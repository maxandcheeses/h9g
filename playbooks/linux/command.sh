#!/usr/bin/env bash
# @name: Run a command
# @description: Run one command on a host over SSH and show its output (h9g <host> -- COMMAND)
# @kind: command
# @hidden: true
# @flags: [--host HOST [--port N] [--user U] | --ssh-alias NAME] -- COMMAND...
# @tags: ssh, command, run, remote
# @interrupt: passthrough
#
# Runs the command given after -- on the host, with a terminal when there is
# one so interactive programs work. It runs exactly what you type: nothing is
# added or checked, so it can change things. `h9g <host> -- COMMAND`
# uses it (hidden: for an interactive session use shell).

set -euo pipefail
# shellcheck source=../../lib/common.sh
source "${HOMELAB_LIB:-$(cd "$(dirname "$0")/../.." && pwd)/lib}/common.sh"

CMD=()
# shellcheck disable=SC2034  # TARGET_* are read by choose_ssh_target
while [ $# -gt 0 ]; do
  case "$1" in
    --host) need_value "$@"; shift; TARGET_HOST=$1 ;;
    --port) need_value "$@"; shift; TARGET_PORT=$1 ;;
    --user) need_value "$@"; shift; TARGET_USER=$1 ;;
    --ssh-alias) need_value "$@"; shift; TARGET_ALIAS=$1 ;;
    --) shift; CMD=("$@"); break ;;
    -h|--help) show_help "$0"; exit 0 ;;
    *) usage_error "unknown argument: $1 (put the command after --; try --help)" ;;
  esac
  shift
done
require_cmd ssh

[ ${#CMD[@]} -gt 0 ] || usage_error "no command given: h9g <host> -- COMMAND (or shell, for a session)"
choose_ssh_target "host" "" "22" "root"
# The words go to the remote shell as one command line, as with plain ssh.
# homelab-lint: allow int-trap (Ctrl-C belongs to the remote command; ssh -t passes it on)
trap ':' INT
if [ -t 0 ] && [ -t 1 ]; then
  ssh -t -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new ${SSH_PORT:+-p "$SSH_PORT"} "$SSH_DEST" "${CMD[*]}"
else
  ssh_run "${CMD[*]}"
fi
