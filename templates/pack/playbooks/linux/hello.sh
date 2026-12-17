#!/usr/bin/env bash
# @name: Hello from a pack
# @description: Example pack script; shows what a pack script can see
# @kind: script
# @tags: example
set -euo pipefail
source "$HOMELAB_LIB/common.sh"
case "${1:-}" in -h|--help) echo "Prints what a pack playbook can see."; exit 0 ;; esac

step "Hello from pack $HOMELAB_PACK"
info "pack root: $HOMELAB_PACK_ROOT (read-only)"
info "host:      ${TARGET_ALIAS:-${TARGET_HOST:-<not declared in homelab-pack.json env>}}"
ok "done"
