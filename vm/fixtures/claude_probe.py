"""Run inside Claude's Bash sandbox with bb status --json on stdin."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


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
        # Never pass proxy credentials or raw Docker diagnostics to the model.
        return "missing-engine-tls" if b"x509" in engine.stderr.lower() else "missing-engine"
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
