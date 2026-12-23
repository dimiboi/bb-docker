# Test a deployment in a Debian VM

Use a Debian 12 VM to try a release before deploying it to your Docker host. Lima runs a native ARM64 guest on Apple Silicon and an AMD64 guest on GitHub’s Ubuntu runners. Each guest has its own Linux kernel, Docker daemon and AppArmor policy store. That lets the test exercise boot ordering and kernel security checks that an ordinary container shares with its host.

## GitHub Actions

[Deployment E2E](../.github/workflows/e2e.yaml) runs `just e2e` on pull requests and pushes to `main`. Once the workflow is on the default branch, open **Actions → Deployment E2E → Run workflow** to test a branch manually. The separate **Validate** workflow still runs the fast checks and image builds.

The job uses [Lima on an Ubuntu 24.04 runner](https://lima-vm.io/docs/examples/gha/) with QEMU and KVM. The VM gets two CPUs and 5 GiB of RAM. The test reduces BB Box’s memory reserve to 2048 MiB inside this guest so the 2 GiB worker fits. Production settings stay unchanged. The job has a 30-minute timeout and a newer run for the same event and ref cancels the previous one.

No deployment secrets or self-hosted runner are needed. The workflow uses a read-only repository token for setup, disables Git credential persistence and sends only the checked-out release and test scripts to the guest. The cold boot restarts the guest. It leaves the runner and your deployment host alone.

## Run a clean test locally

Install [Lima](https://lima-vm.io/), [just](https://just.systems/), Git, OpenSSH and Python 3.11 or newer. On an Apple Silicon Mac with Homebrew, `brew install lima just` supplies the first two. Linux hosts also need QEMU and access to KVM. The tested Lima version is 2.3.1. Allow four CPUs, 8 GiB of RAM and space for a 60 GiB sparse disk. Downloads from Debian, Docker, GitHub and npm require internet access. Docker Desktop is unnecessary for the VM.

From the repository root, run `just e2e`. The test creates a uniquely named guest, prints the commit under test and deletes the guest on success or failure. It can take several minutes. Use the persistent guest below to inspect a failure.

**Which code runs?** The local test driver and guest setup scripts come from your checkout. The deployment uses the same Git archive and remote Python program as `just deploy`, taken from the commit at `HEAD` when the test starts. Local edits to the deployment files do not enter that archive. Commit them first. The upgrade and intentional failure use two temporary commits in a throwaway local clone. They leave your branch untouched.

## What the test proves

- The guest installs Docker Engine 29.6.2, Compose 5.1.3 and Buildx 0.33.0. Buildx is pinned because a newer release rejected the Compose builds that request host networking.
- A fresh plan and deployment start BB and the AppArmor loader. BB requires sign-in. An empty client home receives HTTP 401.
- The [pinned BB Box plugin](installation.md) creates a persistent worker using the example configuration with a smaller test image. The worker connects directly to `http://bb.local:38886` on the guest’s Docker network. Its AppArmor profile is enforced, seccomp is active and the guest Docker socket is absent. A Bubblewrap command can read a control file while a synthetic credential directory is hidden.
- The guest generates a private CA and client certificate. The worker reaches the rootless [development engine](development-engine.md) with its Docker context. A request without a client certificate fails. Compose builds and serves a BusyBox HTTP app. A second container reads the expected page over Compose DNS. The app cannot reach the controller address that the worker can reach.
- Repeating the deployment preserves running container IDs. A change to the recovery script triggers controller replacement. A deliberate image build failure leaves the successful release selected. Explicit rollback restores the original release.
- The VM shuts down and boots again. The test checks the same containers return, the worker reconnects, and markers in the controller home and a development volume survive. It repeats the worker and application probes.

## Inspect a persistent guest

| Command | Effect |
| --- | --- |
| `just vm-up` | Create or resume the separate `bb-test` VM and prepare Docker. |
| `just vm-deploy` | Apply committed HEAD to that guest. On first use this starts the controller and loader. |
| `just vm-test` | Plan and deploy HEAD, add the test worker and engine if needed, redeploy and run the live checks. This includes the deploy step. |
| `just vm-ssh` | Open the guest shell as `bbtest`. Inspect `/srv/bb/current`, `docker ps -a` or `docker exec bb bb machine list`. |
| `just vm-down` | Stop the guest and retain its disk. |
| `just vm-destroy` | Permanently delete `bb-test` and its data. |

For a short feedback loop, run `just vm-up` once and repeat `just vm-test` after each commit. Reserve `just e2e` for clean installation, upgrade, failure, rollback and cold boot. Use `just test` for offline checks.

## Isolation and limits

VM commands ignore `.deploy.env`, `DEPLOY_HOST`, `DEPLOY_ROOT` and the usual Lima instance directory. The dedicated Lima home is `~/.bb-docker-lima`. The [template](../vm/debian.yaml) uses plain mode, no shared directories and no SSH agent forwarding. The client uses Lima’s SSH configuration on loopback and checks the guest marker and login before running commands. No production data, provider login, pairing code or BB Connect account is required. Never add real credentials to a test guest.

The guest has outbound networking and may reach other machines on your network. Run only trusted commits and plugins. The controller controls Docker **inside the guest**. Its test memory limit is 2 GiB to allow plugin installation. A forced interruption can leave a disposable VM behind. Inspect `LIMA_HOME="$HOME/.bb-docker-lima" limactl list` and confirm the exact instance before removing it.

The test worker uses Debian, the controller’s BB version and the fork’s startup scripts. It skips the full Ubuntu developer image and agent toolchains. The test covers a sandbox primitive with synthetic files. It does not verify provider policies, model inference, BB Connect or upgrades of your host OS.
