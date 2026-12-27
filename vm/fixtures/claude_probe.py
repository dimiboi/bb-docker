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
            expected = Path(__file__).with_name("engine-id").read_text(encoding="utf-8").strip()
            if not expected:
                return "missing-engine"
            engine = subprocess.run(["docker", "info", "--format", "[{{json .ID}},{{json .SecurityOptions}}]"],
                                    capture_output=True, timeout=30)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return "missing-engine"
        if engine.returncode:
            # Never pass proxy credentials or raw Docker diagnostics to the model.
            return "missing-engine-tls" if b"x509" in engine.stderr.lower() else "missing-engine"
        try:
            observed, security_options = json.loads(engine.stdout)
        except (TypeError, ValueError):
            return "missing-engine"
        if (not isinstance(observed, str) or observed.strip() != expected
                or not isinstance(security_options, list)
                or not all(isinstance(option, str) for option in security_options)
                or "name=rootless" not in security_options):
            return "missing-engine"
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
