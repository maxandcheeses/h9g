#!/usr/bin/env bash
# updates reboot: restarts it, after its own confirm (docs/STANDARD.md §7.5:
# an upgrade never reboots on its own). The connection drops as it goes down.
set -euo pipefail
# shellcheck source=_lib.sh
source "$(dirname "$0")/_lib.sh"
cmd="${SUDO}sh -c 'if command -v systemctl >/dev/null 2>&1; then systemctl reboot; else reboot; fi'"
if h9g_planning; then
  why=$(ssh_run "[ ! -f /var/run/reboot-required ] || echo 'it says it needs one (/var/run/reboot-required)'" 2>/dev/null || true)
  echo "Reboot ${SSH_DEST}${H9G_CONTEXT:+ ($H9G_CONTEXT)}${why:+: $why}"
  [ "$PVE" != 1 ] || [ -n "${H9G_CONTEXT:-}" ] || echo "It is a Proxmox VE host: its guests shut down and start again as their start-at-boot settings say."
  h9g_plan "$cmd"
  exit 0
fi
step "Rebooting ${SSH_DEST}"
ssh_run "$cmd" || true      # its connection ends as it goes down
ok "reboot started: it answers again in a minute or so"
