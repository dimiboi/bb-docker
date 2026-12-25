FROM bb-test/worker:1
COPY codex_guard.py /etc/codex/guard.py
COPY requirements.toml /etc/codex/requirements.toml
RUN mv /usr/local/sbin/bb-box-start /usr/local/sbin/bb-box-start.upstream
COPY --chmod=0755 migration-start.sh /usr/local/sbin/bb-box-start
LABEL bb-docker.vm-fixture="migration"
