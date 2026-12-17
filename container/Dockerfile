# Runtime for every playbook. Built locally by the
# CLI on first use; it rebuilds by itself when this folder changes.
# Add tools your scripts need to the apk line.
FROM alpine:3.20

RUN apk add --no-cache \
      bash coreutils findutils grep sed gawk \
      ca-certificates curl jq git python3 \
      openssh-client iputils bind-tools netcat-openbsd \
      tzdata vim nano

COPY entrypoint.sh /usr/local/bin/homelab-entrypoint
RUN chmod 0755 /usr/local/bin/homelab-entrypoint

WORKDIR /homelab
ENTRYPOINT ["/usr/local/bin/homelab-entrypoint"]
