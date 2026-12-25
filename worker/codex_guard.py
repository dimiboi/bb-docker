"""Check BB machine directories without opening credentials or walking worktrees."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys

MACHINES = Path("/home/box/.bb-machines")
POLICY = Path("/etc/codex/requirements.toml")
# These are the controller and package-cache homes used by BB Box bootstrap.
BOOTSTRAP_HOMES = ("bb.local-38886", "127.0.0.1-38886")
DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW
LEGACY = str(MACHINES / "*" / "auth.json")
REQUIRED = {
    "/etc/bb-sandbox-canary",
    "/home/box/.codex/auth.json",
    "/home/box/.pi/agent/auth.json",
    "/home/box/.claude.json",
    "/home/box/.claude/.credentials.json",
}


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def endpoints(raw, *, retained=False):
    try:
        import tomllib
    except ImportError:
        raise SystemExit("Managed Codex policy checks require Python 3.11 or newer") from None
    try:
        rules = tomllib.loads(raw.decode())["permissions"]["filesystem"]["deny_read"]
    except (ValueError, KeyError, TypeError):
        raise SystemExit("Invalid Codex permissions.filesystem.deny_read") from None
    require(isinstance(rules, list) and all(isinstance(p, str) for p in rules),
            "Expected Codex deny_read to be a list of paths")
    require(REQUIRED.issubset(rules), "Missing required Codex credential or canary denial")
    names = set()
    for path in rules:
        if retained and path == LEGACY:
            continue
        require(re.fullmatch(r"/[A-Za-z0-9._/-]+", path) and ".." not in Path(path).parts
                and str(Path(path)) == path, "Codex deny_read requires exact absolute paths")
        if path.startswith(str(MACHINES) + "/"):
            name = Path(path).parent.name
            require(path == str(MACHINES / name / "auth.json")
                    and re.fullmatch(r"[a-z0-9][a-z0-9.-]*-[1-9][0-9]{0,4}", name),
                    "Invalid Codex machine denial")
            names.add(name)
    require(names, "Missing Codex machine credential denial")
    return names


def inspect_homes(fd):
    found = {}
    for name in os.listdir(fd):
        require(not name.startswith("."), "Unexpected BB machine directory or set-aside identity")
        try:
            home = os.open(name, DIRECTORY, dir_fd=fd)
        except NotADirectoryError:
            raise SystemExit("Unexpected BB machine directory or set-aside identity") from None
        try:
            require(not any(entry.startswith("auth.json.") for entry in os.listdir(home)),
                    "Unfinished BB credential write")
            try:
                auth = os.stat("auth.json", dir_fd=home, follow_symlinks=False)
            except FileNotFoundError:
                found[name] = False
            else:
                require(stat.S_ISREG(auth.st_mode) and auth.st_nlink == 1, "Unsafe BB machine credential")
                found[name] = True
        finally:
            os.close(home)
    return found


def inventory(root):
    try:
        fd = os.open(root, DIRECTORY)
    except FileNotFoundError:
        return {}, False
    except NotADirectoryError:
        raise SystemExit("Unsafe BB machine root") from None
    try:
        info = os.fstat(fd)
        return inspect_homes(fd), info.st_uid == 0 and not info.st_mode & 0o022
    finally:
        os.close(fd)


def installed():
    try:
        info = POLICY.lstat()
    except FileNotFoundError:
        return None
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
            "Unsafe installed Codex policy")
    return POLICY.read_bytes()


def prepare(root=MACHINES):
    box = pwd.getpwnam("box")
    raw = installed()
    require(raw is not None, "Missing installed Codex policy")
    allowed = endpoints(raw)
    require(allowed.issuperset(BOOTSTRAP_HOMES), "Missing Codex denial for a BB bootstrap home")
    root.mkdir(exist_ok=True)
    fd = os.open(root, DIRECTORY)
    try:
        os.fchown(fd, 0, box.pw_gid)
        os.fchmod(fd, 0o750)
        found = inspect_homes(fd)
        require(allowed.issuperset(found), "Undeclared BB machine directory")
        for name in BOOTSTRAP_HOMES:
            if name not in found:
                os.mkdir(name, mode=0o700, dir_fd=fd)
            home = os.open(name, DIRECTORY, dir_fd=fd)
            try:
                info = os.fstat(home)
                # Retry a mkdir interrupted before fchown. Check and change
                # ownership through the same descriptor.
                if (info.st_uid == 0 and info.st_gid == os.getegid()
                        and stat.S_IMODE(info.st_mode) == 0o700 and not os.listdir(home)):
                    os.fchown(home, box.pw_uid, box.pw_gid)
                    info = os.fstat(home)
                require(info.st_uid == box.pw_uid and info.st_mode & 0o700 == 0o700,
                        "BB bootstrap home must be owned and writable by box")
            finally:
                os.close(home)
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["prepare"]:
            prepare()
        elif sys.argv[1:] == ["inspect"]:
            found, locked = inventory(MACHINES)
            raw = installed()
            print(json.dumps(dict(homes=found, locked=locked,
                                  policy=hashlib.sha256(raw).hexdigest() if raw else None)))
        else:
            raise SystemExit("Expected prepare or inspect")
    except OSError:
        raise SystemExit("Unable to verify BB machine directories or Codex policy") from None
