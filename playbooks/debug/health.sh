#!/usr/bin/env bash
# debug health: the host's watch (docs/STANDARD.md §7.11); playbook.json says what it takes.
set -euo pipefail
# shellcheck source=_lib.sh
source "$(dirname "$0")/_lib.sh"
dbg_watch
