# shellcheck shell=bash
# What the group's actions share: lib/, the flags (each action takes only
# those its own @flags lists: flag_ok), and the connection. Each action sets
# ACTION, sources this file, then does its one thing.
# shellcheck source=../../../lib/common.sh
source "${HOMELAB_LIB:-$(cd "$(dirname "$0")/../../.." && pwd)/lib}/common.sh"

# shellcheck disable=SC2034  # TARGET_* are read by choose_ssh_target
while [ $# -gt 0 ]; do
  flag_ok "$1" || usage_error "unknown argument: $1 (try --help)"
  case "$1" in
    --host) need_value "$@"; shift; TARGET_HOST=$1 ;;
    --port) need_value "$@"; shift; TARGET_PORT=$1 ;;
    --user) need_value "$@"; shift; TARGET_USER=$1 ;;
    --ssh-alias) need_value "$@"; shift; TARGET_ALIAS=$1 ;;
    --yes|-y) export HOMELAB_ASSUME_YES=1 ;;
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
