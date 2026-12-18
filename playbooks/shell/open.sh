#!/usr/bin/env bash
# shell open: a login shell on the host (its TARGET_* settings).
set -euo pipefail
# shellcheck source=../../lib/common.sh
source "${HOMELAB_LIB:-$(cd "$(dirname "$0")/../.." && pwd)/lib}/common.sh"
require_cmd ssh
[ -t 0 ] || die "an interactive shell needs a terminal"
choose_ssh_target "host" "" "22" "root"
info "connecting to ${SSH_DEST}${SSH_PORT:+ port $SSH_PORT} (exit or Ctrl-D to come back)"
ssh_shell
