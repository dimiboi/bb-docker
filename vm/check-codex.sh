#!/bin/bash
# Run in the VM from the deployed release. Keep the real worker home out
# of the test container and let Codex create its own sandbox namespaces.
set -euo pipefail
cd "$(dirname "$0")"
worker=$1
image=$(docker inspect --format '{{.Image}}' "$worker")
profile=$(mktemp)
container=
cleanup() {
    rm -f "$profile"
    if [[ -n $container ]]; then
        docker rm -f "$container" >/dev/null
    fi
}
trap cleanup EXIT

docker exec bb cat /etc/bb-box/browser-seccomp.json > "$profile"
container=$(docker create --pull never --network none --user box --workdir /home/box \
    --security-opt apparmor=bb-box-nested-v1 --security-opt "seccomp=$profile" \
    --entrypoint /usr/bin/python3 "$image" -I -u /tmp/codex.py)
docker container inspect "$container" | python3 -I codex.py "$profile"
docker cp codex.py "$container:/tmp/codex.py"
docker cp codex-denials.sh "$container:/tmp/codex-denials.sh"
docker start --attach "$container"
