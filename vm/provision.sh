#!/bin/bash
# Runs as root only inside the disposable Debian guest.
set -euo pipefail
case ${1:-fast} in
    fast) manage_worker=0 ;;
    full) manage_worker=1 ;;
    *) exit 2 ;;
esac
test "$(cat /etc/bb-docker-test)" = bb-docker-test-v1
test "$(id -u bbtest)" = 1000
arch=$(dpkg --print-architecture)
case "$arch" in amd64|arm64) ;; *) echo "Unsupported guest: $arch" >&2; exit 1 ;; esac
test "$(cat /sys/module/apparmor/parameters/enabled)" = Y
test -c /dev/net/tun
if ! command -v docker >/dev/null; then
    export DEBIAN_FRONTEND=noninteractive
    install -d -m 0755 /etc/apt/keyrings /etc/docker
    curl -fsSL --retry 3 https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
    echo '1500c1f56fa9e26b9b8f42452a553675796ade0807cdce11975eb98170b3a570  /etc/apt/keyrings/docker.asc' | sha256sum -c
    chmod 0644 /etc/apt/keyrings/docker.asc
    echo "deb [arch=$arch signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian bookworm stable" > /etc/apt/sources.list.d/docker.list
    echo '{"features":{"containerd-snapshotter":false}}' > /etc/docker/daemon.json
    apt-get -o Acquire::Retries=3 update -qq
    version=5:29.6.2-1~debian.12~bookworm
    apt-get -o Acquire::Retries=3 install -y --no-install-recommends apparmor openssl python3 \
        docker-ce="$version" docker-ce-cli="$version" containerd.io docker-buildx-plugin=0.33.0-1~debian.12~bookworm \
        docker-compose-plugin=5.1.3-1~debian.12~bookworm
fi
usermod -aG docker bbtest
systemctl enable --now docker
install -d -m 0700 -o bbtest -g bbtest /srv/bb /srv/bb/{data,config,engine}
docker info --format '{{.ServerVersion}} {{.CgroupVersion}} {{.Driver}} {{json .SecurityOptions}}'
docker compose version
if ! test -f /srv/bb/config/bb.env; then
    umask 077
    printf '%s\n' 'BB_APP_URL=http://bb.local:38886' 'BB_MEMORY=1536m' > /srv/bb/config/bb.env
fi
sed -i -E '/^[[:space:]]*BB_MANAGE_WORKER[[:space:]]*=/d' /srv/bb/config/bb.env
sed -i -E 's/^[[:space:]]*BB_MEMORY[[:space:]]*=.*/BB_MEMORY=1536m/' /srv/bb/config/bb.env
printf 'BB_MANAGE_WORKER=%s\n' "$manage_worker" >> /srv/bb/config/bb.env
if [[ $manage_worker == 1 ]]; then
    sed -i -E '/^[[:space:]]*BB_WORKER_RESERVE_MIB[[:space:]]*=/d' /srv/bb/config/bb.env
    printf '%s\n' 'BB_WORKER_RESERVE_MIB=1024' >> /srv/bb/config/bb.env
fi
chown bbtest:bbtest /srv/bb/config/bb.env
chmod 0600 /srv/bb/config/bb.env
