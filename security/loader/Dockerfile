FROM debian:bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends apparmor \
    && rm -rf /var/lib/apt/lists/*

COPY policy /policy
COPY entrypoint.sh /entrypoint.sh
RUN chmod 0555 /entrypoint.sh

ENTRYPOINT ["/entrypoint.sh"]
