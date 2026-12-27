# Give agents a Docker engine for tests

[Overview](../README.md) · [Security model](security.md) · [Maintenance](operations.md)

This optional Compose project lets a worker run Docker builds and application tests without mounting the host socket. The test daemon runs in a sibling container on the Docker host. All development clients share that daemon. Anyone holding a client certificate and key can control it.

## Why a sibling?

Running another container runtime directly inside the worker conflicted with its sandbox. In the reference tests, rootless Podman eventually assembled an image, but running it and building a Dockerfile with `RUN` failed at nested procfs. A separate service keeps the extra permissions away from the editor, agents and project tools. It also lets the engine restart without restarting the BB server.

[The image](../engine/engine/Dockerfile) starts from Docker's rootless DinD image. The [startup script](../engine/engine/start) installs firewall rules, changes to UID 1000 and starts RootlessKit with slirp4netns and host loopback disabled. The outer init retains startup capabilities. The RootlessKit parent has zero effective capabilities and a SETUID/GID bounding set. The nested daemon uses VFS and its own address pools. VFS avoids relying on overlay mounts inside another container. It copies filesystem layers, which can increase build time and disk usage. Monitor the engine volume if you build large images. This is a custom Linux configuration with a shared kernel. Review [the exceptions](security.md) before use.

## Prepare the deployment

Run commands from the project root on the Docker host. Define `worker` as in [installation](installation.md). The root project must already provide the `bb_default` network and `bb-local/security:v1` loader base image. You also need Bash, Python 3, OpenSSL, `/dev/net/tun` and UID 1000 ownership of the server key directory. The worker needs Docker CLI, Buildx, Compose, OpenSSL and Python 3.

```sh
docker network inspect bb_default --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}'
docker image inspect bb-local/security:v1 --format '{{.Id}}'
test -c /dev/net/tun
id -u
docker exec -u box "$worker" sh -ec '
  /usr/bin/docker --version
  /usr/bin/docker buildx version
  /usr/bin/docker compose version
  openssl version
  python3 --version
'
```

For manual Compose, create a private `engine/.env` with `BB_BRIDGE_CIDR` set to the IPv4 subnet of `bb_default` from the inspection above. For SSH deployment, the host derives this setting. Both workflows require an explicit `EXTRA_BLOCKED_CIDRS` entry. See the [engine settings example](../config/engine.env.example).

The bridge subnet controls which clients can reach the Docker API. Review the [built-in outbound blocks](../engine/engine/start) and add any other local networks to `EXTRA_BLOCKED_CIDRS` as a space-separated list of IPv4 CIDRs. Include any custom blocks from a previous installation. Leave the value empty only if the built-in blocks cover all your local ranges. Compose requires an explicit choice.

- Check that the inner networks `10.179.0.0/24` and `10.180.0.0/16` do not overlap required destinations.
- Use the persistent Docker label for `BB_BOX_ID`. Certificate provisioning requires exactly one container matching that label and the expected worker name. The worker must be running for provisioning.
- Run certificate generation as the host account with UID 1000 on this rootful, non-remapped Docker installation. The rootless daemon needs read access to the private server key. Adapt ownership deliberately on other systems. Do not make keys world-readable.

## Start the daemon with manual Compose

The generator writes `engine/seccomp.json` and `engine/loader/policy` from the main profiles. Review both before building. Run `init` only for a new CA. If you already have the server files and issuer, reuse them and skip `init`. Keep the private issuer directory out of all images, containers and repositories.

```sh
(
  set -e
  cd engine
  umask 077
  python3 generate.py
  bash certs.sh init
  docker compose -p bb-engine config -q
  docker compose -p bb-engine build
  docker compose -p bb-engine up -d --wait
  docker compose -p bb-engine ps
)
```

The `policy` service installs `bb-rootless-v1`. The `engine` service waits for its health check. Compose mounts the server certificate directory read-only and stores daemon state in `bb-engine_data`. Only `bb_default` exposes TCP 2376. No host port is published.

## Enable the engine with SSH deployment

Deploy the controller first and create the worker. From the deployment root on the host, set the TLS paths before running certificate commands. For a new CA, run the following under the certificate ownership requirements above. Reuse existing material if you are adopting an engine.

```sh
export ENGINE_SERVER_DIR="$PWD/engine/server"
export ENGINE_ISSUER_DIR="$PWD/engine/issuer"
mkdir -p engine
bash current/engine/certs.sh init
```

With those paths still exported, set `BB_BOX_ID` to the verified worker label and run `bash current/engine/certs.sh client` to create the worker’s `dev-engine` context before deploying the daemon. If the context already exists, confirm that it points to this engine and uses the existing CA. The deployment verifies connectivity through that context.

Create the private `config/engine.env` under the deployment root after reviewing the blocked ranges above. Run `just plan` and `just deploy` from the operator checkout. After verification, activate the context in the worker and check it using the last two commands below. Removing `engine.env` while the engine exists is rejected. Plan a separate migration to disable the engine.

## Provision the worker

The worker and daemon have independent lifecycles. A network endpoint lets a replacement worker reconnect without sharing a host socket or mounting host directories. Other services on the bridge can reach the same endpoint, so the daemon requires a trusted client certificate.

