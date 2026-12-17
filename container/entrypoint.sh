#!/bin/sh
# Prepares the container, then runs the requested command.
#
# SSH: a host folder mounted at /run/host-ssh (config/container.json mounts
# ~/.ssh there by default) is copied into /root/.ssh with the ownership and
# permissions ssh insists on. Only regular files at the top level are copied
# (no agent sockets). The copy lives only as long as the container, so
# known_hosts additions are not written back to the host.
set -e

if [ -d /run/host-ssh ]; then
  mkdir -p /root/.ssh
  chmod 700 /root/.ssh
  find /run/host-ssh -maxdepth 1 -type f -exec cp {} /root/.ssh/ \;
  find /root/.ssh -type f -exec chmod 600 {} \;
  if [ -f /root/.ssh/config ]; then
    # Tolerate macOS-only options in a config copied from a Mac.
    { echo "IgnoreUnknown UseKeychain,AddKeysToAgent"; cat /root/.ssh/config; } > /root/.ssh/config.tmp
    mv /root/.ssh/config.tmp /root/.ssh/config
  fi
fi

exec "$@"
