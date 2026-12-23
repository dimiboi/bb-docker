# Maintenance and troubleshooting

[Overview](../README.md) · [Installation](installation.md) · [Security](security.md)

## Deploy reviewed commits

On the operator computer, use Git, OpenSSH, Python 3.9 or newer and `just`. Copy [`.deploy.env.example`](../.deploy.env.example) to the ignored `.deploy.env` and keep it private. Set `DEPLOY_HOST` to an SSH alias or `user@hostname`. Set `DEPLOY_ROOT` to a canonical absolute host path without spaces or symlinks. The file uses plain `KEY=value` lines without shell expansion. Exported values take precedence. Configure SSH host verification and noninteractive authentication in advance.

The host needs Python 3.9 or newer, access to the local Docker socket and the [Linux Compose prerequisites](installation.md#1-check-the-host). Git and `just` are needed only on the operator computer for SSH deployments. Prepare a persistent deployment root owned by the SSH user with mode 0700. Allow at least 2 GiB free there plus room for Docker builds and data. For a fresh install, prepare an empty `data/` writable by container UID 1000. Leave the engine disabled until the worker is ready.

Store host overrides in mode-0600 files under `config/` in that root. [`bb.env`](../config/bb.env.example) is optional and accepts the worker label, app URL and resource settings. [`engine.env`](../config/engine.env.example) enables the [optional development engine](development-engine.md#enable-the-engine-with-ssh-deployment). Deployment supplies the absolute data and server TLS mount paths, the Docker socket group and the bridge subnet.

For example, an operator deploying to the SSH alias `dev-host` would put these two lines in `.deploy.env` on their own computer.

```dotenv
DEPLOY_HOST=dev-host
DEPLOY_ROOT=/srv/bb
```

Once the host is prepared, make changes in your local checkout. Test and commit them, then review the plan before applying it. GitHub Actions validates pushes and pull requests without deployment credentials. The SSH commands use your local commit, so pushing to GitHub is optional.

| Operator command | Behavior |
| --- | --- |
| `just test` | Runs offline checks. The test suite also needs Python 3.11 or newer, Git, Bash and Docker Compose. |
| `just lint` | Runs ShellCheck locally. |
| `just plan` | Checks the host and previews which services the clean, committed `HEAD` would apply. Uses temporary staging without building images, restarting services or changing release pointers. |
| `just deploy` | Sends the clean, committed `HEAD` and applies affected services. |
| `just status` | Shows current and previous revisions, checks running image IDs against the current release and tests service health. |
| `just rollback` | Reapplies the previous successful release using retained images. |
| `just openspec` | Installs the pinned [OpenSpec CLI and global skills](agents.md#openspec) in the worker from the clean, committed `HEAD`. Leaves services and release pointers alone. |

Plan and deploy send a Git archive of the commit. Keep credentials, private configuration, TLS keys and runtime state out of commits. An idle check blocks service changes when threads are active or queued, including hidden threads. Keep new work paused throughout the maintenance window and check status afterward.

Deployment manages the Compose services. The worker keeps its installed tools and preferences. Apply [agent configuration changes](agents.md) separately, including changes to the wrappers. An update to the worker or engine security policies, including firewall rules, needs a planned migration.

## Adopt an existing installation

1. Make a consistent [backup](#what-to-back-up) and inspect the running Compose projects. Keep the existing `bb` and, if enabled, `bb-engine` project names, the `bb_default` bridge, worker and engine volume.
2. Select the private deployment root so that its `data/` is the exact path already bound to `/home/node`. For an existing engine, its `engine/server/` must likewise be the live TLS mount and `engine/issuer/` must contain the existing CA key. If those paths or root ownership requirements cannot be met, schedule a separate migration before adoption.
3. Match the live app URL and resource limits in the host env files. For an existing engine, create `config/engine.env` and carry over its effective extra blocked IPv4 ranges. Include an explicit `EXTRA_BLOCKED_CIDRS=` if there are none. Preserve required sign-in and the existing worker identity. If auto-detection is ambiguous, set `BB_BOX_ID` in `config/bb.env` to the intended worker’s Docker label.
4. With the existing stack healthy, run `just plan`. Resolve differences in mounts, profiles, firewall rules or settings before deploying. The first managed deployment can rebuild and recreate services so they use the release tree. Keep the original deployment copy until you have verified the adopted installation. The existing installation becomes the starting state, with no previous managed release on first adoption.

## Update and roll back

Successful verification advances `current` to `releases/<commit>` and records the prior successful revision in `previous` when the revision changes. Keep the release directories, metadata and retained images available. Avoid pruning these images while you rely on rollback. Health checks cover the policy loaders, required sign-in and controller reachability, including from the existing worker. With the engine enabled, checks also exercise the worker’s `dev-engine` context.

Rollback uses the current host settings and persistent state. It cannot rewind database changes, settings, worker disks, TLS or application volumes. Check data compatibility before rolling back software. Policy changes and changes to engine topology across releases require an explicit migration. A failure during apply or verification leaves the release pointers unchanged even if services have already changed. Check live state privately and recover it before retrying. Use `just rollback` only when the previous successful release is the intended target.

## Host maintenance

For file-based commands, use the manual project directory or the SSH deployment root’s `current/` directory as appropriate. Use your actual BB machine name if it differs from `dev-box`.

## Capacity planning

Size the worker for the commands that run together. An editor, a compiler and two agent processes in the same worker draw from one memory limit. When a build runs through the optional daemon, its application containers share a separate budget.

| Component | Memory limit | CPU limit | Where to change it |
| --- | ---: | ---: | --- |
| Controller and setup, each | 1280 MiB | 1.5 | [BB_MEMORY](../config/bb.env.example) |
| Persistent worker | 2 GiB | 2 | [BB Box preset](box.example.json) |
| Each policy loader | 64 MiB | Host default | Its Compose project |
| Development engine and all test containers | 1 GiB | 1.5 | [Engine Compose](../engine/docker-compose.yaml) |

These example limits cap consumption. Actual idle use varies. The worker preset applies when creating a machine. Editing the example file does not resize a running worker.

Set `BB_MEMORY` in the host’s `config/bb.env` for SSH deployments or in `.env` for manual Compose. Leave `BB_MEMORY_SWAP` unset to keep the combined memory and swap limit equal to `BB_MEMORY`, which disables swap for the controller and setup. Explicit overrides take precedence over the defaults.

Three controls affect how much work can run at once. The BB Box backend limits the number of machines and reserves host memory when deciding whether to provision another one. The example uses one box and a 5500 MiB reserve. Adjust that reserve to leave room for the host and other services. The concurrency plugin separately limits active turns. Start with one active turn and measure memory pressure during a representative build before increasing concurrency.

## Check the layers in order

```sh
docker ps -a --filter label=com.docker.compose.project=bb
docker exec bb-security /entrypoint.sh check
curl -fsS http://127.0.0.1:38886/health
docker exec bb bb access require-sign-in
docker exec bb bb server access list
docker exec bb bb machine list
docker exec bb bb box list --all
docker exec bb bb box doctor
docker exec bb bb concurrency-limit status
```

| Symptom | First check |
| --- | --- |
| `bb-setup` stopped | Exit 0 is normal. If it failed, check write access to `data/` and inspect the setup logs privately. |
| Server health succeeds but the phone cannot connect | Verify Connect is ready and the device is paired. Check DNS and outbound HTTPS. Avoid opening a LAN port as a shortcut. |
| Onboarding waits for a computer | Check the BB Box machine, its image and its route. Server health does not prove a worker has enrolled. |
| Machine online but a provider is missing | Check the executable and sign-in as `box`. Run `docker exec bb bb provider models bb-harness --machine dev-box` or substitute the relevant provider. A plugin-level discovery error can coexist with successful machine-specific discovery. Test a real turn. |
| Sandbox fails before a command runs | Verify the actual container profile, seccomp settings, `bwrap` and `socat`. Test a disposable checkout in the provider's normal mode. Doctor does not exercise every namespace flag combination. |
| Docker works in a terminal but fails in Claude | Check the selected context, both wrappers, proxy settings, certificate validity and a newly started session. Follow the [engine test](development-engine.md#test-from-inside-the-worker). |
| Turns queue or disappear under load | Check concurrency, `docker stats --no-stream`, `MemAvailable`, `/proc/pressure/memory` and OOM flags. The one-box backend limit counts machines. Turn limits are separate. |

For the optional engine, run these additional checks with `worker` set to the current container ID.

```sh
docker ps -a --filter label=com.docker.compose.project=bb-engine
docker exec bb-engine-policy /entrypoint.sh check
docker inspect --format '{{.Name}} {{.AppArmorProfile}} {{.State.OOMKilled}}' "$worker" bb-engine
docker exec -u box "$worker" docker context show
docker exec -u box "$worker" docker info --format '{{.ServerVersion}} {{.Driver}} {{.SecurityOptions}}'
```

Expect `bb-box-nested-v1` on the worker, `bb-rootless-v1` on the engine, and a rootless server reached through `dev-engine`. Never include full environment dumps or authentication files in a bug report.

## Worker image builds

Server and worker images have different build paths. A working build with host networking does not establish that the controller or worker can reach registries. Check DNS resolution and HTTPS from the affected container. For a restrictive host firewall, identify the actual bridge subnet and resolver before allowing the required traffic.

A worker created from an existing image or snapshot can keep running after an image refresh fails. Inspect `docker exec bb bb box images list` and the specific build failure before rebuilding. Plugin installation exhausted the previous 768 MiB controller limit. If this happens again, schedule installation during a quiet period and review the [controller memory budget](#capacity-planning).

For a manual fallback, check out the [pinned fork](https://github.com/dimiboi/bb-box/commit/fef0235f6df74d3e02692e782f7dd0ceefee56d8) separately on the Docker host. Review `setup/docker/build.sh` before running it. It may prune old build cache when disk space is low. From that checkout, `bash setup/docker/build.sh linux` builds the Linux target and leaves the BB app download to enrollment. If using `--bb-url` to include the app during the build, the URL must be reachable by both the script and the build container. Host loopback normally points at a different machine inside the build. Verify the resulting tag and run Doctor.

## What to back up

| State | Where it lives | Recovery implications |
| --- | --- | --- |
| BB account, settings, threads, plugins and Harness state | `data/` mounted at `/home/node` | Use a consistent snapshot or stop writes before copying. Harness uses SQLite with associated WAL files. |
| Repositories, tools and provider sessions | Worker writable layer and BB Box snapshots | Recreating a machine can discard its disk. Push or back up important work separately. Snapshots can contain active credentials. |
| Application images and named volumes | `bb-engine_data` on the host | Independent of the worker snapshot. Back up application data consistently. VFS can use considerable disk. |
| Development TLS identity | `engine/issuer/`, `engine/server/` and the worker's `~/.docker` | Protect the CA offline. The issuer key must never be mounted into the engine. |
| Deployment settings | Host `config/` for SSH deployments, or `.env` and optional `engine/.env` for manual Compose | Keep private copies of the settings and any local Compose or policy edits. |

The box name and the BB machine display name can diverge after a rename. Check `bb box machines` before using a name in snapshot commands. To preview a snapshot's impact without taking it, run `docker exec bb bb box snapshot take dev-box --machine --check`. Remove `--check` only when ready for a pause. A restore replaces the worker disk. Preserve newer changes first and make sure no active thread depends on the worker.

## Start order and upgrades

Docker restart policies can start a container before its required AppArmor profile exists. [The controller recovery hook](../security/recover.sh) waits up to 60 seconds by default for the worker loader and checks the engine loader in parallel. Each path retries only the identified exited container with the expected missing-profile error. If you replace the worker, review the configured `BB_BOX_ID` and migrate any recorded identity before resuming SSH deployment. The hook runs at controller startup.

After a host update, check securityfs, AppArmor support, loader health, applied profiles, network membership and a real sandbox command. No host startup script is installed. A kernel or Docker update can change which sandbox operations are permitted.

- **BB server.** Update the Dockerfile pin and shared Compose image tag together. Build `setup`, preserve the previous image and matching data backup, and schedule an idle period for controller replacement. This does not upgrade the existing worker.
- **BB Box and agents.** Check compatibility before updating a fork or replacing a plugin source. A new image affects newly created boxes. Preserve the current disk before migration. On a replacement machine, reinstall the agent settings, wrappers and client context, then verify every provider.
- **Policies.** Version the profile names across the loader, consumers and recovery script. Recheck BB Box settings. Docker applies container security options at creation. Use a disk-preserving migration for the worker. Regenerate engine policies after reviewing the inputs.
- **Network.** Inspect every `bb_default` endpoint before removing the network. The worker is managed outside Compose. Coordinate its lifecycle with BB Box and preserve the engine volume. Restore the parent network first, confirm its subnet and firewall, then bring back the worker and engine. Never use `down -v` for an ordinary restart.
- **TLS.** Client certificates last 365 days and the server certificate 730 days. Check `openssl x509 -in engine/server/server.pem -noout -dates`. For ordinary client renewal, switch away from the old context while idle, remove only that context, then repeat client provisioning. Reissuing a certificate does not revoke the previous one. For a lost key, rotate the CA and both endpoints, recreate the daemon with its data volume retained, and verify the replacement client.
