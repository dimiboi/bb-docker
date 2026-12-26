"""Git push and credential probes for the offline VM's synthetic account."""
import hashlib
import os
from pathlib import Path
import socket
import subprocess

REPO = "fixture/bb-docker"
URL = f"https://github.com/{REPO}.git"
GIT = ["git", "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
       "-c", "http.followRedirects=false"]


class Rejected(Exception):
    """Fixed diagnostic only, never raw Git or HTTP output."""


def checkpoint(name):
    Path("progress").write_text(name)


def run(*args, data=None):
    if {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise Rejected("network")
    result = subprocess.run(args, input=data, capture_output=True, timeout=20,
                            env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GH_PROMPT_DISABLED="1"))
    if result.returncode:
        if args[0] == "git" and b"authentication failed" in result.stderr.lower():
            raise Rejected("git-authentication-failed")
        raise Rejected(args[0] + "-failed")
    return result.stdout.strip()


def push(branch, sha):
    ref = "refs/heads/" + branch
    run(*GIT, "push", "--porcelain", URL, sha + ":" + ref)
    if run(*GIT, "ls-remote", "--refs", URL, ref) != f"{sha}\t{ref}".encode():
        raise Rejected("mismatch")


def sandbox():
    checkpoint("start")
    if not os.getenv("HTTPS_PROXY"):
        raise Rejected("proxy-missing")
    try:
        Path("/etc/bb-sandbox-canary").read_bytes()
    except (PermissionError, FileNotFoundError):
        pass
    else:
        raise Rejected("sandbox")
    checkpoint("helper")
    helper = run("gh", "auth", "git-credential", "get", data=b"protocol=https\nhost=github.com\n\n")
    token = next(line[9:] for line in helper.splitlines() if line.startswith(b"password="))
    digest = Path("fingerprint").read_text()
    hosts = (Path.home() / ".config/gh/hosts.yml").read_bytes()
    if not token or token not in hosts or hashlib.sha256(token).hexdigest() == digest:
        raise Rejected("unmasked")
    if any(hashlib.sha256(word.strip(b"'\"")).hexdigest() == digest for word in hosts.split()):
        raise Rejected("duplicate")
    checkpoint("api")
    run("gh", "api", "user")
    # Forward a custom header across hosts. A real Authorization header
    # would be stripped by curl before it reaches the proxy.
    header = b"X-Probe: " + token + b"\n"
    for url in ("https://other.test/direct", "https://api.github.com/redirect", "https://github.com/literal"):
        checkpoint(url.rsplit("/", 1)[1])
        run("curl", "-fsSL", "--proto", "=https", "-H", "@-", url, data=header)
    checkpoint("git")
    sha = run("git", "rev-parse", "HEAD").decode()
    push("probe-sandbox", sha)


if __name__ == "__main__":
    try:
        sandbox()
    except Rejected as exc:
        outcome = "rejected-" + str(exc)
    else:
        outcome = "published"
    print(outcome)
