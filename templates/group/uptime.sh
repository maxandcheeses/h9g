#!/usr/bin/env bash
# @name: Uptime
# @description: How long the machine has been up, and its load (read-only)
# @flags: [--host HOST [--port N] [--user U] | --ssh-alias NAME]
# @order: 10
#
# Shows uptime and load. Read-only: the group's @default.

set -euo pipefail
# shellcheck disable=SC2034  # for _lib.sh and its helpers
ACTION='uptime'
# shellcheck source=/dev/null
source "$(dirname "$0")/_lib.sh"
ssh_run uptime
