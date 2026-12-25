"""Run bb-docker against a private Lima guest. No configurable SSH target."""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import time

from scripts.deploy import git, payload

HERE = Path(__file__).resolve().parent
HOME = Path.home() / ".bb-docker-lima"
ROOT = "/srv/bb"
MARKER = "bb-docker-test-v1"
GUARD = f'test "$(cat /etc/bb-docker-test)" = {MARKER} && test "$(id -un)" = bbtest || exit 81; '
MACHINE_URL = "http://bb.local:38886"


def require(condition, error):
    if not condition:
        raise SystemExit(error)


class VM:
    def __init__(self, name="bb-test"):
        self.name = name
        self.directory = HOME / name

    def lima(self, *args):
        env = {k: v for k, v in os.environ.items()
               if k in ("PATH", "HOME", "USER", "TMPDIR", "LANG", "TERM")}
        env["LIMA_HOME"] = str(HOME)
        subprocess.run(["limactl", *args], env=env, check=True)

    def owned(self):
        config = self.directory / "lima.yaml"
        return (not HOME.is_symlink() and not self.directory.is_symlink()
                and config.is_file() and not config.is_symlink()
                and MARKER in config.read_text())

    def start(self):
        require(not HOME.is_symlink(), "Refusing a symlinked Lima home")
        if self.directory.exists():
            require(self.owned(), "Refusing unrecognized VM")
            self.lima("start", "-y", self.name)
        else:
            # Fit the smaller standard private-repository runner, including QEMU.
            limits = ("--cpus=2", "--memory=6") if os.getenv("GITHUB_ACTIONS") == "true" else ()
            self.lima("start", "-y", "--name=" + self.name, *limits, str(HERE / "debian.yaml"))

    def stop(self, destroy=False):
        require(self.owned(), "Refusing to stop or delete an unrecognized VM")
        if destroy:
            self.lima("delete", "--force", self.name)
        else:
            self.lima("stop", self.name)

    def ssh(self, command, data=b"", *, interactive=False, capture=False, check=True):
        require(self.owned(), "Run just vm-up first")
        args = ["ssh", "-t" if interactive else "-T", "-a", "-S", "none",
                "-o", "IdentityAgent=none", "-o", "ClearAllForwardings=yes", "-o", "Hostname=127.0.0.1",
                "-F", str(self.directory / "ssh.config"), "lima-" + self.name, GUARD + command]
        result = subprocess.run(args, input=None if interactive else data,
                                capture_output=capture, check=False)
        if check and result.returncode:
            if capture:
                sys.stderr.buffer.write(result.stderr)
                sys.stdout.buffer.write(result.stdout)
            # Avoid printing the entire embedded host program in exception output.
            raise SystemExit(f"{self.name} command failed ({result.returncode})")
        return result

    def script(self, name, *args):
        command = "sudo bash" if name == "provision" else "bash"
        self.ssh(command + " -s -- " + shlex.join(args),
                 (HERE / (name + ".sh")).read_bytes())

    def deploy(self, revision, action="deploy", *extra, **opts):
        print(f"{action} {revision[:12]} on {self.name}", flush=True)
        return self.ssh(*payload(action, ROOT, revision, *extra), **opts)

    def ids(self, *, booting=False):
        rows = self.ssh("docker ps --no-trunc --format '{{.Names}} {{.ID}}'", capture=True,
                        check=not booting)
        if rows.returncode:
            return {}  # SSH can be ready before dockerd during a cold boot.
        return dict(line.split() for line in rows.stdout.decode().splitlines())

    def worker(self):
        worker = self.ssh("docker ps -q --no-trunc --filter label=bbbox.box",
                          capture=True).stdout.decode().strip()
        require(re.fullmatch(r"[0-9a-f]{64}", worker), "Expected one running BB Box")
        return worker

    def connected_machine(self):
        for _ in range(60):
            rows = self.ssh("docker exec bb bb machine list --json", capture=True, check=False)
            if rows.returncode == 0:
                machines = [m for m in json.loads(rows.stdout)
                            if m["name"] == "dev-box" and m.get("machineProviderId") == "bb-box"]
                if len(machines) == 1 and machines[0]["status"] == "connected":
                    return machines[0]["id"]
            time.sleep(2)
        raise SystemExit("Expected one connected dev-box machine")

    def worker_check(self, revision):
        worker = self.worker()
        self.ssh(f"docker exec -i -u box {worker} bash -s",
                 git("show", revision + ":worker/check.sh"))
        # Codex needs to create its own user/mount namespaces. Run with
        # the worker's actual profiles, no shared home and no outer bwrap.
        self.ssh("""set -eu
profile=$(mktemp)
trap 'rm -f "$profile"' EXIT
docker exec bb cat /etc/bb-box/browser-seccomp.json > "$profile"
image=$(docker inspect --format '{{.Image}}' """ + worker + """)
docker run -i --rm --pull never --network none --user box --workdir /home/box \
  --security-opt apparmor=bb-box-nested-v1 --security-opt "seccomp=$profile" \
  --entrypoint /usr/bin/python3 "$image" -I -u -
""", git("show", revision + ":vm/codex.py"))

    def machine_url(self):
        value = self.ssh("docker exec bb bb settings show --json", capture=True)
        return json.loads(value.stdout)["generalSettings"]["machineServerUrl"]

    def test(self, revision):
        self.deploy(revision, "plan")
        self.deploy(revision)
        self.script("worker")
        self.deploy(revision)
        before = self.ids()
        self.deploy(revision)
        require(before and self.ids() == before, "Repeat deploy replaced containers")
        self.deploy(revision, "status")
        self.script("check")


