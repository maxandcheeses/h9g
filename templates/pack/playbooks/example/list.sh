#!/usr/bin/env bash
# example list: one ::h9g row per item, in the resource's column order (read-only).
set -euo pipefail
# shellcheck source=_lib.sh
source "$(dirname "$0")/_lib.sh"
ssh_run "du -sk /tmp/example-* 2>/dev/null" | while read -r size path; do
  h9g_row "${path##*/}" "${size}K"
done
