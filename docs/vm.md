# Test a deployment in a Debian VM

Use a Debian 12 VM to try a release before deploying it to your Docker host. Lima runs a native ARM64 guest on Apple Silicon and an AMD64 guest on GitHub’s Ubuntu runners. Each guest has its own Linux kernel, Docker daemon and AppArmor policy store. That lets the test exercise boot ordering and kernel security checks that an ordinary container shares with its host.

## GitHub Actions

[Deployment E2E](../.github/workflows/e2e.yaml) runs both `just e2e` and `just e2e-full` on every pull request, including documentation and spec changes. Each suite uses one disposable Debian guest. Manual dispatch also runs both. Only pushes to `main` use the [suite selector](../vm/suites.py) to skip the full suite when deployment inputs are unchanged. A missing comparison base runs both.

[Validate](../.github/workflows/validate.yaml) runs offline tests, checks shell scripts, validates OpenSpec specs and active changes with the locked worker CLI, scans for credentials and builds images.

Before submitting a PR, run focused offline tests, `git diff --check` and relevant strict OpenSpec validation. GitHub Actions handles image builds and VM tests. You can open a PR without a local VM or access to the deployment host.

Check **Validate** and both **Debian 12 / amd64** jobs on the latest PR revision. Fix any failures on the branch and wait for fresh results. A cancelled, skipped or missing run leaves that revision unverified. Agents hand the PR link, commit and results to a human for approval and manual merge. Production deployment is a separate step.

