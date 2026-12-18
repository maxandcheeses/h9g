# shellcheck shell=bash
# shellcheck disable=SC2034  # MANAGER and SUDO are read by the actions
# What the updates actions share: lib/, the connection (the host's TARGET_*
# settings), and which package manager the host has (MANAGER: apt, dnf or
# apk; SUDO: "sudo -n " when not root). Reading never changes anything.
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
printf '%s %s\n' "$m" "$s"
REMOTE
) || die "can't reach ${SSH_DEST}"
MANAGER=${probe%% *}
SUDO=''
[ "${probe#* }" = root ] || SUDO='sudo -n '
[ "$MANAGER" != none ] || h9g_refuse "${SSH_DEST} has no apt, dnf or apk: updates there come from its platform"