@contextmanager
def fixture_checkout(revision):
    # Use real commits without adding refs, files or hooks to the working repository.
    original = Path.cwd()
    with tempfile.TemporaryDirectory() as tmp:
        git("clone", "--quiet", "--no-checkout", "--no-hardlinks", ".", tmp)
        os.chdir(tmp)
        try:
            git("-c", "core.hooksPath=/dev/null", "checkout", "-q", "--detach", revision)

            def fixture(path, change, *, replace=False):
                with open(path, "w" if replace else "a") as out:
                    out.write(change + "\n" if replace else "\n" + change + "\n")
                git("-c", "user.name=VM test", "-c", "user.email=test@example.invalid",
                    "-c", "core.hooksPath=/dev/null", "commit", "--no-gpg-sign", "-qm", "test", "--", path)
                return git("rev-parse", "HEAD").decode().strip()

            yield fixture
        finally:
            os.chdir(original)


def current_release(vm, revision):
    vm.ssh(f"test $(readlink /srv/bb/current) = releases/{revision}")


def cold_boot(vm, before):
    boot = vm.ssh("cat /proc/sys/kernel/random/boot_id", capture=True).stdout
    vm.stop()
    vm.start()
    require(boot != vm.ssh("cat /proc/sys/kernel/random/boot_id", capture=True).stdout,
            "Expected a fresh kernel boot")
    for _ in range(60):
        if vm.ids(booting=True) == before:
            break
        time.sleep(2)
    require(before == vm.ids(), "Containers did not recover after reboot")


def check_browser(bb, machine, thread):
    # The stock headless backend disables Chrome's sandbox. Use only our data URL.
    def browser(*args):
        return bb("browser-automation", *args, "--thread", thread)

    opened = browser("open", "--backend", "local", "--headless", "--machine", machine)
    session = opened["id"]
    try:
        require(opened["hostId"] == machine and opened["backend"] == "local",
                "Unexpected Browser Automation route")
        script = ('const p = await browser.getPage("main"); '
                  'await p.goto("data:text/html,<h1>bb-vm-browser</h1>"); await p.snapshot()')
        result = browser("run", session, "--script", script)
        require(result["exitCode"] == 0 and "bb-vm-browser" in result["text"],
                "Browser Automation could not inspect the synthetic page")
    finally:
        browser("close", session)
    print("Native headless Browser Automation passed", flush=True)


def refuse_queued_upgrade(vm, current, candidate, *, browser=False):
    def bb(*args):
        result = vm.ssh("docker exec bb bb " + shlex.join([*args, "--json"]), capture=True)
        return json.loads(result.stdout)

    before = vm.ids()
    worker = vm.worker()
    vm.ssh(f"docker exec -u box {worker} mkdir -p /home/box/queued-fixture")
    project = bb("project", "create", "--root", "/home/box/queued-fixture",
                 "--machine", vm.connected_machine(), "--name", "Queued fixture")
    # Future dispatch makes this deterministic without credentials or inference.
    thread = bb("thread", "spawn", "--project", project["id"], "--provider", "codex",
                "--model", "gpt-6-sol", "--send-at", "7d", "--prompt", "Disposable queued-work check")
    try:
        require(any(row["id"] == thread["id"] and row.get("queuedWork") == "waiting"
                    for row in bb("thread", "list", "--include-hidden")), "Expected queued work")
        if browser:
            check_browser(bb, vm.connected_machine(), thread["id"])
        result = vm.deploy(candidate, capture=True, check=False)
        require(result.returncode == 1 and b"Active or queued threads" in result.stderr,
                "Deployment was not blocked by queued work")
        current_release(vm, current)
        require(vm.ids() == before and vm.worker() == worker, "Refused deployment changed containers")
    finally:
        bb("thread", "delete", thread["id"], "--yes")


