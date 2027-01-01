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
from scripts import box_pin
from vm import cache, github_suite, scenarios

HERE = Path(__file__).resolve().parent
HOME = Path.home() / ".bb-docker-lima"
ROOT = "/srv/bb"
MARKER = "bb-docker-test-v1"
GUARD = f'test "$(cat /etc/bb-docker-test)" = {MARKER} && test "$(id -un)" = bbtest || exit 81; '
MACHINE_URL = "http://bb.local:38886"
SOURCE_BB = "0.52.0"
SOURCE_BOX = dict(origin=box_pin.ORIGIN, version="0.6.1", commit="6f4e3ff86e853e7d385956ea6c1a3bce7885d413",
                  sha256="413ca01ab11441531a4aa094c67eee18e61515ab90017407ffe9e6888a9733be")


def require(condition, error):
    if not condition:
        raise SystemExit(error)


class VM:
    def __init__(self, name="bb-test"):
        self.name = name
        self.directory = HOME / name

    def lima(self, *args, capture=False):
        env = {k: v for k, v in os.environ.items()
               if k in ("PATH", "HOME", "USER", "TMPDIR", "LANG", "TERM")}
        env["LIMA_HOME"] = str(HOME)
        result = subprocess.run(["limactl", *args], env=env, check=True, capture_output=capture)
        return result.stdout if capture else None

    def owned(self):
        config = self.directory / "lima.yaml"
        return (not HOME.is_symlink() and not self.directory.is_symlink()
                and config.is_file() and not config.is_symlink()
                and MARKER in config.read_text())

    def start(self, *, template=None):
        require(not HOME.is_symlink(), "Refusing a symlinked Lima home")
        if cache.exists(self.directory):
            require(template is None, "Refusing to start an existing VM with a new template")
            require(self.owned(), "Refusing unrecognized VM")
            self.lima("start", "-y", self.name)
        else:
            # Fit the smaller standard private-repository runner, including QEMU.
            limits = ("--cpus=2", "--memory=6") if os.getenv("GITHUB_ACTIONS") == "true" else ()
            self.lima("start", "-y", "--name=" + self.name, *limits, str(template or HERE / "debian.yaml"))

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

    def script(self, name, *args, revision=None):
        filename = name + ".sh"
        data = git("show", revision + ":vm/" + filename) if revision else (HERE / filename).read_bytes()
        command = "sudo bash" if name == "provision" else "bash"
        self.ssh(command + " -s -- " + shlex.join(args), data)

    def deploy(self, revision, action="deploy", **opts):
        print(f"{action} {revision[:12]} on {self.name}", flush=True)
        return self.ssh(*payload(action, ROOT, revision), **opts)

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
        self.ssh(f"python3 -I {ROOT}/current/vm/fixtures/box_source.py")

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

    def claude_github(self, revision, token_digest):
        self.ssh(shlex.join(["python3", "-I", f"{ROOT}/releases/{revision}/vm/check_claude.py",
                             self.worker(), self.connected_machine(), "github", token_digest]))

    def machine_url(self):
        value = self.ssh("docker exec bb bb settings show --json", capture=True)
        return json.loads(value.stdout)["generalSettings"]["machineServerUrl"]

    def test(self, revision, *, disposable=False):
        self.deploy(revision, "plan")
        self.deploy(revision)
        self.script("worker")
        self.verify_box_source()
        if disposable:
            scenarios.activation(self, revision)
        else:
            self.deploy(revision)
        before = self.ids()
        self.deploy(revision)
        self.verify_box_source()
        require(before and self.ids() == before, "Repeat deploy replaced containers")
        self.deploy(revision, "status")
        self.script("check")


def fixture_commit(*paths):
    git("-c", "user.name=VM test", "-c", "user.email=test@example.invalid",
        "-c", "core.hooksPath=/dev/null", "commit", "--no-gpg-sign", "-qm", "test", "--", *paths)
    return git("rev-parse", "HEAD").decode().strip()


def source_fixture():
    # This fixture shares the target's dependency graph. Review it when dependencies change.
    manifest, lock = Path("controller/package.json"), Path("controller/package-lock.json")
    package, locked = json.loads(manifest.read_text()), json.loads(lock.read_text())
    packages = locked["packages"]
    package["dependencies"]["bb-app"] = packages[""]["dependencies"]["bb-app"] = SOURCE_BB
    packages["node_modules/bb-app"].update(
        version=SOURCE_BB, resolved=f"https://registry.npmjs.org/bb-app/-/bb-app-{SOURCE_BB}.tgz",
        integrity="sha512-2EwkbNZceNoGGfTqrbJRYrxbsL/iTsPLrALzS29Gxf0AsdGxHLE6FVdqiJuWuMoLbzRwDtO54XdU39361g5R9g==")
    manifest.write_text(json.dumps(package) + "\n")
    lock.write_text(json.dumps(locked, indent=2) + "\n")
    return fixture_commit(str(manifest), str(lock))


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
                return fixture_commit(path)

            yield fixture
        finally:
            os.chdir(original)


