# Self-host BB with Docker

Start a coding task in [BB](https://getbb.app) on your laptop, close the lid, and review the diff on your phone.

In your BB client, select the **BB server** (the controller) on your always-on Linux host. Start a thread there to give a coding agent its task. The controller stores this conversation and can coordinate the agent’s next tool call while your laptop sleeps. If your laptop hosts the thread, it must stay awake even when a remote worker runs every command.

Agents edit repositories and run commands in a **persistent Ubuntu worker** on the same host. Only agents that build images or run containers need the **development engine**, a second Docker daemon for their apps.

**Internet access is required.** In this setup, desktop, browser and phone clients and the worker’s machine session all use BB Connect, a relay that requires a BB account. The controller connects outbound. The host publishes only `127.0.0.1:38886`. Relay outages during active tasks remain untested.

Agents need a reachable cloud model or [separate inference host](docs/agents.md#local-inference-with-pi). If your laptop serves the model, sleep interrupts inference. Work can also pause for your approval.

> [!WARNING]
> **Use this setup for one trusted owner.** The controller and its plugins can administer the host through `/var/run/docker.sock`. Agents share a Linux account and can affect each other’s files, credentials and development containers. Use separate infrastructure for mutually untrusted workloads. Review the [security model](docs/security.md) before installation.

## Check your host

- **Required** — Native Linux Docker Engine with a local Unix socket, BuildKit, Compose, cgroup v2, custom AppArmor profiles, seccomp and unprivileged user namespaces. Allow DNS and outbound HTTPS.
- **Optional development engine** — The host also needs `/dev/net/tun`, Bash, Python 3 and OpenSSL. Check the [worker tools and network prerequisites](docs/development-engine.md#prepare-the-deployment).
- **Capacity** — The worker’s two CPUs and 2 GiB of RAM are example limits. The 5500 MiB host memory reserve affects whether the worker can be created. Neither defines minimum hardware. Review [capacity planning](docs/operations.md#capacity-planning).

The reference deployment runs on an amd64 host with Linux 6.18, Docker Engine 29.6, Compose v5 and BB 0.52.0. A Debian 12 ARM64 VM also exercised fresh installation and cold boot with a smaller test worker. Docker Desktop and host OS upgrades remain unverified.

**[Start with installation](docs/installation.md)** to bring up BB with manual Compose or deploy a reviewed commit over SSH. If BB is already running on your host, follow the [adoption guide](docs/operations.md#adopt-an-existing-installation) to preserve its state.

Run `just test` for offline checks. Run `just e2e` for a deployment rehearsal in a [disposable Debian VM](docs/vm.md). [GitHub Actions](docs/vm.md#github-actions) runs the same suite on AMD64 for pull requests and pushes to `main`. The [deployment guide](docs/operations.md#deploy-reviewed-commits) covers `just plan`, `just deploy`, `just status` and `just rollback`.

## How BB runs a task

Containers let you reuse your existing Docker host without managing a separate VM, but they share the host kernel.

The [main Compose project](docker-compose.yaml) runs initial setup, starts the controller and loads the worker’s security profile. The **[BB Box](https://github.com/ahkohd/bb-box) plugin** runs in the controller and asks the host Docker daemon to create the worker as a sibling container. You’ll see the worker in `docker ps` and BB’s machine list, outside Compose.

Installation uses a [pinned BB Box fork](https://github.com/dimiboi/bb-box/commit/fef0235f6df74d3e02692e782f7dd0ceefee56d8) because it passes a named AppArmor profile and a seccomp file to Docker. Other versions must support both [configuration fields](docs/box.example.json).

```mermaid
flowchart TB
    Client["Desktop, browser or phone"] <--> Relay["BB Connect"]
    subgraph Host["Linux host"]
        Controller["Controller with BB Box"] -->|Host socket| Docker["Host Docker daemon"]
        Docker -->|Creates| Worker["Persistent Ubuntu worker"]
        subgraph Optional["Optional Docker tests"]
            Engine["Development engine"] --> Tests["App, database and tests"]
        end
        Worker -->|Docker CLI over mutual TLS| Engine
    end
    Relay <-->|Client session| Controller
    Relay <-->|Machine session| Worker
    Worker --> Model["Cloud or self-hosted model"]
```

### Testing a web app fix against PostgreSQL

1. With the self-hosted server selected in BB, choose the worker for a new thread. Ask the agent to fix a failing database query and add a regression test.
2. The agent edits the checkout. The worker’s Docker CLI sends the build context to the development engine.
3. Compose starts the app and PostgreSQL. A test container calls `http://app:8080` by service name and checks the response against the expected records.
4. The agent removes the test stack and reports the result. Reopen the thread on your phone to review the diff and test output.

## What survives a restart

The controller stores identity, threads and plugin data in `data/`, mounted at `/home/node`. For SSH deployments, it lives at the deployment root outside the release directories. Reusing it preserves state across controller replacement.

The worker’s writable layer keeps checkouts, tools and sign-ins across threads and restarts of the same container. Reuse saves setup time, but concurrent edits can collide. Separate Git worktrees reduce conflicts while sharing account access.

**Back up checkouts separately from the controller home.** Deleting or replacing the worker can lose local changes. Restoring a snapshot replaces its disk, so save newer work first. Development images, cache and volumes live separately in `bb-engine_data`, outside worker snapshots. See [backup and recovery](docs/operations.md#what-to-back-up).

## Why optional Docker tests use a second daemon

Codex and Claude Code use Bubblewrap to sandbox shell commands. The worker’s AppArmor and seccomp rules allow the namespace and mount operations it needs. Starting containers requires broader permissions. The [optional Compose project](engine/docker-compose.yaml) gives the rootless development engine separate profiles, storage, networking and resource limits.

To keep host administration out of agent commands, the worker’s Docker CLI connects to the development engine over mutual TLS. The host socket stays out of the worker. Anyone with the client certificate and key controls every project on the development engine.

- **Bind mounts** such as `.:/app` resolve on the development engine’s filesystem and miss the worker checkout. Use Dockerfile `COPY` with a restrictive `.dockerignore`, or `docker cp`.
- **Published ports** stay inside the development engine’s network. A laptop browser cannot reach the app at `localhost:8080`. Run a browser or HTTP probe as a Compose service on the app network. See the [working HTTP example](docs/development-engine.md#test-from-inside-the-worker).

## What was tested

Checks covered shell sandboxing for Codex and Claude Code, inference with the Pi coding agent, multi-stage builds, Compose HTTP requests and volume persistence across a development engine restart. The Claude Docker test used the installed CLI with a simulated model response. The development engine rejected a client without a certificate and blocked sample connections to private destinations.

[Operations and troubleshooting](docs/operations.md) · [Third-party notices and adapted Moby policies](docs/third-party.md)
