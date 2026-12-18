#!/usr/bin/env bash
# command run: H9G_IN_COMMAND on the host, as one command line (as with
# plain ssh). h9g <host> -- WORDS gives it; for a session use shell.
set -euo pipefail
# shellcheck source=../../lib/common.sh
source "${HOMELAB_LIB:-$(cd "$(dirname "$0")/../.." && pwd)/lib}/common.sh"
require_cmd ssh
choose_ssh_target "host" "" "22" "root"
# homelab-lint: allow int-trap (Ctrl-C belongs to the remote command; ssh -t passes it on)
trap ':' INT
if [ -t 0 ] && [ -t 1 ]; then
  ssh_cmd -t -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new ${SSH_PORT:+-p "$SSH_PORT"} "$SSH_DEST" "$(_ssh_inner_tty "$H9G_IN_COMMAND")"
else
  ssh_run "$H9G_IN_COMMAND"
fi
