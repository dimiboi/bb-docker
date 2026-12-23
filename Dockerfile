FROM docker:29.6.2-cli AS dockercli
FROM node:24-bookworm
ARG BB_VERSION=0.52.0
RUN npm install -g "bb-app@${BB_VERSION}" \
    && mkdir -p /home/node/projects /home/node/.local/bin \
    && chown -R node:node /home/node
COPY --chmod=755 entrypoint.sh /usr/local/bin/start-bb
COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=dockercli /usr/local/libexec/docker/cli-plugins/docker-buildx /usr/local/libexec/docker/cli-plugins/docker-buildx
USER node
ENV HOME=/home/node
WORKDIR /home/node
CMD ["bb-server", "--server-bind-host", "0.0.0.0", "--server-port", "38886"]
