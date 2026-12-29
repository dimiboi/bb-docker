"""Private deployment journal and reference-aware host cleanup. Caller holds the root lock."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile


def require(ok, message="Deployment evidence inconsistent. Stop for operator review."):
    if not ok:
        raise SystemExit(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def sync(directory):
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(value if isinstance(value, bytes) else json.dumps(value).encode())
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)
    sync(path.parent)


def read(path):
    require(not path.is_symlink())
    if not path.exists():
        return {}
    require(path.is_file() and not path.stat().st_mode & 0o077)
    data = json.loads(path.read_bytes())
    require(isinstance(data, dict) and data)
    return data


def remove(path):
    path.unlink(missing_ok=True)
    sync(path.parent)


def storage(root):
    stat = (root / "data").stat()
    return [stat.st_dev, stat.st_ino]


class Journal:
    def __init__(self, root, current, old, *, report=True):
        self.root = root
        self.path = root / ".pending.json"
        self.marker = root / ".attempt.json"
        self.data = read(self.path)
        self.active = read(self.marker)
        self.start = dict(current=current, manifest=digest(old), storage=storage(root))
        require(old.get("storage", self.start["storage"]) == self.start["storage"],
                "Controller storage changed. Stop for operator review.")
        self.completed = False
        if self.active:
            attempt = self.active["attempt"]
            require(attempt and self.active["storage"] == self.start["storage"])
            self.completed = old.get("attempt") == attempt or (
                self.active.get("recovered") and self.active["start"] == self.start)
            if not self.completed:
                require(self.active["start"] == self.start and self.data.get("attempt") == attempt
                        and self.data.get("comparison") is not None
                        and self.binding() == self.active)
        if report and (self.data.get("cleanup") or self.completed):
            print("Cleanup pending. Recheck retained tags, receipts and release binds.", flush=True)
        if report and self.active and not self.completed:
            print("Incomplete apply. Check current and recover before retrying.", flush=True)

    def binding(self):
        return dict(attempt=self.data["attempt"], start=self.start, storage=self.start["storage"],
                    candidate=self.data["candidate"], comparison=digest(self.data["comparison"]))

    def save(self):
        write(self.path, self.data)

    def begin(self, candidate, recovery):
        if self.completed:
            self.finish()
        if self.active:
            require(recovery or self.data["candidate"] == candidate,
                    "Interrupted deployment. Recover current before changing candidate.")
            return
        if self.data.get("candidate") != candidate or "comparison" in self.data:
            self.data = dict(cleanup=self.data.get("cleanup", {}))
        if "attempt" not in self.data:
            self.data.update(attempt=secrets.token_hex(16), candidate=candidate)
        self.save()

    def arm(self, comparison):
        if not self.active:
            self.data["comparison"] = comparison
            self.save()
            self.active = self.binding()
            write(self.marker, self.active)
        return self.data["comparison"]

    def publish(self, revision, record, tmp):
        record.update(attempt=self.data["attempt"], storage=self.start["storage"])
        write(self.root / "releases" / (revision + ".json"), record)
        if self.start["current"] != revision:
            link = tmp / "current"
            link.symlink_to("releases/" + revision)
            link.replace(self.root / "current")
            sync(self.root)

    def finish(self, *, recovered=False):
        if recovered:
            write(self.marker, dict(self.active, recovered=True))
        remove(self.marker)
        self.active = {}
        self.completed = False
        self.data = dict(cleanup=self.data.get("cleanup", {}))
        self.save()

    def intent(self, name, tag):
        self.data.setdefault("intent", {})[name] = tag
        self.save()

    def bound(self, name, tag, image):
        require(self.data["intent"][name] == tag)
        self.data.setdefault("built", {})[name] = dict(tag=tag, image=image)
        if name == "worker":
            self.data.setdefault("cleanup", {})[tag] = image
        self.save()

    def own(self, key, identity):
        self.data.setdefault("cleanup", {})[key] = identity
        self.save()

    def scratch(self):
        path = self.root / ".scratch.json"
        name = read(path).get("scratch")
        if name:
            require(re.fullmatch(r"\.stage-[a-f0-9]{32}", name))
            directory = self.root / name
            require(not directory.is_symlink())
            if directory.exists():
                shutil.rmtree(directory)
            remove(path)

    def stage(self):
        self.scratch()
        name = ".stage-" + secrets.token_hex(16)
        write(self.root / ".scratch.json", dict(scratch=name))
        directory = self.root / name
        directory.mkdir(mode=0o700)
        return directory

    def retire(self, current, record, docker, files, *, receipt_only=None):
        """Deletion is optional. Persist each success and retry failures independently."""
        targets = self.data.get("cleanup", {})
        if not targets:
            return
        require(not self.active)
        try:
            references = set(record["images"].values())
            references.add(record.get("worker", {}).get("image"))
            mounts = []
            for ident in docker("ps", "-aq", "--no-trunc").splitlines():
                item = json.loads(docker("inspect", ident))[0]
                references.add(item["Image"])
                mounts.extend(Path(m["Source"]).resolve() for m in item["Mounts"] if m["Type"] == "bind")
            for key, value in list(targets.items()):
                if receipt_only is not None:
                    if key != receipt_only:
                        continue
                    require(not tagged(docker, key))
                if re.fullmatch("[a-f0-9]{40}", key):
                    if key != current:
                        tree = self.root / "releases" / key
                        require(not tree.is_symlink() and (not tree.exists() or digest(files(tree)) == value))
                        if any(tree == path or tree in path.parents or path in tree.parents for path in mounts):
                            print("Cleanup retained release with live bind", key)
                            continue
                        manifest = tree.with_suffix(".json")
                        if manifest.exists():
                            require(read(manifest)["archive"] == value)
                            remove(manifest)
                        if tree.exists():
                            shutil.rmtree(tree)
                else:
                    if key == record.get("worker", {}).get("tag"):
                        del targets[key]
                        continue
                    if not retire_tag(self.root, key, value, references, docker, receipt_only=bool(receipt_only)):
                        continue
                del targets[key]
                self.save()
        except (OSError, subprocess.TimeoutExpired, RuntimeError, SystemExit, ValueError, KeyError, IndexError, TypeError):
            print("Cleanup pending. Check ownership and Docker references privately.", flush=True)


def tagged(docker, tag):
    rows = docker("image", "ls", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}} {{.ID}}", tag)
    return dict(row.split() for row in rows.splitlines()).get(tag)


def retire_tag(root, tag, expected, references, docker, *, receipt_only=False):
    match = re.fullmatch(r"bb-deploy/(worker|bb|bb-security|policy|engine):([a-f0-9]{64})", tag)
    require(match and re.fullmatch("sha256:[a-f0-9]{64}", expected))
    actual = tagged(docker, tag)
    if actual and actual != expected:
        print("Cleanup retained moved tag", tag)
        return False
    if expected in references:
        print("Cleanup retained referenced image", tag)
        return False
    if actual:
        require(not receipt_only)
        info = json.loads(docker("image", "inspect", tag))[0]
        require(info["Id"] == expected)
        if any(alias != tag for alias in info["RepoTags"] or []):
            print("Cleanup retained shared image", tag)
            return False
        docker("image", "rm", "--no-prune", tag)
    if match[1] == "worker":
        receipt = root / "releases" / ("worker-" + match[2] + ".id")
        require(not receipt.is_symlink())
        if receipt.exists():
            require(receipt.read_text() == expected and not tagged(docker, tag))
            remove(receipt)
    return True
