FROM bb-test/worker:1
# Match the worker image even when the deployment stages files under umask 077.
COPY --chmod=0644 codex_guard.py /etc/codex/guard.py
COPY --chmod=0644 requirements.toml /etc/codex/requirements.toml
RUN mv /usr/local/sbin/bb-box-start /usr/local/sbin/bb-box-start.upstream
COPY --chmod=0755 migration-start.sh /usr/local/sbin/bb-box-start
LABEL bb-docker.vm-fixture="migration"
