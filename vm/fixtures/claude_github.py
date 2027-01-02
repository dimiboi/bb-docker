"""Run inside Claude's Bash sandbox. Print verified-<thread> or one reason word, never a token or a response body.

The expected token digest is beside this file. Only digests of the synthetic login are ever compared.
"""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

EXPECTED = Path(__file__).with_name("github-digest")
PUBLIC = "https://github.com/octocat/Hello-World.git"
DOWN = (b"Could not resolve host", b"timed out", b"dial tcp", b"Failed to connect", b"Connection refused")


def digest(value):
    return hashlib.sha256(value.strip()).hexdigest()


def run(*args, cwd=None, data=None):
    return subprocess.run(args, cwd=cwd, input=data, capture_output=True, timeout=120,
                          env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))


def unreachable(result):
    return any(marker in result.stderr for marker in DOWN)


def credential(expected):
    """gh and Git's own credential helper must both return the worker's login, not a placeholder."""
    token = run("gh", "auth", "token", "--hostname", "github.com")
    if token.returncode or digest(token.stdout) != expected:
        return "gh-token"
    filled = run("git", "credential", "fill", data=b"protocol=https\nhost=github.com\n\n")
    password = re.search(rb"^password=(.*)$", filled.stdout, re.MULTILINE)
    if filled.returncode or not password or digest(password[1]) != expected:
        return "git-credential"
    return None


def remote():
    listed = run("git", "ls-remote", PUBLIC, "HEAD")
    if listed.returncode:
        return "network" if unreachable(listed) else "ls-remote"
    return None


def push_and_discovery():
    with tempfile.TemporaryDirectory(dir=".") as scratch:
        (Path(scratch) / "file").write_text("github check\n")
        for step in (("init", "-q"), ("add", "file"),
                     ("-c", "user.name=GitHub check", "-c", "user.email=check@example.invalid",
                      "-c", "commit.gpgsign=false", "commit", "-qm", "github check"),
                     ("remote", "add", "origin", PUBLIC)):
            if run("git", *step, cwd=scratch).returncode:
                return "push"
        # GitHub answers a synthetic token with its own 401, which proves the request got there.
        pushed = run("git", "push", "--dry-run", "origin", "HEAD:refs/heads/github-check", cwd=scratch)
        if unreachable(pushed):
            return "network"
        if pushed.returncode == 0 or b"Invalid username or token" not in pushed.stderr:
            return "push"
        # gh must read the https origin, find github.com and then reach the API, which rejects the token.
        viewed = run("gh", "repo", "view", "--json", "name", cwd=scratch)
        if unreachable(viewed):
            return "network"
        if viewed.returncode == 0 or b"known GitHub host" in viewed.stderr or b"401" not in viewed.stderr:
            return "discovery"
    return None


def main():
    thread = os.environ.get("BB_THREAD_ID", "")
    if not re.fullmatch(r"thr_[a-zA-Z0-9_-]+", thread):
        return "wrong-thread"
    try:
        expected = EXPECTED.read_text().strip()
        failure = credential(expected) or remote() or push_and_discovery()
    except subprocess.TimeoutExpired:
        failure = "timeout"
    except (OSError, ValueError, subprocess.SubprocessError):
        failure = "no-fixture"
    return failure or "verified-" + thread


if __name__ == "__main__":
    phase, = sys.argv[1:]
    if phase != "github":
        raise SystemExit("Unknown probe phase")
    print(main())
