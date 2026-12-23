#!/bin/bash
# Provision a real BB Box machine, with a small test image in place of the IDE toolchains.
set -euo pipefail
cd /srv/bb
umask 077
pin=fef0235f6df74d3e02692e782f7dd0ceefee56d8
bb() { docker exec bb bb "$@"; }
if ! bb box backend list >/dev/null 2>&1; then
    bb plugin install --yes "git:https://github.com/dimiboi/bb-box.git@$pin"
fi
bb settings general machineServerUrl http://bb.local:38886
if ! docker ps -aq --filter label=bbbox.box | grep -q .; then
    # Only send the two startup scripts to the builder, never the controller home.
    context=$(mktemp -d)
    trap 'rm -rf "$context"' EXIT
    cp "data/.bb/plugins/cache/git/github.com/dimiboi/bb-box/$pin/setup/docker/"{start,fork-hold} "$context"
    docker build -q -t bb-test/worker:1 -f - "$context" <<'EOF'
FROM docker:29.6.2-cli AS cli
FROM bb-controller-local:0.52.0
USER root
WORKDIR /
RUN groupmod -n box node && usermod -l box -m -d /home/box node \
    && apt-get update && apt-get install -y --no-install-recommends bubblewrap socat sudo dbus-bin \
    && ln -s /usr/local/bin/docker /usr/bin/docker
ENV HOME=/home/box
COPY --from=cli /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose
COPY --chmod=0755 start /usr/local/sbin/bb-box-start
COPY --chmod=0755 fork-hold /usr/local/libexec/bb-box/fork-hold
LABEL bbbox.image-version="1" bbbox.fork-hold="1"
CMD ["/usr/local/sbin/bb-box-start"]
EOF
    python3 -c 'import json,sys
cfg = json.load(sys.stdin)
fields = cfg["backends"][0]["fields"]
fields["linux-image"] = "bb-test/worker:1"
# Leave room for the worker if the example reserve exceeds the guest capacity.
with open("/proc/meminfo") as info:
    memory_mib = int(info.readline().split()[1]) // 1024
if memory_mib < fields["reserve-memory-mib"] + cfg["kinds"]["linux"]["presets"]["small"]["memoryMiB"]:
    fields["reserve-memory-mib"] = 2048
json.dump(cfg, sys.stdout)' <current/docs/box.example.json |
        docker exec -i bb sh -ec 'cat >/tmp/box.json'
    bb box config check /tmp/box.json
    bb box config apply /tmp/box.json
    bb box machines add linux --size small --name dev-box
fi
worker=$(docker ps -q --no-trunc --filter label=bbbox.box)
[[ $worker =~ ^[0-9a-f]{64}$ ]]
BB_BOX_ID=$(docker inspect --format '{{index .Config.Labels "bbbox.box"}}' "$worker")
export BB_BOX_ID ENGINE_SERVER_DIR="$PWD/engine/server" ENGINE_ISSUER_DIR="$PWD/engine/issuer"
if ! test -d engine/issuer; then
    bash current/engine/certs.sh init
fi
if ! docker exec -u box "$worker" docker context inspect dev-engine >/dev/null 2>&1; then
    bash current/engine/certs.sh client
fi
echo 'EXTRA_BLOCKED_CIDRS=' >config/engine.env
