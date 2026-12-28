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
import shutil
import subprocess
import sys
import tempfile
import time

from scripts.deploy import git, payload
from vm.fixtures.box_source import ORIGIN, PIN, check_source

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

    def verify_box_source(self):
        result = self.ssh("docker exec bb bb plugin source bb-box --json", capture=True)
        check_source(result.stdout)

    def worker_check(self, revision):
        worker = self.worker()
        self.ssh(f"docker exec -i -u box {worker} bash -s",
                 git("show", revision + ":worker/check.sh"))
        self.ssh(shlex.join(["bash", f"{ROOT}/releases/{revision}/vm/check-codex.sh", worker]))

    def claude_check(self, revision, *, ordinary_only=False):
        args = ["python3", "-I", f"{ROOT}/releases/{revision}/vm/check_claude.py",
                self.worker(), self.connected_machine()]
        if ordinary_only:
            args.append("ordinary")
        self.ssh(shlex.join(args))

    def machine_url(self):
        value = self.ssh("docker exec bb bb settings show --json", capture=True)
        return json.loads(value.stdout)["generalSettings"]["machineServerUrl"]

    def test(self, revision):
        self.deploy(revision, "plan")
        self.deploy(revision)
        self.script("worker")
        self.verify_box_source()
        self.deploy(revision)
        before = self.ids()
        self.deploy(revision)
        self.verify_box_source()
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
                    if not replace:
                        out.write("\n")
                    if isinstance(change, Path):
                        with change.open() as source:
                            shutil.copyfileobj(source, out)
                    else:
                        out.write(change + "\n")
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
    worker = worker_state(vm)
    with fixture_checkout(revision) as fixture:
        upgraded = fixture("security/recover.sh", "# VM upgrade fixture")
        refuse_queued_upgrade(vm, revision, upgraded)
        vm.deploy(upgraded)
        running = vm.ids()
        require(running["bb"] != base["bb"], "Upgrade did not replace the controller")
        require(running == dict(base, bb=running["bb"]), "Upgrade replaced another service")
        require(worker_state(vm) == worker, "Controller upgrade changed the reduced worker")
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
        require(worker_state(vm) == worker, "Controller recovery changed the reduced worker")
        vm.deploy(revision, "rollback")
    current_release(vm, revision)
    before = vm.ids()
    require(before["bb"] != running["bb"] and before == dict(base, bb=before["bb"]),
            "Rollback should replace only the controller")
    require(worker_state(vm) == worker, "Rollback changed the reduced worker")
    cold_boot(vm, before)
    require(worker_state(vm) == worker, "Cold boot changed the reduced worker")
    vm.verify_box_source()
    vm.deploy(revision, "status")
    vm.script("check", "persist")
    vm.script("check")


@dataclass(frozen=True)
class WorkerState:
    container: str
    image: str
    box: str
    machine: str
    home: str


def worker_state(vm):
    worker = vm.worker()
    inspect = ('{{.Image}} {{index .Config.Labels "bbbox.box"}} '
               '{{range .Mounts}}{{if eq .Destination "/home/box"}}'
               '{{.Type}}:{{.Name}}:{{.RW}}{{end}}{{end}}')
    result = vm.ssh(f"docker inspect --format {shlex.quote(inspect)} {worker}", capture=True)
    image, box, *mounts = result.stdout.decode().split()
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", box), "Expected a BB Box ID")
    home = f"bbbox-{box}-home"
    require(mounts == [f"volume:{home}:true"], "Worker has an unexpected home mount")
    return WorkerState(worker, image, box, vm.connected_machine(), home)


