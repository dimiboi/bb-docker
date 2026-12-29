import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import continuity, host, lifecycle, sample

FIRST, SECOND = "a" * 40, "b" * 40
IMAGE = "sha256:" + "a" * 64
TAG = "bb-deploy/worker:" + "b" * 64


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.root / "data").mkdir()
        self.releases = self.root / "releases"
        self.releases.mkdir()
        (self.releases / FIRST).mkdir()
        (self.releases / SECOND).mkdir()
        (self.root / "current").symlink_to("releases/" + FIRST)
        self.old = dict(images={}, previous=None)
        self.j = self.open()
        self.j.begin(SECOND, False)

    def open(self):
        return lifecycle.Journal(self.root, FIRST, self.old)

    def test_lost_or_corrupt_evidence_stops_even_offline(self):
        self.j.arm(dict(offline=False, upload="original"))
        self.assertEqual(self.j.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.j.marker.stat().st_mode & 0o777, 0o600)
        original = self.j.path.read_bytes()
        for change in (dict(comparison={}), dict(attempt="other"), dict(candidate=FIRST), None):
            if change:
                lifecycle.write(self.j.path, {**json.loads(original), **change})
            else:
                self.j.path.unlink()
            with self.assertRaisesRegex(SystemExit, "operator review"):
                self.open()
        lifecycle.write(self.j.path, original)
        self.assertEqual(self.open().arm(dict(offline=True))["upload"], "original")
        with self.assertRaisesRegex(SystemExit, "operator review"):
            lifecycle.Journal(self.root, FIRST, dict(self.old, network="foreign"))

    def test_recovery_completion_precedes_sample_removal(self):
        self.j.arm({"offline": False})
        with patch.object(lifecycle, "remove", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.j.finish(recovered=True)
        self.j.path.unlink()
        j = self.open()
        j.begin(FIRST, True)
        self.assertTrue(j.arm(dict(offline=True))["offline"])

    def test_recovery_retires_comparison_before_removing_marker(self):
        self.j.own(TAG, IMAGE)
        self.j.arm({"upload": "original"})
        def unlink_then_crash(path):
            path.unlink()
            raise InterruptedError
        with patch.object(lifecycle, "remove", unlink_then_crash), self.assertRaises(InterruptedError):
            self.j.finish(recovered=True)
        retry = self.open()
        self.assertEqual(retry.data, {"cleanup": {TAG: IMAGE}})
        retry.begin(FIRST, True)
        self.assertEqual(retry.arm({"offline": True}), {"offline": True})

    def test_atomic_selection_after_staged_manifest(self):
        self.j.arm({"threads": {}})
        record = {"images": {}}
        with patch.object(Path, "replace", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.j.publish(SECOND, record, self.releases)
        self.assertFalse(self.open().completed)
        self.assertEqual(host.pointer(self.root, "current"), FIRST)
        (self.root / "current").unlink()
        (self.root / "current").symlink_to("releases/" + SECOND)
        self.assertTrue(lifecycle.Journal(self.root, SECOND, record).completed)

    def test_same_revision_requires_exact_attempt(self):
        self.j.begin(FIRST, False)
        self.j.arm(dict(offline=True))
        self.assertFalse(self.open().completed)
        self.j.publish(FIRST, self.old, self.root)
        self.assertTrue(self.open().completed)

    def test_only_recorded_scratch_is_removed(self):
        other = self.root / ".stage-unrelated"
        other.mkdir()
        scratch = self.j.stage()
        (scratch / "build").mkdir()
        self.j.intent("worker", TAG)
        retry = self.open()
        self.assertFalse(retry.active)
        retry.scratch()
        self.assertFalse(scratch.exists())
        self.assertTrue(other.exists())
        self.assertNotIn("cleanup", retry.data.get("intent", {}))

    def test_partial_release_removal_rechecks_ownership_and_binds(self):
        tree = self.releases / SECOND
        manifest = tree.with_suffix(".json")
        for name in ("one", "two"):
            (tree / name).write_text(name)
        archive = lifecycle.digest(host.files(tree))
        lifecycle.write(manifest, dict(archive=archive))
        self.j.own(SECOND, archive)
        other = self.releases / ("c" * 40)
        other.mkdir()
        self.j.own(other.name, lifecycle.digest({}))
        self.j.finish()
        mounts = []

        def docker(*args):
            if args == ("ps", "-aq", "--no-trunc"):
                return "stopped"
            self.assertEqual(args, ("inspect", "stopped"))
            return json.dumps([dict(Image=IMAGE, Mounts=mounts)])

        def clean():
            self.open().retire(FIRST, self.old, docker, host.files)

        rmtree = lifecycle.shutil.rmtree
        def interrupt(target):
            if (target / "one").exists():
                (target / "one").unlink()
                raise InterruptedError
            rmtree(target)

        with patch.object(lifecycle.shutil, "rmtree", interrupt):
            clean()
        self.assertFalse(manifest.exists())
        self.assertFalse(tree.exists())
        self.assertFalse(other.exists())
        remaining, = self.releases.glob("*/two")
        self.assertTrue(self.open().data["cleanup"])
        tree.mkdir()
        (tree / "unrelated").touch()
        mounts.append(dict(Type="bind", Source=str(remaining)))
        clean()
        self.assertEqual(remaining.read_text(), "two")
        mounts.clear()
        remaining.write_text("changed")
        clean()
        self.assertEqual(remaining.read_text(), "changed")
        remaining.write_text("two")
        clean()
        self.assertFalse(remaining.parent.exists())
        self.assertTrue((tree / "unrelated").exists())
        self.assertFalse(self.open().data["cleanup"])

    def test_controller_pair_respects_aliases_stopped_setup_and_interruption(self):
        version = "bb-controller-local:0.52.0"
        protection = "bb-deploy/bb:" + IMAGE.split(":")[1]
        tags = {version: IMAGE, protection: IMAGE}
        for tag in tags:
            self.j.own(tag, IMAGE)
        self.j.finish()
        setup = [IMAGE]
        def docker(*args):
            if args == ("ps", "-aq", "--no-trunc"):
                return "bb-setup"
            if args == ("inspect", "bb-setup"):
                return json.dumps([dict(Image=setup[0], State=dict(Running=False), Mounts=[])])
            tag = args[-1]
            if args[:2] == ("image", "ls"):
                return tag + " " + tags[tag] if tag in tags else ""
            if args[:2] == ("image", "inspect"):
                return json.dumps([dict(Id=tags[tag], RepoTags=[k for k, v in tags.items() if v == tags[tag]])])
            self.assertEqual(args[:3], ("image", "rm", "--no-prune"))
            del tags[tag]
            if tags:
                raise KeyboardInterrupt()

        def clean():
            self.open().retire(FIRST, self.old, docker, host.files)
        clean()
        self.assertEqual(len(tags), 2)
        setup[0] = "different"
        tags["unrelated:shared"] = IMAGE
        clean()
        self.assertEqual(len(tags), 3)
        tags[version] = "moved"
        clean()
        self.assertEqual(tags[version], "moved")
        tags[version] = IMAGE
        del tags["unrelated:shared"]
        with self.assertRaises(KeyboardInterrupt):
            clean()
        self.assertEqual(tags, {protection: IMAGE})
        clean()
        self.assertEqual(tags, {})
        self.assertFalse(self.open().data["cleanup"])

    def test_referenced_moved_shared_and_interrupted_cleanup(self):
        receipt = self.releases / ("worker-" + TAG.split(":")[1] + ".id")
        lifecycle.write(receipt, IMAGE.encode())
        self.j.own(TAG, IMAGE)
        self.j.own(SECOND, lifecycle.digest({}))
        calls = []
        aliases = [TAG]
        mounts = [dict(Type="bind", Source=str(self.releases / SECOND / "policy"))]
        current = [IMAGE]
        actual = [IMAGE]

        def docker(*args):
            calls.append(args)
            if args == ("ps", "-aq", "--no-trunc"):
                return "stopped"
            if args == ("inspect", "stopped"):
                return json.dumps([dict(Image=current[0], Mounts=mounts)])
            if args[:2] == ("image", "ls"):
                return TAG + " " + actual[0] if actual else ""
            if args[:2] == ("image", "inspect"):
                return json.dumps([dict(Id=IMAGE, RepoTags=aliases)])
            self.assertEqual(args, ("image", "rm", "--no-prune", TAG))
            actual.clear()
            raise InterruptedError()

        def clean():
            self.open().retire(FIRST, self.old, docker, host.files)
        clean()
        current[0] = "other"
        aliases.append("someone/else:shared")
        clean()
        aliases.pop()
        actual[0] = "moved"
        clean()
        self.assertFalse(any(args[1] == "rm" for args in calls))
        self.assertTrue((self.releases / SECOND).exists())
        actual[0] = IMAGE
        clean()
        self.assertTrue(receipt.exists())
        mounts.clear()
        clean()
        self.assertFalse(receipt.exists())
        self.assertFalse((self.releases / SECOND).exists())
        self.assertFalse(self.open().data["cleanup"])


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.rows = [dict(id=f"t{i}", projectId="p", environmentId="e", archivedAt=None,
                          visibility="visible") for i in range(201)]
        self.rows[-1].update(archivedAt=123, environmentId=None)
        self.rows[1]["visibility"] = "hidden"
        self.lookups = []
        self.file = dict(path=["p", "secret"], digest="hash")

    def docker(self, *args, **kwargs):
        if args[1] == "-i":
            return json.dumps(self.file)
        cmd = args[3:5]
        if cmd == ("thread", "list"):
            self.assertIn("--include-hidden", args)
            self.assertIn("--include-archived", args)
            offset = int(args[args.index("--offset") + 1])
            return json.dumps(self.rows[offset:offset + 200])
        ident = args[5]
        if cmd == ("thread", "show"):
            row = next(r for r in self.rows if r["id"] == ident)
            return json.dumps(dict(thread=dict(row, workEnvironmentIds=["other"]),
                                   environment=dict(id="e", hostId="h") if row["environmentId"] else None))
        if cmd == ("environment", "show"):
            self.lookups.append(ident)
            return json.dumps(dict(id=ident, hostId="h"))
        self.assertEqual(cmd, ("thread", "log"))
        return json.dumps([dict(id="event", type="user", threadId=ident, data="secret body")])

    def test_pages_associations_archived_history_and_pinned_samples(self):
        before = continuity.observe(self.docker, "box", "endpoint")
        self.assertEqual(self.lookups, ["e", "other"])
        self.assertEqual(len(before["threads"]), 201)
        self.assertEqual(set(before["events"]), {"visible", "hidden", "archived"})
        self.assertNotIn("secret body", json.dumps(before))
        self.rows.reverse()
        continuity.observe(self.docker, "box", "endpoint", before=before)
        self.file = None
        with self.assertRaisesRegex(SystemExit, "upload"):
            continuity.observe(self.docker, "box", "endpoint", before=before)
        self.rows.pop()
        with self.assertRaisesRegex(SystemExit, "threads"):
            continuity.observe(self.docker, "box", "endpoint", before=before)

    def test_empty_offline_and_redaction(self):
        self.rows.clear()
        self.file = None
        before = continuity.observe(self.docker, offline=True)
        self.assertEqual(continuity.observe(self.docker, before=before)["threads"], {})
        def broken(*args):
            raise RuntimeError("private body")
        with self.assertRaisesRegex(SystemExit, "listing") as error:
            continuity.observe(broken)
        self.assertNotIn("private body", str(error.exception))

    def test_probe_refuses_symlinks_and_unsafe_parts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            directory = root.parts[1:]
            path = root / "attachment"
            path.write_bytes(b"original")
            first = sample.sample(directory)
            path.write_bytes(b"changed")
            self.assertNotEqual(first, sample.sample(directory, first["path"]))
            path.unlink()
            path.symlink_to("/etc/hosts")
            for parts in (None, [".."], ["/etc/hosts"], ["attachment"]):
                with self.assertRaises((OSError, ValueError)):
                    sample.sample(directory, parts)


class ActivationTests(unittest.TestCase):
    def test_activation_validates_configuration_volume_tags_and_container_ids(self):
        activation = dict(images=dict(policy=IMAGE, engine=IMAGE), binding="bound", volume="original",
                          tags=dict(policy="loader", engine="daemon"), containers=dict(policy="old"),
                          creating="engine")
        live = dict(policy=dict(Id="old", Image=IMAGE), engine=dict(Id="new", Image=IMAGE))
        with patch.object(host, "image_id", return_value=IMAGE) as image:
            host.check_activation(activation, "bound", live, "original")
            for key, value in (("binding", "changed"), ("volume", None), ("containers", {"engine": "wrong"})):
                with patch.dict(activation, {key: value}), self.assertRaises(SystemExit):
                    host.check_activation(activation, "bound", live, "original")
            image.return_value = "foreign"
            with self.assertRaisesRegex(SystemExit, "tag changed"):
                host.check_activation(activation, "bound", live, "original")
