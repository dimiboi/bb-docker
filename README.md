# bb-docker

[![Validate](https://github.com/dimiboi/bb-docker/actions/workflows/validate.yaml/badge.svg)](https://github.com/dimiboi/bb-docker/actions/workflows/validate.yaml)
[![Deployment E2E](https://github.com/dimiboi/bb-docker/actions/workflows/e2e.yaml/badge.svg)](https://github.com/dimiboi/bb-docker/actions/workflows/e2e.yaml)

Docker Compose files, security profiles and deployment scripts for self-hosting a [BB](https://getbb.app) server on an always-on Linux host, with coding agents working in a sandboxed, persistent worker container.

Start a task from your laptop or phone, close the lid, and let the agent keep working on the host. Review the diff later from any BB client.

> [!WARNING]
> **Use this setup for one trusted owner.** The controller and its plugins can administer the host through `/var/run/docker.sock`. Agents share a Linux account and can affect each other's files, credentials and development containers. Use separate infrastructure for mutually untrusted workloads. Read the [security model](docs/security.md) before installing.

## What you get

- **Controller.** The BB server runs in Docker and stores threads, identity and plugin data in `data/`. The host publishes only `127.0.0.1:38886`. The managed controller sets `machineServerUrl` to `http://bb.local:38886`. Worker sessions connect directly over the Docker bridge. Client access still uses BB Connect, so no inbound port is needed.
- **Persistent worker.** An Ubuntu container where Codex, Claude Code and Pi edit repositories and run commands. BB Box can replace the container while keeping checkouts, sign-ins and machine identity on a per-box home volume.
- **Optional development engine.** A separate rootless Docker daemon, reached over mutual TLS. Agents can build images and run Compose stacks without access to the host socket.
- **Reviewed deployments.** Preview the changes, deploy a Git commit over SSH, check for drift and recover or roll back using retained images.
- **Agent setup.** The [worker image](worker/Dockerfile) supplies OpenSpec and ten skills, Chrome for Testing, sandbox policies, the BB CLI and Docker launchers, and pinned fnm 1.39.0 with Node.js 26.15.1 for agents while keeping BB on bundled Node 24.21.0.
- **Tests.** Offline checks, plus an end-to-end deployment suite in a disposable Debian VM that also runs on GitHub Actions.

## How it fits together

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
    Controller <-->|Machine session over bb_default| Worker
    Worker --- Home[(Named home volume)]
    Worker --> Model["Cloud or self-hosted model"]
```

The [main Compose project](docker-compose.yaml) runs initial setup, starts the controller and loads the worker's security profile. The [BB Box](https://github.com/ahkohd/bb-box) plugin in the controller asks the host Docker daemon to create the worker as a sibling container. The worker appears in `docker ps` and in BB's machine list, outside Compose. Installation pins a [BB Box fork](https://github.com/dimiboi/bb-box/commit/35585411761f25219d5031abb72f880705bbaea2) that passes the named AppArmor profile and seccomp file to Docker.

Select the self-hosted server in your BB client so threads live on the controller. A thread hosted on your laptop stops when the laptop sleeps, even if the worker runs every command. Agents also need a reachable model, either a cloud provider or a [separate inference host](docs/agents.md#local-inference-with-pi), and work can pause for your approval. If your laptop serves the model, inference stops when it sleeps.

## Requirements

- A native Linux Docker Engine with a local Unix socket, BuildKit, Compose, cgroup v2, custom AppArmor profiles, seccomp and unprivileged user namespaces.
- Outbound DNS and HTTPS, and a BB account for BB Connect.
- For the development engine: `/dev/net/tun`, Bash, Python 3 and OpenSSL. See its [prerequisites](docs/development-engine.md#prepare-the-deployment).
- Enough memory for the controller, the worker and a host reserve. The defaults are examples, not minimums. See [capacity planning](docs/operations.md#capacity-planning).

## Get started

1. Read the [security model](docs/security.md).
2. [Install BB and the worker](docs/installation.md), using SSH deployment. If BB already runs on the host, [adopt the existing installation](docs/operations.md#adopt-an-existing-installation) to keep its state.
3. [Configure the agents](docs/agents.md): sign in and verify the sandbox policies.
4. Optionally, [add the development engine](docs/development-engine.md) for agents that build images or run containers.

Existing installations keep their worker unmanaged until you opt in. If you have the older BB Box plugin, read the [upgrade limitation](docs/operations.md#worker-home-migration) first.

## Everyday commands

| Command | What it does |
| --- | --- |
| `just test` | Runs offline checks of scripts, policies, Compose and deployment behavior. |
| `just lint` | Runs ShellCheck. |
| `just plan` | Previews what the committed `HEAD` would change on the host. |
| `just deploy` | Deploys the committed `HEAD` over SSH. |
| `just status` | Shows the current release and service health. |
| `just recover` | Repair a failed upgrade by reapplying the last verified release. |
| `just migrate-worker` | Back up and migrate a compatible legacy worker before rebuilding it. |
| `just backup` | Create and verify a narrowed state backup on the host (images skipped by default). |
| `just backup-images` | Create a backup including compressed service image archives. |
| `just restore <backup-id>` | Restore a verified backup. A full restore discards later changes outside preserved excluded worker paths. |
| `just rollback` | Reapplies the previous release. Persistent data is not reverted. |
| `just e2e` | Fast VM lifecycle and deployment checks. |
| `just e2e-full` | Full worker image upgrade, recovery and sandbox suite in a disposable VM. |

Run `just` for the full list. The [deployment guide](docs/operations.md#deploy-reviewed-commits) covers the SSH settings, and the [VM guide](docs/vm.md) covers the test guest.

## Documentation

| Guide | Covers |
| --- | --- |
| [Installation](docs/installation.md) | Host checks, configuration, first start, clients, BB Box and the persistent worker. |
| [Agents](docs/agents.md) | Provider sign-in, Codex and Claude Code sandbox policies, browser automation, Pi and local inference. |
| [Security model](docs/security.md) | Trust boundaries, command sandboxes, AppArmor and seccomp, network rules and credential exposure. |
| [Development engine](docs/development-engine.md) | The rootless Docker daemon for tests, its TLS client and adapting real projects. |
| [Operations](docs/operations.md) | Deployments, updates, capacity, troubleshooting, backups and start order. |
| [VM tests](docs/vm.md) | The disposable Debian guest, GitHub Actions and what the suite proves. |
| [Third-party notices](docs/third-party.md) | Adapted Moby security profiles and dependencies. |

## Repository layout

```text
docker-compose.yaml  Controller, setup and worker security loader
Dockerfile           Controller image
entrypoint.sh        Controller first-run setup
config/              Managed controller and box settings, host examples
worker/              Production worker image, launchers and checks
security/            Worker AppArmor loader, seccomp, provider policies, BB CLI launcher
engine/              Optional rootless development engine and its TLS tooling
scripts/             SSH deployment client and host
vm/                  Debian VM test harness
tests/               Offline test suite
docs/                Guides
```

## Limitations

- Containers share the host kernel. The worker is hardened, not isolated like a VM.
- Agents share one Linux account, and sandboxed commands can see other processes in the worker. See [how command sandboxes work](docs/security.md#how-command-sandboxes-work).
- Remote clients depend on BB Connect. The managed worker uses the Docker bridge.
- A home volume survives a rebuild. Files elsewhere in the worker are disposable. Push work regularly and see [what to back up](docs/operations.md#what-to-back-up).
- In the development engine, bind mounts and published ports behave differently from a local Docker. See [adapting a real project](docs/development-engine.md#adapt-a-real-project).

## Status

**Existing installations** keep their original worker management by default. BB 0.52.0 cannot switch an installed Git plugin to another pinned commit in place. If you have the older `fef0235` pin, keep it installed. Removal deletes plugin state. Read the [migration limits](docs/operations.md#worker-home-migration) before opting in.

The earlier personal reference installation runs on amd64 with Linux 6.18, Docker Engine 29.6, Compose v5 and BB 0.52.0. Fresh installation and cold boot were also tested in a Debian 12 ARM64 VM. Docker Desktop and host OS upgrades are untested.

Manual checks on the reference host covered shell sandboxing for Codex and Claude Code, Pi inference, multi-stage builds, Compose HTTP requests and volume persistence across an engine restart. The Claude Docker test used a simulated model response. The engine rejected a client without a certificate and blocked sample connections to private destinations. The [VM guide](docs/vm.md#what-the-test-proves) and the [agent checks](docs/agents.md#check-the-result) list what the automated tests cover and what they skip.

## License

Copyright 2026 Dmitry Makarov. Licensed under the [Apache License 2.0](LICENSE). The worker security profiles are adapted from Moby under the same license. See [third-party notices](docs/third-party.md).
