"""Keep an optional, stopped BuildKit base for disposable local Lima guests."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from scripts.deploy import git, release


BASE = "bb-build-cache"
RECEIPT = ".bb-build-cache.json"
GIB = 1024 ** 3
BUILD_INPUTS = (
    "vm/debian.yaml", "vm/provision.sh", "vm/cache.py", "vm/cache-build.sh",
    "Dockerfile", ".dockerignore", "entrypoint.sh", "controller", "scripts/box_pin.py",
    "worker", "security", "engine",
)
DISPOSABLE = re.compile(r"bb-e2e-(?:full-)?[a-f0-9]{8}")


def fingerprint(revision):
    tree = git("ls-tree", "-rz", revision, "--", *BUILD_INPUTS)
    return hashlib.sha256(tree).hexdigest()


@contextmanager
def locked(home):
    if home.is_symlink():
        raise SystemExit("Refusing a symlinked Lima home")
    home.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(home / ".bb-build-cache.lock", os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def exists(path):
    return path.exists() or path.is_symlink()


def read_receipt(path):
    if path.is_symlink() or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("base") == BASE else {}


def disk_file(vm):
    for name in ("disk", "diffdisk"):
        path = vm.directory / name
        if path.is_file() and not path.is_symlink():
            return path
    raise RuntimeError("Cannot identify the Lima base disk")


def seal(vm):
    stat = disk_file(vm).stat()
    config = hashlib.sha256((vm.directory / "lima.yaml").read_bytes()).hexdigest()
    return dict(config=config, disk=[stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns])


def stopped(vm):
    if not vm.owned():
        return False
    try:
        row = json.loads(vm.lima("list", "--json", BASE, capture=True))
        return row.get("name") == BASE and row.get("status") == "Stopped"
    except (OSError, ValueError, AttributeError, subprocess.CalledProcessError):
        return False


def create(vm, revision):
    home = vm.directory.parent
    receipt = home / RECEIPT
    if vm.name != BASE or git("status", "--porcelain"):
        raise SystemExit("Prepare the Lima base from a clean committed checkout")
    with locked(home):
        if exists(receipt) or exists(vm.directory):
            raise SystemExit("A Lima base already exists. Remove it before refresh.")
        if shutil.disk_usage(home).free < 16 * GIB:
            raise SystemExit("Allow at least 16 GiB of free host storage to prepare the Lima base")
        inputs = fingerprint(revision)
        fd = os.open(receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(dict(base=BASE), stream)
        try:
            print(f"Preparing Lima build cache from {revision}", flush=True)
            with tempfile.TemporaryDirectory(prefix="bb-lima-template-") as scratch:
                template = Path(scratch) / "debian.yaml"
                template.write_bytes(git("show", revision + ":vm/debian.yaml"))
                vm.start(template=template)
            vm.script("provision", "full", revision=revision)
            vm.ssh("umask 077 && mkdir /srv/bb/cache-source && tar -xf - -C /srv/bb/cache-source",
                   release(revision))
            vm.ssh("cd /srv/bb/cache-source && bash vm/cache-build.sh")
            vm.ssh("rm -rf /srv/bb/cache-source")
            vm.script("cache-build", "check", revision=revision)
            vm.stop()
            if not stopped(vm):
                raise RuntimeError("Lima base did not stop cleanly")
            receipt.write_text(json.dumps(dict(base=BASE, inputs=inputs, seal=seal(vm))) + "\n")
        except BaseException:
            if vm.owned():
                vm.stop(destroy=True)
            if not exists(vm.directory):
                receipt.unlink()
            raise
    print(f"Stopped Lima build cache ready: {BASE}", flush=True)


def delete(vm):
    with locked(vm.directory.parent):
        receipt = vm.directory.parent / RECEIPT
        if vm.name != BASE or not read_receipt(receipt) or not stopped(vm):
            raise SystemExit("Refusing to delete an unrecognized or running Lima base")
        vm.stop(destroy=True)
        receipt.unlink()


def independent_clone(base, guest, original):
    try:
        if not guest.owned():
            return False
        disk = disk_file(guest)
        return disk.stat().st_nlink == 1 and not disk.samefile(disk_file(base)) and seal(base) == original
    except (OSError, RuntimeError):
        return False


def try_clone(factory, guest, revision):
    home = guest.directory.parent
    receipt = home / RECEIPT
    if home.is_symlink() or not exists(receipt):
        return False
    if not DISPOSABLE.fullmatch(guest.name) or exists(guest.directory):
        raise SystemExit("Refusing to clone over an existing or non-disposable VM")
    with locked(home):
        if exists(guest.directory):
            raise SystemExit("Refusing to clone over an existing VM")
        record = read_receipt(receipt)
        base = factory(BASE)
        try:
            local_setup_edits = git("diff", revision, "--", "vm/debian.yaml", "vm/provision.sh", "vm/cache-build.sh")
            ready = (not local_setup_edits and record.get("inputs") == fingerprint(revision) and stopped(base)
                     and record.get("seal") == seal(base))
        except (OSError, RuntimeError):
            ready = False
        if not ready:
            print("Lima build cache unavailable or stale. Starting a fresh guest.", flush=True)
            return False
        disk = disk_file(base).stat()
        if shutil.disk_usage(home).free < disk.st_blocks * 512 + 4 * GIB:
            print("Insufficient free space to allow for a Lima clone. Starting a fresh guest.", flush=True)
            return False
        try:
            guest.lima("clone", "-y", "--start=false", "--ssh-port=0", BASE, guest.name)
        except subprocess.CalledProcessError as error:
            if exists(guest.directory):
                if not independent_clone(base, guest, record["seal"]):
                    raise RuntimeError(f"Refusing to remove an unverified Lima clone: {guest.name}") from error
                guest.stop(destroy=True)
                if exists(guest.directory):
                    raise RuntimeError(f"Lima did not remove the failed clone: {guest.name}") from error
            print(f"Lima clone failed ({error.returncode}). Starting a fresh guest.", flush=True)
            return False
        if not independent_clone(base, guest, record["seal"]):
            raise RuntimeError("Could not verify the independent Lima clone")
    print(f"Using stopped Lima build cache {BASE} for {guest.name}", flush=True)
    return True
