"""Faults are injected only into disposable-guest payloads, never production releases."""
import base64
import importlib.util
import io
import json
from pathlib import Path
import shlex
import tempfile
import zipfile

from scripts.deploy import git, payload

BASELINE = "8a1f8bef6d8024da9be8dcde75a2b24a24cc3b2d"
ROOT = "/srv/bb"


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def interrupt(vm, revision, point):
    command, source = payload("deploy", ROOT, revision)
    args = shlex.split(command)
    result = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(args[4]))) as original, \
            zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED) as changed:
        for name in original.namelist():
            data = original.read(name)
            module = "scripts/lifecycle.py" if point == "completion" else "__main__.py"
            if name == module:
                startup = '                compose(s, "up", "-d", "--wait", "--no-build", "--no-deps", "--no-recreate", s)'
                line, replacement = {
                    "policy": (startup, startup + '\n                if s == "policy":\n'
                               '                    raise SystemExit("fixture policy")'),
                    "creation": (startup, '                if s == "engine":\n'
                                 '                    compose(s, "up", "--no-start", "--no-build", "--no-deps", "--no-recreate", s)\n'
                                 '                    raise SystemExit("fixture creation")\n' + startup),
                    "selection": ('        journal.publish(sha, record, tmp)',
                                  '        raise SystemExit("fixture selection")'),
                    "completion": ('        remove(self.marker)',
                                   '        remove(self.marker)\n        raise SystemExit("fixture completion")'),
                    "cleanup": ('    journal.retire(sha, record, docker, files)',
                                '    raise SystemExit("fixture cleanup")'),
                    "upload": ('    observations(comparison)',
                               '    upload = root.joinpath("data/.bb/attachments", *comparison["upload"]["path"])\n'
                               '    upload.rename(root / ".fixture-upload")\n'
                               '    observations(comparison)'),
                }[point]
                require(data.count(line.encode()) == 1, "Missing fault location")
                data = data.replace(line.encode(), replacement.encode())
            changed.writestr(name, data)
    args[4] = base64.b64encode(result.getvalue()).decode()
    failure = vm.ssh(shlex.join(args), source, capture=True, check=False)
    message = b"continuity check failed (upload)" if point == "upload" else ("fixture " + point).encode()
    if failure.returncode != 1 or message not in failure.stderr:
        # The host program emits only redacted diagnostics.
        raise SystemExit(f"Expected guest fault at {point}. {failure.stderr.decode()[-300:]}")


def read(vm, command):
    return vm.ssh(command, capture=True).stdout


def record(vm):
    return json.loads(read(vm, "cd /srv/bb && cat $(readlink current).json"))


def metadata(vm):
    return read(vm, "cd /srv/bb && stat -c '%i %y' current $(readlink current).json "
                    "&& sha256sum $(readlink current).json")


def stable(vm, revision):
    def fingerprint():
        return (metadata(vm), read(vm, "docker inspect --format '{{.Id}} {{.State.StartedAt}}' "
                                       "$(docker ps -aq | sort) | sort"))
    before = fingerprint()
    vm.deploy(revision)
    require(before == fingerprint(), "Repeat changed container IDs, starts or release metadata")


def check_images(vm, saved):
    for service, image in saved["images"].items():
        name = {"policy": "bb-engine-policy", "engine": "bb-engine"}.get(service, service)
        require(read(vm, "docker inspect --format '{{.Image}}' " + name).decode().strip() == image,
                "Unexpected running service image")
        vm.ssh("docker image inspect " + image + " >/dev/null")
    if "worker" in saved:
        worker = saved["worker"]
        receipt = ROOT + "/releases/worker-" + worker["inputs"] + ".id"
        require(read(vm, "cat " + receipt).decode() == worker["image"]
                and read(vm, "docker image inspect --format '{{.Id}}' " + worker["tag"]).decode().strip()
                == worker["image"], "Verified worker image or receipt lost")


def engine(vm):
    return (read(vm, "cd /srv/bb && sha256sum engine/server/*.pem engine/issuer/ca.key"),
            read(vm, "docker exec -u box " + vm.worker() + " docker --context dev-engine info --format '{{.ID}}'"),
            read(vm, "docker volume inspect --format '{{.CreatedAt}}' bb-engine_data"),
            read(vm, "docker exec -u box " + vm.worker() +
                 " find /home/box/.docker/contexts/tls -name '*.pem' -exec sha256sum {} + | sort"))


def activation(vm, revision):
    before = metadata(vm)
    current = record(vm)
    require(not {"policy", "engine"}.intersection(current["images"]), "Expected first activation")
    interrupt(vm, revision, "policy")
    inspect_policy = "docker inspect --format '{{.Id}} {{.State.StartedAt}}' bb-engine-policy"
    policy = read(vm, inspect_policy)
    vm.deploy(revision, "recover")
    require(read(vm, inspect_policy) == policy and metadata(vm) == before,
            "Recovery changed the pending policy loader or published it")
    interrupt(vm, revision, "creation")
    inspect_engine = "docker inspect --format '{{.Id}} {{.State.Status}}' bb-engine"
    created = read(vm, inspect_engine)
    require(created.split()[1] == b"created", "Expected an unstarted engine")
    vm.deploy(revision, "recover")
    require(read(vm, inspect_engine) == created and metadata(vm) == before,
            "Recovery changed the unstarted engine or published it")
    interrupt(vm, revision, "selection")
    require(vm.ids()["bb-engine"] == created.split()[0].decode(), "Retry replaced the unstarted engine")
    vm.script("check", "seed")
    original = engine(vm)
    pending = vm.ids()
    if "worker" in current:
        vm.ssh(shlex.join(["docker", "exec", "bb", "bb", "box", "stop", current["box"], "--machine"]))
    result = vm.deploy(revision, "recover", capture=True)
    require(b"activation pending" in result.stdout and metadata(vm) == before, "Activation recovery published")
    for name in ("bb-engine", "bb-engine-policy"):
        require(vm.ids()[name] == pending[name], "Recovery replaced a pending service")
    interrupt(vm, revision, "completion")
    saved = record(vm)
    require({"engine", "policy"} <= saved["images"].keys(), "Activation did not publish both images")
    check_images(vm, saved)
    for action in ("plan", "status"):
        result = vm.deploy(revision, action, capture=True)
        require(b"Cleanup pending" in result.stdout, "Published activation must report pending cleanup")
    stable(vm, revision)
    vm.deploy(revision, "recover")
    require(read(vm, inspect_policy) == policy, "Retry replaced or restarted the policy loader")
    vm.script("check", "persist")
    require(engine(vm) == original, "Engine identity changed through activation recovery")


