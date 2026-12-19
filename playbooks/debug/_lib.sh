# shellcheck shell=bash
# shellcheck disable=SC2034  # DBG_* are read by lib/debug.sh
# What the debug actions share: lib/, their inputs as lib/debug.sh's
# DBG_* values, and the connection (the host's TARGET_* settings). Every
# action only reads: nothing restarts, writes, or wakes sleeping disks.
LIB=${HOMELAB_LIB:-$(cd "$(dirname "$0")/../.." && pwd)/lib}
# shellcheck source=../../lib/common.sh
source "$LIB/common.sh"
# shellcheck source=../../lib/debug.sh
source "$LIB/debug.sh"
# shellcheck source=../../lib/h9g.sh
source "$LIB/h9g.sh"

DBG_LINES=${H9G_IN_LINES:-50}
DBG_UNIT=${H9G_IN_UNIT:-}
DBG_LOG_MODE=${H9G_IN_MODE:-}
DBG_DMESG=${H9G_IN_DMESG:-}
DBG_SINCE=${H9G_IN_SINCE:-}
DBG_TIMESTAMPS=${H9G_IN_TIMESTAMPS:-0}
DBG_PREVIOUS=${H9G_IN_PREVIOUS:-0}
dbg_connect "host" "" "22" "root"
