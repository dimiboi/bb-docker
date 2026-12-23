# Install BB and a persistent worker

[Overview](../README.md) · [Security model](security.md) · [Next step: configure agents](agents.md)

Choose manual Compose or [SSH deployment from a reviewed commit](operations.md#deploy-reviewed-commits). For manual Compose, use a fresh deployment copy on the Linux host. For SSH deployment, complete the host checks below and follow the deployment guide, then continue with [client pairing](#4-connect-a-client) using `current/` under your deployment root as the project directory. For an existing installation, follow [adoption](operations.md#adopt-an-existing-installation) before applying changes.

Commands below run in Bash on the Linux host from the project root unless marked otherwise. The main Compose project is `bb`. The development engine is optional.

> [!IMPORTANT]
> Keep account data, keys and private settings outside tracked files. Git ignore rules cannot protect secrets already tracked.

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
| [box.example.json](box.example.json) | Review the one-box limit, 5500 MiB memory reserve and two-core, 2 GiB preset. The network must be the one created below. |

The [Dockerfile](../Dockerfile) pins the controller software and Compose names the resulting image. Some builds use `build.network: host` because the test host’s resolver was bound to loopback. Remove that setting if ordinary build networking works. Runtime services use separate network settings.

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

The reference build used a [specific fork revision](https://github.com/dimiboi/bb-box/commit/fef0235f6df74d3e02692e782f7dd0ceefee56d8). We chose this revision because it lets the controller pass named AppArmor and file-based seccomp policies to Docker when creating the worker. If you choose another version, check that it supports both fields in [the example configuration](box.example.json) before creating the machine.

Review the plugin source before installation. If the plugin ID already exists, preserve its settings and resolve the source conflict before proceeding. Removing an existing plugin can affect stored state.

```sh
docker exec -it bb bb plugin install git:https://github.com/dimiboi/bb-box.git@fef0235f6df74d3e02692e782f7dd0ceefee56d8
docker exec bb bb box backend list
docker exec -i bb sh -ec 'umask 077; cat > /tmp/box.example.json' < docs/box.example.json
docker exec bb bb box config check /tmp/box.example.json
```

The CLI reads files inside the controller. Inspect the check results. **The following apply command replaces the entire BB Box configuration.** Use it only on a fresh instance after reviewing the example. For an existing installation, start with `bb box config show --json`, merge only the intended changes, retain the current revision and check again.

```sh
docker exec bb bb box config apply /tmp/box.example.json
docker exec bb bb box images list
```

The example points at `/etc/bb-box/seccomp.json` inside the controller and `bb-box-nested-v1` in the host kernel. It sets `privileged` to false. Verify these values before creating a machine.

### Build the Linux image

If a compatible image is already available, skip the build. Otherwise use the image identifier shown by `bb box images list`. The reference version uses `docker/bbbox/linux:1`. Building the worker downloads tools and can take considerably longer than building the controller. Review [the build script](https://github.com/dimiboi/bb-box/blob/fef0235f6df74d3e02692e782f7dd0ceefee56d8/setup/docker/build.sh) first. Under disk pressure it can prune older host build cache.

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

The remaining guides use `worker` for the current container ID. Set it in each administrator shell after confirming the label.

```sh
read -r -p 'Box label: ' box_id
worker=$(docker ps -q --no-trunc --filter "label=bbbox.box=$box_id")
docker inspect --format '{{.Name}} {{.AppArmorProfile}} {{.HostConfig.Privileged}}' "$worker"
docker exec -u box "$worker" sh -c 'id; bwrap --version; command -v socat; test ! -S /var/run/docker.sock'
```

Expect `bb-box-nested-v1` and `false`. If the lookup is empty or ambiguous, resolve it before installing anything. Continue with [agent configuration](agents.md).