def current_release(vm, revision):
    vm.ssh(f"test $(readlink /srv/bb/current) = releases/{revision}")


def cold_boot(vm, before, worker):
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
    require(worker_state(vm) == worker, "Cold boot changed the worker identity, image or home")
    vm.verify_box_source()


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
    if not browser:
        vm.ssh("docker exec -i bb tee /tmp/fixture.txt >/dev/null", b"fixture-upload")
        bb("project", "attachment", "upload", project["id"], "--client-file", "/tmp/fixture.txt")


def lifecycle(vm, upgraded):
    with fixture_checkout(upgraded) as fixture:
        target = json.loads(Path("controller/package.json").read_text())["dependencies"]["bb-app"]
        source = source_fixture()
        vm.test(source, disposable=True)
        vm.script("check", "seed")
        worker = worker_state(vm)
        engine = scenarios.engine(vm)
        intermediate = fixture("Dockerfile", "LABEL vm.phase=intermediate")
        scenarios.partial(vm, source, intermediate, worker_state)
        vm.deploy(intermediate)
        base = vm.ids()
        obsolete = scenarios.record(vm)["images"]["bb"]
        require(scenarios.read(vm, "docker exec bb bb --version").strip() == SOURCE_BB.encode(), "Wrong source BB")
        refuse_queued_upgrade(vm, intermediate, upgraded)
        scenarios.missing_upload(vm, upgraded)
        replacement = vm.ids()
        require(scenarios.read(vm, "docker exec bb bb --version").strip() == target.encode(), "Wrong target BB")
        current_release(vm, intermediate)
        scenarios.cleanup(vm, upgraded)
        current_release(vm, upgraded)
        require(vm.ids() == replacement, "Forward retry replaced containers")
        require(scenarios.engine(vm) == engine, "Controller upgrade changed engine storage or TLS")
        vm.ssh(f"! docker image inspect bb-controller-local:{SOURCE_BB} >/dev/null 2>&1")
        retired = "bb-deploy/bb:" + obsolete.split(":")[1]
        vm.ssh(f"! docker image inspect {retired} >/dev/null 2>&1")
        vm.ssh(f"test ! -e /srv/bb/releases/{intermediate}")
        running = vm.ids()
        require(running["bb"] != base["bb"], "Upgrade did not replace the controller")
        require(running == dict(base, bb=running["bb"]), "Upgrade replaced another service")
        require(worker_state(vm) == worker, "Controller upgrade changed the reduced worker")
        git("-c", "core.hooksPath=/dev/null", "checkout", "-q", "--detach", upgraded)
        failed = fixture("Dockerfile", "RUN exit 42")
        result = vm.deploy(failed, capture=True, check=False)
        require(result.returncode == 1 and b"bb build setup" in result.stdout
                and b"docker compose -p failed" in result.stderr, "Expected a build failure")
        require(vm.ids() == running, "Failed build disturbed running services")
        current_release(vm, upgraded)
        scenarios.check_images(vm, scenarios.record(vm))
        print("Intentional build failure preserved the active release", flush=True)
        vm.ssh("docker stop bb")
        vm.deploy(upgraded, "recover")
        current_release(vm, upgraded)
        vm.deploy(upgraded, "status")
        require(worker_state(vm) == worker, "Controller recovery changed the reduced worker")
        current_release(vm, upgraded)
        before = vm.ids()
        require(before["bb"] != running["bb"] and before == dict(base, bb=before["bb"]),
                "Recovery should replace only the controller")
        require(worker_state(vm) == worker, "Recovery changed the reduced worker")
        cold_boot(vm, before, worker)
        vm.deploy(upgraded, "status")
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


