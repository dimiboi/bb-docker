# Maintenance and troubleshooting

[Overview](../README.md) · [Installation](installation.md) · [Security](security.md)

## Deploy reviewed commits

On the operator computer, use Git, OpenSSH, Python 3.9 or newer and `just`. Copy [`.deploy.env.example`](../.deploy.env.example) to the ignored `.deploy.env` and keep it private. Set `DEPLOY_HOST` to an SSH alias or `user@hostname`. Set `DEPLOY_ROOT` to a canonical absolute host path without spaces or symlinks. The file uses plain `KEY=value` lines without shell expansion. Exported values take precedence. Configure SSH host verification and noninteractive authentication in advance.

The host needs Python 3.11 or newer for managed workers (3.9 for controller-only installations), Bash, curl, tar, gzip, sha256sum, access to the local Docker socket and the [Linux Compose prerequisites](installation.md#1-check-the-host). Git and `just` are needed only on the operator computer for SSH deployments. Prepare a persistent deployment root owned by the SSH user with mode 0700. Allow at least 2 GiB free there plus room for Docker builds and data. For a fresh install, prepare an empty `data/` writable by container UID 1000. Leave the engine disabled until the worker is ready.

Store host overrides in mode-0600 files under `config/` in that root. [`bb.env`](../config/bb.env.example) is optional and accepts the worker label, app URL and resource settings. [`engine.env`](../config/engine.env.example) enables the [optional development engine](development-engine.md#enable-the-engine-with-ssh-deployment). Deployment supplies the absolute data and server TLS mount paths, the Docker socket group and the bridge subnet.

Deployment creates a verified pre-deploy backup under the deployment root's `backups/` directory before the first real mutation. `just plan`, `just status` and a no-op deploy do not create backups. The backup briefly quiesces and restarts the live services unchanged, then deployment rechecks idle state and worker identity before continuing. A failed backup aborts before any release or container change.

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
| `just plan` | Previews the services and managed worker changes for the clean, committed `HEAD`. Uses temporary staging without building images, restarting services or changing release pointers. |
| `just deploy` | Sends the clean, committed `HEAD` and applies affected services. |
| `just status` | Checks current and previous revisions, running images, managed settings, worker identity, sandbox configuration and service health. |
| `just rollback` | Reapplies the previous successful release using retained images. |
| `just recover` | Restores the currently verified release after a failed deployment. |
| `just backup [reason]` | Creates and verifies a state backup under `/volume1/docker/bb/backups/` (or the configured root's `backups/`); image archives are optional. |
| `just backup-images [reason]` | Same backup with compressed service image archives included explicitly. |
| `just restore <backup-id>` | Restores one exact verified backup after preserving the current broken state. A full restore discards all later changes. |

Plan and deploy send a Git archive of the commit. Keep credentials, private configuration, TLS keys and runtime state out of commits. An idle check blocks service changes when threads are active or queued, including hidden threads. Deployment interruption can leave services partially updated while release pointers remain unchanged. For upgrades between compatible releases inspect `just status`, then use `just recover` to restore the current verified release. On a first install with no verified release, inspect the failure and retry the same commit once the cause is resolved. A successful setup can be resumed when the private `releases/setup.json` matches the commit and the completed setup container’s image. Preserve the setup container and data directory on failure. Keep new work paused throughout the maintenance window and check status afterward.

## Worker management

A fresh deployment manages the worker by default. Set `BB_MANAGE_WORKER=0` in the host’s private `config/bb.env` before first deploy to run controller-only. Existing installations keep their current worker unmanaged until you set `BB_MANAGE_WORKER=1`. Once a managed release succeeds, deployment refuses to abandon the worker.

- [Controller configuration](../config/controller.json) sets the server-wide machine URL to `http://bb.local:38886`, the server-wide `idleProviderSessionTimeoutMinutes` to 10, enables the built-in Browser Automation plugin, seeds the Claude launcher and sets a limit of four concurrent turns globally and on the managed worker. Check every enrolled machine can reach that Docker-only address before adoption. Client access still uses BB Connect.
- BB masks the launcher value. Deployment verifies the managed row and note. A changed value with an unchanged note is invisible to status. An unmarked existing row blocks adoption. Review it privately and explicitly set the intended non-secret value and note through BB before retrying.
- The deployer checks BB 0.52.0 and requires Browser Automation to be running. The controller maintains a marked [instructions block](../config/worker-agents.md) in `/home/node/.bb/AGENTS.md`. Personal text outside the block stays intact.
- [BB Box settings](../config/box.json) select the image, sandbox, 4608 MiB host reserve and two-core, 3 GiB worker preset. Deployment reconciles size drift by resizing the existing worker through its stable box ID without `--restart` or `--force`, and verifies the new size after creation or rebuild. A conflicting configuration revision stops the deploy. Run `just plan` again. The other BB settings use read, compare and write, so avoid concurrent edits.
- The managed worker mirrors `concurrency.global`. BB Box enrollment supplies its machine ID, so renaming the machine does not change the target. On first install, deployment sets the host limit after enrollment. Deployment leaves other machines’ overrides unchanged. All machines still share the global limit of four turns. Check `bb concurrency-limit status --json` for `globalLimit: 4`, `override: 4` and `effectiveLimit: 4` on the managed machine. Its `automaticLimit` can still be 2. A matching deployment makes no concurrency writes.

If adopting a reviewed launcher row, use the following command on the host. This replaces its value. Update the declaration first if the intended path differs.

```sh
printf '%s' /usr/local/bin/claude-bb | docker exec -i bb bb machine env set BB_CLAUDE_CODE_EXECUTABLE \
  --note 'Managed by bb-docker. Expected value: /usr/local/bin/claude-bb'
```

### Worker enrollment

Use one active enrollment per managed worker. BB Box can seed a second folder for the loopback package cache. The [image policy](../security/codex-policy/requirements.toml) reserves both exact credential paths. Before BB Box signals readiness, [the guard](../worker/codex_guard.py) locks the machine directory to root ownership with mode 0750 and group `box`. It provisions only the controller and loopback homes listed in `BOOTSTRAP_HOMES` and verifies that `box` can write to them. On retry it can finish provisioning an empty directory left by an interrupted startup. It preserves populated identities and rejects unknown homes or `.set-aside` identities.

Use a canonical lower-case server name or IPv4 address with an explicit non-default port. Before onboarding another endpoint, review and deploy its exact denial in a separate image release. This reserves policy coverage without creating a directory in the worker home, so the reservation alone does not block rollback. Review bootstrap provisioning separately when the controller endpoint changes. Keep agent work paused throughout enrollment and re-enrollment. A sandbox started before a file exists may miss the new credential or its temporary sibling. Use a separate worker for another server. Never enroll live, use custom bootstrap paths or override `BB_DATA_DIR`. The shared account owns its home and can have sudo access. The directory guard protects the ordinary BB lifecycle and cannot confine an administrator or arbitrary code with those privileges. **Block rollout** where other enrollment paths are enabled or maintenance isolation cannot be guaranteed.

`just plan` and apply check the real TOML deny list against the endpoint and existing homes. Unknown homes, set-aside identities, aliases or temporary credentials require private review. Preserve the home and backup. A URL change also needs prior policy coverage and an enrolled identity at the destination. Apply verifies the installed policy digest before publishing. `just status` compares it against the deployed release. A verified upgrade from the previous wildcard is supported. Restoring that older release reintroduces the enumeration race and lacks the startup guard. After deployment verify a real Auto-mode resume on the installed provider version.

## Existing BB Box source

On the host, run `docker exec bb bb plugin source bb-box --json`. Check both fields.

| Field | Expected value |
| --- | --- |
| `requested` | `git:https://github.com/ahkohd/bb-box.git@6f4e3ff86e853e7d385956ea6c1a3bce7885d413` |
| `resolved` | `https://github.com/ahkohd/bb-box.git@6f4e3ff86e853e7d385956ea6c1a3bce7885d413 (6f4e3ff86e85)` |

BB 0.52.0 cannot change an installed Git pin in place while preserving plugin state. Keep an incompatible plugin installed. Removal deletes its configuration, secrets and records. A managed deployment with the correct installed source reuses it. A changed worker image can trigger a rebuild through BB Box after the backup and idle checks.

Run `docker exec bb bb box install-id --json` and compare the live ID to the worker and home volume labels. Confirm the container matches the selected box and recorded BB machine. Inspect mounts and temporary filesystems. The only mount covering `/home/box`, its ancestors or its descendants must be the writable `bbbox-<box-id>-home` volume at `/home/box`. A separately created volume does not carry a home stored in the writable layer. For an unsupported home or evidence of an unfinished copy, preserve the original container, volume, retained images and private recovery files, independently back up the authoritative home and stop for manual review.

### Interrupted first upstream deployment

If the upstream plugin is already installed and `current` still points to a fork-pinned release, `just recover` selects that incompatible release and refuses. After publishing the first upstream release, `just rollback` likewise refuses a fork-pinned predecessor. Check the authoritative predecessor in the current release record. With BB reachable, refusal occurs before worker, engine or tag changes. With BB stopped, recovery may prepare and restart the verified controller and required loader before it can check sign-in, idle work and source. It reports those changes and leaves the engine tags and release pointers in place. At controller boot, the loader hook may retry an exactly identified container whose AppArmor startup failed because the profile was missing. An ordinary stopped worker stays stopped on refusal.

1. Pause new work and preserve both releases, their images, the original box and home, and the transition backup. Determine which release is current and which services stopped. Ordinary deployment needs the existing services running.
2. Compare the exact retained image IDs against Docker and check the original container identities, networks, mounts and sandbox policy. Check loader health. A missing image, uncertain replacement or unverifiable identity requires manual investigation.
3. Bring up only the confirmed original controller services needed for checks. With BB healthy, recheck both upstream source fields, required sign-in, idle and queued work, live installation ID, box, enrollment, mounted home and effective AppArmor and seccomp policy. If the original worker is stopped and those checks pass, start the same box with `docker exec bb bb box start <box-id> --machine`. Confirm reconnection, original files and engine access after bringing up any confirmed stopped engine services. Preserve the upstream plugin and live controller data.
4. Review `just plan` and retry the same upstream candidate after correcting the original failure. After successful publication, check `just status`, machine identity, home and engine access. A repeat deployment should leave the running services in place. Roll back only to a compatible predecessor.

## Adopt an existing installation

1. Make a consistent [backup](#what-to-back-up) and inspect the running Compose projects. Keep the existing `bb` and, if enabled, `bb-engine` project names, the `bb_default` bridge, worker and engine volume.
2. Select the private deployment root so that its `data/` is the exact path already bound to `/home/node`. For an existing engine, its `engine/server/` must likewise be the live TLS mount and `engine/issuer/` must contain the existing CA key. If those paths or root ownership requirements cannot be met, schedule a separate migration before adoption.
3. Match the live app URL and resource limits in the host env files. For an existing engine, create `config/engine.env` and carry over its effective extra blocked IPv4 ranges. Include an explicit `EXTRA_BLOCKED_CIDRS=` if there are none. Preserve required sign-in and the existing worker identity. If auto-detection is ambiguous, set `BB_BOX_ID` in `config/bb.env` to the intended worker’s Docker label.
4. With the existing stack healthy, run `just plan`. Resolve differences in mounts, profiles, firewall rules or settings before deploying. The first SSH deployment can rebuild and recreate services so they use the release tree. Keep the original deployment copy until you have verified the adopted installation. The existing installation becomes the starting state, with no previous release on first adoption. Review [worker management](#worker-management) and [BB Box source and home checks](#existing-bb-box-source) before opting in.

## Update and roll back

The deployer replaces the verified manifest, then the `current` link, then the `previous` link. Each replacement is atomic on its own. The manifest selected by `current` records the authoritative rollback target. If an interruption leaves the `previous` link out of sync, `just status` reports drift and exits unsuccessfully. `just plan` reports the mismatch without writing. Run `just recover` to verify the selected release and synchronize the link. Older manifests without a predecessor field still use the link for rollback. Keep the release directories, metadata and retained images available. Avoid pruning these images while you rely on rollback. Health checks cover the policy loaders, required sign-in and controller reachability, including from the existing worker. With the engine enabled, checks also exercise the worker’s `dev-engine` context.

If the controller is stopped, recovery restores its verified image and required loader before checking sign-in and queued work. A stopped managed worker must still match the live BB Box installation ID, its own mounted home and its recorded BB machine enrollment. Recovery starts it through BB Box. Uncertain ownership or missing home state requires manual review.

Rollback uses current host overrides and reconciles the target release’s managed settings. It cannot rewind database changes, worker homes, TLS or application volumes. Rollback across the first managed worker release is blocked. Use `just recover` to reapply that release after a later failure. Undoing adoption requires a separate restore from backup. Check data compatibility before rolling back software. AppArmor, engine policy and engine topology changes require an explicit migration. A failure during apply or verification leaves the release pointers unchanged even if services have already changed. Check live state privately and recover it before retrying. Use `just rollback` only when the previous successful release is the intended target.

## Host maintenance

For file-based commands, use the manual project directory or the SSH deployment root’s `current/` directory as appropriate. Use your actual BB machine name if it differs from `dev-box`.

## Capacity planning

Size the worker for the commands that run together. An editor, a compiler and two agent processes in the same worker draw from one memory limit. When a build runs through the optional daemon, its application containers share a separate budget.

| Component | Memory limit | CPU limit | Where to change it |
| --- | ---: | ---: | --- |
| Controller and setup, each | 1280 MiB | 1.5 | [BB_MEMORY](../config/bb.env.example) |
| Persistent worker | 3 GiB | 2 | [BB Box preset](../config/box.json) |
| Each policy loader | 64 MiB | Host default | Its Compose project |
| Development engine and all test containers | 1 GiB | 1.5 | [Engine Compose](../engine/docker-compose.yaml) |

These example limits cap consumption. Actual idle use varies. The worker preset applies when creating a machine, and deployment now reconciles size drift on an existing worker through BB Box without `--restart` or `--force`. A resize that reports a required restart fails with an explicit message instead of restarting the worker implicitly.

The default one-box budget uses a 4608 MiB reserve: controller 1280 MiB + development engine 1024 MiB + about 1280 MiB for the other NAS containers + about 1024 MiB for host userland and safety margin. Worker 3072 MiB + reserve 4608 MiB = 7680 MiB host memory; this is an OOM ceiling, not an expected allocation. Leave swap disabled (`MemorySwap == Memory`). `BB_WORKER_RESERVE_MIB` in the host's `config/bb.env` overrides `reserve-memory-mib` from `config/box.json`; the effective reserve is printed by plan, status and apply. Keep the override explicit and review it when sizing the host.

Set `BB_MEMORY` in the host’s `config/bb.env` for SSH deployments or in `.env` for manual Compose. Leave `BB_MEMORY_SWAP` unset to keep the combined memory and swap limit equal to `BB_MEMORY`, which disables swap for the controller and setup. Explicit overrides take precedence over the defaults.

Three controls affect how much work can run at once. The BB Box backend limits the number of machines and reserves host memory when deciding whether to provision another one. The example uses one box and a 4608 MiB reserve; `BB_WORKER_RESERVE_MIB` in `config/bb.env` overrides it. The managed worker can use all four global turn slots even when BB detects two available processors. Monitor memory pressure during parallel builds using `memory.current`, `memory.peak`, provider RSS, `MemAvailable` and worker `memory.events` OOM counters. The managed idle provider session timeout is 10 minutes and applies server-wide.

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

Docker build containers use the default bridge (`docker network inspect bridge`; commonly `172.17.0.0/16`; observed on the NAS as `172.17.0.0/16`), not the worker bridge. Firewall rules that allow DNS or HTTPS from the worker network do not cover builds. Verify DNS, HTTPS and HTTP separately from a container on the default bridge before changing policy; a failed build can reflect DNS, transport, or an upstream HTTP-source restriction. On hosts with a default-deny firewall in front of Docker forwarding (such as UGOS), review and apply only the narrowly supported egress needed for that bridge through the host's supported firewall API. The reviewed Docker-build scope is `UDP/53` and `TCP/443` only, source restricted to the verified default-bridge CIDR, under the supported interface selector. The `ugos-firewall` project exposes `--interface` as free text and its API/profile exposes no interface enumeration or validation proving `docker0` is supported; existing Docker-subnet rules use `interface=all`. Because there is no destination-IP selector and `interface=all` applies broadly, allowing the default bridge grants **all containers on that bridge** access to any reachable destination on UDP/53 and TCP/443, including NAS, LAN and Tailscale services listening on those ports. Review and accept that scope before applying; stop if unacceptable. Do **not** add HTTP/80 (the worker build handles apt over HTTPS) or TCP/53 unless separately proven necessary. UGOS manages its own firewall chains; use its Control Panel firewall API (the local `ugos-firewall` project wraps it), never raw `iptables`/`nft`, manual UI edits, or `--network=host`. Firewall APIs that save the whole profile require reading a fresh profile before each write and removing only explicitly owned rules by their current positions after re-reading.

A worker created from an existing image or snapshot can keep running after an image refresh fails. Inspect `docker exec bb bb box images list` and the specific build failure before rebuilding. Plugin installation exhausted the previous 768 MiB controller limit. If this happens again, schedule installation during a quiet period and review the [controller memory budget](#capacity-planning).

For managed workers, [the build script](../worker/build.sh) verifies the pinned upstream archive, copies the CA bundle directly from the digest-pinned `node:24-bookworm` image into the fetch/linux stages, runs a short build-only source rewrite once per stage (`worker/apt-https.sh`) and rewrites the `guest/baseline.sh` fallback to HTTPS, then builds the [worker image](../worker/Dockerfile). It keeps normal TLS verification throughout and fails closed on any remaining active HTTP source; it does not rewrite upstream apt helper logic, use host networking or bypass network controls. Apt failures stop the build. Deployment saves a private `releases/worker-<input-digest>.id` after the build so a retry uses the same image. This file alone does not mark the release successful. Keep the corresponding `bb-deploy/worker` tags and images for recovery. A missing or retagged image blocks deployment until you recover the recorded image. The upstream ARM64 baseline uses live APT repositories, so two builds from the same source can differ. The provider CLIs in the home update independently. [Check their versions](agents.md#check-the-tools) after rebuilding.

## Backup and restore

`just backup [reason]` creates `/volume1/docker/bb/backups/<UTC>-<reason>/` (using the configured deployment root's `backups/` directory) on the persistent deployment volume, never `/tmp`. The directory is private (`0700` files and directories), written through a private staging directory and published only after complete verification. It keeps a persistent recovery snapshot rather than agent scratch, caches or unused Docker layers. Before stopping services it prints the projected payload size, whether image archives are included, whether the engine volume is skipped, and the expected downtime scope; after completion it prints the actual archives size, observed stopped-service time and any pruned automatic backups.

Included state:

- `data.tar.gz`: controller `data/`, captured while `bb` is stopped (SQLite `bb.db` with WAL/SHM, attachments, auth/machine keys, plugin state/configuration and local plugins, including installed plugin source under `data/.bb/plugins`). Excluded as regenerable caches/debug: `data/.npm` and `data/.bb/logs`; installed Git plugin source under `data/.bb/plugins/cache` is kept because BB Box and other installed plugins load from it and it is not reliably reproducible offline. `backups/`, `migrations/` and maintenance directories are also excluded from recursive captures.
- `config.tar.gz`: private deployment environment/configuration.
- `engine.tar.gz`: engine TLS material (`engine/server/` and `engine/issuer/`).
- `releases.tar.gz`: release metadata, current/previous release trees and pointers needed for recovery.
- `worker-home.tar.gz`: worker identity/configuration/sign-in/session/thread state and unpushed work from `bbbox-<box-id>-home` — including `.ssh`, `.gitconfig`, `.config`, `.local/bin`, `.claude`, `.claude.json`, `.codex` configuration/auth/sessions, `.pi`, `.bb-machines` auth/config/host-id/thread-storage, `.agents`, `.bb`, `.docker` and `projects/`. Excluded as regenerable worker caches/debug/package directories: `.npm/_cacache`, `.npm/_prebuilds`, `.npm/_logs`, `stocktmp`, `.codex/packages`, `.cache`, `.local/share/claude`, `.local/share/fnm`, `.bb-machines/*/plugins`, `.bb-machines/*/npm`, `.bb-machines/*/plugin-host-artifacts` and `.bb-machines/*/logs`. Credentials, machine identity, session/thread storage and project work in included paths are captured. Separately protect linked worktrees and Git metadata under any excluded paths, including excluded plugin directories.
- `engine-data.tar.gz`: included only when `bb-engine_data` actually has engine containers (`containers/*/config.v2.json`) or volumes (`volumes/*/_data`). When it has none, the archive is skipped (15+ GiB of unused image layers are not copied) and the manifest records `engine.volumeIncluded: false` with the reason. Restore leaves a skipped engine volume untouched.
- Service images: by default no image tarball is written; all image IDs and tags are still recorded in `manifest.json`, and restore requires those images to remain in the local Docker daemon (or fails closed with a clear message). `just backup-images [reason]` (or `python3 scripts/deploy.py backup [reason] --images`) explicitly includes a compressed `images.tar.gz` for current/previous release and worker images.

`manifest.json` records schema/flags, component sizes/SHA-256, images, releases, engine/worker metadata, exclusion lists and whether it is an automatic pre-deploy backup. `SHA256SUMS` and `RESTORE.md` complete the directory. `RESTORE.md` and manifests contain no secret values. Verification reopens every archive, checks checksums, tar integrity, paths, ownership, modes, xattrs and ACLs (including the UGOS archive-bit exception), and reads back stopped volumes.

A manual backup runs the same read-only deployment checks and idle validation when the controller is reachable, checks free space before stopping anything, then stops the worker through BB Box, stops the engine only when its volume is included, stops the controller `bb` last, captures included state (compression, image saves and full verification run after restart), and restarts loaders/controller, worker and engine in safe order before reporting the backup ID. A failed capture restarts what it stopped and leaves no staging directory advertised as a backup. If restart verification fails after capture, the verified backup is still published and kept.

Automatic pre-deploy backups use the narrowed scope with image archives skipped and retention keeping the latest three automatic pre-deploy backups; older automatic backups are pruned after a new one is verified. Manual backups and pre-restore snapshots are not pruned automatically. Every real deployment still creates a pre-deploy backup; `just plan`, `just status` and no-op deploys do not.

Use the reviewed checkout with the source check for restore. When a capture contains a worker and a current release, `manifest.json` records `bbBoxCompatibility` with that release ID and a status. `match` requires both live CLI source fields to agree with the current release's declared pin during capture. `mismatch`, `unknown`, and older worker captures without evidence are for manual recovery only. Keep verified transition material outside automatic rotation. After publishing the first upstream release, take a fresh manual backup and check for a `match` bound to its new current release. Keep the recorded images.

`just restore <backup-id>` requires the exact backup ID and validates permissions, manifest schema, `SHA256SUMS`, archive paths and archive integrity. Worker restore through a release also requires a valid recorded source match bound to that backup's current release before any snapshot or service change. Before overwriting, it preserves the current broken state in a private `backups/<UTC>-pre-restore-<id>/` snapshot using the same verified capture helpers. An offline snapshot can verify with unknown compatibility and still preserve the live state before an eligible restore. If preservation fails, restore stops before overwriting any data. Restore then stops controller, worker and engine, restores images (from the archive when present, otherwise verifying/retagging the locally retained image IDs), releases metadata and pointers atomically, config/TLS, data with numeric ownership, and included volumes with numeric owners, xattrs and ACLs (allowing only the UGOS archive-bit addition on readback; recreating absent volumes with recorded labels). For the worker home, paths excluded from the backup are staged from the live volume before replacement and merged back afterward, so excluded live worker-home data survives restore. It recreates the security loader, policy loader, controller and engine services from the restored release and images, reconciles or rebuilds the worker to the manifest worker image through BB Box, and verifies health, required sign-in, SQLite integrity (accepting both controller module layouts), BB machine identity/enrollment, worker home labels/mount/files and rootless engine access.

**A full restore discards all changes made after that backup outside the preserved excluded worker-home paths.** Confirm the backup ID before running. `just rollback` remains the fast release rollback and does not restore data; `just restore` is the explicit full-state recovery path. If restore fails midway, keep the reported pre-restore snapshot path and partial state for manual recovery; do not delete the preserved snapshot or backup.

Automatic pre-deploy retention keeps the three newest automatic backups. Manual backups and pre-restore snapshots remain until deliberately removed. Prefer pruning old automatic `pre-deploy-*` backups over manual or pre-restore snapshots, never delete a backup you are relying on for rollback/recovery, and check `manifest.json`/`SHA256SUMS` before deleting anything unexpected.

Rollback restores the retained release’s concurrency policy. Earlier releases may reset the global limit to one and clear host overrides. Verify the selected release and check `docker exec bb bb concurrency-limit status --json` after rollback.

## What to back up

| State | Where it lives | Recovery implications |
| --- | --- | --- |
| BB account, settings, threads, plugins and Harness state | `data/` mounted at `/home/node` | Use a consistent snapshot or stop writes before copying. Harness uses SQLite with associated WAL files. |
| Repositories, tools and provider sessions | Managed volume `bbbox-<box-id>-home` mounted at `/home/box` | Back up the entire home, including hidden files and machine credentials. Keep historical copy artifacts private and preserve them separately. |
| Application images and named volumes | `bb-engine_data` on the host | Independent of the worker home. Back up application data consistently. VFS can use considerable disk. |
| Development TLS identity | `engine/issuer/`, `engine/server/` and the worker's `~/.docker` | Protect the CA offline. The issuer key must never be mounted into the engine. |
| Deployment settings | Host `config/` for SSH deployments, or `.env` and optional `engine/.env` for manual Compose | Keep private copies of the settings and any local Compose or policy edits. |

**Managed workers cannot use BB Box snapshots.** Use `just backup` for the repository-owned verified capture of the worker home, controller data, TLS and releases (and `just backup-images` when service image archives are explicitly needed), or follow the pinned [home volume backup and restore procedure](https://github.com/ahkohd/bb-box/blob/6f4e3ff86e853e7d385956ea6c1a3bce7885d413/docs/guide/home-volume.md#back-up-and-restore-a-home-volume). Run BB commands through `docker exec bb bb` and Docker commands on the host. Confirm the mounted volume and its labels, stop the box, archive it read-only and test extraction into an empty scratch volume. Compare contents, modes and numeric owners before relying on the backup. Keep the archive private. For restore, preserve any newer data first, restore into the empty, correctly labelled volume while the box is stopped, then start it and verify enrollment, files and engine access.

**Legacy writable-layer workers only.** The box name and the BB machine display name can diverge after a rename. Check `bb box machines` before using a name in snapshot commands. To preview a snapshot's impact without taking it, run `docker exec bb bb box snapshot take dev-box --machine --check`. Remove `--check` only when ready for a pause. A restore replaces the worker disk. Preserve newer changes first and make sure no active thread depends on the worker.

## Start order and upgrades

Docker restart policies can start a container before its required AppArmor profile exists. [The controller recovery hook](../security/recover.sh) waits up to 60 seconds by default for the worker loader and checks the engine loader in parallel. Each path retries only the identified exited container with the expected missing-profile error. If you replace the worker, review the configured `BB_BOX_ID` and migrate any recorded identity before resuming SSH deployment. The hook runs at controller startup.

After a host update, check securityfs, AppArmor support, loader health, applied profiles, network membership and a real sandbox command. No host startup script is installed. A kernel or Docker update can change which sandbox operations are permitted.

- **BB server.** Update the Dockerfile pin, `controller/package.json`, the shared Compose image tag and the version check in `scripts/controller.py` together. Regenerate the lockfile with `npm --prefix controller install --package-lock-only --ignore-scripts` and review dependency and integrity changes. Build `setup`, preserve the previous image and matching data backup, and schedule an idle period for controller replacement. This does not upgrade the existing worker.
- **BB Box and agents.** Check compatibility before updating a fork or replacing a plugin source. Managed deployment rebuilds the worker when the image ID or effective seccomp policy changes. Back up the home first. Check each provider and the client context after the rebuild.
- **Policies.** Version the profile names across the loader, consumers and recovery script. Recheck BB Box settings. Docker applies container security options at creation. Use a disk-preserving migration for the worker. Regenerate engine policies after reviewing the inputs.
- **Network.** Inspect every `bb_default` endpoint before removing the network. The worker is managed outside Compose. Coordinate its lifecycle with BB Box and preserve the engine volume. Restore the parent network first, confirm its subnet and firewall, then bring back the worker and engine. Never use `down -v` for an ordinary restart.
- **TLS.** Client certificates last 365 days and the server certificate 730 days. Check `openssl x509 -in engine/server/server.pem -noout -dates`. For ordinary client renewal, switch away from the old context while idle, remove only that context, then repeat client provisioning. Reissuing a certificate does not revoke the previous one. For a lost key, rotate the CA and both endpoints, recreate the daemon with its data volume retained, and verify the replacement client.
