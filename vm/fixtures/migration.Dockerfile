FROM bb-test/worker:1
# Match worker/Dockerfile. The policy needs a traversable parent even when
# the deployment stages its build context under umask 077.
RUN --mount=type=bind,target=/mnt/fixture \
    install -D -m 0644 /mnt/fixture/requirements.toml /etc/codex/requirements.toml \
 && install -m 0644 /mnt/fixture/codex_guard.py /etc/codex/guard.py \
 && runuser -u box -- /usr/bin/python3 -I /etc/codex/guard.py inspect >/dev/null \
 && mv /usr/local/sbin/bb-box-start /usr/local/sbin/bb-box-start.upstream \
 && install -m 0755 /mnt/fixture/migration-start.sh /usr/local/sbin/bb-box-start
LABEL bb-docker.vm-fixture="migration"