def backup_restore(vm, revision):
    before = worker_state(vm)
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
    require(manifest["releases"]["current"] == revision and
            manifest.get("bbBoxCompatibility") == {"release": revision, "status": "match"},
            "Manual backup did not record the source match for its current release")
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
    restored = worker_state(vm)
    require((restored.box, restored.machine, restored.home) == (before.box, before.machine, before.home),
            "Full restore changed the worker machine identity or home")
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
    base = worker_state(vm)
    vm.verify_box_source()
    labels = vm.ssh(f"docker image inspect --format '{{{{json .Config.Labels}}}}' {base.image}", capture=True)
    provenance = json.loads(labels.stdout)
    require(provenance.get("org.opencontainers.image.base.name") == ORIGIN.removesuffix(".git")
            and provenance.get("io.getbb.worker.bb-box-revision") == PIN,
            "The worker image does not identify the pinned upstream BB Box source")
    require(vm.machine_url() == MACHINE_URL, "Fresh deploy did not set the machine server URL")
    limit = json.loads(git("show", revision + ":config/controller.json"))["concurrency"]["global"]
    limits = json.loads(vm.ssh("docker exec bb bb concurrency-limit status --json", capture=True).stdout)
    require(limits["globalLimit"] == limit and any(
        row["id"] == base.machine and row["override"] == row["effectiveLimit"] == limit
        for row in limits["hosts"]), "Fresh deploy did not set the managed worker turn limit")
    before = vm.ids()
    vm.deploy(revision)
    require(vm.ids() == before, "Repeat deploy after initial enrollment changed containers")
    vm.verify_box_source()
    vm.script("worker", "full")
    vm.deploy(revision)
    require(worker_state(vm) == base, "Engine provisioning replaced the worker")
    vm.script("check")
    vm.worker_check(revision)
    vm.claude_check(revision)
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
        require(worker_state(vm) == base and vm.machine_url() == MACHINE_URL,
                "Uncovered endpoint changed the worker or controller")
    vm.script("check", "seed")
    vm.ssh(f"docker exec bb bb box stop {base.box} --machine")
    status = vm.ssh(f"docker inspect --format '{{{{.State.Status}}}}' {base.container}", capture=True)
    require(status.stdout.strip() == b"exited", "The managed worker did not stop")
    vm.deploy(revision, "recover")
    current_release(vm, revision)
    require(worker_state(vm) == base, "Recovery changed the managed worker or its mounted home")
    vm.script("check", "persist")
    vm.script("check")
    print("Stopped worker recovered with its original home and mTLS engine access", flush=True)
    backup_restore(vm, revision)

    before = vm.ids()
    vm.deploy(revision, "plan")
    vm.deploy(revision)
    require(vm.ids() == before and worker_state(vm) == base, "Repeat deploy replaced containers")
    vm.deploy(revision, "status")

    def drift(active):
        require(vm.connected_machine() == active.machine, "Expected the original machine before drift")
        url = "http://bb.local:38887"
        vm.ssh(f"docker exec bb bb settings general machineServerUrl {url}")
        require(vm.machine_url() == url, "Test could not introduce settings drift")
        return url

    with fixture_checkout(revision) as fixture:
        future_home = "/home/box/.bb-machines/vm-future.invalid-38886"
        policy = Path("security/codex-policy/requirements.toml")
        entries, closing = policy.read_text().rsplit("]", 1)
        upgraded = fixture(str(policy), f'{entries}  "{future_home}/auth.json",\n]{closing.rstrip()}', replace=True)
        vm.deploy(upgraded, "plan")
        current_release(vm, revision)
        require(vm.ids() == before and worker_state(vm) == base, "Upgrade plan changed running services")
        refuse_queued_upgrade(vm, revision, upgraded, browser=True)
        vm.deploy(upgraded)
        current_release(vm, upgraded)
        running = worker_state(vm)
        require(running.container != base.container and running.image != base.image,
                "Upgrade did not replace the worker with a new image")
        require((running.box, running.machine, running.home) == (base.box, base.machine, base.home),
                "Upgrade changed worker identity or home")
        vm.ssh(f"docker exec -u box {running.container} test ! -e {shlex.quote(future_home)}")
        vm.script("check", "persist")
        vm.worker_check(upgraded)
        vm.claude_check(upgraded, ordinary_only=True)

        drift_url = drift(running)
        result = vm.deploy(upgraded, "status", capture=True, check=False)
        require(result.returncode == 1, "Status did not report settings drift")
        vm.deploy(upgraded, "plan")
        require(vm.machine_url() == drift_url, "Plan corrected live settings")
        vm.deploy(upgraded)
        require(vm.machine_url() == MACHINE_URL, "Deploy did not correct settings drift")
        vm.deploy(upgraded, "status")
        require(worker_state(vm) == running, "Drift correction replaced the worker")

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
        require(worker_state(vm) == running, "Recovery changed the active worker")
        vm.deploy(upgraded, "status")

        vm.deploy(upgraded, "rollback")
    current_release(vm, revision)
    restored = worker_state(vm)
    require(restored.container != running.container and restored.image == base.image,
            "Rollback did not restore the original worker image")
    require((restored.box, restored.machine, restored.home) == (base.box, base.machine, base.home),
            "Rollback changed worker identity or home")
    vm.script("check", "persist")
    vm.worker_check(revision)
    cold_boot(vm, vm.ids())
    require(worker_state(vm) == restored, "Cold boot changed worker identity or image")
    vm.deploy(revision, "status")
    vm.script("check", "persist")
    vm.script("check")
    vm.worker_check(revision)


def e2e(revision, *, full=False):
    mode = "full" if full else "fast"
    prefix = "bb-e2e-full-" if full else "bb-e2e-"
    vm = VM(prefix + secrets.token_hex(4))
    require(not vm.directory.exists(), "Test VM already exists")
    print(f"Testing {revision} in {vm.name}", flush=True)
    try:
        vm.start()
        vm.script("provision", mode)
        if full:
            full_lifecycle(vm, revision)
        else:
            vm.test(revision)
            lifecycle(vm, revision)
    finally:
        if vm.owned():
            vm.stop(destroy=True)
    print(f"{mode} deployment, recovery, rollback and cold boot passed", flush=True)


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
