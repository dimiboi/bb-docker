#!/bin/sh
set -eu
engine_fingerprint=${1:-}
case $engine_fingerprint in
  ''|*[!0-9a-f]*) echo 'Expected the host fingerprint' >&2; exit 1 ;;
esac
id=$(docker info --format '{{range .SecurityOptions}}{{if eq . "name=rootless"}}{{$.ID}}{{end}}{{end}}')
id=${id#"${id%%[![:space:]]*}"}
id=${id%"${id##*[![:space:]]}"}
test -n "$id" || { echo 'Missing rootless engine identity' >&2; exit 1; }
fingerprint=$(printf '%s' "$id" | sha256sum)
test "${fingerprint%% *}" = "$engine_fingerprint" || { echo 'Unexpected engine' >&2; exit 1; }

# Even cleanup contacts the daemon. Install it only after verifying the target.
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -f "$work/Dockerfile" "$work/compose.yaml"; rmdir "$work"' EXIT
cp Dockerfile compose.yaml "$work/"
(
  cd "$work"
  export COMPOSE_FILE="$PWD/compose.yaml"
  COMPOSE_PROJECT_NAME="bbtest-$(basename "$work" | tr -cd 'a-zA-Z0-9' | tr 'A-Z' 'a-z')"
  export COMPOSE_PROJECT_NAME
  trap 'docker compose down --rmi local' EXIT
  docker compose up -d --build --wait app
  docker compose run --rm -T --no-deps probe
  docker compose exec -T app cat /www/index.html
)