def lifecycle(vm, revision):
    vm.script("check", "seed")
    base = vm.ids()
    with fixture_checkout(revision) as fixture:
        upgraded = fixture("security/recover.sh", "# VM upgrade fixture")
        refuse_queued_upgrade(vm, revision, upgraded)
        vm.deploy(upgraded)
        running = vm.ids()
        require(running["bb"] != base["bb"], "Upgrade did not replace the controller")
        require(running == dict(base, bb=running["bb"]), "Upgrade replaced another service")
        failed = fixture("Dockerfile", "RUN exit 42")
        result = vm.deploy(failed, capture=True, check=False)
        require(result.returncode == 1 and b"bb build setup" in result.stdout
                and b"docker compose -p failed" in result.stderr, "Expected a build failure")
        require(vm.ids() == running, "Failed build disturbed running services")
        current_release(vm, upgraded)
        print("Intentional build failure preserved the active release", flush=True)
        vm.ssh("docker stop bb")
        vm.deploy(upgraded, "recover")
        current_release(vm, upgraded)
        vm.deploy(upgraded, "status")
        vm.deploy(revision, "rollback")
    current_release(vm, revision)
    before = vm.ids()
    require(before["bb"] != running["bb"] and before == dict(base, bb=before["bb"]),
            "Rollback should replace only the controller")
    cold_boot(vm, before)
    vm.deploy(revision, "status")
    vm.script("check", "persist")
    vm.script("check")


@dataclass(frozen=True)
class WorkerState:
    container: str
    image: str
    box: str
    machine: str


def managed_worker(vm, *, legacy=False):
    worker = vm.worker()
    inspect = ('{{.Image}} {{index .Config.Labels "bbbox.box"}} '
               '{{range .Mounts}}{{if eq .Destination "/home/box"}}'
               '{{.Type}}:{{.Name}}:{{.RW}}{{end}}{{end}}')
    result = vm.ssh(f"docker inspect --format {shlex.quote(inspect)} {worker}", capture=True)
    image, box, *mounts = result.stdout.decode().split()
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", box), "Expected a BB Box ID")
    expected = [] if legacy else [f"volume:bbbox-{box}-home:true"]
    require(mounts == expected, "Worker has an unexpected home mount")
    return WorkerState(worker, image, box, vm.connected_machine())


