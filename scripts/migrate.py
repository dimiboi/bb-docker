"""Prepare the verified home volume for a managed worker's native BB Box rebuild."""

import hashlib
import json
import os
from pathlib import PurePosixPath
import re
import stat
import subprocess
import tarfile
import tempfile
import uuid


HOME = "/home/box"
BOX_LABEL = "bbbox.box"
INSTALL_LABEL = "bbbox.install"
MIGRATION_LABEL = "io.getbb.worker.home-migration"
RECEIPT_VERSION = 2
CONTAINER_ID = re.compile(r"[a-f0-9]{64}")
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")
MACHINE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
PRIVATE_STATE_ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError,
                        tarfile.TarError, EOFError)
OPEN_SPEC_LINKS = (".npm-global/bin/openspec", ".local/bin/openspec")
QUARANTINE_SUFFIX = ".bbbox-legacy"
COPY_TIMEOUT = 3600

# All arguments after the script are fixed, validated relative paths. Move
# within the same directory so a relative link still resolves from there.
RESTORE = """
set -eu
existing=$(find . -mindepth 1 -maxdepth 1 -print -quit)
test -z "$existing"
tar -xpf - --numeric-owner --same-owner --delay-directory-restore \
    --xattrs --xattrs-include='*' --acls
for source do
    parent=${source%/*}
    prefix=${parent%/*}
    target=$source.bbbox-legacy
    test ! -L "$prefix"
    test -d "$prefix"
    test ! -L "$parent"
    test -d "$parent"
    test -L "$source"
    test ! -e "$target"
    test ! -L "$target"
    mv -T -- "$source" "$target"
done
sync -f .
"""


def _require(ok, message):
    if not ok:
        raise RuntimeError(message)


