"""Read the reviewed BB Box pin and verify its input archive for either build."""
import hashlib
import json
import re
import subprocess
import sys
import tarfile
from pathlib import Path


PIN_FILE = "controller/bb-box.json"
IMAGE_PIN = "/etc/bb-box/source.json"
ORIGIN = "https://github.com/ahkohd/bb-box.git"
DIRECTORY = "/opt/bb-box"
SOURCE = "path:" + DIRECTORY
DIST = DIRECTORY + "/dist"
TMPFS = "rw,nosuid,nodev,uid=1000,gid=1000,mode=0755"
STABLE = r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}"


def valid(pin):
    return (isinstance(pin, dict) and pin.keys() == {"origin", "version", "commit", "sha256"}
            and pin["origin"] == ORIGIN
            and all(isinstance(pin[key], str) and re.fullmatch(pattern, pin[key])
                    for key, pattern in (("version", STABLE), ("commit", r"[0-9a-f]{40}"),
                                         ("sha256", r"[0-9a-f]{64}"))))


def read(path):
    try:
        pin = json.loads(path.read_bytes())
        if valid(pin):
            return pin
    except (OSError, ValueError, RecursionError):
        pass
    raise RuntimeError("Invalid reviewed BB Box source pin")


def fetch(pin, archive):
    commit = pin["commit"]
    subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location", "--retry", "3",
                    f"https://codeload.github.com/ahkohd/bb-box/tar.gz/{commit}", "-o", str(archive)],
                   check=True)
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != pin["sha256"]:
            raise RuntimeError("BB Box source archive did not match the pinned SHA-256")
    try:
        with tarfile.open(archive, "r:gz") as source:
            manifest = json.load(source.extractfile(f"bb-box-{commit}/package.json"))
        if manifest.get("name") == "bb-plugin-bb-box" and manifest.get("version") == pin["version"]:
            return
    except (tarfile.TarError, KeyError, ValueError, AttributeError, OSError):
        pass
    raise RuntimeError("BB Box source manifest did not match the pinned plugin and version")


def worker_labels(pin):
    return {"org.opencontainers.image.base.name": ORIGIN.removesuffix(".git"),
            "io.getbb.worker.bb-box-revision": pin["commit"],
            "io.getbb.worker.bb-box-version": pin["version"],
            "io.getbb.worker.bb-box-archive-sha256": pin["sha256"]}


if __name__ == "__main__":
    try:
        record = read(Path(sys.argv[1]))
        fetch(record, Path(sys.argv[2]))
    except (RuntimeError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from None
    print(record["commit"], record["version"], record["sha256"])
