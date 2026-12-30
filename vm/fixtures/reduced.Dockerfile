ARG CONTROLLER_IMAGE
FROM docker:29.6.2-cli@sha256:be132a9f282288de4afaf63379dff75711fda0147c6b72a9df44e51841402144 AS cli
FROM ${CONTROLLER_IMAGE}
USER root
WORKDIR /
RUN groupmod -n box node && usermod -l box -m -d /home/box node \
    && apt-get update && apt-get install -y --no-install-recommends bubblewrap socat sudo dbus-bin python3 \
    && ln -s /usr/local/bin/docker /usr/bin/docker
ENV HOME=/home/box
COPY --from=cli /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose
COPY --chmod=0755 start /usr/local/sbin/bb-box-start
COPY --chmod=0755 fork-hold /usr/local/libexec/bb-box/fork-hold
LABEL bbbox.image-version="1" bbbox.fork-hold="1"
CMD ["/usr/local/sbin/bb-box-start"]
