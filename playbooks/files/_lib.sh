# shellcheck shell=bash
# shellcheck disable=SC2034  # WHERE and the helpers are the actions'
# What the files actions share (docs/STANDARD.md §7.13): lib/, the
# connection (the host's TARGET_* settings; inside a context every remote
# command goes through H9G_INNER), and this machine's side, lib/xfer.py. A
# path on this machine is the input as h9g mounted it (container mode); its
# H9G_LOCAL_* twin is the path as you gave it, for messages and plans.
LIB=${HOMELAB_LIB:-$(cd "$(dirname "$0")/../.." && pwd)/lib}
# shellcheck source=../../lib/common.sh
source "$LIB/common.sh"
# shellcheck source=../../lib/h9g.sh
source "$LIB/h9g.sh"

choose_ssh_target "host" "" "22" "root"
WHERE="${SSH_DEST}${H9G_CONTEXT:+ $H9G_CONTEXT}"
XFER=(python3 "$LIB/xfer.py")

# q WORD -> WORD quoted for the remote sh
q() { sh_quote "$1"; }

# remote_kind PATH -> "file SIZE", "dir KIB", "none" (its folder is there),
# "noparent" or "other"; dies when it can't ask
remote_kind() {
  local p; p=$(q "$1")
  ssh_run "if [ -d $p ]; then echo dir \$(du -sk $p 2>/dev/null | cut -f1); elif [ -f $p ]; then echo file \$(wc -c < $p); \
elif [ -e $p ] || [ -L $p ]; then echo other; elif [ -d \"\$(dirname $p)\" ]; then echo none; else echo noparent; fi" \
    || die "can't reach $WHERE"
}

# human BYTES -> 12.5 MiB
human() { awk -v n="$1" 'BEGIN { split("B KiB MiB GiB TiB", u); i = 1; while (n >= 1024 && i < 5) { n /= 1024; i++ }
  if (i == 1) printf "%d B", n; else printf "%.1f %s", n, u[i] }'; }