def _docker(action, *args, stdin=None, stdout=subprocess.PIPE, timeout=60, missing=False):
    # Stop output may name private threads. Tar and Docker errors may contain
    # home paths or link targets. Keep every subprocess diagnostic private.
    try:
        result = subprocess.run(
            ["docker", *args], stdin=subprocess.DEVNULL if stdin is None else stdin,
            stdout=stdout, stderr=subprocess.PIPE if missing else subprocess.DEVNULL,
            timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError(f"Worker home migration could not finish {action}.") from None
    if missing and result.returncode and b"no such volume" in result.stderr.lower():
        return None
    _require(result.returncode == 0, f"Worker home migration failed during {action}.")
    return result.stdout


def _worker(worker, box_id, install, *, volume=None):
    ids = _docker("worker lookup", "ps", "-aq", "--no-trunc", "--filter",
                  f"label={BOX_LABEL}={box_id}")
    _require(ids.splitlines() == [worker.encode()], "Expected one container for the managed BB Box.")
    item = json.loads(_docker("worker inspection", "container", "inspect", worker))[0]
    labels = item["Config"]["Labels"]
    _require(item["Id"] == worker and labels.get(BOX_LABEL) == box_id
             and labels.get(INSTALL_LABEL) == install and labels.get("bbbox.backend") == "docker"
             and labels.get("bbbox.thread") == "operator"
             and re.fullmatch(r"/bbbox-" + re.escape(box_id) + r"(?:-[0-9a-f]{8})?", item["Name"]),
             "The container no longer identifies the expected managed BB Box.")
    mounts = item["Mounts"] + [{"Destination": path}
                              for path in (item["HostConfig"].get("Tmpfs") or {})]
    home = PurePosixPath(HOME)
    home_mounts = []
    for mount in mounts:
        destination = PurePosixPath(mount["Destination"])
        if destination == home or destination in home.parents or home in destination.parents:
            home_mounts.append(mount)
    if volume is None:
        _require(not home_mounts, "Expected a legacy home entirely in the worker's writable layer.")
    else:
        _require(len(home_mounts) == 1 and home_mounts[0]["Destination"] == HOME
                 and home_mounts[0].get("Type") == "volume" and home_mounts[0].get("Name") == volume
                 and home_mounts[0].get("RW") is True,
                 "The replacement does not mount the expected writable BB Box home volume.")
    return item


def _running(item):
    state = item["State"]
    return (state["Status"] == "running" and state["Running"] is True
            and state["Paused"] is False and state["Restarting"] is False and state["Pid"] > 0)


def _stopped(item, *, allow_created=False):
    state = item["State"]
    stopped = (state["Status"] == "exited" and state["FinishedAt"]
               or allow_created and state["Status"] == "created")
    _require(stopped and state["Running"] is False
             and state["Paused"] is False and state["Restarting"] is False
             and state["Pid"] == 0,
             "BB Box did not leave its worker stopped.")
    return (item["Name"], item["Image"], state["StartedAt"], state["FinishedAt"],
            item["RestartCount"])


def _volume(name):
    value = _docker("volume inspection", "volume", "inspect", name, missing=True)
    return json.loads(value)[0] if value is not None else None


def _check_volume(volume, labels, name, recovery):
    _require(volume is not None and volume["Name"] == name and volume["Driver"] == "local"
             and volume["Scope"] == "local" and not volume["Options"]
             and volume["Labels"] == labels and volume["CreatedAt"], recovery)


def _attachments(name, recovery, *, worker=None):
    ids = _docker("volume attachment check", "ps", "-aq", "--no-trunc", "--filter",
                  f"volume={name}")
    _require(ids.splitlines() == ([worker.encode()] if worker else []), recovery)


def _helper(name, image, read_only=False):
    mount = f"type=volume,source={name},target=/migration,volume-nocopy"
    if read_only:
        mount += ",readonly"
    return (
        "run", "--rm", "--interactive", "--pull", "never", "--network", "none",
        "--log-driver", "none", "--read-only", "--security-opt", "no-new-privileges",
        "--user", "0:0", "--cap-drop", "ALL", "--cap-add", "DAC_OVERRIDE",
        "--cap-add", "CHOWN", "--cap-add", "FOWNER", "--cap-add", "FSETID",
        "--cap-add", "SETFCAP", "--workdir", "/migration", "--mount", mount,
        "--env", "PATH=/usr/sbin:/usr/bin:/sbin:/bin", "--env", "TAR_OPTIONS=",
        "--entrypoint", "/bin/sh", image,
    )


def _private(path, *, directory):
    info = path.lstat()
    matches = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    _require(matches and info.st_uid == os.geteuid() and not info.st_mode & 0o077
             and (directory or info.st_nlink == 1),
             "Worker home migration requires private deployment files and directories.")


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_file(path, write):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".copy-", delete=False) as file:
        temporary = path.parent / os.path.basename(file.name)
        result = write(file)
        file.flush()
        os.fsync(file.fileno())
        # Publish once, preserving existing and interrupted files for review.
        os.link(temporary, path)
        temporary.unlink()
        _sync_directory(path.parent)
        return result


