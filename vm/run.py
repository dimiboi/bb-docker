"""Run bb-docker against a private Lima guest. No configurable SSH target."""
import argparse
import os
from pathlib import Path
import secrets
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
            limits = ("--cpus=2", "--memory=5") if os.getenv("GITHUB_ACTIONS") == "true" else ()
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
            # Avoid printing the entire embedded host program in exception output.
            raise SystemExit(f"{self.name} command failed ({result.returncode})")
        return result

    def script(self, name):
        self.ssh("sudo bash -s" if name == "provision" else "bash -s",
                 (HERE / (name + ".sh")).read_bytes())

    def deploy(self, revision, action="deploy", **opts):
        print(f"{action} {revision[:12]} on {self.name}", flush=True)
        return self.ssh(*payload(action, ROOT, revision), **opts)

    def ids(self, *, booting=False):
        rows = self.ssh("docker ps --no-trunc --format '{{.Names}} {{.ID}}'", capture=True,
                        check=not booting)
        if rows.returncode:
            return {}  # SSH can be ready before dockerd during a cold boot.
        return dict(line.split() for line in rows.stdout.decode().splitlines())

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


def lifecycle(vm, revision):
    # Use real commits without adding refs, files or hooks to the working repository.
    vm.ssh("set -eu; cd /srv/bb; echo test >data/test-marker; "
           "docker exec -u box $(docker ps -q --filter label=bbbox.box) "
           "docker --context dev-engine run --rm -v test-state:/state busybox:1.37.0-musl "
           "sh -c 'echo test >/state/test-marker'")
    base = vm.ids()
    with tempfile.TemporaryDirectory() as tmp:
        git("clone", "--quiet", "--no-checkout", "--no-hardlinks", ".", tmp)
        os.chdir(tmp)
        try:
            git("-c", "core.hooksPath=/dev/null", "checkout", "-q", "--detach", revision)

            def fixture(path, change):
                with open(path, "a") as out:
                    out.write("\n" + change + "\n")
                git("-c", "user.name=VM test", "-c", "user.email=test@example.invalid",
                    "-c", "core.hooksPath=/dev/null", "commit", "--no-gpg-sign", "-qm", "test", "--", path)
                return git("rev-parse", "HEAD").decode().strip()

            upgraded = fixture("security/recover.sh", "# VM upgrade fixture")
            vm.deploy(upgraded)
            running = vm.ids()
            require(running["bb"] != base["bb"], "Upgrade did not replace the controller")
            require(running == dict(base, bb=running["bb"]), "Upgrade replaced another service")
            failed = fixture("Dockerfile", "RUN exit 42")
            result = vm.deploy(failed, capture=True, check=False)
            require(result.returncode == 1 and b"bb build setup" in result.stdout
                    and b"docker compose -p failed" in result.stderr, "Expected a build failure")
            require(vm.ids() == running, "Failed build disturbed running services")
            vm.ssh(f"test $(readlink /srv/bb/current) = releases/{upgraded}")
            print("Intentional build failure preserved the active release", flush=True)
            vm.deploy(revision, "rollback")
        finally:
            os.chdir(HERE.parent)
    vm.ssh(f"test $(readlink /srv/bb/current) = releases/{revision}")
    before = vm.ids()
    require(before["bb"] != running["bb"] and before == dict(base, bb=before["bb"]),
            "Rollback should replace only the controller")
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
    vm.deploy(revision, "status")
    vm.ssh("test $(cat /srv/bb/data/test-marker) = test && "
           "test $(docker exec -u box $(docker ps -q --filter label=bbbox.box) "
           "docker --context dev-engine run --rm -v test-state:/state busybox:1.37.0-musl "
           "cat /state/test-marker) = test")
    vm.script("check")


def e2e(revision):
    vm = VM("bb-e2e-" + secrets.token_hex(4))
    require(not vm.directory.exists(), "Test VM already exists")
    try:
        vm.start()
        vm.script("provision")
        vm.test(revision)
        lifecycle(vm, revision)
    finally:
        if vm.owned():
            vm.stop(destroy=True)
    print("Deployment, rollback and cold boot passed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["up", "down", "destroy", "deploy", "test", "ssh", "e2e"])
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
        if action == "e2e":
            e2e(revision)
        elif action == "test":
            vm.test(revision)
        else:
            vm.deploy(revision)


if __name__ == "__main__":
    main()
