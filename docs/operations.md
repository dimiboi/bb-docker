# Maintenance and troubleshooting

[Overview](../README.md) · [Installation](installation.md) · [Security](security.md)

Run host commands from the deployment directory. Use the actual machine name if you chose something other than `dev-box`. The examples use `-p` explicitly because the engine and controller are different Compose projects.

## Capacity planning

Size the worker for the commands that run together. An editor, a compiler and two agent processes in the same worker draw from one memory limit. When a build runs through the optional daemon, its application containers share a separate budget.

| Component | Memory limit | CPU limit | Where to change it |
| --- | ---: | ---: | --- |
| Controller and setup, each | 768 MiB | 1.5 | [Main Compose](../docker-compose.yaml) |
| Persistent worker | 2 GiB | 2 | [BB Box preset](box.example.json) |
| Each policy loader | 64 MiB | Host default | Its Compose project |
| Development engine and all test containers | 1 GiB | 1.5 | [Engine Compose](../engine/docker-compose.yaml) |

These example limits cap consumption. Actual idle use varies. The worker preset applies when creating a machine. Editing the example file does not resize a running worker.

Three controls affect how much work can run at once. The BB Box backend limits the number of machines and reserves host memory when deciding whether to provision another one. The example uses one box and a 5500 MiB reserve. Adjust that reserve to leave room for the host and other services. The concurrency plugin separately limits active turns. Start with one active turn and measure memory pressure during a representative build before increasing concurrency.

## Check the layers in order

```sh
docker compose -p bb ps -a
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
(cd engine && docker compose -p bb-engine ps)
docker exec bb-engine-policy /entrypoint.sh check
docker inspect --format '{{.Name}} {{.AppArmorProfile}} {{.State.OOMKilled}}' "$worker" bb-engine
docker exec -u box "$worker" docker context show
docker exec -u box "$worker" docker info --format '{{.ServerVersion}} {{.Driver}} {{.SecurityOptions}}'
```

Expect `bb-box-nested-v1` on the worker, `bb-rootless-v1` on the engine, and a rootless server reached through `dev-engine`. Never include full environment dumps or authentication files in a bug report.

## Worker image builds

Server and worker images have different build paths. A working build with host networking does not establish that the controller or worker can reach registries. Check DNS resolution and HTTPS from the affected container. For a restrictive host firewall, identify the actual bridge subnet and resolver before allowing the required traffic.

A worker created from an existing image or snapshot can keep running after an image refresh fails. Inspect `docker exec bb bb box images list` and the specific build failure before rebuilding. If the controller hits its memory limit during plugin installation, schedule a quiet period and review the temporary memory budget. Plugin installation previously needed more than the 768 MiB steady-state limit.

For a manual fallback, check out the [pinned fork](https://github.com/dimiboi/bb-box/commit/fef0235f6df74d3e02692e782f7dd0ceefee56d8) separately on the Docker host. Review `setup/docker/build.sh` before running it. It may prune old build cache when disk space is low. From that checkout, `bash setup/docker/build.sh linux` builds the Linux target and leaves the BB app download to enrollment. If using `--bb-url` to include the app during the build, the URL must be reachable by both the script and the build container. Host loopback normally points at a different machine inside the build. Verify the resulting tag and run Doctor.

## What to back up

| State | Where it lives | Recovery implications |
| --- | --- | --- |
| BB account, settings, threads, plugins and Harness state | `data/` mounted at `/home/node` | Use a consistent snapshot or stop writes before copying. Harness uses SQLite with associated WAL files. |
| Repositories, tools and provider sessions | Worker writable layer and BB Box snapshots | Recreating a machine can discard its disk. Push or back up important work separately. Snapshots can contain active credentials. |
| Application images and named volumes | `bb-engine_data` on the host | Independent of the worker snapshot. Back up application data consistently. VFS can use considerable disk. |
| Development TLS identity | `engine/issuer/`, `engine/server/` and the worker's `~/.docker` | Protect the CA offline. The issuer key must never be mounted into the engine. |
| Local settings | `.env`, optional `engine/.env`, Compose files, policies and scripts | Keep a private record of the bridge subnet, extra blocked ranges, socket group, box label and pinned versions. |

The box name and the BB machine display name can diverge after a rename. Check `bb box machines` before using a name in snapshot commands. To preview a snapshot's impact without taking it, run `docker exec bb bb box snapshot take dev-box --machine --check`. Remove `--check` only when ready for a pause. A restore replaces the worker disk. Preserve newer changes first and make sure no active thread depends on the worker.

## Start order and upgrades

Docker restart policies can start a container before its required AppArmor profile exists. [The controller recovery hook](../security/recover.sh) waits up to 60 seconds by default for the worker loader and checks the engine loader in parallel. Each path retries only the identified exited container with the expected missing-profile error. A new box identity requires updating the matcher. The hook runs at controller startup and is not a continuous watchdog.

After a host update, check securityfs, AppArmor support, loader health, applied profiles, network membership and a real sandbox command. No host startup script is installed. A kernel or Docker update can change which sandbox operations are permitted.

- **BB server.** Update the Dockerfile pin and shared Compose image tag together. Build `setup`, preserve the previous image and matching data backup, and schedule an idle period for controller replacement. This does not upgrade the existing worker.
- **BB Box and agents.** Check compatibility before updating a fork or replacing a plugin source. A new image affects newly created boxes. Preserve the current disk before migration. On a replacement machine, reinstall the agent settings, wrappers and client context, then verify every provider.
- **Policies.** Version the profile names across the loader, consumers and recovery script. Recheck BB Box settings. Docker applies container security options at creation. Use a disk-preserving migration for the worker. Regenerate engine policies after reviewing the inputs.
- **Network.** Inspect every `bb_default` endpoint before removing the network. The worker is managed outside Compose. Coordinate its lifecycle with BB Box and preserve the engine volume. Restore the parent network first, confirm its subnet and firewall, then bring back the worker and engine. Never use `down -v` for an ordinary restart.
- **TLS.** Client certificates last 365 days and the server certificate 730 days. Check `openssl x509 -in engine/server/server.pem -noout -dates`. For ordinary client renewal, switch away from the old context while idle, remove only that context, then repeat client provisioning. Reissuing a certificate does not revoke the previous one. For a lost key, rotate the CA and both endpoints, recreate the daemon with its data volume retained, and verify the replacement client.
