"""Require the reviewed upstream BB Box source in disposable guests."""
import json
import sys


ORIGIN = "https://github.com/ahkohd/bb-box.git"
PIN = "6f4e3ff86e853e7d385956ea6c1a3bce7885d413"


def check_source(raw):
    try:
        source = json.loads(raw)
        if (source.get("requested") == f"git:{ORIGIN}@{PIN}"
                and source.get("resolved") == f"{ORIGIN}@{PIN} ({PIN[:12]})"):
            return
    except (ValueError, AttributeError):
        pass
    raise SystemExit("VM BB Box requested and resolved sources must match the reviewed upstream pin")


if __name__ == "__main__":
    check_source(sys.stdin.buffer.read())
