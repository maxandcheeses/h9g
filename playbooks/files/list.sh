#!/usr/bin/env bash
# files list: what is in a folder there (ls -la); read-only.
set -euo pipefail
# shellcheck source=_lib.sh
source "$(dirname "$0")/_lib.sh"
path=${H9G_IN_PATH:-}
step "Listing ${path:-the home folder} on $WHERE"
ssh_run "ls -la ${path:+-- $(q "$path")}"