def _digest(file):
    digest = hashlib.sha256()
    for block in iter(lambda: file.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


def _archive_path(name):
    if name.startswith("./"):
        name = name[2:]
    if name in (".", ""):
        return "."
    _require(all(part not in ("", ".", "..") for part in name.split("/")),
             "The home archive contains an unsafe path.")
    return name


def _read_archive(file):
    entries, anchors = {}, {}
    file.seek(0)
    with tarfile.open(fileobj=file, mode="r:") as archive:
        for member in archive:
            path = _archive_path(member.name)
            _require(path not in entries, "The home archive contains a duplicate path.")
            _require(member.type in (tarfile.DIRTYPE, tarfile.REGTYPE, tarfile.AREGTYPE,
                                     tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE),
                     "The home archive contains an unsupported file type.")
            metadata = (member.uid, member.gid, member.mode & 0o7777)
            if member.islnk():
                target = _archive_path(member.linkname)
                _require(target in anchors and entries[target][0] != tarfile.DIRTYPE
                         and entries[target][1] == metadata,
                         "The home archive contains an invalid hard link.")
                entries[path] = entries[target]
                anchors[path] = anchors[target]
                continue
            payload = None
            if member.isreg():
                with archive.extractfile(member) as content:
                    payload = _digest(content)
            elif member.issym():
                payload = member.linkname
            attrs = tuple(sorted((key, value) for key, value in member.pax_headers.items()
                                 if key.startswith("SCHILY.xattr.") or key.startswith("SCHILY.acl.")))
            kind = tarfile.REGTYPE if member.isreg() else member.type
            entries[path] = kind, metadata, payload, attrs
            anchors[path] = path

        # tarfile accepts some archives with no end marker. A successful copy
        # must include the complete tar terminator and only padding after it.
        file.seek(archive.offset)
        _require(file.read(1024) == bytes(1024)
                 and all(block.count(0) == len(block)
                         for block in iter(lambda: file.read(1024 * 1024), b"")),
                 "The home archive is incomplete.")

    _require("." in entries and entries["."][0] == tarfile.DIRTYPE,
             "The home archive is missing its root directory.")
    for path in entries:
        if path == ".":
            continue
        parent = path.rpartition("/")[0] or "."
        _require(parent in entries and entries[parent][0] == tarfile.DIRTYPE,
                 "The home archive has an entry beneath a non-directory.")
    return entries, anchors


def _manifest(entries, anchors, moves):
    """Describe the filesystem independently of tar ordering and hard-link anchors."""
    canonical = {}
    for path, anchor in anchors.items():
        mapped = moves.get(path, path)
        canonical[anchor] = min(canonical.get(anchor, mapped), mapped)
    return {moves.get(path, path): (*entry, canonical[anchors[path]])
            for path, entry in entries.items()}


def _matches_restore(expected, actual):
    # UGOS adds this archive flag even to a new empty volume. Allow only
    # that addition. An existing attribute must survive byte for byte.
    archive_bit = ("SCHILY.xattr.ug.archive_bit", "\x13\0\0\0")
    if expected.keys() != actual.keys():
        return False
    for path, entry in expected.items():
        restored = actual[path]
        if restored == entry:
            continue
        kind, metadata, payload, attrs, anchor = entry
        if any(key == archive_bit[0] for key, _ in attrs):
            return False
        with_flag = tuple(sorted((*attrs, archive_bit)))
        if restored != (kind, metadata, payload, with_flag, anchor):
            return False
    return True


def _summaries(file):
    entries, anchors = _read_archive(file)
    moves = {}
    for path in OPEN_SPEC_LINKS:
        parent = path.rpartition("/")[0]
        for directory in (parent, parent.rpartition("/")[0]):
            _require(directory not in entries or entries[directory][0] != tarfile.SYMTYPE,
                     "An OpenSpec search directory is a symlink. Resolve that directory layout "
                     "privately on the original worker before retrying migration.")
        if path in entries and entries[path][0] == tarfile.SYMTYPE:
            destination = path + QUARANTINE_SUFFIX
            _require(destination not in entries, "An OpenSpec quarantine path is already occupied.")
            moves[path] = destination
    expected = _manifest(entries, anchors, moves)
    return entries, anchors, expected, tuple(moves)


def _capture(file, worker, unchanged):
    _docker("stopped home backup", "cp", f"{worker}:{HOME}/.", "-", stdout=file,
            timeout=COPY_TIMEOUT)
    unchanged()
    _, _, restored, moves = _summaries(file)
    file.seek(0)
    return restored, moves, _digest(file)


def _migration_directory(root, worker, box_id, image_id, *, create=False):
    _require(CONTAINER_ID.fullmatch(worker)
             and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", box_id)
             and IMAGE_ID.fullmatch(image_id),
             "Worker home migration needs full container and image IDs and a stable box ID.")
    _private(root, directory=True)
    directory = root
    for part in ("migrations", box_id):
        child = directory / part
        if create:
            child.mkdir(mode=0o700, exist_ok=True)
        _private(child, directory=True)
        if create:
            _sync_directory(directory)
        directory = child
    return directory


def _install_id():
    install = json.loads(_docker("BB Box install lookup", "exec", "bb", "bb", "box", "install-id",
                                 "--json"))["installId"]
    _require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", install), "Invalid BB Box install identity.")
    return install


def _labels(install, box_id, token):
    return {INSTALL_LABEL: install, BOX_LABEL: box_id, "bbbox.home": "true", MIGRATION_LABEL: token}


def _read_receipt(path, recovery):
    try:
        _private(path, directory=False)
        receipt = json.loads(path.read_text())
    except (OSError, ValueError, RuntimeError):
        raise RuntimeError(f"The migration receipt is missing, invalid or not private. {recovery}") from None
    _require(isinstance(receipt, dict) and receipt.get("version") == RECEIPT_VERSION
             and all(isinstance(receipt.get(key), str) and receipt[key] for key in
                     ("worker", "machine_id", "install", "box", "image", "token", "volume_created", "sha256"))
             and CONTAINER_ID.fullmatch(receipt["worker"])
             and MACHINE_ID.fullmatch(receipt["machine_id"])
             and IMAGE_ID.fullmatch(receipt["image"])
             and re.fullmatch(r"[a-f0-9]{32}", receipt["token"])
             and re.fullmatch(r"[a-f0-9]{64}", receipt["sha256"]),
             f"The migration receipt is incomplete or from an unsupported version. {recovery}")
    return receipt


def _verify_backup(backup, receipt, recovery):
    try:
        _private(backup, directory=False)
        with backup.open("rb") as file:
            matches = _digest(file) == receipt["sha256"]
    except (OSError, RuntimeError):
        raise RuntimeError(f"The saved home backup is missing or unreadable. {recovery}") from None
    _require(matches, f"The saved home backup failed its integrity check. {recovery}")


def prepare(root, worker, box_id, image_id, machine_id):
    """Stop the legacy worker and verify its home volume before native rebuild.

    The caller holds the deployment lock and has checked the BB Box pin, idle
    state and existing BB machine ID. A failure prevents native rebuild.
    """
    try:
        _prepare(root, worker, box_id, image_id, machine_id)
    except PRIVATE_STATE_ERRORS:
        raise RuntimeError("Worker home migration could not validate its private files or Docker state. "
                           "Preserve the original worker, volume and migration artifacts for manual review.") from None


def _prepare(root, worker, box_id, image_id, machine_id):
    _require(isinstance(machine_id, str) and MACHINE_ID.fullmatch(machine_id),
             "Worker home migration requires the verified BB machine ID.")
    directory = _migration_directory(root, worker, box_id, image_id, create=True)
    name = f"bbbox-{box_id}-home"
    recovery = (
        f"Home volume {name} has no matching verified migration. Manual review is required. "
        f"Keep the original worker and all artifacts in migrations/{box_id}/. Preserve the volume "
        "independently if it exists. To rebaseline, first confirm the original worker is authoritative, "
        "then free the volume name and set aside the old backup, receipt and any partial files "
        "in a private recovery location."
    )
    install = _install_id()
    _require(_docker("target image lookup", "image", "inspect", "--format", "{{.Id}}",
                     image_id).strip() == image_id.encode(), "The target worker image is unavailable.")

    volume = _volume(name)
    receipt_file = directory / "receipt.json"
    receipt = None
    if receipt_file.exists() or receipt_file.is_symlink():
        receipt = _read_receipt(receipt_file, recovery)
        token = receipt["token"]
        _require(receipt["worker"] == worker and receipt["install"] == install
                 and receipt["box"] == box_id and receipt["machine_id"] == machine_id
                 and receipt["image"] == image_id,
                 f"The saved receipt belongs to a different source, machine or target image. {recovery}")
    else:
        _require(volume is None and not any(directory.iterdir()), recovery)
        token = uuid.uuid4().hex
    labels = _labels(install, box_id, token)
    backup = directory / f"home-{token}.tar"
    if receipt is not None:
        _check_volume(volume, labels, name, recovery)
        _require(volume["CreatedAt"] == receipt["volume_created"], recovery)
        _attachments(name, recovery)
        _verify_backup(backup, receipt, recovery)

    original = _worker(worker, box_id, install)
    if _running(original):
        _docker("BB Box stop", "exec", "bb", "bb", "box", "stop", box_id, "--machine",
                stdout=subprocess.DEVNULL)
        original = _worker(worker, box_id, install)
    stopped = _stopped(original)

    def unchanged():
        _require(_stopped(_worker(worker, box_id, install)) == stopped,
                 "The original worker changed during migration. Keep it and the private backups.")

    if receipt is None:
        try:
            expected, moves, digest = _atomic_file(backup, lambda file: _capture(file, worker, unchanged))
        except RuntimeError as error:
            raise RuntimeError(f"{error} {recovery}") from None
        _require(_volume(name) is None, recovery)
        create_labels = [arg for key, value in labels.items() for arg in ("--label", f"{key}={value}")]
        _docker("home volume creation", "volume", "create", *create_labels, name,
                stdout=subprocess.DEVNULL)
        volume = _volume(name)
        _check_volume(volume, labels, name, recovery)
        _attachments(name, recovery)
        with backup.open("rb") as file:
            try:
                _docker("home volume restore", *_helper(name, image_id),
                        "-c", RESTORE, "restore-home", *moves, stdin=file,
                        stdout=subprocess.DEVNULL, timeout=COPY_TIMEOUT)
            except RuntimeError as error:
                raise RuntimeError(f"{error} {recovery}") from None
    else:
        with backup.open("rb") as file:
            entries, anchors, expected, _ = _summaries(file)
            baseline = _manifest(entries, anchors, {})
        with tempfile.TemporaryFile(dir=directory) as file:
            _docker("stopped home recheck", "cp", f"{worker}:{HOME}/.", "-", stdout=file,
                    timeout=COPY_TIMEOUT)
            _require(_manifest(*_read_archive(file), {}) == baseline,
                     f"The original worker home has changed since its saved backup. {recovery}")

    _attachments(name, recovery)
    with tempfile.TemporaryFile(dir=directory) as file:
        try:
            _docker("home volume readback", *_helper(name, image_id, read_only=True),
                    "-c", "exec tar -cpf - --format=pax --numeric-owner --xattrs "
                    "--xattrs-include='*' --acls .", stdout=file, timeout=COPY_TIMEOUT)
            actual = _manifest(*_read_archive(file), {})
        except RuntimeError as error:
            raise RuntimeError(f"{error} {recovery}") from None
    _require(_matches_restore(expected, actual), recovery)
    unchanged()
    checked = _volume(name)
    _check_volume(checked, labels, name, recovery)
    _require(checked["CreatedAt"] == volume["CreatedAt"], recovery)
    _attachments(name, recovery)

    if receipt is None:
        receipt = {
            "version": RECEIPT_VERSION, "worker": worker, "machine_id": machine_id,
            "box": box_id, "install": install, "image": image_id,
            "token": token, "volume_created": checked["CreatedAt"], "sha256": digest,
        }
        _atomic_file(receipt_file, lambda file: file.write((json.dumps(receipt) + "\n").encode()))


def verify_resume(root, worker, box_id, image_id):
    """Return the saved machine ID for the stopped or running replacement."""
    recovery = ("Manual review is required. Preserve the replacement worker, mounted home volume "
                "and private migration artifacts.")
    try:
        directory = _migration_directory(root, worker, box_id, image_id)
        receipt = _read_receipt(directory / "receipt.json", recovery)
        install = _install_id()
        _require(receipt["worker"] != worker and receipt["box"] == box_id
                 and receipt["install"] == install and receipt["image"] == image_id,
                 f"The saved migration receipt does not match the requested replacement. {recovery}")
        token = receipt["token"]
        _verify_backup(directory / f"home-{token}.tar", receipt, recovery)

        # A rebuilt worker can write in the volume as soon as it starts.
        # Verify the mounted volume's identity without reading its contents.
        name = f"bbbox-{box_id}-home"
        replacement = _worker(worker, box_id, install, volume=name)
        _require(replacement["Image"] == image_id
                 and replacement["Config"]["Labels"].get("bbbox.rebuild-from") == receipt["worker"],
                 f"The replacement image or rebuild lineage does not match the migration receipt. {recovery}")
        if not _running(replacement):
            # BB Box can keep a stopped replacement without booting it.
            _stopped(replacement, allow_created=True)
        volume = _volume(name)
        _check_volume(volume, _labels(install, box_id, token), name, recovery)
        _require(volume["CreatedAt"] == receipt["volume_created"], recovery)
        _attachments(name, recovery, worker=worker)
        return receipt["machine_id"]
    except PRIVATE_STATE_ERRORS:
        raise RuntimeError("Could not validate the private migration files or the replacement's Docker state. "
                           + recovery) from None
