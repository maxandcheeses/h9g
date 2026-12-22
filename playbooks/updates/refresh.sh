#!/usr/bin/env bash
# updates refresh: fetches the package lists; installs nothing.
set -euo pipefail
# shellcheck source=_lib.sh
source "$(dirname "$0")/_lib.sh"
case "$MANAGER" in
  apt) cmd="${SUDO}apt-get update -q" ;;
  dnf) cmd="${SUDO}dnf -q makecache" ;;
  apk) cmd="${SUDO}apk update -q" ;;
esac
note=$(pve_repo_note)
if h9g_planning; then
  [ -z "$note" ] || echo "Note: $note"
  h9g_plan "$cmd"
  exit 0
fi
step "Refreshing the package lists on ${SSH_DEST}"
ssh_run "$cmd"
ok "package lists refreshed: updates list shows what is pending"
