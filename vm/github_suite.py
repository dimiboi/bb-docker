"""Full-suite checks for the shared GitHub login: Claude's sandbox and the controller.

Only synthetic logins are used, and they never reach GitHub as anything but an invalid
credential. The suite compares digests and never prints a token.
"""
import hashlib
import json
import secrets
import shlex
import time

from scripts import github_login

GH = "gh auth token --hostname github.com"
PLUGIN = "github"
STAMP = ('test -f "$HOME/.config/gh/hosts.yml" && stat -c "%i %Y" "$HOME/.config/gh/hosts.yml" '
         '&& sha256sum <"$HOME/.config/gh/hosts.yml" || echo missing')


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def synthetic_login():
    return "gho_vmsynthetic" + secrets.token_hex(16)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class GithubChecks:
    def __init__(self, vm, revision):
        self.vm, self.revision = vm, revision
        self.worker = vm.worker()
        self.logins = []     # every synthetic login the suite issued
        self.captured = []   # everything the suite read back, scanned for those logins
        self.mirror = None   # the controller's login file (inode, mtime, digest) after the last deployment

    def deploy(self, action="deploy", revision=None):
        result = self.vm.deploy(revision or self.revision, action, capture=True)
        text = (result.stdout + result.stderr).decode()
        self.captured.append(text)
        return text

    def sign_in(self, login):
        self.logins.append(login)
        hosts = f"github.com:\n    oauth_token: {login}\n    git_protocol: https\n"
        self.vm.ssh(f"docker exec -i -u box {self.worker} sh -ec "
                    + shlex.quote('umask 077; mkdir -p "$HOME/.config/gh"; cat >"$HOME/.config/gh/hosts.yml"'),
                    hosts.encode())

    def sign_out(self):
        self.vm.ssh(f"docker exec -u box {self.worker} sh -ec " + shlex.quote('rm -f "$HOME/.config/gh/hosts.yml"'))

    def token_digest(self, container, user):
        """The SHA-256 of `gh auth token` in a container, or "none". The token stays in this process."""
        result = self.vm.ssh(f"docker exec -u {user} {container} {GH}", capture=True, check=False)
        token = result.stdout.decode().strip()
        return digest(token) if result.returncode == 0 and token else "none"

    def stamp(self):
        return self.vm.ssh(shlex.join(["docker", "exec", "-u", "node", "bb", "sh", "-c", STAMP]),
                           capture=True).stdout.decode().strip()

    def report(self, text, state):
        require(f"controller login: {state}" in text, f"Deployment did not report controller login {state}")

    def shared_login(self, *, signed_in=True):
        worker, controller = self.token_digest(self.worker, "box"), self.token_digest("bb", "node")
        if signed_in:
            require(worker != "none" and controller == worker, "The controller's gh does not hold the worker's login")
        else:
            require(worker == controller == "none", "A login survived sign-out on the worker or the controller")

    def version(self, container, user):
        out = self.vm.ssh(f"docker exec -u {user} {container} gh --version", capture=True).stdout.decode()
        return out.splitlines()[0]

    def plugin_status(self):
        """Return the GitHub plugin's status and detail from `bb plugin list`, once it has settled."""
        for _ in range(30):
            rows = json.loads(self.vm.ssh("docker exec bb bb plugin list --json", capture=True).stdout)["plugins"]
            row = next((row for row in rows if row["id"] == PLUGIN), None)
            if row and row.get("status") != "starting":
                return row["status"], row.get("statusDetail") or ""
            time.sleep(2)
        raise SystemExit("The GitHub plugin did not settle")

    def check_plugin(self):
        status, detail = self.plugin_status()
        print(f"GitHub plugin reports {status}: {detail or 'no detail'}", flush=True)
        # The plugin names this exact failure when the controller has no gh. It need not accept the login.
        require("GitHub CLI not found" not in detail, "The GitHub plugin still reports the GitHub CLI as missing")

    def install_plugin(self):
        """Install BB's bundled GitHub plugin and record what it reports about the controller's CLI."""
        found = json.loads(self.vm.ssh(f"docker exec bb bb plugin search {PLUGIN} --json", capture=True).stdout)
        require(any(row.get("pluginId") == PLUGIN for row in found),
                "BB's bundled source does not offer the GitHub plugin")
        self.vm.ssh(f"docker exec bb bb plugin install builtin:{PLUGIN} --yes")
        self.check_plugin()

    def scan(self):
        """No synthetic login may appear in deployment output or in the controller and worker logs."""
        for name in ("bb", self.worker):
            self.captured.append(self.vm.ssh(f"docker logs {name} 2>&1", capture=True).stdout.decode())
        leaked = [login for login in self.logins if any(login in text for text in self.captured)]
        require(not leaked, "A synthetic login reached deployment output or a log")

    def run(self):
        signed_out = self.vm.ssh(f"docker exec -u box {self.worker} {GH}", capture=True, check=False)
        require(signed_out.returncode == 1 and github_login.SIGNED_OUT in signed_out.stderr.decode(),
                "Signed-out gh did not exit 1 with its no-token message")
        self.report(self.deploy("status"), "missing login")
        self.shared_login(signed_in=False)

        first, second = synthetic_login(), synthetic_login()
        self.sign_in(first)
        self.report(self.deploy(), "match")
        self.shared_login()
        # BB Box pins the worker's gh, and the controller pins the same release.
        require(self.version(self.worker, "box") == self.version("bb", "node"),
                "gh differs between the controller and the worker")

        # A repeat with the same login writes nothing.
        before = self.stamp()
        self.report(self.deploy(), "match")
        require(self.stamp() == before, "A repeat deployment rewrote the controller login file")

        self.install_plugin()
        self.vm.claude_github(self.revision, digest(first))

        self.sign_in(second)
        self.report(self.deploy(), "match")
        self.shared_login()
        self.check_plugin()  # only that the CLI is found. The offline tests cover the reload

        self.sign_out()
        self.report(self.deploy(), "missing login")
        self.shared_login(signed_in=False)

        # Keep the last login. Later recovery and cold boot must preserve its copy.
        self.sign_in(synthetic_login())
        self.report(self.deploy(), "match")
        self.shared_login()
        self.mirror = self.stamp()
        self.scan()
        print("Shared GitHub login checks passed", flush=True)

    def survives(self, revision):
        """After recovery or a cold boot the controller still shares the last login and wrote nothing."""
        self.worker = self.vm.worker()
        self.report(self.deploy("status", revision), "match")
        self.shared_login()
        require(self.stamp() == self.mirror, "The controller's login file was rewritten")
        self.scan()
        print("The controller's GitHub login survived", flush=True)

    def finish(self, revision):
        """Remove the synthetic login and confirm that deployment removes the controller's copy too."""
        self.sign_out()
        self.report(self.deploy("deploy", revision), "missing login")
        self.shared_login(signed_in=False)
        self.scan()


def github_checks(vm, revision):
    checks = GithubChecks(vm, revision)
    checks.run()
    return checks
