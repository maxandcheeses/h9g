#!/usr/bin/env bash
# @name: Clean /tmp
# @description: Delete files in /tmp older than a week
# @flags: [--host HOST [--port N] [--user U] | --ssh-alias NAME] [--yes]
# @order: 20
#
# Deletes files in /tmp not changed for 7 days. Shows the command and asks
# first; unattended runs need --yes.

set -euo pipefail
# shellcheck disable=SC2034  # for _lib.sh and its helpers
ACTION='clean-tmp'
# shellcheck source=/dev/null
source "$(dirname "$0")/_lib.sh"
cmd="find /tmp -xdev -type f -mtime +7 -delete"
step "On ${SSH_DEST}: $cmd"
if ! confirm "Delete them?"; then info "Nothing changed (unattended runs need --yes)."; exit 1; fi
ssh_run "$cmd"
ok "done"
