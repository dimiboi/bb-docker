#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
issuer=${ENGINE_ISSUER_DIR:-./issuer}
server=${ENGINE_SERVER_DIR:-./server}
case ${1:-} in
  init)
    if [[ -e $issuer || -L $issuer || -e $server || -L $server ]]; then
      echo 'Certificate directories already exist' >&2
      exit 1
    fi
    mkdir -- "$issuer" "$server"
    openssl req -new -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 -subj /CN=bb-dev-engine-ca -keyout "$issuer/ca.key" -out "$server/ca.pem" -addext basicConstraints=critical,CA:TRUE -addext keyUsage=critical,keyCertSign,cRLSign
    openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -subj /CN=bb-engine -keyout "$server/server-key.pem" |
      openssl x509 -req -CA "$server/ca.pem" -CAkey "$issuer/ca.key" -set_serial "0x$(openssl rand -hex 16)" -days 730 -out "$server/server.pem" -extfile <(printf 'subjectAltName=DNS:bb-engine,IP:127.0.0.1\nextendedKeyUsage=serverAuth\nbasicConstraints=critical,CA:FALSE\n')
    openssl verify -purpose sslserver -CAfile "$server/ca.pem" "$server/server.pem"
    ;;
  client)
    LC_ALL=C
    box_id=${BB_BOX_ID:-}
    case $box_id in
      ''|[!a-zA-Z0-9]*|*[!a-zA-Z0-9_-]*)
        echo 'Set BB_BOX_ID to the persistent BB Box label' >&2
        exit 1 ;;
    esac
    box=$(docker ps -aq --no-trunc --filter "label=bbbox.box=$box_id" \
      --filter "name=^/bbbox-$box_id(-[0-9a-f]{8})?$")
    if [[ ! $box =~ ^[0123456789abcdef]{64}$ ]]; then
      echo 'Expected exactly one container matching BB_BOX_ID' >&2
      exit 1
    fi
    test -r "$server/ca.pem" && test -r "$issuer/ca.key" || {
      echo 'Cannot read the engine CA certificate or issuer key' >&2
      exit 1
    }
    cli=(docker exec -u box "$box")
    ! "${cli[@]}" docker context inspect dev-engine >/dev/null 2>&1 || { echo 'dev-engine already exists' >&2; exit 1; }
    dir=$("${cli[@]}" mktemp -d)
    [[ $dir =~ ^/tmp/tmp\.[a-zA-Z0-9]+$ ]]
    trap '"${cli[@]}" rm -f "$dir/key.pem" "$dir/cert.pem" "$dir/ca.pem"; "${cli[@]}" rmdir "$dir"' EXIT
    put() { docker exec -i -u box "$box" sh -c 'umask 077; cat > "$1"' sh "$dir/$1"; }
    put ca.pem <"$server/ca.pem"
    "${cli[@]}" openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -subj /CN=dev-box -keyout "$dir/key.pem" |
      openssl x509 -req -CA "$server/ca.pem" -CAkey "$issuer/ca.key" -set_serial "0x$(openssl rand -hex 16)" -days 365 -extfile <(printf 'extendedKeyUsage=clientAuth\nbasicConstraints=critical,CA:FALSE\n') |
      put cert.pem
    "${cli[@]}" docker context create dev-engine --docker "host=tcp://bb-engine:2376,ca=$dir/ca.pem,cert=$dir/cert.pem,key=$dir/key.pem"
    ;;
  *) echo 'Usage: bash certs.sh init|client' >&2; exit 2 ;;
esac
