#!/usr/bin/env bash
# @name: Shell
# @description: Interactive SSH shell on any host
# @kind: shell
# @flags: [--host HOST [--port N] [--user U] | --ssh-alias NAME]
# @tags: ssh, shell, terminal, console
# @order: 1
# @interrupt: passthrough
#
# Asks which host (a host from a list, or an ssh
# config alias), then opens a login shell there. Ctrl-C goes to the remote
# shell; leave with `exit` or Ctrl-D.

set -euo pipefail
# shellcheck source=../../lib/common.sh
source "${HOMELAB_LIB:-$(cd "$(dirname "$0")/../.." && pwd)/lib}/common.sh"

# shellcheck disable=SC2034  # TARGET_* are read by choose_ssh_target
while [ $# -gt 0 ]; do
  case "$1" in
    --host) need_value "$@"; shift; TARGET_HOST=$1 ;;
    --port) need_value "$@"; shift; TARGET_PORT=$1 ;;
    --user) need_value "$@"; shift; TARGET_USER=$1 ;;
    --ssh-alias) need_value "$@"; shift; TARGET_ALIAS=$1 ;;
    -h|--help) show_help "$0"; exit 0 ;;
    *) usage_error "unknown argument: $1 (try --help)" ;;
  esac
  shift
done
require_cmd ssh
[ -t 0 ] || die "an interactive shell needs a terminal"

choose_ssh_target "host" "" "22" "root"
info "connecting to ${SSH_DEST}${SSH_PORT:+ port $SSH_PORT} (exit or Ctrl-D to come back)"
ssh_shell
