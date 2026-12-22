#!/usr/bin/env bash
# updates check: exits 0 when the host has apt, dnf or apk (_lib.sh refuses
# otherwise), and isn't Home Assistant's SSH add-on (its apk packages are the
# add-on's own: Home Assistant's updates are the home-assistant pack's
# ha-updates); read-only.
set -euo pipefail
# shellcheck source=_lib.sh
source "$(dirname "$0")/_lib.sh"
ha=$(ssh_run "command -v ha >/dev/null 2>&1 && [ -d /data ] && [ -f /etc/alpine-release ] && echo ha-addon" 2>/dev/null || true)
if [ "$ha" = ha-addon ]; then
  h9g_refuse "${SSH_DEST} is Home Assistant's SSH add-on: its updates are ha-updates'"
fi
echo "${SSH_DEST} has $MANAGER"
