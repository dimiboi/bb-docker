# Appended to the pinned BB Box Dockerfile by build.sh.
FROM linux AS worker
ARG BB_BOX_REVISION
ARG BB_BOX_VERSION
ARG IMAGE_SOURCES_SHA256
ARG TARGETARCH
LABEL org.opencontainers.image.base.name="https://github.com/ahkohd/bb-box" \
      io.getbb.worker.bb-box-revision="${BB_BOX_REVISION}" \
      io.getbb.worker.bb-box-version="${BB_BOX_VERSION}" \
      io.getbb.worker.bb-box-archive-sha256="${IMAGE_SOURCES_SHA256}"

RUN --mount=type=bind,source=worker,target=/mnt/worker \
    bash /mnt/worker/chrome.sh "$TARGETARCH" \
 && bash /mnt/worker/fnm-node.sh "$TARGETARCH" \
 && bash /mnt/worker/openspec-skills.sh \
 && install -D -m 0644 /mnt/worker/codex-requirements.toml /etc/codex/requirements.toml \
 && install -m 0644 /mnt/worker/codex_guard.py /etc/codex/guard.py \
 && echo synthetic >/etc/bb-sandbox-canary \
 && install -d /etc/claude-code \
 && jq -s '.[0] * .[1]' /mnt/worker/candidate.json /mnt/worker/managed-settings.json >/etc/claude-code/managed-settings.json \
 && install -m 0755 /mnt/worker/claude-bb /mnt/worker/docker /usr/local/bin/ \
 && install -D -m 0755 /mnt/worker/link-tools.sh /usr/local/libexec/bb-worker/link-tools.sh \
 && mv /usr/local/sbin/bb-box-start /usr/local/sbin/bb-box-start.upstream \
 && install -m 0755 /mnt/worker/start /usr/local/sbin/bb-box-start

COPY bb-box.json /etc/bb-box/source.json
