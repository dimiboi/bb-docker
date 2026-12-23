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

## Why two AppArmor policies?

There are two different kinds of nesting. Codex and Claude need to create Linux sandboxes for individual commands. A Docker daemon needs to create process, mount, network and other namespaces for complete containers. The latter requires more permissions. The development engine has its own policy so that its exceptions do not apply to the agent machine.

### Worker

[The worker loader](../security/loader/entrypoint.sh) installs [the worker policy](../security/loader/policy) using the AppArmor parser in its image. The name is `bb-box-nested-v1`. The [seccomp policy](../security/seccomp.json) permits selected namespace operations, including the network-sharing and network-isolated Bubblewrap paths. The Docker client in the controller reads this file. The kernel applies the named AppArmor profile to the worker.

Installing Bubblewrap alone fixes a missing-binary warning. A working sandbox also needs the right kernel features and permissions. Test real shell commands from the provider. The reference Codex workspace path used a different clone flag combination from an earlier diagnostic probe.

### Development engine

[The generator](../engine/generate.py) derives `bb-rootless-v1` and a separate seccomp policy from the worker sources. It adds namespace operations needed by RootlessKit and the container runtime. [The runtime wrapper](../engine/engine/runc) suppresses new keyring creation on container startup.

The engine uses `systempaths=unconfined` so a nested process can mount fresh procfs. The generated profile adds denies for sensitive paths and restricts writes under `/proc/sys`. These rules do not reproduce all Docker default masks. Keep this exception on the engine only. Both levels share the host kernel. Use a stronger isolation boundary for hostile workloads.

### Boot and upgrades

AppArmor policy lives in the running kernel. A profile loaded once can be absent after a reboot. Packaging the parser and profile in a dedicated loader makes the policy part of the Compose deployment and avoids a host-specific startup script. That convenience gives the loader permission to add system-wide policy.

Both loader containers use read-only roots, no network and no Docker socket. They add missing profiles and accept existing profiles only in enforce mode. The check verifies the profile name and enforcement mode only. Rebuilding an image with changed rules under an existing name can leave the old policy active. Use versioned names and update every consumer together. See [operations](operations.md).

## Network boundaries

- **Client access.** Only loopback port 38886 is published on the host. BB Connect makes the application reachable through the relay. Keep sign-in required. Remove lost clients in BB's device settings.
- **Worker.** The bridge permits communication with the controller and may reach LAN, tailnet and host services. No host-wide egress firewall is supplied. Inspect both IPv4 and IPv6 routing and firewall rules if you require stronger isolation.
- **Agent commands.** Codex used the worker network in the tested BB workspace mode. Claude used a separate namespace and a filtering proxy. The controller's BB CLI relay gives agents session-scoped BB capabilities, including delegation.
- **Development containers.** The [engine startup script](../engine/engine/start) installs IPv4 rules in the engine container's own outer network namespace. The API accepts the configured bridge source range on TCP 2376 and requires client certificates. The rules permit public HTTP and HTTPS and local resolver traffic, and reject private and special-use ranges including the tailnet. IPv6 is disabled on this outer network. These rules do not protect the worker itself. Public web access can still carry sensitive data.
- **Optional local inference.** Tailscale access grants apply to the connecting machine. Other processes using the same host route can reach the same endpoint. Keep application authentication enabled.

## Credential exposure

The [agent guide](agents.md) describes the exact settings. The most important exception is GitHub. In the supplied Codex policy **any sandboxed Codex shell command can read the GitHub CLI token** if one is stored in `~/.config/gh/hosts.yml`. Use a narrowly scoped login or deny that path and accept the effect on authenticated commands.

Claude's supplied masking rules are specific to the GitHub credential format and API host. They still let commands act as the account. Neither provider policy guarantees protection from a different agent using the same machine. Do not rely on these rules to protect the development Docker key.

Keep server data, CA keys, provider logins, environment dumps, machine snapshots and configuration backups private. Use a separate deployment copy. If a secret reaches a repository, revoke or rotate it before handling repository history.
