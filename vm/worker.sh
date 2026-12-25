#!/bin/bash
# Provision the test engine. Only the fast suite provisions its own worker.
set -euo pipefail
cd /srv/bb
umask 077
bb() { docker exec bb bb "$@"; }
provision_worker() (
    home_volume=$1
    pin=35585411761f25219d5031abb72f880705bbaea2
    if ! bb box backend list >/dev/null 2>&1; then
        bb plugin install --yes "git:https://github.com/dimiboi/bb-box.git@$pin"
    fi
    bb settings general machineServerUrl http://bb.local:38886
    if [ "$home_volume" = false ] && [ -n "$(docker ps -aq --filter label=bbbox.box)" ]; then
        echo "Legacy fixture requires a fresh VM with no worker" >&2
        exit 1
    fi
    if [ -z "$(docker ps -aq --filter label=bbbox.box)" ]; then
        if ! docker image inspect bb-test/worker:1 >/dev/null 2>&1; then
            # Only send the two startup scripts to the builder, never the controller home.
            context=$(mktemp -d)
            trap 'rm -rf "$context"' EXIT
            cp "data/.bb/plugins/cache/git/github.com/dimiboi/bb-box/$pin/setup/docker/"{start,fork-hold} "$context"
            docker build -q -t bb-test/worker:1 -f current/vm/fixtures/legacy.Dockerfile "$context"
        fi
        python3 -I current/vm/fixtures/box_config.py "$home_volume" <current/docs/box.example.json |
            docker exec -i bb sh -ec 'cat >/tmp/box.json'
        bb box config check /tmp/box.json
        bb box config apply /tmp/box.json
        bb plugin reload bb-box
        bb box machines add linux --size small --name dev-box
    fi
)
case ${1:-fast} in
    fast) provision_worker true ;;
    legacy) provision_worker false ;;
    full) ;; # The initial production deploy creates dev-box.
    *) exit 2 ;;
esac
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
