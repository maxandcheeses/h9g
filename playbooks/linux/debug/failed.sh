#!/usr/bin/env bash
# @name: Failed services
# @description: Failed systemd units
# @flags: [--host HOST [--port N] [--user U] | --ssh-alias NAME]
# @order: 40
#
# Failed systemd units. Read-only.

set -euo pipefail
# shellcheck source=/dev/null
source "$(dirname "$0")/_lib.sh"
dbg_flags "" "$@"
connect
dbg_failed