def migrate_legacy_worker(vm, revision):
    vm.deploy(revision)
    vm.script("worker", "legacy")
    vm.script("check", "seed-home")
    legacy = managed_worker(vm, legacy=True)
    receipt_path = f"{ROOT}/migrations/{legacy.box}/receipt.json"
    vm.ssh("set -eu; cd /srv/bb; "
           "sed -i 's/^BB_MANAGE_WORKER=0$/BB_MANAGE_WORKER=1/' config/bb.env; "
           "printf '%s\\n' BB_WORKER_RESERVE_MIB=1024 >> config/bb.env")
    with fixture_checkout(revision) as fixture:
        fixture("worker/build.sh", """#!/bin/bash
set -euo pipefail
docker build --tag "$1" -f - security/codex-policy <<'DOCKERFILE'
FROM bb-test/worker:1
COPY guard.py requirements.toml /etc/codex/
RUN mv /usr/local/sbin/bb-box-start /usr/local/sbin/bb-box-start.upstream \
 && printf '%s\\n' '#!/bin/sh' 'set -e' 'python3 -I /etc/codex/guard.py prepare' \
    'exec /usr/local/sbin/bb-box-start.upstream "$@"' > /usr/local/sbin/bb-box-start \
 && chmod 755 /usr/local/sbin/bb-box-start
LABEL bb-docker.vm-fixture="migration"
DOCKERFILE
""".strip(), replace=True)
        # A first attempt leaves the original stopped with a verified home copy.
        fixture("scripts/migrate.py", """
_vm_prepare = prepare
def prepare(root, worker, box_id, *args, **kwargs):
    first = not (root / "migrations" / box_id / "receipt.json").exists()
    _vm_prepare(root, worker, box_id, *args, **kwargs)
    if first:
        raise RuntimeError("VM interruption after migration receipt")
""")
        # A second attempt replaces and reconnects the worker before failing
        # ahead of release publication. The third must adopt that replacement.
        migrated = fixture("scripts/box.py", """
_vm_converge = converge
def converge(src, tag, image_id, worker, box_id, machine_id, **kwargs):
    current = _vm_converge(src, tag, image_id, worker, box_id, machine_id, **kwargs)
    if kwargs.get("migrating") and current[0] != worker:
        raise RuntimeError("VM interruption after migration replacement")
    return current
""")
        result = vm.deploy(migrated, capture=True, check=False)
        require(result.returncode == 1 and b"Worker home is in its container" in result.stderr,
                "Expected normal deploy to refuse the legacy worker")
        current_release(vm, revision)
        require(managed_worker(vm, legacy=True) == legacy, "Refused deploy changed the legacy worker")

        def interrupted(message):
            result = vm.deploy(migrated, "migrate-worker", capture=True, check=False)
            require(result.returncode == 1 and message in result.stderr,
                    f"Expected {message.decode()}: {result.stderr.decode().strip()}")
            current_release(vm, revision)

        interrupted(b"VM interruption after migration receipt")
        status = vm.ssh(f"docker inspect --format '{{{{.State.Status}}}}' {legacy.container}", capture=True)
        require(status.stdout.strip() == b"exited", "Receipt interruption did not leave the original stopped")
        raw = vm.ssh(f"test \"$(stat -c %a {receipt_path})\" = 600 && cat {receipt_path}", capture=True).stdout
        receipt = json.loads(raw)
        require(receipt["box"] == legacy.box and receipt["worker"] == legacy.container
                and receipt["machine_id"] == legacy.machine,
                "Migration receipt does not identify the legacy worker")

        interrupted(b"VM interruption after migration replacement")
        replacement = managed_worker(vm)
        require(replacement.container != legacy.container
                and replacement.image != legacy.image and replacement.image == receipt["image"],
                "Migration did not start a replacement on the receipt's worker image")
        require((replacement.box, replacement.machine) == (legacy.box, legacy.machine),
                "Migration changed the worker identity")
        vm.script("check", "seed-engine")
        vm.script("check", "persist")

        before = vm.ids()
        result = vm.deploy(migrated, capture=True, check=False)
        require(result.returncode == 1 and b"Unfinished worker migration" in result.stderr,
                "Ordinary deploy bypassed migration receipt verification")
        require(vm.ids() == before, "Refused ordinary deploy changed containers")
        vm.deploy(migrated, "migrate-worker")
        current_release(vm, migrated)
        resumed = vm.ids()
        require(resumed.get("bb-security") == before.get("bb-security"),
                "Resumed migration replaced bb-security")
        require(managed_worker(vm) == replacement, "Resumed migration replaced the worker")
        before = vm.ids()
        vm.deploy(migrated)
        require(vm.ids() == before and managed_worker(vm) == replacement,
                "Repeat deploy replaced containers")
        require(vm.ssh(f"cat {receipt_path}", capture=True).stdout == raw, "Migration receipt changed on resume")
        vm.ssh(f"docker exec bb bb box stop {replacement.box} --machine")
        vm.deploy(migrated, "recover")
        require(managed_worker(vm) == replacement, "Recovery changed the stopped worker identity")
        vm.deploy(migrated, "status")
        vm.script("check", "persist")
    print("Legacy worker migration resumed through both interruptions", flush=True)


