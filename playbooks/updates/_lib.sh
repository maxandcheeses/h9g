# shellcheck shell=bash
# shellcheck disable=SC2034  # MANAGER, SUDO and PVE are read by the actions
# What the updates actions share: lib/, the connection (the host's TARGET_*
# settings), and which package manager the host has (MANAGER: apt, dnf or
# apk; SUDO: "sudo -n " when not root; PVE: 1 on Proxmox VE, whose apt
# upgrades are dist-upgrades, docs/STANDARD.md §7.5). Reading never changes anything.
LIB=${HOMELAB_LIB:-$(cd "$(dirname "$0")/../.." && pwd)/lib}
# shellcheck source=../../lib/common.sh
source "$LIB/common.sh"
# shellcheck source=../../lib/h9g.sh
source "$LIB/h9g.sh"

choose_ssh_target "host" "" "22" "root"
probe=$(ssh_script <<'REMOTE'
if command -v apt-get >/dev/null 2>&1; then m=apt
elif command -v dnf >/dev/null 2>&1; then m=dnf
elif command -v apk >/dev/null 2>&1; then m=apk
else m=none; fi
if [ "$(id -u)" = 0 ]; then s=root; else s=user; fi
if command -v pveversion >/dev/null 2>&1; then p=1; else p=0; fi
printf '%s %s %s\n' "$m" "$s" "$p"
REMOTE
) || die "can't reach ${SSH_DEST}"
read -r MANAGER who PVE <<<"$probe"
SUDO=''
[ "$who" = root ] || SUDO='sudo -n '
# The watch runs on every host (watches don't ask `check`): nothing to report where there's no manager.
[ "$MANAGER" != none ] || [ "${UPDATES_WATCH:-0}" != 1 ] || exit 0
[ "$MANAGER" != none ] || h9g_refuse "${SSH_DEST} has no apt, dnf or apk: updates there come from its platform"

# REBOOT_RE: packages whose new version only counts after a reboot (the REBOOT column).
REBOOT_RE='^(linux-image|linux-modules|linux-generic|linux-lts|linux-virt|linux-edge|linux-firmware|kernel|kernel-core|kernel-modules|proxmox-kernel|pve-kernel|systemd|libc6|glibc|dbus|microcode|intel-microcode|amd64-microcode)'

# pve_repo_note -> on Proxmox, a line naming the enterprise repository when
# it is on without an active subscription (apt-get update fails on it: 401).
pve_repo_note() {
  [ "$PVE" = 1 ] || return 0
  ssh_run "f=\$(grep -ls '^[^#]*enterprise.proxmox.com' /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources 2>/dev/null | head -n 1)
    [ -n \"\$f\" ] || exit 0
    pvesubscription get 2>/dev/null | grep -q 'status: [Aa]ctive' && exit 0
    echo \"\$f uses Proxmox's enterprise repository without an active subscription: fetching it fails (401) until it is switched to no-subscription or turned off\"" 2>/dev/null || true
}
