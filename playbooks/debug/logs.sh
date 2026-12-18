#!/usr/bin/env bash
# debug logs: playbook.json says what it is and takes.
set -euo pipefail
# shellcheck source=_lib.sh
source "$(dirname "$0")/_lib.sh"
[ "$DBG_LOG_MODE" != unit ] || [ -n "$DBG_UNIT" ] || h9g_refuse "--mode unit needs --unit NAME"
dbg_logs