def full_lifecycle(vm, revision):
    vm.deploy(revision, "plan")
    require(not vm.ids(), "Fresh plan started containers")
    vm.ssh("test ! -e /srv/bb/current")
    vm.deploy(revision)
    fresh = worker_state(vm)
    vm.verify_box_source()
    vm.ssh(f"docker exec -u box {fresh.container} sh -ec " + shlex.quote(
        'export PATH="$HOME/.local/bin:$HOME/.npm-global/bin:$PATH"; '
        'for tool in codex claude pi; do "$tool" --version </dev/null; done'))
    require(vm.machine_url() == MACHINE_URL, "Fresh deploy did not set the machine server URL")
    limit = json.loads(git("show", revision + ":config/controller.json"))["concurrency"]["global"]
    limits = json.loads(vm.ssh("docker exec bb bb concurrency-limit status --json", capture=True).stdout)
    require(limits["globalLimit"] == limit and any(
        row["id"] == fresh.machine and row["override"] == row["effectiveLimit"] == limit
        for row in limits["hosts"]), "Fresh deploy did not set the managed worker turn limit")
    scenarios.stable(vm, revision)
    vm.ssh(shlex.join(["cd", ROOT]) + " && " + shlex.join([
        "python3", "-I", "current/vm/fixtures/reset_installation.py", revision, fresh.container, fresh.home]))
    with fixture_checkout(revision) as fixture:
        source = fixture(box_pin.PIN_FILE, json.dumps(SOURCE_BOX, indent=2), replace=True)
        full_upgrade(vm, source, revision, fresh)


def full_upgrade(vm, revision, target, fresh):
    vm.deploy(revision)
    vm.verify_box_source()
    base = worker_state(vm)
    require(all(getattr(base, key) != getattr(fresh, key) for key in ("box", "home", "machine")),
            "Upgrade fixture reused fresh-install state")
    vm.script("worker", "full")
    scenarios.activation(vm, revision)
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

    with fixture_checkout(revision) as fixture:
        candidate = fixture("Dockerfile", "LABEL vm.phase=partial")
        scenarios.partial(vm, revision, candidate, worker_state)
    vm.ssh(shlex.join(["python3", "-I", f"{ROOT}/releases/{revision}/vm/check_claude.py",
                       vm.worker(), vm.connected_machine(), "seed"]))
    samples = scenarios.thread_samples(vm)
    original_engine = scenarios.engine(vm)
    before = vm.ids()
    vm.deploy(revision, "plan")
    vm.deploy(revision)
    require(vm.ids() == before and worker_state(vm) == base, "Repeat deploy replaced containers")
    vm.deploy(revision, "status")

    vm.ssh("cd /srv/bb && cp -r current/vm/fixtures/optional-plugin data/optional-plugin "
           "&& docker exec bb bb plugin install --yes path:/home/node/optional-plugin")

    def bundles(state, version):
        return json.loads(scenarios.read(vm, shlex.join(["python3", "-I",
            f"{ROOT}/current/vm/fixtures/box_bundles.py", state.container, state.machine, version])))

    old_bundles = bundles(base, "0.6.1")
    plan = vm.deploy(target, "plan", capture=True).stdout
    require(b"BB Box upgrade 0.6.1" in plan and b"0.7.1" in plan and b"rebuild" in plan,
            "Plan did not preview the bundled BB Box upgrade")
    require(vm.ids() == before and worker_state(vm) == base, "BB Box upgrade plan changed services")
    refuse_queued_upgrade(vm, revision, target, browser=True)
    old = scenarios.record(vm)
    old_worker = scenarios.missing_upload(vm, target)
    pending = vm.ids()
    failure = vm.deploy(revision, "recover", capture=True, check=False)
    require(failure.returncode == 1 and b"upgrade pending" in failure.stderr and vm.ids() == pending,
            "Current recovery crossed the pending BB Box upgrade")
    scenarios.cleanup(vm, target)
    require(vm.ids() == pending and scenarios.thread_samples(vm) == samples and scenarios.engine(vm) == original_engine,
            "BB Box retry changed the verified containers, thread data or engine state")
    vm.verify_box_source()
    current = worker_state(vm)
    upgraded_bundles = bundles(current, "0.7.1")
    require(all(upgraded_bundles[key] == old_bundles[key] for key in ("install", "registration", "optional"))
            and all(upgraded_bundles[key] != old_bundles[key] for key in ("app", "host")),
            "Effective BB Box bundles or persistent registrations did not match the upgrade")
    print("Verified 0.7.1 variables.state and the new frontend and host bundles", flush=True)
    require(current.container != base.container and current.image != base.image and
            (current.box, current.machine, current.home) == (base.box, base.machine, base.home),
            "BB Box upgrade did not rebuild the enrolled worker on its original home")
    saved = scenarios.record(vm)
    require(saved["images"] == dict(old["images"], bb=saved["images"]["bb"])
            and saved["images"]["bb"] != old["images"]["bb"], "BB Box upgrade changed unrelated service images")
    vm.ssh(f"test ! -e /srv/bb/releases/worker-{old_worker['inputs']}.id "
           f"&& ! docker image inspect {old_worker['tag']} >/dev/null 2>&1")
    updates = json.loads(scenarios.read(vm, "docker exec bb bb plugin outdated --json"))
    entry, = (row for row in updates if row["id"] == "bb-box")
    require(entry["outcome"] == "pinned" and not entry.get("candidate") and not entry.get("rangeUpgrade"),
            "BB offered an independent update for the bundled BB Box")
    vm.script("check", "persist")
    vm.script("check")
    vm.worker_check(target)
    vm.ssh("docker exec bb touch /opt/bb-box/dist/vm-ephemeral && docker restart bb")
    require(worker_state(vm) == current, "Controller restart changed worker identity")
    vm.verify_box_source()
    vm.ssh("docker exec bb test ! -e /opt/bb-box/dist/vm-ephemeral")
    restarted_bundles = bundles(current, "0.7.1")
    require(all(restarted_bundles[key] == upgraded_bundles[key] for key in ("install", "registration", "optional")),
            "Controller restart changed a persistent plugin registration")
    print("Verified live 0.7.1 server, frontend and host bundles after restart", flush=True)
    vm.deploy(target, "recover")
    scenarios.stable(vm, target)
    require(worker_state(vm) == current, "Recovery changed the upgraded worker")
    login = github_suite.github_checks(vm, target)
    require(worker_state(vm) == current, "The GitHub login checks changed the worker")
    revision, base, before = target, current, vm.ids()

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
        old = scenarios.missing_upload(vm, upgraded)
        scenarios.cleanup(vm, upgraded)
        vm.ssh("test ! -e /srv/bb/releases/worker-" + old["inputs"] + ".id")
        vm.ssh("! docker image inspect " + old["tag"] + " >/dev/null 2>&1")
        require(scenarios.thread_samples(vm) == samples, "Thread history or associations changed")
        require(scenarios.engine(vm) == original_engine, "Nested engine changed during worker replacement")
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
        scenarios.check_images(vm, scenarios.record(vm))
        # Give recover a live difference to repair while reapplying the saved release.
        drift(running)
        vm.deploy(upgraded, "recover")
        current_release(vm, upgraded)
        login.survives(upgraded)
        require(vm.machine_url() == MACHINE_URL, "Recovery did not restore current settings")
        require(worker_state(vm) == running, "Recovery changed the active worker")
        vm.deploy(upgraded, "status")

        current_release(vm, upgraded)
        restored = worker_state(vm)
        require(restored == running, "Recovery changed the verified worker")
        vm.script("check", "persist")
        vm.worker_check(upgraded)
        cold_boot(vm, vm.ids(), restored)
        login.survives(upgraded)
        vm.script("check", "persist")
        vm.script("check")
        vm.worker_check(upgraded)
        login.finish(upgraded)


