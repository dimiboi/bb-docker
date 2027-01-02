# Maintenance and troubleshooting

[Overview](../README.md) · [Installation](installation.md) · [Security](security.md)

## Deploy reviewed commits

On the operator computer, use Git, OpenSSH, Python 3.9 or newer and `just`. Copy [`.deploy.env.example`](../.deploy.env.example) to the ignored `.deploy.env` and keep it private. Set `DEPLOY_HOST` to an SSH alias or `user@hostname`. Set `DEPLOY_ROOT` to a canonical absolute host path without spaces or symlinks. The file uses plain `KEY=value` lines without shell expansion. Exported values take precedence. Configure SSH host verification and noninteractive authentication in advance.

The host needs Python 3.11 or newer for managed workers (3.9 for controller-only installations), Bash, curl, tar, gzip, sha256sum, access to the local Docker socket and the [Linux Compose prerequisites](installation.md#1-check-the-host). Git and `just` are needed only on the operator computer for SSH deployments. Prepare a persistent deployment root owned by the SSH user with mode 0700. Allow at least 2 GiB free there plus room for Docker builds and data. For a fresh install, prepare an empty `data/` writable by container UID 1000. Leave the engine disabled until the worker is ready.

Store host overrides in mode-0600 files under `config/` in that root. [`bb.env`](../config/bb.env.example) is optional and accepts the worker label, app URL and resource settings. [`engine.env`](../config/engine.env.example) enables the [optional development engine](development-engine.md#enable-the-engine-with-ssh-deployment). Deployment supplies the absolute data and server TLS mount paths, the Docker socket group and the bridge subnet.

The owner protects persistent state independently. Deployment never reads, creates or rotates backups. Preserve old captures separately with their original tools and image prerequisites. Cleanup can reclaim the local images an old capture needs.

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
| `just plan` | Previews the services and managed worker changes for the clean, committed `HEAD`. Uses temporary staging without building images, restarting services or changing the current selection. |
| `just deploy` | Sends the clean, committed `HEAD` and applies affected services. |
| `just status` | Checks the current revision, running images, managed settings, worker identity, sandbox configuration and service health. |
| `just recover` | Restores current unless a controller version upgrade is pending. |

Plan and deploy send a Git archive of the commit. Keep credentials, private configuration, TLS keys and runtime state out of commits. An idle check blocks service changes when threads are active or queued, including hidden threads. Deployment interruption can leave services partially updated while the current selection remains unchanged. For upgrades between compatible releases inspect `just status`, then use `just recover` to restore the current verified release. On a first install with no verified release, inspect the failure and retry the same commit once the cause is resolved. A successful setup can be resumed when the private `releases/setup.json` matches the commit and the completed setup container’s image. Preserve the setup container and data directory on failure. Keep new work paused throughout the maintenance window and check status afterward.

## Worker management

A fresh deployment manages the worker by default. Set `BB_MANAGE_WORKER=0` in the host’s private `config/bb.env` before first deploy to run controller-only. Existing installations keep their current worker unmanaged until you set `BB_MANAGE_WORKER=1`. First opt-in verifies an already connected worker in place. The upstream requested and resolved sources, exact image, policy, size, home, enrollment, BB Box configuration and newly managed controller settings must already match. A build may be needed to establish the candidate image ID. Resolve differences separately before adoption. Only subsequent managed releases can resize or replace that worker. Once a managed release succeeds, deployment refuses to abandon the worker.

- [Controller configuration](../config/controller.json) sets the server-wide machine URL to `http://bb.local:38886`, the server-wide `idleProviderSessionTimeoutMinutes` to 10, enables the built-in Browser Automation plugin, seeds the Claude launcher and sets a limit of four concurrent turns globally and on the managed worker. Check every enrolled machine can reach that Docker-only address before adoption. Client access still uses BB Connect.
- BB masks the launcher value. Deployment verifies the managed row and note. A changed value with an unchanged note is invisible to status. An unmarked existing row blocks adoption. Review it privately and explicitly set the intended non-secret value and note through BB before retrying.
- The deployer checks the pinned BB version and requires Browser Automation to be running. The controller maintains a marked [instructions block](../config/worker-agents.md) in `/home/node/.bb/AGENTS.md`. Personal text outside the block stays intact.
- [BB Box settings](../config/box.json) select the image, sandbox, 4608 MiB host reserve and two-core, 3 GiB worker preset. Deployment reconciles size drift by resizing the existing worker through its stable box ID without `--restart` or `--force`, and verifies the new size after creation or rebuild. A conflicting configuration revision stops the deploy. Run `just plan` again. The other BB settings use read, compare and write, so avoid concurrent edits.
- The managed worker mirrors `concurrency.global`. BB Box enrollment supplies its machine ID, so renaming the machine does not change the target. On first install, deployment sets the host limit after enrollment. Deployment leaves other machines’ overrides unchanged. All machines still share the global limit of four turns. Check `bb concurrency-limit status --json` for `globalLimit: 4`, `override: 4` and `effectiveLimit: 4` on the managed machine. Its `automaticLimit` can still be 2. A matching deployment makes no concurrency writes.

If adopting a reviewed launcher row, use the following command on the host. This replaces its value. Update the declaration first if the intended path differs.

```sh
printf '%s' /usr/local/bin/claude-bb | docker exec -i bb bb machine env set BB_CLAUDE_CODE_EXECUTABLE \
  --note 'Managed by bb-docker. Expected value: /usr/local/bin/claude-bb'
```

### Worker enrollment

Use one active enrollment per managed worker. BB Box can seed a second folder for the loopback package cache. The [image policy](../security/codex-policy/requirements.toml) reserves both exact credential paths. Before BB Box signals readiness, [the guard](../worker/codex_guard.py) locks the machine directory to root ownership with mode 0750 and group `box`. It provisions only the controller and loopback homes listed in `BOOTSTRAP_HOMES` and verifies that `box` can write to them. On retry it can finish provisioning an empty directory left by an interrupted startup. It preserves populated identities and rejects unknown homes or `.set-aside` identities.

Use a canonical lower-case server name or IPv4 address with an explicit non-default port. Before onboarding another endpoint, review and deploy its exact denial in a separate image release. This reserves policy coverage without creating a directory in the worker home, so a compatible redeploy can still use the original policy. Review bootstrap provisioning separately when the controller endpoint changes. Keep agent work paused throughout enrollment and re-enrollment. A sandbox started before a file exists may miss the new credential or its temporary sibling. Use a separate worker for another server. Never enroll live, use custom bootstrap paths or override `BB_DATA_DIR`. The shared account owns its home and can have sudo access. The directory guard protects the ordinary BB lifecycle and cannot confine an administrator or arbitrary code with those privileges. **Block rollout** where other enrollment paths are enabled or maintenance isolation cannot be guaranteed.

`just plan` and apply check the real TOML deny list against the endpoint and existing homes. Unknown homes, set-aside identities, aliases or temporary credentials require private review. Preserve the home and independent copies. A URL change also needs prior policy coverage and an enrolled identity at the destination. Apply verifies the installed policy digest before publishing. `just status` compares it against the deployed release. After deployment verify a real Auto-mode resume on the installed provider version.

## Existing BB Box source

For managed updates, start from a verified upstream release and an enrolled worker with its own mounted home. Review the recorded image IDs, source declaration and mounted state before planning changes. The owner prepares installations outside this baseline separately.

On the host, run `docker exec bb bb plugin source bb-box --json`. Check both fields.

| Field | Expected value |
| --- | --- |
| `requested` | `path:/opt/bb-box` |
| `resolved` | `path:/opt/bb-box` |

`bb plugin list --json` reports the effective running version. Compare it with the reviewed pin and controller image from `current`. The version retained in registration metadata can lag after an image upgrade. Deployment reuses a compatible registration and uses BB Box for subsequent worker rebuilds. Optional plugins remain under the owner's control in BB.

Keep existing Git registrations and their state intact during routine deployment. BB 0.52.1 rejected direct Git-to-path registration in the disposable trial. Removal and re-registration rotated the plugin's HTTP token and recreated its schedule. Any conversion needs a separate owner-reviewed procedure for state protection, verification and recovery. Establish a verified path-based release before the first bundled upgrade.

Run `docker exec bb bb box install-id --json` and compare the live ID to the worker and home volume labels. Confirm the container matches the selected box and recorded BB machine. Inspect mounts and temporary filesystems. Mount the root of the writable `bbbox-<box-id>-home` volume directly at `/home/box` and keep all other mounts outside that path, its ancestors and descendants. If the volume uses tmpfs, keep the original worker mounted and preserve its files separately before stopping it. A separately created volume does not carry a home stored in the writable layer. For an unsupported home or evidence of an unfinished copy, preserve the original container, volume, retained images and private recovery files, independently back up the authoritative home and stop for manual review.

## Adopt an existing installation

1. Make a consistent [backup](#what-to-back-up) and inspect the running Compose projects. Keep the existing `bb` and, if enabled, `bb-engine` project names, the `bb_default` bridge, worker and engine volume.
2. Select the private deployment root so that its `data/` is the exact path already bound to `/home/node`. For an existing engine, its `engine/server/` must likewise be the live TLS mount and `engine/issuer/` must contain the existing CA key. If those paths or root ownership requirements cannot be met, schedule a separate migration before adoption.
3. Match the live app URL and resource limits in the host env files. For an existing engine, create `config/engine.env` and carry over its effective extra blocked IPv4 ranges. Include an explicit `EXTRA_BLOCKED_CIDRS=` if there are none. Preserve required sign-in and the existing worker identity. If auto-detection is ambiguous, set `BB_BOX_ID` in `config/bb.env` to the intended worker’s Docker label.
4. With the existing stack healthy, run `just plan`. Resolve differences in mounts, profiles, firewall rules or settings before deploying. The first SSH deployment can rebuild and recreate services so they use the release tree. Keep the original deployment copy until you have verified the adopted installation. The existing installation becomes the starting state, with no previous release on first adoption. Review [worker management](#worker-management) and [BB Box source and home checks](#existing-bb-box-source) before opting in.

## GitHub login on the controller

BB's GitHub plugin runs `gh` inside the controller, so the controller image includes a pinned GitHub CLI and deployment copies the worker's `gh` login file to it. To sign in for the first time or to rotate the token, run `gh auth login` on the worker, then redeploy. Deployment reads the token with `gh auth token` as `box`, copies `~/.config/gh/hosts.yml` byte for byte to the controller's `/home/node/.config/gh/hosts.yml` (mode 0600) through a helper that replaces the file atomically, and never prints it. Nothing contacts GitHub.

`just plan` and `just status` compare the controller's copy with the worker's login without changing anything, and print one of these lines:

| Line | Meaning |
| --- | --- |
| `controller login: match` | The controller's copy is identical to the worker's. |
| `controller login: missing login` | The worker has no login and the controller has no copy. |
| `controller login: differs from the worker login. Redeploy to refresh it` | The copy is missing or stale. This is a report. Neither command fails for it. |
| `controller login: unknown. The worker login or the controller could not be read, so the controller login stays` | The worker or `bb` is stopped, or its login file or `gh` could not be read. Nothing changed and the deployment still finishes. |

A redeploy writes the copy after the new controller answers and reloads the GitHub plugin if it is installed. It removes the copy only when `gh` on the worker reports that it is signed out. If the reload fails, deployment prints `Warning: could not reload the GitHub plugin` and continues. Reload the plugin in BB to probe the login again.

## Update and recover

### Reviewed controller upgrade

The exact `bb-app` dependency in [controller/package.json](../controller/package.json) sets the target. Fresh installs use it directly. On a verified installation, the deployer compares major, minor and patch numerically. It reconciles the same version, accepts a higher stable version and refuses downgrades. Complete adoption, worker changes and engine activation separately.

From the reviewed checkout in a quiet window, run `just plan`. Confirm the displayed source and target versions and expect `Apply: bb`. The settings preview only reads old BB. Run `just deploy`, then `just status`. A repeat should leave services unchanged. The controller reuses the existing data bind, worker, home, TLS and engine volume.

Before the deployer records the version pair and prepared image in the private comparison and arms replacement, ordinary recovery remains available. Once armed, BB may have migrated persistent data. Plan and status report the pending upgrade and recovery refuses to run old BB, even offline. Use the target deployer throughout. The previous deployer rejects the upgrade marker as inconsistent evidence. After publication, recovery uses the new current even if cleanup is pending.

Retry `just deploy` from the same reviewed commit. The deployer reuses the prepared image and original thread and file observations. It replaces a still-running verified source or checks the running candidate in place. If BB has stopped, identity or evidence is uncertain, or a continuity check keeps failing, preserve both images, private records and data for owner-led forward repair. Never clear the journal, move release pointers or launch older software to bypass a failed check.

### Reviewed bundled BB Box upgrade

Advance the stable version, full commit and archive checksum together in [the source record](../controller/bb-box.json). Keep BB and unrelated service inputs fixed. Run `just plan` and check the old and new BB Box versions and commits. A managed release previews the controller replacement and worker rebuild. A controller-only release requires an empty BB Box registration and no worker. Complete adoption separately.

The deployer protects the exact current images before reusing tags. After verifying the candidate controller and running BB Box, it saves only `linux-image` with BB Box's configuration revision check, then guards the rebuild of the original enrolled worker. Publication follows reconnection, continuity and applicable engine mTLS checks. Run `just status` to verify the new current. A repeat deploy should have no changes.

The same forward-only recovery limit applies once the replacement is armed, even though BB and its tag keep the same version. Retry `just deploy` from the exact reviewed candidate. If the configuration save or rebuild already succeeded, the retry verifies and reuses it. An unexpected tag, managed settings drift, a stopped controller or uncertain worker identity requires owner review with both images and the original comparison retained.

### Current release recovery

A running or stopped controller must use the selected image or the exact replacement recorded in the armed comparison with both pins unchanged. Retrying an ordinary replacement reuses that image and stops if its tag has moved. An unverified image blocks recovery even if both records have disappeared. A mutable tag or a build receipt alone cannot prove identity.

Publication atomically selects a verified manifest through `current`. For repairs at the same revision the manifest replacement commits the repair. An interrupted apply can leave a mix of containers. Inspect `just status`. Unless a controller version upgrade is pending, use `just recover` with the current images and live host overrides before retrying. Keep release files, image tags, worker receipts and private pending records intact. If verification detects missing evidence or inaccessible data, leave the installation in place for owner review.

For managed workers, recovery checks the bundled source pin, exact image, registered path and running version before worker or engine changes. When BB is stopped, deployment prepares only the verified controller and required loader before checking sign-in, queued work and the plugin. The boot hook can retry an identified container after a missing AppArmor profile is loaded. An ordinarily stopped worker needs its verified installation ID, mounted home and recorded enrollment before recovery starts it through BB Box. Investigate uncertain identity, missing images or missing home state before retrying.

Recovery cannot rewind persistent state. To return to compatible older software, review a revert and deploy it with the current deployer. Rebuilt images can differ. Incompatible BB migrations, policy changes, destructive storage changes and topology migrations require separate owner maintenance.

### Interrupted engine activation

If the engine stopped between creation and startup, recovery leaves it stopped. Only a matching deploy can start it in place. If the managed worker stopped, recovery checks the host configuration and server TLS first, then verifies the original client certificates after BB Box reconnects the worker.

Keep `config/engine.env`, the bridge, firewall, TLS and original volume in place. If you configured the engine before creating any resources, recovery reports the unapplied opt-in. During first activation, recovery checks the pending inputs and only reapplies services already in current. A pending activation keeps its images and original observations. Retry the same reviewed deployment with matching overrides to finish. Both the loader and daemon must verify together, including rootless access through the worker's mutual TLS context. Missing ownership evidence or conflicting settings require owner review. Never remove the configuration to bypass these checks.

### Thread access and cleanup

The deployer compares every listed thread's project, environment, attached environments, host, visibility and archive state. It samples the oldest available event in each category, one uploaded attachment and one file under the enrolled machine's thread storage when available. Checks use the service accounts and stream file hashes locally. This is a sample, so the owner still needs independent data protection. A new offline recovery reports which earlier checks were unavailable and verifies restored access.

Keep the private `.pending.json`, `.attempt.json` and `.scratch.json` records with the installation. A failed verification keeps the original samples for retry and recovery. If cleanup stops after publication, the matching attempt ID in the current manifest lets deployment discard the completed comparison safely. Lost or inconsistent evidence requires operator review. Never clear it to force a retry.

After publication, cleanup can remove the old `bb-controller-local:<version>` tag and the deployer's protection tag together. It records the version tag only when the verified source container used it and it still names the recorded image. A stopped setup container can keep both tags in use. Leave it intact.

Plan and status report outstanding cleanup separately. Deploy and recover retry cleanup after verification, even when no service changes. Docker can retain images shared with other tags or referenced by running or stopped containers. Old release trees stay while bind mounts use them. A moved tag or uncertain ownership requires review. No cleanup touches the nested daemon, backups, host volumes or shared build cache.

Before deleting an obsolete release tree, deployment verifies its contents and moves it to a private `releases/.retiring-*` path recorded in the journal. Leave these paths in place. After interruption, cleanup checks the directory identity, remaining file hashes and bind mounts before continuing. A conflict leaves that tree pending while other eligible resources can still be removed.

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

## What to back up

| State | Where it lives | Recovery implications |
| --- | --- | --- |
| BB account, settings, threads, plugins and Harness state | `data/` mounted at `/home/node` | Use a consistent snapshot or stop writes before copying. Harness uses SQLite with associated WAL files. |
| Repositories, tools and provider sessions | Managed volume `bbbox-<box-id>-home` mounted at `/home/box` | Back up the entire home, including hidden files and machine credentials. Keep historical copy artifacts private and preserve them separately. |
| Application images and named volumes | `bb-engine_data` on the host | Independent of the worker home. Back up application data consistently. VFS can use considerable disk. |
| Development TLS identity | `engine/issuer/`, `engine/server/` and the worker's `~/.docker` | Protect the CA offline. The issuer key must never be mounted into the engine. |
| Deployment settings | Host `config/` for SSH deployments, or `.env` and optional `engine/.env` for manual Compose | Keep private copies of the settings and any local Compose or policy edits. |

**Managed workers cannot use BB Box snapshots.** For independent protection follow the pinned [home volume backup and restore procedure](https://github.com/ahkohd/bb-box/blob/13c8c97161fb68593b27b8a06bd02baf22eddbe4/docs/guide/home-volume.md#back-up-and-restore-a-home-volume). Run BB commands through `docker exec bb bb` and Docker commands on the host. Confirm the mounted volume and its labels, stop the box, archive it read-only and test extraction into an empty scratch volume. Compare contents, modes and numeric owners before relying on the backup. Keep the archive private. For restore, preserve any newer data first, restore into the empty, correctly labelled volume while the box is stopped, then start it and verify enrollment, files and engine access.

## Start order and upgrades

Docker restart policies can start a container before its required AppArmor profile exists. [The controller recovery hook](../security/recover.sh) waits up to 60 seconds by default for the worker loader and checks the engine loader in parallel. Each path retries only the identified exited container with the expected missing-profile error. If you replace the worker, review the configured `BB_BOX_ID` and migrate any recorded identity before resuming SSH deployment. The hook runs at controller startup.

After a host update, check securityfs, AppArmor support, loader health, applied profiles, network membership and a real sandbox command. No host startup script is installed. A kernel or Docker update can change which sandbox operations are permitted.

- **BB server.** Review upstream migrations and compatibility with the installed version. For a compatible upgrade, edit only the exact `bb-app` version in `controller/package.json`, run `npm --prefix controller install --package-lock-only --ignore-scripts` and review the lockfile diff. If dependencies changed, check the [fast VM fixture](vm.md) still works with its source package. Commit both package files and follow the [upgrade procedure](#reviewed-controller-upgrade).
- **BB Box and agents.** Verify both source fields against the selected upstream pin. Prepare an incompatible installation separately and preserve the plugin state. Removing the plugin deletes its configuration, secrets and records. Managed deployment rebuilds the worker when the image ID or effective seccomp policy changes. Back up the home first. Check each provider and the client context after the rebuild.
- **Policies.** Version the profile names across the loader, consumers and recovery script. Recheck BB Box settings. Docker applies container security options at creation. Use a disk-preserving migration for the worker. Regenerate engine policies after reviewing the inputs.
- **Network.** Inspect every `bb_default` endpoint before removing the network. The worker is managed outside Compose. Coordinate its lifecycle with BB Box and preserve the engine volume. Restore the parent network first, confirm its subnet and firewall, then bring back the worker and engine. Never use `down -v` for an ordinary restart.
- **TLS.** Client certificates last 365 days and the server certificate 730 days. Check `openssl x509 -in engine/server/server.pem -noout -dates`. For ordinary client renewal, switch away from the old context while idle, remove only that context, then repeat client provisioning. Reissuing a certificate does not revoke the previous one. For a lost key, rotate the CA and both endpoints, recreate the daemon with its data volume retained, and verify the replacement client.
