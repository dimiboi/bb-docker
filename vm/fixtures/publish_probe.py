"""Publication protocol experiment. Only for the offline VM's synthetic account."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess

REPO = "fixture/bb-docker"
URL = f"https://github.com/{REPO}.git"
PULLS = f"repos/{REPO}/pulls"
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
        error = result.stderr.lower()
        reason = next((name for name in ("certificate", "authentication failed", "403", "401", "502",
                                         "permission denied", "no such host", "proxy", "tls", "eof",
                                         "could not resolve", "refused", "login") if name.encode() in error),
                      "failed")
        raise Rejected(args[0] + "-" + reason.replace(" ", "-"))
    return result.stdout.strip()


def tip(ref):
    line = run(*GIT, "ls-remote", "--refs", URL, ref).decode()
    if not line:
        return None
    if not re.fullmatch(r"[a-f0-9]{40}\t" + re.escape(ref), line):
        raise Rejected("unexpected-ref")
    return line[:40]


def publish(branch, sha, previous, approved):
    # Both the authorization input and the remote here are VM fixtures.
    if (approved != (REPO, branch, sha) or not re.fullmatch("probe-[a-z]+", branch)
            or not re.fullmatch("[a-f0-9]{40}", sha)):
        raise Rejected("scope")
    ref = "refs/heads/" + branch
    current = tip(ref)
    if current != sha:
        if current != previous:
            raise Rejected("stale")
        if current:
            run("git", "merge-base", "--is-ancestor", current, sha)
        run(*GIT, "push", "--porcelain", "--force-with-lease=" + ref + ":" + (current or ""),
            URL, sha + ":" + ref)
        if tip(ref) != sha:
            raise Rejected("mismatch")
    existing = json.loads(run("gh", "api", f"{PULLS}?state=open&base=main&head=fixture:{branch}"))
    if not existing:
        existing = [json.loads(run("gh", "api", PULLS, "-f", "head=" + branch,
                                   "-f", "base=main", "-f", "title=Offline fixture"))]
    if len(existing) != 1 or existing[0]["head"]["sha"] != sha or existing[0]["head"]["ref"] != branch:
        raise Rejected("unexpected-pr")
    return existing[0]["number"]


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
    if any(hashlib.sha256(word).hexdigest() == digest for word in hosts.split()):
        raise Rejected("duplicate")
    checkpoint("api")
    run("gh", "api", "user")
    # Forward a custom header across hosts. A real Authorization header
    # would be stripped by curl before it reaches the proxy.
    for url in ("https://other.test/direct", "https://api.github.com/redirect"):
        checkpoint(url.rsplit("/", 1)[1])
        run("curl", "-fsSL", "--proto", "=https", "-H", "@-", url, data=b"X-Probe: " + token + b"\n")
    checkpoint("git")
    sha = run("git", "rev-parse", "HEAD").decode()
    publish("probe-sandbox", sha, None, (REPO, "probe-sandbox", sha))


if __name__ == "__main__":
    try:
        sandbox()
    except Rejected as exc:
        outcome = "rejected-" + str(exc)
    else:
        outcome = "published"
    Path("outcome").write_text(outcome)
    print(outcome)
