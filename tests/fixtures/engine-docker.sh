#!/bin/sh
set -eu
case "$1" in
  info)
    test "$3" = '{{range .SecurityOptions}}{{if eq . "name=rootless"}}{{$.ID}}{{end}}{{end}}' || exit 2
    printf '%s' "$OBSERVED"
    exit "$STATUS" ;;
  compose)
    test "$COMPOSE_FILE" = "$PWD/compose.yaml"
    test -f "$COMPOSE_FILE"
    echo "$2" ;;
  *) exit 2 ;;
esac
