#!/usr/bin/env bash
# example remove: the item is the row it runs on ($H9G_TARGET). In the plan
# phase it only says what it would run; h9g asks, then runs the apply phase.
set -euo pipefail
# shellcheck source=_lib.sh
source "$(dirname "$0")/_lib.sh"
name=$H9G_TARGET
case "$name" in example-*) ;; *) usage_error "not an example item: $name" ;; esac
cmd="rm -rf /tmp/$(sh_quote "$name")"
if h9g_planning; then
  h9g_plan "$cmd"
  exit 0
fi
step "Removing $name on ${SSH_DEST}"
ssh_run "$cmd"
ok "removed $name"
