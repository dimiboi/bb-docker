# Test a deployment in a Debian VM

Use a Debian 12 VM to try a release before deploying it to your Docker host. Lima runs a native ARM64 guest on Apple Silicon and an AMD64 guest on GitHub’s Ubuntu runners. Each guest has its own Linux kernel, Docker daemon and AppArmor policy store. That lets the test exercise boot ordering and kernel security checks that an ordinary container shares with its host.

## GitHub Actions

[Deployment E2E](../.github/workflows/e2e.yaml) runs both `just e2e` and `just e2e-full` on every pull request, including documentation and spec changes. Each suite gets its own disposable Debian guest. Manual dispatch also runs both. Only pushes to `main` use the [suite selector](../vm/suites.py) to skip the full suite when deployment inputs are unchanged. A missing comparison base runs both.

[Validate](../.github/workflows/validate.yaml) runs offline tests, repeats the backup tests with an unrelated worker ID, checks shell scripts, validates OpenSpec specs and active changes with the locked worker CLI, scans for credentials and builds images.

Before submitting a PR, run focused offline tests, `git diff --check` and relevant strict OpenSpec validation. GitHub Actions handles image builds and VM tests. You can open a PR without a local VM or access to the deployment host.

Check **Validate** and both **Debian 12 / amd64** jobs on the latest PR revision. Fix any failures on the branch and wait for fresh results. A cancelled, skipped or missing run leaves that revision unverified. Agents hand the PR link, commit and results to a human for approval and manual merge. Production deployment is a separate step.

