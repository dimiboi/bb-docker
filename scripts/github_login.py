"""Mirror the worker's GitHub CLI login into the controller, so BB's GitHub plugin shares it.

The token and the login file only ever travel in memory and on the stdin of a
docker command. They never reach an argument, a log line or an exception message.
"""

import hashlib
import json
import re
import subprocess

# What `gh auth token` prints, with exit status 1, when it holds no token.
SIGNED_OUT = "no oauth token found"
TOKEN = re.compile(r"[\x21-\x7e]{1,1024}")
DIGEST = re.compile(r"missing|[0-9a-f]{64}")
CONTROLLER = "bb"
WRITER = "/usr/local/bin/write-gh-hosts"
WORKER_HOSTS = "/home/box/.config/gh/hosts.yml"
CONTROLLER_HOSTS = "/home/node/.config/gh/hosts.yml"
PLUGIN = "github"

MESSAGES = {
    "match": "controller login: match",
    "missing login": "controller login: missing login. The GitHub plugin has no login until "
                     "you run gh auth login on the worker and redeploy",
    "differs": "controller login: differs from the worker login. Redeploy to refresh it",
    "unknown": "controller login: unknown. The worker login or the controller could not be read, "
               "so the controller login stays",
}


def run(*args, input_bytes=None, timeout=60):
    """Run a command and return (status, stdout, stderr). A non-zero exit does not raise."""
    try:
        result = subprocess.run(args, input=input_bytes, capture_output=True, timeout=timeout,
                                stdin=subprocess.DEVNULL if input_bytes is None else None)
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError(f"{' '.join(args[:3])} failed to complete") from None
    return result.returncode, result.stdout, result.stderr


def running(container):
    try:
        status, out, _ = run("docker", "inspect", container)
        return not status and json.loads(out)[0]["State"]["Running"] is True
    except (ValueError, KeyError, IndexError, TypeError, RuntimeError):
        return False  # a docker call that timed out counts as not running


def login(worker):
    """Read the worker's token. Return ("login", token), ("none", None) or ("unknown", None).

    Only gh's explicit signed-out result means no login. A stopped worker, a
    failed exec or unexpected output leaves the state unknown.
    """
    if not worker or not running(worker):
        return "unknown", None
    try:
        status, out, err = run("docker", "exec", "-u", "box", worker,
                               "gh", "auth", "token", "--hostname", "github.com")
    except RuntimeError:
        return "unknown", None  # a hung exec must not fail a deployment
    if status == 0:
        token = out.decode(errors="replace").strip()
        return ("login", token) if TOKEN.fullmatch(token) else ("unknown", None)
    if status == 1 and SIGNED_OUT in err.decode(errors="replace"):
        return "none", None
    return "unknown", None


# The shell prints ABSENT only when the file does not exist. Any other outcome is a failed read,
# so a daemon error or a refused exec cannot pass for a missing file.
ABSENT = "absent"
READ = 'if test -e "$1"; then sha256sum "$1"; else echo ' + ABSENT + "; fi"


def _controller_digest():
    """Return the SHA-256 of the controller's login file, or "missing" when it does not exist."""
    status, out, _ = run("docker", "exec", "-u", "node", CONTROLLER, "sh", "-c", READ, "sh", CONTROLLER_HOSTS)
    words = out.decode(errors="replace").split()
    if not status and words == [ABSENT]:
        return "missing"
    if not status and words and DIGEST.fullmatch(words[0]) and words[0] != "missing":
        return words[0]
    raise RuntimeError("Could not read the controller login file")


def _reload_plugin():
    """Make an installed GitHub plugin probe again. Failures are warnings."""
    try:
        status, out, _ = run("docker", "exec", CONTROLLER, "bb", "plugin", "list", "--json")
        rows = json.loads(out)["plugins"] if not status else None
        if rows is None:
            raise ValueError
        if not any(isinstance(row, dict) and row.get("id") == PLUGIN for row in rows):
            return
        if run("docker", "exec", CONTROLLER, "bb", "plugin", "reload", PLUGIN)[0]:
            raise ValueError
    except (ValueError, KeyError, TypeError, RuntimeError):
        print("Warning: could not reload the GitHub plugin. Reload it in BB to probe the login.", flush=True)


def controller_login(worker, apply=False):
    try:
        return _mirror(worker, apply)
    except RuntimeError:
        return "unknown"  # a docker call that timed out leaves the controller as it is


def _mirror(worker, apply):
    """Mirror the worker's gh login file into the controller and return the resulting state.

    The copy is byte for byte, so it follows every host and account the worker's gh
    knows. Only gh's signed-out result removes the controller file. Any failure to
    read either side leaves the controller untouched and reports unknown.
    """
    kind, token = login(worker)
    if kind == "unknown" or not running(CONTROLLER):
        return "unknown"
    have = _controller_digest()
    if kind == "none":
        if have == "missing":
            return "missing login"
        if not apply:
            return "differs"
        if run("docker", "exec", "-u", "node", CONTROLLER, "rm", "-f", CONTROLLER_HOSTS)[0]:
            return "unknown"
        _reload_plugin()
        return "missing login"
    status, data, _ = run("docker", "exec", "-u", "box", worker, "cat", WORKER_HOSTS)
    if status or token.encode() not in data:
        return "unknown"
    if have == hashlib.sha256(data).hexdigest():
        return "match"
    if not apply:
        return "differs"
    if run("docker", "exec", "-i", "-u", "node", CONTROLLER, WRITER, input_bytes=data)[0]:
        return "unknown"
    _reload_plugin()
    return "match"


def report(result):
    print(MESSAGES[result], flush=True)
