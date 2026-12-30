#!/bin/bash
# Prebuild the reviewed release without starting any deployment service.
set -euo pipefail

if [[ ${1:-} == check ]]; then
    test "$(find /srv/bb -mindepth 1 -maxdepth 1 -printf '%f\n' | sort)" = $'config\ndata\nengine'
    test "$(find /srv/bb/config -mindepth 1 -printf '%f\n')" = bb.env
    test -z "$(find /srv/bb/data /srv/bb/engine -mindepth 1 -print -quit)"
    test ! -e "$HOME/.bb"
    test ! -e "$HOME/.docker/config.json"
    test -z "$(docker ps -aq)"
    test -z "$(docker volume ls -q)"
    test -z "$(docker image ls -aq)"
    test "$(docker network ls --format '{{.Name}}' | sort)" = $'bridge\nhost\nnone'
    docker system df
    exit
fi

test "$PWD" = /srv/bb/cache-source
test -z "$(docker ps -aq)"
test -z "$(docker volume ls -q)"
test -z "$(docker image ls -aq)"
export BUILDKIT_PROGRESS=plain
docker buildx build --output=type=cacheonly .
docker build -t bb-local/security:v1 security/loader
bash worker/build.sh bb-build-cache/worker:prepare
(cd engine && python3 -I generate.py)
docker buildx build --output=type=cacheonly engine/loader
docker buildx build --output=type=cacheonly engine/engine
docker image rm --no-prune bb-local/security:v1 bb-build-cache/worker:prepare