The job uses [Lima on an Ubuntu 24.04 runner](https://lima-vm.io/docs/examples/gha/) with QEMU and KVM. The VM gets two CPUs and 6 GiB of RAM. The test sets the controller memory limit to 1536 MiB and reduces BB Box’s memory reserve to 1024 MiB inside this guest so the 3 GiB worker fits. Production settings stay unchanged. The fast job has a 30-minute timeout and the full job has 75 minutes. A newer run for the same event and ref cancels the previous one.

No deployment secrets or self-hosted runner are needed. The workflow uses a read-only repository token for setup, disables Git credential persistence and sends only the checked-out release and test scripts to the guest. The cold boot restarts the guest. It leaves the runner and your deployment host alone.

## Run a clean test locally

Install [Lima](https://lima-vm.io/), [just](https://just.systems/), Git, OpenSSH and Python 3.11 or newer. On an Apple Silicon Mac with Homebrew, `brew install lima just` supplies the first two. Linux hosts also need QEMU and access to KVM. The tested Lima version is 2.3.1. Allow four CPUs, 8 GiB of RAM and space for a 60 GiB sparse disk. Downloads from Debian, Docker, GitHub and npm require internet access. Docker Desktop is unnecessary for the VM.

From the repository root, run `just e2e` for the fast suite. Run `just e2e-full` for the full worker image upgrade and recovery suite. The test creates a uniquely named guest, prints the commit under test and deletes the guest on success or failure. It can take several minutes. Use the persistent guest below to inspect a failure.

**Which code runs?** The local test driver and guest setup scripts come from your checkout. The deployment uses the same Git archive and remote Python program as `just deploy`, taken from the commit at `HEAD` when the test starts. Local edits to the deployment files do not enter that archive. Commit them first. The upgrade and failure fixtures use temporary commits in a throwaway local clone. They leave your branch untouched.

### Reuse a local build cache

From a clean, trusted commit, run `just vm-cache-prepare` once. Allow at least 16 GiB of free host storage for preparation. The command uses that commit's Debian template and provisioning scripts to create `bb-build-cache` and install Docker. It warms BuildKit with the committed controller, worker, policy and engine build inputs. Preparation builds images without deploying services. The stopped base has empty controller and engine directories, no enrolled workers, no credentials and no deployment image tags.

Creating the base opts local `just e2e` and `just e2e-full` into reuse. Each runner uses `limactl clone` to create an independent writable guest, then runs the same provisioning, deployment, checks and cleanup. The base stays stopped. BuildKit may reuse unchanged layers, while each suite still builds and verifies its own images. Changed build or provisioning inputs, a missing or changed base, or insufficient space for a clone select a fresh guest. Requests for dependencies of older fixture pins can still require downloads.

If cloning fails, the runner starts a fresh guest when the destination is absent or it has verified and removed the independent partial clone. A destination whose identity cannot be verified is left for inspection.

Use `python3 -m vm.run e2e --cold` or `python3 -m vm.run e2e-full --cold` to force a fresh guest. GitHub Actions always uses `--cold` for both PR suites. Refresh with `just vm-cache-clean` followed by `just vm-cache-prepare` from the new reviewed commit. `vm-cache-clean` removes only the stopped build cache. Keep the cache for build inputs alone, and use the separate inspection guest for deployments and troubleshooting. See [Lima clone](https://lima-vm.io/docs/reference/limactl_clone/) and [Docker build exporters](https://docs.docker.com/build/exporters/).

## What the test proves

- The guest installs Docker Engine 29.6.2, Compose 5.1.3 and Buildx 0.33.0. All image builds use Docker’s default build network.
- A fresh plan and deployment start BB and the AppArmor loader. BB requires sign-in. An empty client home receives HTTP 401.
- The [pinned BB Box plugin](installation.md) creates a worker. The worker connects directly to `http://bb.local:38886` on the guest’s Docker network. Its AppArmor profile is enforced, seccomp is active and the guest Docker socket is absent. A standalone Bubblewrap command can read a control file while a synthetic credential directory is hidden.
- The guest generates a private CA and client certificate. The worker reaches the rootless [development engine](development-engine.md) with its Docker context. A request without a client certificate fails. Compose builds and serves a BusyBox HTTP app. A second container reads the expected page over Compose DNS. The app cannot reach the controller address that the worker can reach.
- Each suite schedules a BB thread seven days in the future, checks that queued work blocks the upgrade without changing containers or the current release, then deletes the test thread and retries the upgrade. No model request is needed.
- Repeating the deployment preserves running container IDs. A deliberate image build failure leaves the successful release selected. Recovery reapplies the verified current release.
- The VM shuts down and boots again. The test checks the same containers return, the worker reconnects, and markers in the controller home and a development volume survive. It repeats the worker and application probes and verifies the bundled path, live version, exact controller image and writable dist tmpfs.

- Both guests interrupt first engine activation just after the policy loader starts, before deployment records its ID. Recovery and retry must preserve its ID and start time. The next interruption leaves the engine created but stopped. Recovery must leave it stopped and retry must start it in place. Both guests interrupt again before publication, recover current and retry the same revision. The full guest stops the managed worker before this recovery. Both guests check daemon and certificate identities, a development volume marker and both published images.
- Both guests interrupt activation again after publication, between removal of the attempt marker and cleanup of the comparison. Plan and status must report pending cleanup. A repeat must reconcile it with stable starts, IDs and release metadata, and recovery must still succeed.
- A separate controller replacement fails before selection and is recovered in place. After an interrupted cleanup, a repeat must reclaim eligible resources without changing starts, IDs or release metadata. Unrelated tags, live binds, existing backup markers and nested data must survive.

### Fast suite

`just e2e` runs one disposable guest with unmanaged worker settings. The reduced Debian image uses two startup scripts copied from the controller image and has its own mounted home. The fixture registers `path:/opt/bb-box` and verifies the running plugin and source on setup and reuse. A throwaway commit pins the test source to BB 0.52.0 using its published integrity and the target lockfile’s dependency graph. When that graph changes, review the fixture in `vm/run.py` for compatibility. One label change exercises ordinary partial recovery. The suite then upgrades to the pinned BB version of the commit under test and checks the running CLI on each side. Removing a sampled attachment must block publication and retry until the bytes return. Cleanup interruption and an idle repeat must preserve the replacement, worker, enrollment, home, engine and TLS. A separate build based on HEAD must reach the deliberate build failure before stopped-controller recovery and cold boot.

### Full suite

`just e2e-full` starts with managed deployment of HEAD on an empty host. It builds the Ubuntu [worker image](../worker/Dockerfile), checks the bundled path and image provenance, enrolls the machine, verifies provider CLIs and repeats deployment. It removes that disposable installation and its owned tags before provisioning a separate 0.6.1 path-based fixture, retaining only build cache. After engine provisioning it seeds persistent markers, stops the worker through BB Box and recovers the unchanged release. The same container, image, box, machine and named home must reconnect with its markers and mTLS engine access.

A local scripted Claude responder seeds ordinary, hidden and archived BB history without external inference. The fixture uploads synthetic bytes through BB and writes a file in the enrolled worker's thread storage. During replacement it temporarily moves the sampled upload. Verification and retry must fail until the exact file returns. The suite compares associations, archived history, engine identity and file bytes and checks retirement of the obsolete worker tag and receipt.

The full suite upgrades the bundled plugin to 0.7.1 on BB 0.52.1 and verifies the controller and worker rebuild, effective server, frontend and host bundles, the absence of a BB Box update offer and an optional user plugin. It checks that the live 0.6.1 server lacks `variables.state` and calls that RPC on 0.7.1 after replacement and again after restart. It checks forward retry, regeneration from an empty dist mount and repeat deployment. A separate worker image change exercises the managed sandbox policy and ordinary recovery. The suite injects controller drift and a failed worker build, checks recovery and cold-boots the verified release.

[Worker checks](../worker/check.sh) inspect the provider CLIs, launcher, Docker plugins, OpenSpec and skills, installed policies and sandbox behavior. They check that Codex sandbox commands and Claude Code’s Bash tool can read a control file while access to a synthetic credential is denied. The full suite also checks rejection of an unknown enrollment and an uncovered controller URL. The [VM launcher](../vm/check-codex.sh) copies the [Codex probe](../vm/codex.py) and [denial checks](../vm/codex-denials.sh) from the tested release into a disposable container. It uses the same worker image, AppArmor and seccomp profiles, with no network or mounted home. Synthetic readable files stand in for every configured Codex credential. Repeated sandbox commands must hide each one. The test starts a disk-backed Codex thread, adds an instruction file, then resumes the same thread in a new app-server process and verifies instruction discovery. A concurrent task must create and remove worktree placeholders during those operations. These checks repeat after replacement, recovery and cold boot. Claude Code receives a deterministic tool request from a loopback server. Both CLIs use a temporary home without provider credentials. The checks also run JavaScript in standalone headless Chrome and check its renderer sandbox. The Browser Automation plugin’s own launcher can pass `--no-sandbox`. The full VM also opens a native headless Browser Automation session on the worker, checks the snapshot of a synthetic data URL, then closes the session. It does not require a desktop or visit an external page.

The [Claude provider test](../vm/check_claude.py) runs in a disposable BB project against a loopback model endpoint. An ordinary thread checks the launcher, session-specific BB CLI access, sandbox denial and rootless Docker over mutual TLS. The full suite repeats this check after worker replacement.

A second thread sets a native Goal. Its probe verifies a local Git transport rejection without contacting GitHub. The scripted responder matches the tool result to the request, returns a completion marker and supplies the Goal verdict. The test checks the final thread log for a single command and marker, then stops and resumes that same session. An ordinary follow-up must retain the previous report without another Goal evaluation or Git operation. This tests the provider's handling of a scripted verdict. It cannot predict how a live model will interpret publication rules or enforce a retry limit.

### Shared GitHub login checks

The full suite proves that Claude's sandbox and the controller use the worker's GitHub login after the bundled BB Box upgrade, with synthetic logins only. It never uses a real credential and never pushes to GitHub. It compares SHA-256 digests and never prints a token.

- The worker starts signed out. `gh auth token` must exit 1 with `no oauth token found`, and `status` reports `controller login: missing login`.
- The suite writes a random synthetic `hosts.yml` on the worker and redeploys. The controller reports `match`, and the digest of `gh auth token` in `bb` equals the worker's. The same `gh --version` must run in both, because the pinned BB Box release pins the worker's `gh` and the controller image pins the same release. A repeat deployment leaves the controller's login file with the same inode, time and content.
- It installs BB's bundled GitHub plugin with `bb plugin install builtin:github --yes` and reads its status from `bb plugin list`. The test requires only that the detail no longer says `GitHub CLI not found`. A synthetic token is not accepted by GitHub, and the suite does not require it.
- A sandboxed Claude command, run by the [Claude provider test](../vm/check_claude.py) in its `github` mode with the [probe](../vm/fixtures/claude_github.py), checks four things against the synthetic login:
  - `gh auth token` and `git credential fill` both return a token whose digest equals the worker's, so neither is a placeholder.
  - `git ls-remote` of `octocat/Hello-World` exits 0.
  - `git push --dry-run` to that public repository gets GitHub's own 401 with "Invalid username or token". That proves the request reached GitHub, and the synthetic token cannot publish anything.
  - `gh repo view` in a checkout whose origin is an `https://github.com/` URL gets past repository discovery and reaches the GitHub API, which answers 401.
- A new login and a redeploy change the controller's copy. The offline tests cover the plugin reload. Sign-out and a redeploy remove the copy.
- After the recovery and again after the cold boot, `status` reports `match` and the controller's login file is unchanged. At the end the suite signs out, redeploys, and requires the controller's copy to be gone.
- No synthetic login appears in deployment output or in the controller and worker logs.

**These checks depend on the guest reaching GitHub.** The probe reports a network failure as `network`, not as a login failure. Rerun the job if it appears.

## Inspect a persistent guest

| Command | Effect |
| --- | --- |
| `just vm-up` | Create or resume the separate `bb-test` VM and prepare Docker. |
| `just vm-deploy` | Apply committed HEAD to that guest. On first use this starts the controller and loader. |
| `just vm-test` | Plan and deploy HEAD, add the test worker and engine if needed, redeploy and run the live checks. This includes the deploy step. |
| `just vm-ssh` | Open the guest shell as `bbtest`. Inspect `/srv/bb/current`, `docker ps -a` or `docker exec bb bb machine list`. |
| `just vm-down` | Stop the guest and retain its disk. |
| `just vm-destroy` | Permanently delete `bb-test` and its data. |

For a short feedback loop, run `just vm-up` once and repeat `just vm-test` after each commit. Reserve `just e2e-full` for worker image replacement, failure recovery and cold boot. `just e2e` covers deployment decisions and basic lifecycle checks without the full worker image rebuild suite. Use `just test` for offline checks.

## Isolation and limits

VM commands ignore `.deploy.env`, `DEPLOY_HOST`, `DEPLOY_ROOT` and the usual Lima instance directory. The dedicated Lima home is `~/.bb-docker-lima`. The [template](../vm/debian.yaml) uses plain mode, no shared directories and no SSH agent forwarding. The client uses Lima’s SSH configuration on loopback and checks the guest marker and login before running commands. No production data, provider login, pairing code or BB Connect account is required. Never add real credentials to a test guest.

The guest has outbound networking and may reach other machines on your network. Run only trusted commits and plugins. The controller controls Docker **inside the guest**. Its test memory limit is 1536 MiB to allow plugin installation while leaving headroom for the 3 GiB worker. A forced interruption can leave a disposable VM behind. Inspect `LIMA_HOME="$HOME/.bb-docker-lima" limactl list` and confirm the exact instance before removing it.

The persistent guest uses the fast worker fixture. Neither suite verifies authenticated provider turns, model inference, BB Connect or upgrades of your host OS.
