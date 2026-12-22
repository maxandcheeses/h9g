#!/usr/bin/env bash
# updates upgrade: every pending package, or the ones in H9G_IN_PACKAGE
# (names, checked by h9g; one per line).
set -euo pipefail
# shellcheck source=_lib.sh
source "$(dirname "$0")/_lib.sh"
pkgs=$(printf '%s' "${H9G_IN_PACKAGE:-}" | tr '\n' ' ' | sed 's/ *$//')
case "$MANAGER:${pkgs:+some}" in
  apt:)     if [ "$PVE" = 1 ]; then   # Proxmox VE: never plain upgrade (it can hold back what a release needs)
              cmd="${SUDO}env DEBIAN_FRONTEND=noninteractive apt-get -y -q dist-upgrade"
            else
              cmd="${SUDO}env DEBIAN_FRONTEND=noninteractive apt-get -y -q upgrade"
            fi ;;
  apt:some) cmd="${SUDO}env DEBIAN_FRONTEND=noninteractive apt-get -y -q install --only-upgrade $pkgs" ;;
  dnf:*)    cmd="${SUDO}dnf -y -q upgrade${pkgs:+ $pkgs}" ;;
  apk:*)    cmd="${SUDO}apk upgrade -q${pkgs:+ $pkgs}" ;;
esac
if h9g_planning; then
  case "$MANAGER" in
    apt) count=$(ssh_run "apt list --upgradable 2>/dev/null | grep -c 'upgradable from' || true") ;;
    dnf) count=$(ssh_run "dnf -q -C check-update 2>/dev/null | grep -c '^[^ ]*\.[^ ]* ' || true") ;;
    apk) count=$(ssh_run "apk version -l '<' 2>/dev/null | grep -c ' < ' || true") ;;
  esac
  [ -n "$pkgs" ] || [ "${count:-0}" != 0 ] || h9g_nothing "No pending updates on ${SSH_DEST} (refresh fetches new package lists)."
  echo "${pkgs:-$count package(s)} on ${SSH_DEST}$([ "$PVE" != 1 ] || [ -n "$pkgs" ] || echo ' (Proxmox VE: a dist-upgrade, as Proxmox requires)')"
  echo "It never reboots: updates reboot does, after its own confirm."
  h9g_plan "$cmd"
  exit 0
fi
step "Upgrading on ${SSH_DEST}"
h9g_progress 1 2 upgrading
ssh_run "$cmd"
h9g_progress 2 2 finished
ok "upgraded"
if ssh_run "[ -f /var/run/reboot-required ]" 2>/dev/null; then warn "${SSH_DEST} needs a reboot (/var/run/reboot-required)"; fi
