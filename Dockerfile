FROM docker:29.6.2-cli@sha256:be132a9f282288de4afaf63379dff75711fda0147c6b72a9df44e51841402144 AS dockercli
FROM node:24-bookworm@sha256:94e2ee3f505eff24c7ce2b866a6df9285f9652c42c9beefd1070ec3effc13e1f
COPY controller/package*.json /opt/bb/
RUN cd /opt/bb && npm ci --omit=dev --no-audit --no-fund \
    && node -e "require('node:assert/strict').equal(require('./node_modules/bb-app/package.json').version, require('./package.json').dependencies['bb-app'])" \
    && for tool in bb bb-app bb-server bb-host-daemon; do ln -s "/opt/bb/node_modules/.bin/$tool" "/usr/local/bin/$tool"; done \
    && mkdir -p /home/node/projects /home/node/.local/bin \
    && chown -R node:node /home/node
COPY --chmod=755 entrypoint.sh /usr/local/bin/start-bb
COPY controller/bb-box.json /etc/bb-box/source.json
RUN --mount=type=bind,source=controller/bundle.sh,target=/tmp/bundle.sh \
    --mount=type=bind,source=scripts/box_pin.py,target=/tmp/box_pin.py \
    mkdir -p /opt/bb-box && sh /tmp/bundle.sh
RUN --mount=type=bind,source=controller/install-gh.sh,target=/tmp/install-gh.sh \
    sh /tmp/install-gh.sh /usr/local/bin
COPY --chmod=755 controller/write-gh-hosts /usr/local/bin/write-gh-hosts
COPY security/check-worker-home.cjs /etc/bb-box/
# Only managed browser workers need these exact namespace combinations.
# Keep the original policy for existing boxes and the development engine.
RUN --mount=type=bind,source=security/seccomp.json,target=/tmp/base.json \
    --mount=type=bind,source=security/browser-clone.json,target=/tmp/flags.json \
    mkdir -p /etc/bb-box && node -e '\
    const policy = require("/tmp/base.json"); \
    for (const flags of require("/tmp/flags.json")) \
      policy.syscalls.push({names:["clone"],action:"SCMP_ACT_ALLOW", \
        args:[{index:0,value:flags,op:"SCMP_CMP_EQ"}]}); \
    process.stdout.write(JSON.stringify(policy))' >/etc/bb-box/browser-seccomp.json
COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=dockercli /usr/local/libexec/docker/cli-plugins/docker-buildx /usr/local/libexec/docker/cli-plugins/docker-buildx
USER node
ENV HOME=/home/node
WORKDIR /home/node
CMD ["bb-server", "--server-bind-host", "0.0.0.0", "--server-port", "38886"]
