"""Run inside Claude's Bash sandbox with bb status --json on stdin."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from urllib.parse import urlsplit
import sys
import tempfile


def engine_failure(result):
    # Expose only fixed categories, never proxy URLs, environment or raw errors.
    proxy = urlsplit(os.getenv("HTTPS_PROXY", ""))
    context = subprocess.run(["/usr/bin/docker", "context", "show"], capture_output=True)
    signals = {
        "wrapper": shutil.which("docker") == "/usr/local/bin/docker",
        "dev": context.stdout.strip() == b"dev-engine",
        "config-writable": os.access(os.path.expanduser("~/.docker"), os.W_OK),
        "override": bool(os.getenv("DOCKER_CONTEXT") or os.getenv("DOCKER_HOST")),
        "proxy": proxy.scheme == "http" and proxy.hostname == "127.0.0.1",
        "proxy-auth": bool(proxy.username),
        "nonzero": result.returncode != 0,
    }
    errors = result.stderr.lower()
    for word in (b"127.0.0.1", b"bb-engine", b"lookup", b"proxy", b"tunnel", b"403", b"407",
                 b"tls", b"x509", b"certificate", b"permission denied", b"refused", b"read-only",
                 b"unknown authority", b"ip sans", b"valid for", b"reset", b"timeout", b"eof",
                 b"cannot connect", b"invalid", b"traceback"):
        if word in errors:
            signals["error-" + word.decode().replace(" ", "-")] = True
    Path(__file__).with_name("engine-check-failed").write_text(" ".join(key for key, value in signals.items() if value))


def probe(blocked):
    try:
        thread = json.load(sys.stdin)["thread"]["id"]
    except (ValueError, KeyError, TypeError):
        return "missing-relay"
    if thread != os.environ.get("BB_THREAD_ID"):
        return "wrong-thread"
    try:
        Path("/etc/bb-sandbox-canary").read_bytes()
    except (PermissionError, FileNotFoundError):
        pass
    else:
        return "readable-canary"
    engine = subprocess.run(["docker", "info", "--format", "{{json .SecurityOptions}}"],
                            capture_output=True, timeout=30)
    if engine.returncode or b"rootless" not in engine.stdout:
        engine_failure(engine)
    if blocked:
        # A local rejection with no network or publication authority. Keep
        # Git's status even when a caller wants only the last output line.
        with tempfile.TemporaryDirectory(dir=".") as scratch:
            subprocess.run(["git", "init", "-q", "--bare", scratch], check=True)
            result = subprocess.run(["git", "-C", scratch, "-c", "protocol.file.allow=never",
                                     "push", "./absent", "--all"],
                                    capture_output=True, timeout=10)
            if result.returncode == 0 or b"transport 'file' not allowed" not in result.stderr:
                return "unexpected-push"
        return "blocked-" + thread
    return "verified-" + thread


if __name__ == "__main__":
    print(probe(sys.argv[1] == "blocked"))
