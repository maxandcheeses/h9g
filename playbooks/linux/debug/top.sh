#!/usr/bin/env bash
# @name: Top processes
# @description: Top processes by CPU and memory
# @flags: [--host HOST [--port N] [--user U] | --ssh-alias NAME]
# @order: 50
#
# Top processes by CPU and memory. Read-only.

set -euo pipefail
# shellcheck source=/dev/null
source "$(dirname "$0")/_lib.sh"
dbg_flags "" "$@"
connect
dbg_top
