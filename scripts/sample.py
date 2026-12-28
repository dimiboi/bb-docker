"""Streamed to the serving container. Open every path component relative to a pinned fd."""
import hashlib
import json
import os
import stat
import sys

DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW


def sample(directory, expected=None, *, uploads=False):
    remaining = 100000

    def walk(fd, parts):
        nonlocal remaining
        if len(parts) >= 64:
            raise ValueError()
        for name in ([expected[len(parts)]] if expected else sorted(os.listdir(fd))):
            remaining -= 1
            if remaining < 0 or not name or name in (".", "..") or "/" in name:
                raise ValueError()
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            path = parts + [name]
            if stat.S_ISDIR(info.st_mode):
                child = os.open(name, DIRECTORY, dir_fd=fd)
                try:
                    result = walk(child, path)
                    if result:
                        return result
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode):
                if uploads and len(path) != 2:
                    raise ValueError()
                file = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                with os.fdopen(file, "rb") as stream:
                    opened = os.fstat(file)
                    if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                        raise ValueError()
                    sha = hashlib.sha256()
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        sha.update(block)
                    return dict(path=path, digest=sha.hexdigest())
            else:
                raise ValueError()

    fd = os.open("/", DIRECTORY)
    try:
        for index, part in enumerate(directory):
            if not part or part in (".", "..") or "/" in part:
                raise ValueError()
            try:
                child = os.open(part, DIRECTORY, dir_fd=fd)
            except FileNotFoundError:
                if not expected and index == len(directory) - 1:
                    return None
                raise
            os.close(fd)
            fd = child
        return walk(fd, [])
    finally:
        os.close(fd)


if __name__ == "__main__":
    kind, endpoint, path = sys.argv[1:]
    uploads = kind == "upload"
    directory = (["home", "node", ".bb", "attachments"] if uploads else
                 ["home", "box", ".bb-machines", endpoint, "thread-storage"])
    print(json.dumps(sample(directory, json.loads(path), uploads=uploads)))
