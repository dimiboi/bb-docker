#!/bin/sh
# Docker restart policies do not honor Compose's dependency order at boot.
# Only retry this project's missing-profile failure. Never delay BB startup.
(
  docker_cmd=${DOCKER_CLI:-docker}
  labels='{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}'
  i=0
  while [ "$i" -lt 60 ]; do
    status=$("$docker_cmd" inspect --format "$labels|{{.State.Health.Status}}" bb-engine-policy 2>/dev/null) || exit 0
    case "$status" in
      'bb-engine|policy|healthy') break ;;
      'bb-engine|policy|'*) sleep 1; i=$((i + 1)) ;;
      *) exit 0 ;;
    esac
  done
  [ "$status" = 'bb-engine|policy|healthy' ] || exit 0
  data=$("$docker_cmd" inspect --format "{{.Id}}|$labels|{{.State.Status}}|{{.AppArmorProfile}}|{{.State.Error}}" bb-engine 2>/dev/null) || exit 0
  id=${data%%|*}
  [ "${#id}" = 64 ] || exit 0
  case "${data#*|}" in
    'bb-engine|engine|exited|bb-rootless-v1|'*'unable to apply apparmor profile'*'no such file or directory'*)
      "$docker_cmd" start "$id" >/dev/null || echo "BB engine recovery failed" >&2 ;;
  esac
) </dev/null &
# Best-effort recovery for the narrowly identified AppArmor startup failure.
(
  docker_cmd=${DOCKER_CLI:-docker}
  LC_ALL=C
  box_id=${BB_BOX_ID:-}
  case $box_id in
    '') exit 0 ;;
    [!a-zA-Z0-9]*|*[!a-zA-Z0-9_-]*)
      echo "Invalid BB_BOX_ID, skipping box recovery" >&2
      exit 0 ;;
  esac

  timeout=${BB_RECOVERY_WAIT_SECONDS:-60}
  case $timeout in ''|*[!0-9]*) timeout=60;; esac
  health=
  i=0
  while [ "$i" -lt "$timeout" ]; do
    health=$("$docker_cmd" inspect --format '{{.State.Health.Status}}' bb-security 2>/dev/null) || health=
    [ "$health" = healthy ] && break
    sleep 1
    i=$((i + 1))
  done
  [ "$health" = healthy ] || { echo "bb-security unavailable, skipping box recovery" >&2; exit 0; }

  box=$("$docker_cmd" ps -aq --no-trunc --filter "label=bbbox.box=$box_id" \
    --filter "name=^/bbbox-$box_id(-[0-9a-f]{8})?$") || exit 0
  [ "${#box}" = 64 ] || exit 0
  case $box in *[!0123456789abcdef]*) exit 0 ;; esac
  data=$("$docker_cmd" inspect --format '{{.Id}}|{{.State.Status}}|{{json .HostConfig.SecurityOpt}}|{{.State.Error}}' "$box" 2>/dev/null) || exit 0
  id=${data%%|*}; rest=${data#*|}
  status=${rest%%|*}; rest=${rest#*|}
  security=${rest%%|*}; error=${rest#*|}
  [ "$id" = "$box" ] && [ "$status" = exited ] || exit 0
  case $security in *\"apparmor=bb-box-nested-v1\"*) ;; *) exit 0;; esac
  case $error in *'unable to apply apparmor profile'*'no such file or directory'*) ;; *) exit 0;; esac
  # A start retry must still use the named home at the volume root.
  home=bbbox-$box_id-home
  mount_format='{{range .Mounts}}{{if eq .Destination "/home/box"}}{{.Type}}|{{.Name}}|{{.RW}}{{end}}{{end}}'
  mount=$("$docker_cmd" inspect --format "$mount_format" "$id" 2>/dev/null) || exit 0
  [ "$mount" = "volume|$home|true" ] || exit 0
  spec_format='{{if .HostConfig.VolumesFrom}}{{len .HostConfig.VolumesFrom}}{{else}}0{{end}}{{range .HostConfig.Mounts}}{{if eq .Target "/home/box"}}|{{.Type}}|{{.Source}}|{{with .VolumeOptions}}{{.Subpath}}{{end}}{{end}}{{end}}'
  spec=$("$docker_cmd" inspect --format "$spec_format" "$id" 2>/dev/null) || exit 0
  if [ "$spec" != 0 ]; then
    case "${spec#*|}" in
      "volume|$home|"|"volume|$home|."|"volume|$home|./"|"volume|$home|/") ;;
      *) echo "Cannot verify the BB Box home mount, skipping box recovery" >&2; exit 0 ;;
    esac
  fi
  storage=$("$docker_cmd" volume inspect --format '{{if .Options}}{{index .Options "type"}}{{end}}' "$home" 2>/dev/null) || exit 0
  if [ "$storage" = tmpfs ]; then
    echo "BB Box home uses tmpfs. Preserve its files separately before recovery." >&2
    exit 0
  fi
  "$docker_cmd" start "$id" >/dev/null || echo "BB Box recovery failed" >&2
) || :
exec "$@"
