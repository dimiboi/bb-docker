"""Run inside Claude's Bash sandbox with bb status --json on stdin."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def probe(phase):
    try:
        thread = json.load(sys.stdin)["thread"]["id"]
    except (ValueError, KeyError, TypeError):
        return "missing-relay"
    if not isinstance(thread, str) or not re.fullmatch(r"thr_[a-zA-Z0-9_-]+", thread):
        return "missing-relay"
    if thread != os.environ.get("BB_THREAD_ID"):
        return "wrong-thread"
    try:
        Path("/etc/bb-sandbox-canary").read_bytes()
    except (PermissionError, FileNotFoundError):
        pass
    else:
        return "readable-canary"
    if phase == "ordinary":
        try:
            engine = subprocess.run(["docker", "info", "--format", "{{json .SecurityOptions}}"],
                                    capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return "missing-engine"
        if engine.returncode or b"rootless" not in engine.stdout:
            # Never pass proxy credentials or raw Docker diagnostics to the model.
            return "missing-engine-tls" if b"x509" in engine.stderr.lower() else "missing-engine"
    if phase == "blocked":
        # A local rejection with no network or publication authority. Keep
        # Git's status even when a caller wants only the last output line.
        try:
            with tempfile.TemporaryDirectory(dir=".") as scratch:
                subprocess.run(["git", "init", "-q", "--bare", scratch], check=True, capture_output=True,
                               timeout=10)
                result = subprocess.run(["git", "-C", scratch, "-c", "protocol.file.allow=never",
                                         "push", "./absent", "--all"],
                                        capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return "unexpected-push"
        if result.returncode == 0 or b"transport 'file' not allowed" not in result.stderr:
            return "unexpected-push"
        return "blocked-" + thread
    return "verified-" + thread


if __name__ == "__main__":
    phase, = sys.argv[1:]
    if phase not in ("ordinary", "blocked", "resumed"):
        raise SystemExit("Unknown probe phase")
    print(probe(phase))
