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


def inventory(root):
    # lstat every level. In particular reject set-aside identities, aliases and
    # unfinished enrollment writes, even when auth.json itself is absent.
    try:
        info = root.lstat()
    except FileNotFoundError:
        return {}, False
    require(stat.S_ISDIR(info.st_mode), "Unsafe BB machine root")
    found = {}
    for folder in root.iterdir():
        require(stat.S_ISDIR(folder.lstat().st_mode) and not folder.name.startswith("."),
                "Unexpected BB machine directory or set-aside identity")
        require(not any(p.name.startswith("auth.json.") for p in folder.iterdir()),
                "Unfinished BB credential write")
        try:
            auth = (folder / "auth.json").lstat()
        except FileNotFoundError:
            found[folder.name] = False
        else:
            require(stat.S_ISREG(auth.st_mode) and auth.st_nlink == 1, "Unsafe BB machine credential")
            found[folder.name] = True
    return found, info.st_uid == 0 and not info.st_mode & 0o022


def installed():
    try:
        info = POLICY.lstat()
    except FileNotFoundError:
        return None
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
            "Unsafe installed Codex policy")
    return POLICY.read_bytes()


def prepare():
    box = pwd.getpwnam("box")
    raw = installed()
    require(raw is not None, "Missing installed Codex policy")
    allowed = endpoints(raw)
    found, _ = inventory(MACHINES)
    require(allowed.issuperset(found), "Undeclared BB machine directory")
    # Run before BB Box signals readiness. Only the endpoint directories
    # belong to box. Ordinary bootstrap writes inside an existing directory.
    MACHINES.mkdir(exist_ok=True)
    fd = os.open(MACHINES, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchown(fd, 0, box.pw_gid)
        os.fchmod(fd, 0o750)
        for name in allowed - found.keys():
            os.mkdir(name, mode=0o700, dir_fd=fd)
            os.chown(name, box.pw_uid, box.pw_gid, dir_fd=fd, follow_symlinks=False)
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
