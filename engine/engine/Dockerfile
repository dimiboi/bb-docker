FROM docker:29.6.2-dind-rootless@sha256:212a9e782c7119fd6a212beaab6b7665a29b663d894d0f6201710c89575ad0ae
USER root
RUN apk add --no-cache setpriv && setpriv --version
COPY --chmod=0555 runc /opt/engine/runc
COPY --chmod=0555 start /opt/engine/start
ENV PATH="/opt/engine:${PATH}" HOME=/home/rootless XDG_RUNTIME_DIR=/run/user/1000 DOCKER_TLS_CERTDIR="" DOCKER_HOST=unix:///run/user/1000/docker.sock
ENTRYPOINT ["/opt/engine/start"]