def backup_restore(vm, revision):
    before = managed_worker(vm)
    marker = "/home/box/.npm/_cacache/vm-preserved"
    vm.ssh(f"docker exec -u box {before.container} sh -ec "
           "'mkdir -p \"$HOME/.npm/_cacache\" && printf vm-preserved > \"$HOME/.npm/_cacache/vm-preserved\"'",
           capture=True)
    result = vm.deploy(revision, "backup", "vm-check", capture=True)
    match = re.search(rb"Backup ([0-9]{8}T[0-9]{6}Z-[A-Za-z0-9-]+)", result.stdout)
    require(match is not None, "Manual backup did not print an ID")
    backup_id = match.group(1).decode()
    backups = vm.ssh("ls -1 /srv/bb/backups", capture=True).stdout.decode().splitlines()
    require(backup_id in backups, "Manual backup directory is missing")
    manifest_raw = vm.ssh(f"cat /srv/bb/backups/{backup_id}/manifest.json", capture=True).stdout
    manifest = json.loads(manifest_raw)
    require(".npm/_cacache" in manifest["excludes"]["workerHome"],
            "Backup manifest does not record worker-home exclusions")
    require(manifest["includeImages"] is False,
            "Manual VM backup unexpectedly included image archives")
    vm.script("check", "persist")
    with fixture_checkout(revision) as fixture:
        changed = fixture("security/recover.sh", "# VM backup and restore fixture")
        vm.deploy(changed)
        current_release(vm, changed)
        vm.script("check", "persist")
    result = vm.deploy(revision, "restore", backup_id, capture=True)
    require(b"Restored " + backup_id.encode() in result.stdout,
            "Restore did not confirm the backup ID")
    current_release(vm, revision)
    vm.deploy(revision)
    vm.deploy(revision, "status")
    restored = managed_worker(vm)
    require((restored.box, restored.machine) == (before.box, before.machine),
            "Full restore changed the worker machine identity")
    vm.ssh(f"docker exec -u box {restored.container} sh -ec "
           f"'test \"$(cat {marker})\" = vm-preserved'", capture=True)
    vm.script("check", "persist")
    backups = vm.ssh("ls -1 /srv/bb/backups", capture=True).stdout.decode().splitlines()
    snapshots = [name for name in backups if "-pre-restore-" + backup_id in name]
    require(len(snapshots) == 1, "Restore did not preserve one pre-restore snapshot")
    quoted = shlex.quote("/srv/bb/backups/" + snapshots[0])
    vm.ssh(f"test -f {quoted}/manifest.json && test -f {quoted}/SHA256SUMS "
           f"&& test -f {quoted}/RESTORE.md")
    print("Backup, restore and pre-restore preservation passed", flush=True)


