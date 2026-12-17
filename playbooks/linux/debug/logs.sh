#!/usr/bin/env bash
# @name: System log
# @description: System log: errors since boot, one service, recent lines, or follow
# @flags: [--host HOST [--port N] [--user U] | --ssh-alias NAME] [--mode errors|unit|recent|follow] [--unit NAME] [--lines N] [--follow]
# @asks: mode unit lines
# @order: 30
#
# System log: errors since boot, one service, recent lines, or follow. Read-only.
#
# --mode errors|unit|recent|follow (--follow is --mode follow), --unit for one
# service, --lines how many (up to 5000).

set -euo pipefail
# shellcheck source=/dev/null
source "$(dirname "$0")/_lib.sh"
dbg_flags "lines unit mode follow" "$@"
connect
dbg_logs
