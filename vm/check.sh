#!/bin/bash
# These checks run in the test VM. Only synthetic state enters the sandbox.
set -euo pipefail
cd /srv/bb
worker=$(docker ps -q --no-trunc --filter label=bbbox.box)
[[ $worker =~ ^[0-9a-f]{64}$ ]]
seed_home() {
    echo test >data/test-marker
    docker exec -u box "$worker" sh -ec '
        umask 077
        mkdir -p "$HOME/vm-checkout"
        echo synthetic >"$HOME/vm-checkout/test-marker"
    '
}

seed_engine() {
    docker exec -u box "$worker" docker --context dev-engine run --rm \
        -v test-state:/state busybox:1.37.0-musl@sha256:ab3c17bffe320906cb217e1ef8d840a2c188a4a133b53216f6f10acb6360981d sh -ec 'echo test >/state/test-marker'
}

case ${1:-check} in
    seed-home)
        seed_home
        exit
        ;;
    seed)
        seed_home
        seed_engine
        exit
        ;;
    persist|home)
        test "$(cat data/test-marker)" = test
        docker exec -u box "$worker" sh -ec '
            file="$HOME/vm-checkout/test-marker"
            test "$(cat "$file")" = synthetic
            test "$(stat -c "%u:%g:%a" "$file")" = "$(id -u):$(id -g):600"
        '
        if [[ $1 == home ]]; then exit; fi
        test "$(docker exec -u box "$worker" docker --context dev-engine run --rm \
            -v test-state:/state busybox:1.37.0-musl@sha256:ab3c17bffe320906cb217e1ef8d840a2c188a4a133b53216f6f10acb6360981d cat /state/test-marker)" = test
        exit
        ;;
    check) ;;
    *) exit 2 ;;
esac
connected=false
for _ in {1..60}; do
    if docker exec bb bb machine list --json | python3 -c '
import json,sys
sys.exit(not any(m["name"]=="dev-box" and m["status"]=="connected"
                 and m["machineProviderId"]=="bb-box" for m in json.load(sys.stdin)))'; then
        connected=true
        break
    fi
    sleep 2
done
test "$connected" = true
if message=$(docker exec -e BB_DATA_DIR=/tmp/guest bb bb status 2>&1); then
    echo "Unauthenticated client was accepted" >&2
    exit 1
fi
[[ $message == *'HTTP 401'* ]]
echo "BB worker connected, anonymous client rejected"
address=$(docker inspect bb --format '{{(index .NetworkSettings.Networks "bb_default").IPAddress}}')
docker exec -i -u box "$worker" bash -seu -o pipefail -- "$address" "$(uname -m)" <<'WORKER'
{
exec </dev/null
test "$(uname -m)" = "$2"
test ! -S /var/run/docker.sock
grep -Fx 'bb-box-nested-v1 (enforce)' /proc/self/attr/current
grep -Eq '^Seccomp:[[:space:]]+2$' /proc/self/status
work=$(mktemp -d)
cd "$work"
mkdir private
echo synthetic >private/credential
echo visible >control
bwrap --new-session --die-with-parent --unshare-user --unshare-ipc --unshare-pid --unshare-net \
    --ro-bind / / --dev /dev --tmpfs "$work/private" --chdir "$work" -- \
    sh -ec 'test "$(cat control)" = visible && test ! -e private/credential'
test "$(cat private/credential)" = synthetic
echo "Sandbox hid the synthetic credential"
export DOCKER_CONTEXT=dev-engine
docker info --format '{{json .SecurityOptions}}' | grep -q rootless
# Reject an unauthenticated request on the same endpoint as the working context.
if error=$(curl -ksS --max-time 5 https://bb-engine:2376/_ping 2>&1); then exit 1; fi
[[ $error == *'alert certificate required'* ]]
curl -fsS --max-time 5 "http://$1:38886/health" >/dev/null
export COMPOSE_PROJECT_NAME=bbcheck
trap 'docker compose down --rmi local; cd /; rm -rf "$work"' EXIT
cat > Dockerfile <<'EOF'
FROM busybox:1.37.0-musl@sha256:ab3c17bffe320906cb217e1ef8d840a2c188a4a133b53216f6f10acb6360981d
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
    image: busybox:1.37.0-musl@sha256:ab3c17bffe320906cb217e1ef8d840a2c188a4a133b53216f6f10acb6360981d
EOF
docker compose up -d --build --wait app
test "$(docker compose run --rm -T --no-deps probe wget -qO- http://app:8080 </dev/null)" = ready
docker compose exec -T app sh -ec 'if wget -T 3 -qO- "$1"; then exit 1; fi' sh "http://$1:38886/health" </dev/null
echo "Compose HTTP passed, development container could not reach controller"
}
WORKER
