#!/usr/bin/env bash
# @name: {{NAME}}
# @description: What this playbook does, in one line
# @kind: script
# @flags: [--host HOST [--port N] [--user U] | --ssh-alias NAME]
# @tags:
#
# A playbook template: copy it to playbooks/<page>/<name>.sh. One playbook
# does one thing; several related things are a group (templates/group/:
# one file per action, docs/STANDARD.md §2.1). Asks which machine; every
# question has a flag, so it also runs unattended. Read-only: a playbook
# that changes things confirms first and takes --yes (then add it to @flags).
# Rules: docs/STANDARD.md; check with `python3 -m homelab_cli.lint`.

# Header keys (docs/STANDARD.md, "Playbook file"):
#   name, description  shown by help and the live view's playbooks
#   kind               what sort of playbook: script, chain, shell, ...
#   flags              every flag; the live view builds its form from them
#   asks               (optional) the flags its form asks, `name:new size`
#   settings, mounts   (in a pack) the settings and mounts it gets (docs/PACKS.md)
#   tags               comma-separated words the live view's / filter matches
# Settings come from config/*.env as variables; never hard-code hosts or IPs.

set -euo pipefail
# shellcheck source=../../lib/common.sh
source "${HOMELAB_LIB:-$(cd "$(dirname "$0")/../.." && pwd)/lib}/common.sh"

# shellcheck disable=SC2034  # TARGET_* are read by choose_ssh_target
while [ $# -gt 0 ]; do
  case "$1" in
    --host) need_value "$@"; shift; TARGET_HOST=$1 ;;
    --port) need_value "$@"; shift; TARGET_PORT=$1 ;;
    --user) need_value "$@"; shift; TARGET_USER=$1 ;;
    --ssh-alias) need_value "$@"; shift; TARGET_ALIAS=$1 ;;
    -h|--help) show_help "$0"; exit 0 ;;
    *) usage_error "unknown argument: $1 (try --help)" ;;
  esac
  shift
done
require_cmd ssh

# Replace MY_HOST with a setting from config/local.env.example.
step "Target"
choose_ssh_target "machine" "${MY_HOST:-}" "22" "root"
info "using $SSH_DEST"
ssh_run uptime
