#!/usr/bin/env bash
# debug pulse: playbook.json says what it is and takes.
set -euo pipefail
# shellcheck source=_lib.sh
source "$(dirname "$0")/_lib.sh"
dbg_pulse /
