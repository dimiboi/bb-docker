"""Shared verification primitives for stopped-home and backup tar archives."""

import gzip
import hashlib
import tarfile


HOME = "/home/box"
OPEN_SPEC_LINKS = (".npm-global/bin/openspec", ".local/bin/openspec")
QUARANTINE_SUFFIX = ".bbbox-legacy"


def _require(ok, message):
    if not ok:
        raise RuntimeError(message)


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
             "The archive contains an unsafe path.")
    return name


def open_archive_stream(file):
    file.seek(0)
    magic = file.read(2)
    file.seek(0)
    if magic == b"\x1f\x8b":
        return gzip.GzipFile(fileobj=file, mode="rb")
    return file


def _read_archive(file, require_root=True):
    entries, anchors = {}, {}
    stream = open_archive_stream(file)
    try:
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:") as archive:
            for member in archive:
                path = _archive_path(member.name)
                _require(path not in entries, "The archive contains a duplicate path.")
                _require(member.type in (tarfile.DIRTYPE, tarfile.REGTYPE, tarfile.AREGTYPE,
                                         tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE),
                         "The archive contains an unsupported file type.")
                metadata = (member.uid, member.gid, member.mode & 0o7777)
                if member.islnk():
                    target = _archive_path(member.linkname)
                    _require(target in anchors and entries[target][0] != tarfile.DIRTYPE
                             and entries[target][1] == metadata,
                             "The archive contains an invalid hard link.")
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
            stream.seek(archive.offset)
            _require(stream.read(1024) == bytes(1024)
                     and all(block.count(0) == len(block)
                             for block in iter(lambda: stream.read(1024 * 1024), b"")),
                     "The archive is incomplete.")
    finally:
        if stream is not file:
            stream.close()

    if require_root:
        _require("." in entries and entries["."][0] == tarfile.DIRTYPE,
                 "The archive is missing its root directory.")
    for path in entries:
        if path == ".":
            continue
        parent = path.rpartition("/")[0] or "."
        if require_root:
            _require(parent in entries and entries[parent][0] == tarfile.DIRTYPE,
                     "The archive has an entry beneath a non-directory.")
        else:
            _require(parent == "." or parent not in entries
                     or entries[parent][0] == tarfile.DIRTYPE,
                     "The archive has an entry beneath a non-directory.")
            parts = path.split("/")[:-1]
            for depth in range(1, len(parts) + 1):
                ancestor = "/".join(parts[:depth])
                _require(ancestor not in entries or entries[ancestor][0] == tarfile.DIRTYPE,
                         "The archive has an entry beneath a non-directory.")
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


def _summaries(file, open_spec_links=OPEN_SPEC_LINKS):
    entries, anchors = _read_archive(file)
    moves = {}
    for path in open_spec_links:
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