The client step creates a private key inside the worker, signs its request with the host-side CA and installs a context named `dev-engine`. It refuses to overwrite an existing context. For manual Compose, run the following from the project root with `box_id` and `worker` set as in [installation](installation.md#6-create-the-persistent-machine).

```sh
BB_BOX_ID="$box_id" bash engine/certs.sh client
docker exec -u box "$worker" /usr/bin/docker context use dev-engine
docker exec -u box "$worker" /usr/bin/docker info --format '{{.ServerVersion}} {{.Driver}} {{.SecurityOptions}}'
```

Expect VFS and rootless mode. The engine's own health check uses a local Unix socket. The worker-side check verifies DNS, TCP connectivity and mutual TLS too.

### Support sandboxed clients

Buildx records activity under the Docker configuration directory even when the daemon is remote. The [wrapper](../engine/docker) gives it temporary writable state in read-only sandboxes. Docker's streaming commands can also attempt a direct connection from Claude's isolated network. The wrapper opens a per-command loopback listener and tunnels encrypted traffic through Claude's HTTP CONNECT proxy. The server certificate includes both `bb-engine` and `127.0.0.1` for this reason.

The [Claude policy](../security/claude-policy/candidate.json) excludes only `bb-engine` from proxy TLS termination. The launcher allows the connection on port 2376. Docker needs the engine's own certificate and the engine needs Docker's client certificate. Substituting a proxy certificate breaks this handshake. GitHub API requests still use proxy TLS termination for credential masking.

Managed workers already include both launchers. Skip this installation and continue with the test below. For legacy workers, install the wrapper only if the real CLI is `/usr/bin/docker`. Run the command from the manual project directory or the deployment root’s `current/` directory. The command refuses to overwrite another wrapper. Install the [Claude launcher](agents.md#bb-cli-and-child-threads) for Claude integration. Open a new session afterward.

```sh
docker exec -i -u root "$worker" sh -ec '
  test -x /usr/bin/docker
  test ! -e /usr/local/bin/docker
  install -m 0755 /dev/stdin /usr/local/bin/docker
' < engine/docker
```

## Test from inside the worker

The worker saves the engine connection as `dev-engine`. Through Claude's per-command loopback relay, Docker can report `default`. Leave context and host selection to the launcher. The test checks the daemon's identity and rootless mode before it creates a temporary directory or runs Compose.

On the Docker host, read the daemon ID from the engine's Unix socket as UID 1000. This prints the SHA-256 fingerprint of the trimmed ID without hashing a trailing newline.

```sh
(
  set -eu
  id=$(docker exec -u 1000:1000 bb-engine docker \
    -H unix:///run/user/1000/docker.sock info --format '{{.ID}}')
  id=${id#"${id%%[![:space:]]*}"}
  id=${id%"${id##*[![:space:]]}"}
  test -n "$id"
  fingerprint=$(printf '%s' "$id" | sha256sum)
  printf '%s\n' "${fingerprint%% *}"
)
```

In the agent's sandbox, paste only that fingerprint into `engine_fingerprint` for this run. The Docker template emits the ID when the daemon reports the exact rootless security option. Once verified, the example builds a tiny HTTP service, fetches it over Compose DNS and cleans up the project.

```sh
(
  set -eu
  engine_fingerprint='paste-the-host-fingerprint-here'
  case ${engine_fingerprint:-} in
    ''|*[!0-9a-f]*) exit 1 ;;
  esac
  id=$(docker info --format '{{range .SecurityOptions}}{{if eq . "name=rootless"}}{{$.ID}}{{end}}{{end}}')
  id=${id#"${id%%[![:space:]]*}"}
  id=${id%"${id##*[![:space:]]}"}
  test -n "$id"
  fingerprint=$(printf '%s' "$id" | sha256sum)
  test "${fingerprint%% *}" = "$engine_fingerprint"
  work=$(mktemp -d)
  cd "$work"
  COMPOSE_PROJECT_NAME="bbtest-$(basename "$work" | tr -cd 'a-zA-Z0-9' | tr 'A-Z' 'a-z')"
  export COMPOSE_PROJECT_NAME
  trap 'docker compose down --rmi local; rm -f Dockerfile compose.yaml; rmdir "$work"' EXIT
  cat > Dockerfile <<'EOF'
FROM busybox:1.37.0-musl
RUN mkdir /www && echo ready >/www/index.html
CMD ["httpd", "-f", "-p", "8080", "-h", "/www"]
EOF
  cat > compose.yaml <<'EOF'
services:
  app:
    build: .
    healthcheck:
      test: ["CMD", "wget", "-qO-", "http://127.0.0.1:8080"]
      interval: 2s
      timeout: 3s
      retries: 10
  probe:
    image: busybox:1.37.0-musl
    command: ["wget", "-qO-", "http://app:8080"]
EOF
  docker compose up -d --build --wait app
  docker compose run --rm -T --no-deps probe
  docker compose exec -T app cat /www/index.html
)
```

Both checks should print `ready`. A real task follows the same pattern. For example, an agent fixing a database query builds the app with `COPY`, starts it and PostgreSQL with Compose, checks `http://app:8080` from a test container on the same network, then removes the stack. The daemon keeps shared base images and build cache. Do not run a global prune on a shared engine.

## Adapt a real project

The Docker client sends a build context to the daemon. A bind mount such as `.:/app` resolves on the daemon's filesystem and will miss the worker checkout. Use `COPY` with a restrictive `.dockerignore`, `docker cp`, or a named volume. Test with a sibling service on the Compose network. Published app ports remain inside the engine's network namespace. A browser on the laptop cannot use the worker's `localhost` to reach them.
