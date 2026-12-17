#!/usr/bin/env bash
# @name: Overview
# @description: OS, uptime, memory, disks
# @flags: [--host HOST [--port N] [--user U] | --ssh-alias NAME]
# @order: 10
#
# OS, uptime, memory, disks. Read-only.

set -euo pipefail
# shellcheck source=/dev/null
source "$(dirname "$0")/_lib.sh"
dbg_flags "" "$@"
connect
dbg_overview