@contextmanager
def disposable_guest(vm, revision, *, cold=False):
    cloned = not cold and os.getenv("GITHUB_ACTIONS") != "true" and cache.try_clone(VM, vm, revision)
    try:
        vm.start()
        yield cloned
    finally:
        if vm.owned():
            vm.stop(destroy=True)


def e2e(revision, *, full=False, cold=False):
    mode = "full" if full else "fast"
    prefix = "bb-e2e-full-" if full else "bb-e2e-"
    vm = VM(prefix + secrets.token_hex(4))
    require(not vm.directory.exists() and not vm.directory.is_symlink(), "Test VM already exists")
    print(f"Testing {revision} in {vm.name}", flush=True)
    with disposable_guest(vm, revision, cold=cold) as cloned:
        vm.script("provision", mode)
        if cloned:
            vm.script("cache-build", "check")
        if full:
            full_lifecycle(vm, revision)
        else:
            lifecycle(vm, revision)
    print(f"{mode} guest checks passed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["up", "down", "destroy", "deploy", "test", "ssh", "e2e", "e2e-full",
                                           "cache-prepare", "cache-clean"])
    parser.add_argument("--cold", action="store_true", help="Start a fresh guest for a disposable suite")
    args = parser.parse_args()
    action = args.action
    if args.cold and action not in ("e2e", "e2e-full"):
        parser.error("--cold applies only to e2e and e2e-full")
    os.chdir(HERE.parent)
    vm = VM()
    if action == "cache-prepare":
        cache.create(VM(cache.BASE), git("rev-parse", "--verify", "HEAD").decode().strip())
    elif action == "cache-clean":
        cache.delete(VM(cache.BASE))
    elif action == "up":
        vm.start()
        vm.script("provision")
    elif action in ("down", "destroy"):
        vm.stop(destroy=action == "destroy")
    elif action == "ssh":
        vm.ssh("exec bash -l", interactive=True)
    else:
        revision = git("rev-parse", "--verify", "HEAD").decode().strip()
        if action in ("e2e", "e2e-full"):
            e2e(revision, full=action == "e2e-full", cold=args.cold)
        elif action == "test":
            vm.test(revision)
        else:
            vm.deploy(revision)


if __name__ == "__main__":
    main()
