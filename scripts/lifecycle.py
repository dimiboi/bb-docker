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

CLEANUP_ERRORS = (OSError, subprocess.TimeoutExpired, RuntimeError, SystemExit,
                  ValueError, KeyError, IndexError, TypeError)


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
        # Only the selected manifest can prove publication without a marker.
        attempt = self.active.get("attempt") if self.active else self.data.get("attempt")
        self.completed = bool(attempt and current and old.get("attempt") == attempt)
        if self.active:
            require(attempt and self.active["storage"] == self.start["storage"])
            self.completed = self.completed or (
                self.active.get("recovered") and self.active["start"] == self.start)
            if not self.completed:
                require(self.active["start"] == self.start and self.data.get("attempt") == attempt
                        and self.data.get("comparison") is not None
                        and self.binding() == self.active)
        elif not self.completed:
            require("comparison" not in self.data,
                    "Missing attempt marker. Stop for operator review.")
        if self.completed:
            self.data = dict(cleanup=self.data.get("cleanup", {}))
        if report and self.upgrading:
            kind = "BB Box" if self.replacement.get("sourceBox") != self.replacement.get("targetBox") else "BB"
            print(f"{kind} upgrade pending. Retry the same commit with the upgraded deployer.", flush=True)
        elif report and (self.data.get("cleanup") or self.completed):
            print("Cleanup pending. Recheck retained tags, receipts and release binds.", flush=True)
        if report and self.active and not self.completed and not self.upgrading:
            print("Incomplete apply. Check current and recover before retrying.", flush=True)

    @property
    def replacement(self):
        return self.data.get("comparison", {}).get("replacement")

    @property
    def upgrading(self):
        item = self.replacement
        return bool(item and (item["source"] != item["target"]
                              or item.get("sourceBox") != item.get("targetBox")))

    def binding(self):
        marker = dict(attempt=self.data["attempt"], start=self.start, storage=self.start["storage"],
                      candidate=self.data["candidate"], comparison=digest(self.data["comparison"]))
        if self.upgrading:
            # Older readers compare the whole marker but never interpret comparison.
            replacement = self.replacement
            marker["upgrade"] = (replacement["targetBox"] if replacement.get("sourceBox") !=
                                 replacement.get("targetBox") else replacement["target"])
        return marker

    def save(self):
        write(self.path, self.data)

    def begin(self, candidate, recovery):
        if self.completed:
            self.finish()
        if self.active:
            require(recovery or self.data["candidate"] == candidate,
                    "Interrupted deployment. Recover current before changing candidate.")
            return
        if self.data.get("candidate") != candidate:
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
        # Recovery has no new manifest. Keep its proof until the comparison
        # is durably retired, including when resuming an interrupted finish.
        recovery = recovered or self.active.get("recovered")
        self.data = dict(cleanup=self.data.get("cleanup", {}))
        if recovery:
            self.save()
        remove(self.marker)
        if not recovery:
            self.save()
        self.active = {}
        self.completed = False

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

    def retire_release(self, key, archive, mounts, files):
        tree = self.root / "releases" / key
        manifest = tree.with_suffix(".json")
        require(not tree.is_symlink() and not manifest.is_symlink())
        if bound_path(tree, mounts) or bound_path(manifest, mounts):
            print("Cleanup retained release with live bind", key)
            return False
        contents = None
        if tree.exists():
            require(tree.is_dir())
            contents = files(tree)
            require(digest(contents) == archive)
        if manifest.exists():
            require(read(manifest)["archive"] == archive)
            remove(manifest)
        if contents is not None:
            # Record a private destination before the atomic move. Once
            # deletion starts, the original archive digest no longer matches.
            retired = tree.with_name(".retiring-" + secrets.token_hex(16))
            require(not retired.is_symlink() and not retired.exists() and not bound_path(retired, mounts))
            stat = tree.stat()
            identity = dict(device=stat.st_dev, inode=stat.st_ino, files=contents)
            self.own(retired.name, identity)
            tree.rename(retired)
            sync(tree.parent)
            del self.data["cleanup"][key]
            self.save()
            self.remove_retired(retired.name, identity, mounts, files)
            del self.data["cleanup"][retired.name]
        return True

    def remove_retired(self, key, identity, mounts, files):
        tree = self.root / "releases" / key
        require(not tree.is_symlink() and not bound_path(tree, mounts))
        if tree.exists():
            stat = tree.stat()
            require(tree.is_dir() and (stat.st_dev, stat.st_ino) == (identity["device"], identity["inode"]))
            require(files(tree).items() <= identity["files"].items())
            shutil.rmtree(tree)
            sync(tree.parent)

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
        except CLEANUP_ERRORS:
            print("Cleanup pending. Check Docker references privately.", flush=True)
            return
        for key, value in list(targets.items()):
            try:
                if receipt_only is not None:
                    if key != receipt_only:
                        continue
                    require(not tagged(docker, key))
                if re.fullmatch("[a-f0-9]{40}", key):
                    if key != current and not self.retire_release(key, value, mounts, files):
                        continue
                elif re.fullmatch(r"\.retiring-[a-f0-9]{32}", key):
                    self.remove_retired(key, value, mounts, files)
                elif key != record.get("worker", {}).get("tag"):
                    if not retire_tag(self.root, key, value, references, docker, targets, receipt_only=bool(receipt_only)):
                        continue
                targets.pop(key, None)
                self.save()
            except CLEANUP_ERRORS:
                print("Cleanup pending. Check ownership and Docker references privately.", flush=True)


def bound_path(target, mounts):
    return any(target == path or target in path.parents or path in target.parents for path in mounts)


def tagged(docker, tag):
    rows = docker("image", "ls", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}} {{.ID}}", tag)
    return dict(row.split() for row in rows.splitlines()).get(tag)


CONTROLLER_TAG = r"bb-controller-local:[0-9]+\.[0-9]+\.[0-9]+"


def retire_tag(root, tag, expected, references, docker, targets, *, receipt_only=False):
    match = re.fullmatch(r"bb-deploy/(worker|bb|bb-security|policy|engine):([a-f0-9]{64})", tag)
    versioned = re.fullmatch(CONTROLLER_TAG, tag)
    require((match or versioned) and re.fullmatch("sha256:[a-f0-9]{64}", expected))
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
        owned = {tag}
        protection = "bb-deploy/bb:" + expected.split(":")[1]
        if versioned and targets.get(protection) == expected:
            owned.add(protection)
        elif tag == protection:
            aliases = [key for key, value in targets.items() if value == expected and re.fullmatch(CONTROLLER_TAG, key)]
            if len(aliases) == 1:
                owned.add(aliases[0])
        if set(info["RepoTags"] or []) - owned:
            print("Cleanup retained shared image", tag)
            return False
        docker("image", "rm", "--no-prune", tag)
    if match and match[1] == "worker":
        receipt = root / "releases" / ("worker-" + match[2] + ".id")
        require(not receipt.is_symlink())
        if receipt.exists():
            require(receipt.read_text() == expected and not tagged(docker, tag))
            remove(receipt)
    return True
