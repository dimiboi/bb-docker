# Install BB and a persistent worker

[Overview](../README.md) · [Security model](security.md) · [Next step: configure agents](agents.md)

Use [SSH deployment from a reviewed commit](operations.md#deploy-reviewed-commits) by default. For legacy deployments, see [manual Compose limitations](#manual-compose-legacy-path). For SSH deployment, complete the host checks below and follow the deployment guide, then continue with [client pairing](#4-connect-a-client) using `current/` under your deployment root as the project directory. For an existing installation, follow [adoption](operations.md#adopt-an-existing-installation) before applying changes.

Commands below run in Bash on the Linux host from the project root unless marked otherwise. The main Compose project is `bb`. The development engine is optional.

> [!IMPORTANT]
> Keep account data, keys and private settings outside tracked files. Git ignore rules cannot protect secrets already tracked.

## Managed SSH path

On a clean host, use `just plan` to preview the [deployment](operations.md#deploy-reviewed-commits). Run `just deploy` to build the controller and worker. Deployment registers the [bundled BB Box plugin](../controller/bb-box.json) once at `path:/opt/bb-box`, [configures the controller](../config/controller.json) and creates `dev-box` with its [own home volume](../config/box.json). Review the memory reserve before starting. Use `just status` to check enrollment and health. Use the BB UI to install, update or remove optional plugins.

Complete step 1 below, deploy over SSH, then pair your client in step 4. Skip the manual installation commands in steps 2, 3, 5 and 6. Use the [worker lookup](#identify-the-worker) before following the agent guide.

## Manual Compose legacy path

Manual Compose is retained for existing installations and experiments. It does not provide reviewed release coordination, drift reporting or interruption recovery. Follow the steps below only when accepting those operational limits.

## 1. Check the host

Use a native Linux Docker Engine with a local Unix socket, BuildKit, Compose, AppArmor, seccomp, cgroup v2 and unprivileged user namespaces. Docker must be able to apply custom AppArmor profiles. The host needs outbound HTTPS, DNS and space for the Ubuntu image, build cache, checkouts and snapshots. No external Docker API listener is required.

```sh
docker version
docker compose version
docker info --format '{{.Architecture}} {{.CgroupVersion}} {{json .SecurityOptions}}'
stat -c '%g %a %n' /var/run/docker.sock
cat /sys/module/apparmor/parameters/enabled
ls -l /sys/kernel/security/apparmor/{.load,profiles}
cat /proc/sys/user/max_user_namespaces
docker system df
```

Look for AppArmor enabled (`Y`), seccomp, cgroup v2 and a nonzero namespace limit. Reading securityfs metadata may require administrator privileges. If a capability is missing, investigate before proceeding. Removing the profile or enabling privileged mode changes the trust model.

Read [the security model](security.md) before granting the controller its socket. Choose an administrator-controlled directory. Use a private folder named `bb` on a persistent data volume. A directory that other users can rename or replace is unsafe for administrative build inputs.

## 2. Adapt the deployment copy

| File or directory | What to set |
| --- | --- |
| `.env` | Set `DOCKER_SOCKET_GID` to the numeric group ID of the host Docker socket. See [the BB settings example](../config/bb.env.example) for resource and app URL overrides. Leave `BB_BOX_ID` unset until the worker exists. |
| [docker-compose.yaml](../docker-compose.yaml) | Check that the fixed container names and loopback port 38886 are unused. |
| `data/` | Create this directory for the image's `node` user, UID 1000. Use mode 0700. Check filesystem ACLs and any user namespace remapping. |
| `/opt/bb-box` in the controller image | Contains the root-owned BB Box source and locked dependencies. Compose mounts a node-writable tmpfs at `/opt/bb-box/dist` for generated frontend and host bundles. BB regenerates them on startup and keeps its registry, runtime cache and settings in the existing `data/` bind at `/home/node`. |
| [box.example.json](box.example.json) | Review the one-box limit, 4608 MiB memory reserve and two-core, 3 GiB preset. The network must be the one created below. |

The [Dockerfile](../Dockerfile) installs the controller with `npm ci` from the [reviewed lockfile](../controller/package-lock.json). The SSH deployer derives the image tag from the package pin. Standalone Compose defaults to `bb-controller-local:manual` and builds from the same package files. Compose builds use the default Docker network. To check a host’s builder without cached layers, run `docker compose -p bb build --no-cache setup bb-security` after preparing the environment below. For the engine, run `docker compose -p bb-engine build --no-cache engine` from the prepared engine directory. If resolution fails, check DNS and firewall access from the build network before retrying.

For a fresh deployment, create the ignored `.env` file from the socket metadata. If the file already exists, update the setting there instead.

```sh
export COMPOSE_PROJECT_NAME=bb
umask 077
if [ ! -e .env ]; then
  stat -c 'DOCKER_SOCKET_GID=%g' /var/run/docker.sock > .env
fi
mkdir -p data
stat -c '%u %a %n' data
docker compose config -q
```

If a fresh `data` directory has the wrong owner, have the host administrator assign UID 1000 to that directory. Avoid recursive ownership changes on an existing installation. Use `-p bb` consistently in new shells if the directory name differs.

## 3. Start the server

The controller needs to listen on the Docker bridge so the worker can reach it. To avoid a window with unauthenticated access, the [bootstrap script](../entrypoint.sh) first configures sign-in in a container with no external network. Both services use the same persistent home. Compose starts the bridge listener only after bootstrap succeeds.

```sh
docker compose -p bb build setup bb-security
docker compose -p bb up -d bb-security
docker exec bb-security /entrypoint.sh check
docker compose -p bb up -d bb
docker compose -p bb ps -a
curl -fsS http://127.0.0.1:38886/health
docker exec bb bb access require-sign-in
docker network inspect bb_default --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}'
```

If the loader is still starting, wait for a healthy status and repeat its check. Stop here if it cannot load the profile. The `setup` container should exit with code 0.

Expect a successful health response and required sign-in. Keep the host mapping on `127.0.0.1:38886`. The internal Docker listener is reachable on `http://bb.local:38886` from `bb_default`. The supplied `BB_APP_URL` has no port. Port 80 did not respond on the reference system, so verify the port explicitly when diagnosing an integration.

## 4. Connect a client

This example uses BB Connect, which depends on a BB account, an internet connection and the relay. The controller opens the connection outbound. This avoids managing a public listener, reverse proxy, LAN DNS record or router forwarding rule on the host.

```sh
docker exec -it bb bb account login
docker exec bb bb connect status
docker exec bb bb server access list
docker exec -it bb bb access pair
```

Follow the account sign-in link privately. Wait for Connect to report ready before pairing. If remote access was previously disabled, enable it deliberately with `docker exec bb bb connect on`. Use the URL reported by your server in the browser or BB server picker. Enter the ten-minute pairing code on the new client. Keep these codes out of logs and issues.

## 5. Install and configure BB Box

Use the BB Box bundled in the controller image. It supports named AppArmor profiles, file-based seccomp policies and durable home volumes. Use this registration command only with an empty BB Box registration. Existing Git installations require a separate conversion. See [the source check](operations.md#existing-bb-box-source).

Use the install command on a fresh controller. If an installed plugin has an incompatible source, preserve the installation and arrange separate baseline preparation before managing the worker. Removing the plugin deletes its configuration, secrets and records.

```sh
docker exec -it bb bb plugin install --yes path:/opt/bb-box
docker exec bb bb box backend list
docker exec -i bb sh -ec 'umask 077; cat > /tmp/box.example.json' < docs/box.example.json
docker exec bb bb box config check /tmp/box.example.json
```

The CLI reads files inside the controller. Inspect the check results. **The following apply command replaces the entire BB Box configuration.** Use it only on a fresh instance after reviewing the example. For an existing installation, start with `bb box config show --json`, merge only the intended changes, retain the current revision and check again.

```sh
docker exec bb bb box config apply /tmp/box.example.json
docker exec bb bb box images list
```

The example points at `/etc/bb-box/browser-seccomp.json` inside the controller and `bb-box-nested-v1` in the host kernel. It sets `privileged` to false and `home-volume` to true. Verify these values before creating a machine. BB Box applies the home setting when creating a worker.

### Build the Linux image

If a compatible image is already available, skip the build. Otherwise use the image identifier shown by `bb box images list`. The reference version uses `docker/bbbox/linux:1`. Building the worker downloads tools and can take considerably longer than building the controller. Review [the build script](https://github.com/ahkohd/bb-box/blob/13c8c97161fb68593b27b8a06bd02baf22eddbe4/setup/docker/build.sh) first. Under disk pressure it can prune older host build cache.

```sh
docker exec bb bb box images build docker/bbbox/linux:1 --pinned
docker exec bb bb box doctor
```

If automatic refresh fails, see [image build troubleshooting](operations.md#worker-image-builds). An old refresh error can remain visible after a successful manual build.

## 6. Create the persistent machine

The examples call this machine `dev-box`. Choose any valid name and use it consistently in the agent and maintenance commands. The `machines add` command creates a machine owned by the user, so finishing a thread leaves the machine available.

```sh
docker exec bb bb box machines add linux --size small --name dev-box
docker exec bb bb box machines
docker exec bb bb machine list
docker ps --filter label=bbbox.box --format '{{.Names}} {{.Label "bbbox.box"}}'
```

Check for one ready box and a connected machine. The machine name is your choice. The box label is the persistent identifier. The Docker container ID can change after restoration.

For manual Compose, set `BB_BOX_ID` in the project's `.env` to the **box label** printed above. During an idle period, run `docker compose -p bb up -d --no-deps bb` to apply the setting. For SSH deployments, the next deployment detects a single existing worker. Set `BB_BOX_ID` in the host's `config/bb.env` to select it explicitly.

## Identify the worker

List workers with `docker ps --filter label=bbbox.box --format '{{.Names}} {{.Label "bbbox.box"}}'`. The remaining guides use `worker` for the current container ID. Set it in each administrator shell after confirming the label.

```sh
read -r -p 'Box label: ' box_id
worker=$(docker ps -q --no-trunc --filter "label=bbbox.box=$box_id")
docker inspect --format '{{.Name}} {{.AppArmorProfile}} {{.HostConfig.Privileged}}' "$worker"
docker inspect --format '{{json .Mounts}}' "$worker"
docker volume inspect --format '{{json .Labels}}' "bbbox-$box_id-home"
docker exec bb bb box install-id --json
docker exec -u box "$worker" sh -c 'id; bwrap --version; command -v socat; test ! -S /var/run/docker.sock'
```

Expect `bb-box-nested-v1` and `false`. Verify that `/home/box` is mounted directly from the root of the writable `bbbox-<box-id>-home` volume. Its `bbbox.box` and `bbbox.install` labels must match the box label and live installation ID, and `bbbox.home` must be `true`. If the worker lookup or home verification fails, resolve it before using the worker. Continue with [agent configuration](agents.md).