def partial(vm, current, candidate, worker_state):
    before, saved, original = metadata(vm), record(vm), worker_state(vm)
    controller = vm.ids()["bb"]
    interrupt(vm, candidate, "selection")
    require(vm.ids()["bb"] != controller and metadata(vm) == before, "Expected unpublished replacement")
    vm.deploy(current, "recover")
    check_images(vm, saved)
    require(metadata(vm) == before and worker_state(vm) == original, "Partial recovery changed identity")
    vm.script("check", "persist")


def cleanup(vm, revision):
    vm.ssh("cd /srv/bb && mkdir -p backups && echo preserved >backups/marker "
           "&& docker image tag $(docker inspect -f '{{.Image}}' bb-security) unrelated:keep")
    interrupt(vm, revision, "cleanup")
    for action in ("plan", "status"):
        result = vm.deploy(revision, action, capture=True)
        require(b"Cleanup pending" in result.stdout, "Missing outstanding cleanup report")
    stable(vm, revision)
    vm.ssh("cd /srv/bb && grep -qx preserved backups/marker && docker image inspect unrelated:keep >/dev/null")
    vm.script("check", "persist")


def thread_samples(vm):
    *ids, upload = json.loads(read(vm, "cat /srv/bb/.fixture-threads"))
    threads = json.loads(read(vm, "docker exec bb bb thread list --include-archived --include-hidden --json"))
    rows = {row["id"]: row for row in threads}
    normal, hidden, archived = ids
    require(rows[normal]["visibility"] == "visible" and rows[hidden]["visibility"] == "hidden"
            and rows[archived]["archivedAt"] is not None, "Missing synthetic thread category")
    history = json.loads(read(vm, f"docker exec bb bb thread log {archived} --limit 1 --json"))
    require(history and history[0]["threadId"] == archived, "Archived history unavailable")
    storage = "/home/box/.bb-machines/bb.local-38886/thread-storage/" + normal
    require(read(vm, f"docker exec -u box {vm.worker()} cat {storage}/marker") == b"fixture-storage",
            "Worker thread storage changed")
    project = rows[archived]["projectId"]
    vm.ssh(shlex.join(["docker", "exec", "bb", "bb", "project", "attachment", "download",
                       project, upload, "--client-file", "/tmp/fixture-download"]))
    require(read(vm, "docker exec bb cat /tmp/fixture-download") == b"fixture-upload",
            "Downloaded upload bytes changed")
    return history, [[rows[i][k] for k in ("id", "projectId", "environmentId", "archivedAt", "visibility")]
                     for i in ids]


def missing_upload(vm, revision):
    before = metadata(vm)
    old = record(vm)["worker"]
    interrupt(vm, revision, "upload")
    failure = vm.deploy(revision, check=False, capture=True)
    require(failure.returncode == 1 and b"continuity check failed (upload)" in failure.stderr
            and metadata(vm) == before, "Retry lost the original sampled upload")
    vm.ssh("docker image inspect " + old["tag"] + " >/dev/null")
    vm.ssh("cd /srv/bb && python3 -I current/vm/fixtures/reinstate.py")
    return old


def migrate(vm, revision, worker_state):
    # Import the historical builder alone. Its git reads use the pinned object
    # from the same checkout, including its own host modules and source tar.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "deploy.py"
        path.write_bytes(git("show", BASELINE + ":scripts/deploy.py"))
        spec = importlib.util.spec_from_file_location("baseline_deploy", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        vm.ssh(*module.payload("deploy", ROOT, BASELINE))
    vm.verify_box_source()
    saved = record(vm)
    require(saved["previous"] is None and saved["worker"], "Expected managed null predecessor")
    original = worker_state(vm)
    installation = read(vm, "docker exec bb bb box install-id --json")
    before = metadata(vm)
    vm.script("check", "seed-home")
    interrupt(vm, revision, "selection")
    vm.deploy(revision, "recover")
    require(metadata(vm) == before, "Migration recovery changed baseline metadata")
    check_images(vm, saved)
    for action in ("recover", "upgrade"):
        if action == "upgrade":
            vm.deploy(revision)
            vm.ssh("test $(readlink /srv/bb/current) = releases/" + revision)
        vm.verify_box_source()
        observed = worker_state(vm)
        require((observed.box, observed.machine, observed.home) == (original.box, original.machine, original.home)
                and read(vm, "docker exec bb bb box install-id --json") == installation,
                "Migration changed installation, worker or enrollment")
        vm.script("check", "home")
    stable(vm, revision)