def full_lifecycle(vm, revision):
    vm.deploy(revision, "plan")
    require(not vm.ids(), "Fresh plan started containers")
    vm.ssh("test ! -e /srv/bb/current")
    vm.deploy(revision)
    base = managed_worker(vm)
    require(vm.machine_url() == MACHINE_URL, "Fresh deploy did not set the machine server URL")
    before = vm.ids()
    vm.deploy(revision)
    require(vm.ids() == before, "Repeat deploy after initial enrollment changed containers")
    vm.script("worker", "full")
    vm.deploy(revision)
    require(managed_worker(vm) == base, "Engine provisioning replaced the worker")
    vm.script("check")
    vm.worker_check(revision)
    # The normal enrollment user can update the existing machine but
    # cannot create a directory for another controller.
    attempt = vm.ssh(f"docker exec -u box {base.container} mkdir /home/box/.bb-machines/unknown-1234",
                     capture=True, check=False)
    require(attempt.returncode != 0 and b"Permission denied" in attempt.stderr,
            "Worker allowed an undeclared machine directory")
    with fixture_checkout(revision) as fixture:
        config = Path("config/controller.json")
        candidate = fixture(str(config), config.read_text().replace("bb.local", "new.example"), replace=True)
        for action in ("plan", "deploy"):
            result = vm.deploy(candidate, action, capture=True, check=False)
            require(result.returncode == 1 and b"Missing exact Codex deny_read" in result.stderr,
                    "Expected rejection before changing the enrollment endpoint")
        current_release(vm, revision)
        require(managed_worker(vm) == base and vm.machine_url() == MACHINE_URL,
                "Uncovered endpoint changed the worker or controller")
    vm.script("check", "seed")
    backup_restore(vm, revision)

    before = vm.ids()
    vm.deploy(revision, "plan")
    vm.deploy(revision)
    require(vm.ids() == before and managed_worker(vm) == base, "Repeat deploy replaced containers")
    vm.deploy(revision, "status")

    def drift(active):
        require(vm.connected_machine() == active.machine, "Expected the original machine before drift")
        url = "http://bb.local:38887"
        vm.ssh(f"docker exec bb bb settings general machineServerUrl {url}")
        require(vm.machine_url() == url, "Test could not introduce settings drift")
        return url

    with fixture_checkout(revision) as fixture:
        upgraded = fixture("worker/Dockerfile", 'LABEL bb-docker.vm-fixture="upgrade"')
        vm.deploy(upgraded, "plan")
        current_release(vm, revision)
        require(vm.ids() == before and managed_worker(vm) == base, "Upgrade plan changed running services")
        refuse_queued_upgrade(vm, revision, upgraded, browser=True)
        vm.deploy(upgraded)
        current_release(vm, upgraded)
        running = managed_worker(vm)
        require(running.container != base.container and running.image != base.image,
                "Upgrade did not replace the worker with a new image")
        require((running.box, running.machine) == (base.box, base.machine), "Upgrade changed worker identity")
        label = '{{index .Config.Labels "bb-docker.vm-fixture"}}'
        value = vm.ssh(f"docker inspect --format {shlex.quote(label)} {running.container}", capture=True)
        require(value.stdout.strip() == b"upgrade", "Upgrade image is missing the fixture label")
        vm.script("check", "persist")
        vm.worker_check(upgraded)

        drift_url = drift(running)
        result = vm.deploy(upgraded, "status", capture=True, check=False)
        require(result.returncode == 1, "Status did not report settings drift")
        vm.deploy(upgraded, "plan")
        require(vm.machine_url() == drift_url, "Plan corrected live settings")
        vm.deploy(upgraded)
        require(vm.machine_url() == MACHINE_URL, "Deploy did not correct settings drift")
        vm.deploy(upgraded, "status")
        require(managed_worker(vm) == running, "Drift correction replaced the worker")

        before_failure = vm.ids()
        failed = fixture("worker/Dockerfile", "RUN exit 42")
        result = vm.deploy(failed, capture=True, check=False)
        require(result.returncode == 1 and b"bash worker/build.sh" in result.stderr,
                "Expected a worker build failure")
        current_release(vm, upgraded)
        require(vm.ids() == before_failure, "Failed worker build disturbed running services")
        # Give recover a live difference to repair while reapplying the saved release.
        drift(running)
        vm.deploy(upgraded, "recover")
        current_release(vm, upgraded)
        require(vm.machine_url() == MACHINE_URL, "Recovery did not restore current settings")
        require(managed_worker(vm) == running, "Recovery changed the active worker")
        vm.deploy(upgraded, "status")

        vm.deploy(upgraded, "rollback")
    current_release(vm, revision)
    restored = managed_worker(vm)
    require(restored.container != running.container and restored.image == base.image,
            "Rollback did not restore the original worker image")
    require((restored.box, restored.machine) == (base.box, base.machine), "Rollback changed worker identity")
    vm.script("check", "persist")
    vm.worker_check(revision)
    cold_boot(vm, vm.ids())
    require(managed_worker(vm) == restored, "Cold boot changed worker identity or image")
    vm.deploy(revision, "status")
    vm.script("check", "persist")
    vm.script("check")
    vm.worker_check(revision)


def e2e(revision, *, full=False):
    mode = "full" if full else "fast"
    prefix = "bb-e2e-full-" if full else "bb-e2e-"
    if full:
        cases = [lambda vm: full_lifecycle(vm, revision)]
    else:
        def normal(vm):
            vm.test(revision)
            lifecycle(vm, revision)
        cases = [normal, lambda vm: migrate_legacy_worker(vm, revision)]
    for case in cases:
        vm = VM(prefix + secrets.token_hex(4))
        require(not vm.directory.exists(), "Test VM already exists")
        try:
            vm.start()
            vm.script("provision", mode)
            case(vm)
        finally:
            if vm.owned():
                vm.stop(destroy=True)
    print(f"{mode} deployment, rollback and cold boot passed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["up", "down", "destroy", "deploy", "test", "ssh", "e2e", "e2e-full"])
    action = parser.parse_args().action
    os.chdir(HERE.parent)
    vm = VM()
    if action == "up":
        vm.start()
        vm.script("provision")
    elif action in ("down", "destroy"):
        vm.stop(destroy=action == "destroy")
    elif action == "ssh":
        vm.ssh("exec bash -l", interactive=True)
    else:
        revision = git("rev-parse", "--verify", "HEAD").decode().strip()
        if action in ("e2e", "e2e-full"):
            e2e(revision, full=action == "e2e-full")
        elif action == "test":
            vm.test(revision)
        else:
            vm.deploy(revision)


if __name__ == "__main__":
    main()
