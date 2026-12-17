# shellcheck shell=bash
# The Linux debug actions' shared start: lib/, and how they connect.
LIB=${HOMELAB_LIB:-$(cd "$(dirname "$0")/../../.." && pwd)/lib}
# shellcheck source=../../../lib/common.sh
source "$LIB/common.sh"
# shellcheck source=../../../lib/debug.sh
source "$LIB/debug.sh"

# connect -> the target (asked, or from the flags), checked with ssh.
connect() {
  dbg_connect "host" "" "22" "root"
}