The job uses [Lima on an Ubuntu 24.04 runner](https://lima-vm.io/docs/examples/gha/) with QEMU and KVM. The VM gets two CPUs and 6 GiB of RAM. The test sets the controller memory limit to 1536 MiB and reduces BB Box’s memory reserve to 1024 MiB inside this guest so the 3 GiB worker fits. Production settings stay unchanged. The fast job has a 30-minute timeout and the full job has 75 minutes. A newer run for the same event and ref cancels the previous one.

No deployment secrets or self-hosted runner are needed. The workflow uses a read-only repository token for setup, disables Git credential persistence and sends only the checked-out release and test scripts to the guest. The cold boot restarts the guest. It leaves the runner and your deployment host alone.

## Run a clean test locally

Install [Lima](https://lima-vm.io/), [just](https://just.systems/), Git, OpenSSH and Python 3.11 or newer. On an Apple Silicon Mac with Homebrew, `brew install lima just` supplies the first two. Linux hosts also need QEMU and access to KVM. The tested Lima version is 2.3.1. Allow four CPUs, 8 GiB of RAM and space for a 60 GiB sparse disk. Downloads from Debian, Docker, GitHub and npm require internet access. Docker Desktop is unnecessary for the VM.

From the repository root, run `just e2e` for the fast suite. Run `just e2e-full` for the full worker image upgrade and recovery suite. The test creates a uniquely named guest, prints the commit under test and deletes the guest on success or failure. It can take several minutes. Use the persistent guest below to inspect a failure.

**Which code runs?** The local test driver and guest setup scripts come from your checkout. The deployment uses the same Git archive and remote Python program as `just deploy`, taken from the commit at `HEAD` when the test starts. Local edits to the deployment files do not enter that archive. Commit them first. The upgrade, failure and migration fixtures use temporary commits in a throwaway local clone. They leave your branch untouched.

## What the test proves

- The guest installs Docker Engine 29.6.2, Compose 5.1.3 and Buildx 0.33.0. All image builds use Docker’s default build network.
- A fresh plan and deployment start BB and the AppArmor loader. BB requires sign-in. An empty client home receives HTTP 401.
- The [pinned BB Box plugin](installation.md) creates a worker. The worker connects directly to `http://bb.local:38886` on the guest’s Docker network. Its AppArmor profile is enforced, seccomp is active and the guest Docker socket is absent. A standalone Bubblewrap command can read a control file while a synthetic credential directory is hidden.
- The guest generates a private CA and client certificate. The worker reaches the rootless [development engine](development-engine.md) with its Docker context. A request without a client certificate fails. Compose builds and serves a BusyBox HTTP app. A second container reads the expected page over Compose DNS. The app cannot reach the controller address that the worker can reach.
- Each suite schedules a BB thread seven days in the future, checks that queued work blocks the upgrade without changing containers or the current release, then deletes the test thread and retries the upgrade. No model request is needed.
- Repeating the deployment preserves running container IDs. A deliberate image build failure leaves the successful release selected. Explicit rollback restores the original release.
- The VM shuts down and boots again. The test checks the same containers return, the worker reconnects, and markers in the controller home and a development volume survive. It repeats the worker and application probes.

### Fast suite

`just e2e` starts with unmanaged worker settings. A reduced Debian image uses BB Box’s startup scripts and a writable-layer home. The suite changes the controller recovery script to trigger replacement, stops the controller and exercises recovery, rollback and cold boot. It then opts into management and checks that ordinary deploy refuses the legacy home. A test release interrupts migration after the verified copy and again after the replacement connects. Ordinary deploy cannot bypass the pending migration. Retrying migration must preserve the receipt, machine identity, files and engine access. A repeat deployment must leave all containers in place. The suite then stops the migrated machine and verifies that `recover` restarts it with the same identity and data. This exercises the compatible plugin revision throughout. It cannot prove a transition from the older Git pin.

### Full suite

`just e2e-full` starts with managed deployment on an empty host. It builds the Ubuntu [worker image](../worker/Dockerfile), enrolls the machine and checks that a second deploy leaves containers untouched. A changed image must replace the worker and keep the same box, machine and home. It creates a verified manual backup (asserting the narrowed worker-home exclusions and skipped image archives), plants an excluded cache file in the live worker home, deploys a changed release, restores the backup, verifies the release, controller health, worker machine identity, persisted home files and survival of the excluded live worker-home file, and confirms the pre-restore snapshot remains. The suite injects controller drift and a failed worker build, checks `recover` and `rollback` independently, and cold-boots the restored release.

[Worker checks](../worker/check.sh) inspect the provider CLIs, launcher, Docker plugins, OpenSpec and skills, installed policies and sandbox behavior. They check that Codex sandbox commands and Claude Code’s Bash tool can read a control file while access to a synthetic credential is denied. The full suite also checks rejection of an unknown enrollment and an uncovered controller URL. The [VM launcher](../vm/check-codex.sh) copies the [Codex probe](../vm/codex.py) and [denial checks](../vm/codex-denials.sh) from the tested release into a disposable container. It uses the same worker image, AppArmor and seccomp profiles, with no network or mounted home. Synthetic readable files stand in for every configured Codex credential. Repeated sandbox commands must hide each one. The test starts a disk-backed Codex thread, adds an instruction file, then resumes the same thread in a new app-server process and verifies instruction discovery. A concurrent task must create and remove worktree placeholders during those operations. These checks repeat after replacement, rollback and cold boot. Claude Code receives a deterministic tool request from a loopback server. Both CLIs use a temporary home without provider credentials. The checks also run JavaScript in standalone headless Chrome and check its renderer sandbox. The Browser Automation plugin’s own launcher can pass `--no-sandbox`. The full VM also opens a native headless Browser Automation session on the worker, checks the snapshot of a synthetic data URL, then closes the session. It does not require a desktop or visit an external page.

The [Claude provider test](../vm/check_claude.py) runs in a disposable BB project against a loopback model endpoint. An ordinary thread checks the launcher, session-specific BB CLI access, sandbox denial and rootless Docker over mutual TLS. The full suite repeats this check after worker replacement.

A second thread sets a native Goal. Its probe verifies a local Git transport rejection without contacting GitHub. The scripted responder matches the tool result to the request, returns a completion marker and supplies the Goal verdict. The test checks the final thread log for a single command and marker, then stops and resumes that same session. An ordinary follow-up must retain the previous report without another Goal evaluation or Git operation. This tests the provider's handling of a scripted verdict. It cannot predict how a live model will interpret publication rules or enforce a retry limit.

## Inspect a persistent guest

| Command | Effect |
| --- | --- |
| `just vm-up` | Create or resume the separate `bb-test` VM and prepare Docker. |
| `just vm-deploy` | Apply committed HEAD to that guest. On first use this starts the controller and loader. |
| `just vm-test` | Plan and deploy HEAD, add the test worker and engine if needed, redeploy and run the live checks. This includes the deploy step. |
| `just vm-ssh` | Open the guest shell as `bbtest`. Inspect `/srv/bb/current`, `docker ps -a` or `docker exec bb bb machine list`. |
| `just vm-down` | Stop the guest and retain its disk. |
| `just vm-destroy` | Permanently delete `bb-test` and its data. |

For a short feedback loop, run `just vm-up` once and repeat `just vm-test` after each commit. Reserve `just e2e-full` for worker image replacement, failure recovery, rollback and cold boot. `just e2e` covers deployment decisions and basic lifecycle checks without the full worker image rebuild suite. Use `just test` for offline checks.

## Isolation and limits

VM commands ignore `.deploy.env`, `DEPLOY_HOST`, `DEPLOY_ROOT` and the usual Lima instance directory. The dedicated Lima home is `~/.bb-docker-lima`. The [template](../vm/debian.yaml) uses plain mode, no shared directories and no SSH agent forwarding. The client uses Lima’s SSH configuration on loopback and checks the guest marker and login before running commands. No production data, provider login, pairing code or BB Connect account is required. Never add real credentials to a test guest.

The guest has outbound networking and may reach other machines on your network. Run only trusted commits and plugins. The controller controls Docker **inside the guest**. Its test memory limit is 1536 MiB to allow plugin installation while leaving headroom for the 3 GiB worker. A forced interruption can leave a disposable VM behind. Inspect `LIMA_HOME="$HOME/.bb-docker-lima" limactl list` and confirm the exact instance before removing it.

The persistent guest uses the fast worker fixture. Neither suite verifies authenticated provider turns, model inference, BB Connect or upgrades of your host OS.

## GitHub transport check

The full suite runs the publication probe after rollback, cold boot and all other lifecycle checks. The disposable containers use the restored original worker image and have no external network or mounted home. A loopback HTTPS fixture serves GitHub smart HTTP, an API authentication check and an unrelated destination using a test CA and a synthetic login. The Git control pushes a fixture commit and verifies the remote SHA using the GitHub CLI credential helper. See the [publication probe](../vm/check_publishing.py).

Both sandbox trials allow the same test destinations and their resolved address `127.0.0.1:443`. The baseline keeps API-only credential substitution. The candidate adds `github.com` to the substitution list in its disposable container. Both trials check API substitution and masked shell reads. A literal `X-Probe` sent to `github.com` must carry the placeholder in the baseline and the synthetic token in the candidate. A direct request to the unrelated host and a cross-host redirect must carry only the placeholder at the unrelated host. The fixture checks for token leakage to the scripted model endpoint. In both trials, Git Basic must carry only the placeholder and the server must reject the push.
