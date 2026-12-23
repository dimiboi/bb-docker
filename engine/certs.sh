#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
case ${1:-} in
  init)
    mkdir issuer server
    openssl req -new -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 -subj /CN=bb-dev-engine-ca -keyout issuer/ca.key -out server/ca.pem -addext basicConstraints=critical,CA:TRUE -addext keyUsage=critical,keyCertSign,cRLSign
    openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -subj /CN=bb-engine -keyout server/server-key.pem |
      openssl x509 -req -CA server/ca.pem -CAkey issuer/ca.key -set_serial "0x$(openssl rand -hex 16)" -days 730 -out server/server.pem -extfile <(printf 'subjectAltName=DNS:bb-engine,IP:127.0.0.1\nextendedKeyUsage=serverAuth\nbasicConstraints=critical,CA:FALSE\n')
    openssl verify -purpose sslserver -CAfile server/ca.pem server/server.pem
    ;;
  client)
    box=$(docker ps -q --filter label=bbbox.box=REPLACE_BOX_ID --filter 'name=^/bbbox-REPLACE_BOX_ID(-[0-9a-f]{8})?$')
    test "${#box}" = 12
    cli=(docker exec -u box "$box")
    ! "${cli[@]}" docker context inspect dev-engine >/dev/null 2>&1 || { echo 'dev-engine already exists' >&2; exit 1; }
    dir=$("${cli[@]}" mktemp -d)
    [[ $dir =~ ^/tmp/tmp\.[a-zA-Z0-9]+$ ]]
    trap '"${cli[@]}" rm -f "$dir/key.pem" "$dir/cert.pem" "$dir/ca.pem"; "${cli[@]}" rmdir "$dir"' EXIT
    put() { docker exec -i -u box "$box" sh -c 'umask 077; cat > "$1"' sh "$dir/$1"; }
    put ca.pem <server/ca.pem
    "${cli[@]}" openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -subj /CN=dev-box -keyout "$dir/key.pem" |
      openssl x509 -req -CA server/ca.pem -CAkey issuer/ca.key -set_serial "0x$(openssl rand -hex 16)" -days 365 -extfile <(printf 'extendedKeyUsage=clientAuth\nbasicConstraints=critical,CA:FALSE\n') |
      put cert.pem
    "${cli[@]}" docker context create dev-engine --docker "host=tcp://bb-engine:2376,ca=$dir/ca.pem,cert=$dir/cert.pem,key=$dir/key.pem"
    ;;
  *) echo 'Usage: bash certs.sh init|client' >&2; exit 2 ;;
esac
