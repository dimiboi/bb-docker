# Security model

[Overview](../README.md) · [Agent settings](agents.md) · [Development engine](development-engine.md)

This deployment assumes one owner who trusts the repositories, plugins and agents. It limits accidental access to host files and selected credentials. Threads share an account, and a malicious process in that account can affect other work.

## Who can do what?

| Component | Authority | Consequence |
| --- | --- | --- |
| BB controller and plugins | Read-write host Docker socket through a supplemental group | An administrator of BB or compromised plugin can effectively control the host. Dropping Linux capabilities does not remove this power. |
| Policy loaders | `MAC_ADMIN`, read-only profile list and writable AppArmor `.load` | They can add kernel policy. Protect their images, build inputs and Compose files as host administration code. |
| BB Box worker | Shared Linux account, its disk, network and agent credentials | The reference worker permits passwordless sudo inside the box. The example mounts neither the host Docker socket nor host project directories into the worker. |
| Agent sandbox | Provider-specific restrictions on commands, files and network | An unprotected command, more permissive provider, or delegated child can have wider access. |
| Development Docker client | Mutual-TLS key for the rootless engine | Any client with that key controls all development containers, images and volumes, including other threads’ work. |

Read [Docker daemon security](https://docs.docker.com/engine/security/) before enabling BB Box. A read-only filesystem mount of a Unix socket does not make its API read-only. No unauthenticated Docker TCP endpoint is needed.

## How command sandboxes work

There are two layers. Docker confines the worker as a whole. Inside it, Codex and Claude Code each start Bubblewrap for every shell command, which limits that command to its checkout and to the provider's file and network rules. The controller asks Docker to attach the worker's AppArmor profile and seccomp filter when BB Box creates the container.

```mermaid
flowchart TB
  kernel["Host kernel"] --> docker["Host Docker daemon"]
  controller["Controller with BB Box"] -->|Creates with named profiles| docker
  docker --> worker
  apparmor["AppArmor bb-box-nested-v1"] -.-> worker
  seccomp["Custom seccomp filter"] -.-> worker
  subgraph worker["Unprivileged worker container"]
    account["Shared account box"]
    account --> codex["Codex"]
    account --> claude["Claude Code"]
    account --> pi["Pi"]
    codex --> cbw["Bubblewrap command<br/>Worker network"]
    claude --> abw["Bubblewrap command<br/>Own network and filtering proxy"]
    pi --> pcmd["No command sandbox configured"]
  end
```

Stock Docker settings break the inner layer. The default seccomp filter blocks the namespace creation Bubblewrap needs. With a custom seccomp filter alone, Docker's default AppArmor profile then blocks its mounts. The worker needs both custom profiles. It still runs without privileged mode or added capabilities.

The inner sandbox is kept because it works and adds a second boundary. The worker protects the host from the agents. The inner sandbox limits what one command can change or read inside the worker. If Claude's sandbox stops working after an upgrade, its managed settings make commands fail rather than run unsandboxed. A Claude session that answers normally does not show that its sandbox is on. [Check real commands](agents.md#check-the-result) after changes.

The two providers protect different things. These rows describe the tested provider versions:

| | Codex | Claude Code |
| --- | --- | --- |
| Writes | Checkout only | Checkout only |
| Reads | Anything the worker account can read, except the files its [managed requirements](../security/codex-policy/requirements.toml) deny | Shell and Read tool denied the files in its [settings](../security/claude-policy/candidate.json) |
| GitHub token | Readable, unless you deny `hosts.yml` | Readable. The policy neither masks nor denies `hosts.yml` |
| Network | The worker network, without filtering | Its own namespace and an allowlisting proxy. The policy allows `github.com` and `api.github.com`. Auto can approve more destinations per command |
| `/proc` | Falls back to the worker's procfs on its own | Needs `enableWeakerNestedSandbox` to reuse the worker's procfs |
| BB CLI relay | Reached directly | Needs the [launcher](agents.md#bb-cli-and-child-threads) |

All agents share the `box` account, which has passwordless sudo outside the inner sandbox. File permissions cannot separate them. Early tests found that commands could read other checkouts, other threads' storage and shared login files. Both example policies now deny reads of selected provider and machine credentials. Other files the account can read can still be exposed. Threads also share checkouts, so concurrent edits can collide. Use separate Git worktrees. Share a worker only across projects you trust together. For stronger separation, give each trust group its own worker, or run each agent as a separate Linux user so file permissions can separate them.

### Process visibility

```mermaid
flowchart TB
  subgraph worker["Worker container"]
    cmd["Sandboxed command"]
    other["Other agents and their commands"]
  end
  cmd -.->|"Fresh procfs: refused in Docker"| own["Only its own processes"]
  cmd -->|"Worker procfs: what it gets"| all["Every process in the worker"]
```

Bubblewrap normally mounts a fresh procfs for the command's own process namespace. Docker covers sensitive `/proc` paths in unprivileged containers, and the kernel refuses a new procfs mount while those covers exist. No AppArmor or seccomp rule changes this. Removing the covers with `systempaths=unconfined` would expose them to the whole worker, so only the [development engine](#development-engine) uses it.

The providers therefore reuse the worker's procfs. A command keeps its own process, mount and, for Claude, network namespace, and its write limits. Tests with a synthetic sibling process showed:

- Visible: other processes in the worker and their command lines.
- Hidden: the sibling's environment, other containers and the host.

Keep secrets out of command-line arguments. This is specific to Docker. In Linux VMs and on Linux hosts outside Docker the providers mount a private procfs, and on macOS they use Seatbelt instead of Bubblewrap. Linux 7.2 adds a procfs mount option limited to the caller's processes. It could close this gap once Bubblewrap supports it, which was not tested.

### Known issue with `ps` on Ubuntu 24.04

In the NAS worker's Codex sandbox, Ubuntu 24.04's `procps` package
(`2:4.0.4-4ubuntu3.3`) can exit with `fatal library error, lookup self` even
for `ps --version`. The command's PID is local to its sandbox, while the
inherited `/proc` uses worker PIDs. Looking up the local PID there can fail.
Check the exit status before interpreting an empty process list.

To confirm the mismatch in an affected shell, run
`python3 -c 'import os; print(os.getpid(), open("/proc/self/stat").read().split()[0])'`.
The first number is the sandbox PID and the second is the worker PID.
Do not use worker PIDs to signal processes inside the sandbox. The issue
does not require relaxing Docker's protections. Retest `ps -p $$ -o pid,comm`
in an agent shell after a package or sandbox update.

## Why two AppArmor policies?

There are two different kinds of nesting. Codex and Claude need to create Linux sandboxes for individual commands. A Docker daemon needs to create process, mount, network and other namespaces for complete containers. The latter requires more permissions. The development engine has its own policy so that its exceptions do not apply to the agent machine.

### Worker

[The worker loader](../security/loader/entrypoint.sh) installs [the worker policy](../security/loader/policy) using the AppArmor parser in its image. The name is `bb-box-nested-v1`. The [seccomp policy](../security/seccomp.json) permits selected namespace operations, including the network-sharing and network-isolated Bubblewrap paths. The Docker client in the controller reads this file for legacy workers. During the controller build, the [Dockerfile](../Dockerfile) derives `/etc/bb-box/browser-seccomp.json` for managed workers. It permits three additional exact [clone flag combinations](../security/browser-clone.json) for Chrome's user namespace probe, sandboxed zygote and nested PID namespace. These permissions apply to all processes in the worker. The development engine continues to derive its profile from the original policy.

The [worker check](../worker/check.sh) renders a page with the installed Chrome binary and checks the renderer sandbox. The Browser Automation plugin can launch Chrome with `--no-sandbox`. A successful standalone check does not establish the launch flags of a plugin session. Use a verified sandboxed browser for untrusted content.

The kernel applies the named AppArmor profile to the worker.

Commands in the worker reuse its procfs. See [process visibility](#process-visibility).

### Development engine

[The generator](../engine/generate.py) derives `bb-rootless-v1` and a separate seccomp policy from the worker sources. It adds namespace operations needed by RootlessKit and the container runtime. [The runtime wrapper](../engine/engine/runc) suppresses new keyring creation on container startup.

The engine uses `systempaths=unconfined` so a nested process can mount fresh procfs. The generated profile adds denies for sensitive paths and restricts writes under `/proc/sys`. These rules do not reproduce all Docker default masks. Keep this exception on the engine only. Both levels share the host kernel. Use a stronger isolation boundary for hostile workloads.

### Boot and upgrades

AppArmor policy lives in the running kernel. A profile loaded once can be absent after a reboot. Packaging the parser and profile in a dedicated loader makes the policy part of the Compose deployment and avoids a host-specific startup script. That convenience gives the loader permission to add system-wide policy.

Both loader containers use read-only roots, no network and no Docker socket. They add missing profiles and accept existing profiles only in enforce mode. The check verifies the profile name and enforcement mode only. Rebuilding an image with changed rules under an existing name can leave the old policy active. Use versioned names and update every consumer together. See [operations](operations.md).

## Network boundaries

- **Client access.** Only loopback port 38886 is published on the host. BB Connect makes the application reachable through the relay. Keep sign-in required. Remove lost clients in BB's device settings.
- **Worker.** The bridge permits communication with the controller and may reach LAN, tailnet and host services. No host-wide egress firewall is supplied. Inspect both IPv4 and IPv6 routing and firewall rules if you require stronger isolation.
- **Agent commands.** Codex used the worker network in the tested BB workspace mode. Claude used a separate namespace and a filtering proxy. Neither was tested against LAN destinations. The controller's BB CLI relay gives agents session-scoped BB capabilities, including delegation.
- **Development containers.** The [engine startup script](../engine/engine/start) installs IPv4 rules in the engine container's own outer network namespace. The API accepts the configured bridge source range on TCP 2376 and requires client certificates. The rules permit public HTTP and HTTPS and local resolver traffic, and reject private and special-use ranges including the tailnet. IPv6 is disabled on this outer network. These rules do not protect the worker itself. Public web access can still carry sensitive data.
- **Optional local inference.** Tailscale access grants apply to the connecting machine. Other processes using the same host route can reach the same endpoint. Keep application authentication enabled.

## Credential exposure

With a GitHub CLI login in `~/.config/gh/hosts.yml`, **any sandboxed Codex or Claude Code command can read and copy the token**. The worker's `~/.gitconfig` uses the `gh auth git-credential` helper, which BB Box's enrolment setup writes, so `git` and `gh` authenticate with the real login in both sandboxes. Claude's [example policy](../security/claude-policy/candidate.json) no longer masks the file or denies reading it, and it allows `github.com` beside `api.github.com`. An earlier policy gave shell commands a masked copy. Git sends the token in a base64 `Authorization: Basic` header that the proxy cannot substitute, so Claude could not push. Masking only the file is not enough. Claude also applies a `Read()` deny to shell commands, which makes `gh` and the credential helper fail with "permission denied".

```mermaid
flowchart TB
  file["Worker hosts.yml"]
  file -->|Readable token| codex["Codex sandbox · gh and git"]
  file -->|Readable token| claude["Claude sandbox · gh and git"]
  codex -->|Direct authentication| github["github.com and api.github.com"]
  claude -->|Allowed by the sandbox proxy| github
```

Both paths let commands act with the account's permissions, and a sandboxed Claude command can also send data to `github.com`. Use a narrowly scoped login. The strict option now only narrows Codex: deny `hosts.yml` to Codex as described in the [Codex settings](agents.md#codex). Handing GitHub work to a Claude child thread no longer keeps the token out of a sandbox, because Claude's sandbox reads it too. Codex's experimental credential broker was tested and rejected. Keep the development Docker key separate from untrusted work. Neither policy protects it from every process on the worker.

Deployment also copies the worker's whole `hosts.yml` to the controller's data directory (`/home/node/.config/gh/hosts.yml`, mode 0600), so BB's GitHub plugin can use it. The copy holds the token of every host and account known to the worker's `gh`, not only `github.com`. Anyone who can read controller data or run commands in the `bb` container can read it, and the controller administrators already control the host. Backups of controller data contain it. Sign out on the worker and redeploy to remove the copy.

Keep server data, CA keys, provider logins, environment dumps, machine snapshots and configuration backups private. Use a separate deployment copy. If a secret reaches a repository, revoke or rotate it before handling repository history.

## Known gaps

- The tested worker had a 16,384 process limit, no disk quota and no log rotation. A runaway command could fill the host disk.
- Agent commands were not tested against LAN or tailnet destinations.
- Cold-boot recovery was tested in a VM, not on the reference host.
- Commands can see other processes in the worker. See [process visibility](#process-visibility).
- The policies were tested with specific provider versions. Provider upgrades can change sandbox behavior.
