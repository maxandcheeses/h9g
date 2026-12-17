#!/usr/bin/env bash
# @name: Kernel messages
# @description: Kernel messages (dmesg): errors and warnings, or all
# @flags: [--host HOST [--port N] [--user U] | --ssh-alias NAME] [--dmesg errors|all]
# @asks: dmesg
# @order: 20
#
# Kernel messages (dmesg): errors and warnings, or all. Read-only.
#
# --dmesg errors (default) or all.

set -euo pipefail
# shellcheck source=/dev/null
source "$(dirname "$0")/_lib.sh"
dbg_flags "dmesg" "$@"
connect
dbg_dmesg
