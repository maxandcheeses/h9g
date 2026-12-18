# shellcheck shell=bash
# Chains: a playbook that runs other playbooks from its own source in order
# (the core's playbooks/, or its own pack's), each step using what the
# earlier ones made (docs/STANDARD.md §7.9). A step runs in the chain's own
# process, so a pack's chain runs only that pack's playbooks, in its sandbox.
# Source it after lib/common.sh, then:
#
#   choose_ssh_target ...                  # the chain's host, asked once
#   chain_init
#   chain_step proxmox/create ct --hostname web
#   chain_step proxmox/ct-docker install --vmid {vmid}
#   for s in ${THEN[@]+"${THEN[@]}"}; do chain_then "$s"; done
#   chain_done
#
# - A step is a playbook id (page/name, or a bare name on the chain's page or
#   linux/) under $HOMELAB_PLAYBOOKS, and its arguments, passed as they are:
#   nothing is evaluated.
# - {key} in an argument is the value an earlier step reported with `result
#   KEY VALUE` (lib/common.sh); the latest wins. A key nobody reported stops
#   the chain before the step runs.
# - Every step runs on the chain's host (its --host/--port/--user or
#   --ssh-alias are added), unless the step names a target itself.
# - Each step keeps its own plan and confirm; --yes (HOMELAB_ASSUME_YES)
#   reaches every step. A step that fails or is declined stops the chain,
#   which then says which steps ran (they aren't undone) and which didn't.
#
# Written for bash 3.2.

CHAIN_DIR='' CHAIN_TARGET=() CHAIN_DONE=() CHAIN_N=0

# _chain_books -> HOMELAB_PLAYBOOKS: where steps are (set by h9g; the core's
# playbooks/ when a chain is run by hand).
_chain_books() {
  [ -n "${HOMELAB_PLAYBOOKS:-}" ] || HOMELAB_PLAYBOOKS=$(cd "${LIB:-$HOMELAB_LIB}/.." && pwd)/playbooks
}

chain_init() {
  _chain_books
  CHAIN_DIR=$(mktemp -d "${TMPDIR:-/tmp}/homelab-chain.XXXXXX") || die "can't make a temporary folder"
  : >"$CHAIN_DIR/results"
  trap 'rm -rf "$CHAIN_DIR"' EXIT
  case "$SSH_DEST" in
    *@*) CHAIN_TARGET=(--host "${SSH_DEST#*@}" --user "${SSH_DEST%%@*}") ;;
    *) if [ -n "$SSH_PORT" ]; then CHAIN_TARGET=(--host "$SSH_DEST"); else CHAIN_TARGET=(--ssh-alias "$SSH_DEST"); fi ;;
  esac
  [ -z "$SSH_PORT" ] || CHAIN_TARGET+=(--port "$SSH_PORT")
}

# chain_set KEY VALUE -> a value known before any step runs (the context:
# the host, the guest a chain runs on), used like a step's result.
chain_set() {
  [[ $1 =~ ^[a-z][a-z0-9-]*$ ]] || usage_error "--set: '$1' isn't a key (lowercase letters, digits, '-')"
  case "$2" in *$'\t'*|*$'\n'*) usage_error "--set $1: the value has a tab or a line break" ;; esac
  printf '%s\t%s\n' "$1" "$2" >>"$CHAIN_DIR/results"
}

# chain_get KEY -> the latest value a step reported for KEY (empty if none).
chain_get() {
  awk -F'\t' -v k="$1" '$1 == k { v = $2; found = 1 } END { if (found) print v }' "$CHAIN_DIR/results"
}

# chain_has KEY -> 0 when a step reported KEY.
chain_has() { awk -F'\t' -v k="$1" '$1 == k { f = 1 } END { exit !f }' "$CHAIN_DIR/results"; }

# chain_path ID -> the playbook file for ID (page/name, page/group/action or a
# bare name), or a group's folder (page/group: the step's words pick the
# action, _chain_action).
chain_path() {
  local id=$1 page f cands=()
  [[ $id =~ ^[a-z][a-z0-9_-]*(/[a-z][a-z0-9_-]*){0,2}$ ]] || return 1
  _chain_books
  case "$id" in
    */*) cands=("$id") ;;
    *) page=${HOMELAB_SCRIPT_ID:-}; page=${page#*:}; page=${page%%/*}   # pack:page/name
       [ -n "$page" ] || page=$(basename "$(cd "$(dirname "$0")" && pwd)")
       cands=("$page/$id" "linux/$id") ;;
  esac
  for id in "${cands[@]}"; do
    for f in "$HOMELAB_PLAYBOOKS/$id" "$HOMELAB_PLAYBOOKS/$id".*; do
      [ -f "$f" ] && [ -x "$f" ] && { printf '%s\n' "$f"; return 0; }
    done
    [ -d "$HOMELAB_PLAYBOOKS/$id" ] && [ -f "$HOMELAB_PLAYBOOKS/$id/_group" ] \
      && { printf '%s\n' "$HOMELAB_PLAYBOOKS/$id"; return 0; }
  done
  return 1
}

# _chain_fill WORD -> WORD with each {key} replaced by its result; 1 naming
# the key when nobody reported it.
_chain_fill() {
  local w=$1 out='' key
  while [[ $w =~ ^([^{]*)\{([a-z][a-z0-9-]*)\}(.*)$ ]]; do
    key=${BASH_REMATCH[2]}
    out=$out${BASH_REMATCH[1]}
    w=${BASH_REMATCH[3]}
    chain_has "$key" || { printf '%s\n' "$key"; return 1; }
    out=$out$(chain_get "$key")
  done
  printf '%s\n' "$out$w"
}

# _chain_shown PATH WORD... -> CHAIN_SHOWN: the words, the value after each
# flag the playbook lists in @secrets hidden (they're still passed as they are).
CHAIN_SHOWN=''
_chain_shown() {
  local path=$1 secrets w hide=0 out=()
  shift
  secrets=" $(sed -n '1,40s/^#[[:space:]]*@secrets:[[:space:]]*//p' "$path" | tr ',' ' ') "
  for w in "$@"; do
    if [ "$hide" = 1 ] && [ -n "$w" ]; then out+=("••••••"); else out+=("$w"); fi
    hide=0
    case "$w" in --?*) case "$secrets" in *" ${w#--} "*) hide=1 ;; esac ;; esac
  done
  CHAIN_SHOWN="${out[*]+${out[*]}}"
}

_chain_stop() { # step-number id what-happened exit-code
  local i
  error "recipe stopped at step $1 ($2): $3"
  if [ ${#CHAIN_DONE[@]} -gt 0 ]; then
    info "These steps ran, and stay done:"
    for i in "${CHAIN_DONE[@]}"; do info "  ✓ $i"; done
  else
    info "No step had run, so nothing was changed by the recipe."
  fi
  info "Steps after $1 didn't run."
  exit "$4"
}

# _chain_action DIR WORD... -> CHAIN_ACTION: the action file of group DIR the
# words pick (--action ID, or a first word naming an action, else the
# group's @default), and CHAIN_REST: the other words. 1 when there's none.
CHAIN_ACTION='' CHAIN_REST=()
_chain_action() {
  local dir=$1 action='' w f skip=0 first=1
  shift
  CHAIN_REST=()
  for w in "$@"; do
    if [ "$skip" = 1 ]; then action=$w; skip=0; continue; fi
    case "$w" in
      --action) [ -z "$action" ] && { skip=1; continue; } ;;
      --action=*) [ -z "$action" ] && { action=${w#--action=}; continue; } ;;
    esac
    if [ "$first" = 1 ] && [ -z "$action" ] && [[ $w =~ ^[a-z][a-z0-9_-]*$ ]] && [ -x "$dir/$w.sh" ]; then
      action=$w; first=0; continue
    fi
    first=0
    CHAIN_REST+=("$w")
  done
  [ -n "$action" ] || action=$(sed -n '1,40s/^#[[:space:]]*@default:[[:space:]]*//p' "$dir/_group" | head -n 1)
  [[ $action =~ ^[a-z][a-z0-9_-]*$ ]] || return 1
  for f in "$dir/$action" "$dir/$action".*; do
    [ -f "$f" ] && [ -x "$f" ] && { CHAIN_ACTION=$f; return 0; }
  done
  return 1
}

# chain_step ID ARG... -> runs the step (see the top of this file).
chain_step() {
  local id=$1 path a filled targeted=0 rc=0 args=() out rel
  shift
  CHAIN_N=$((CHAIN_N + 1))
  path=$(chain_path "$id") || _chain_stop "$CHAIN_N" "$id" "no playbook '$id' (page/name)" 2
  if [ -d "$path" ]; then
    _chain_action "$path" "$@" || _chain_stop "$CHAIN_N" "$id" "no such action in group '$id'" 2
    path=$CHAIN_ACTION
    set -- ${CHAIN_REST[@]+"${CHAIN_REST[@]}"}
  fi
  # The access rules (config/access.local.json) hold inside a chain too.
  rel=${path#"$HOMELAB_PLAYBOOKS"/}; rel=${rel%.*}
  case " ${HOMELAB_DENIED:-} " in
    *" $rel "*) _chain_stop "$CHAIN_N" "$id" "$rel is denied by config/access.local.json" 126 ;;
  esac
  id=$rel
  for a in "$@"; do
    filled=$(_chain_fill "$a") || _chain_stop "$CHAIN_N" "$id" "no earlier step reported {$filled}" 2
    args+=("$filled")
    case "$a" in --host|--ssh-alias) targeted=1 ;; esac
  done
  _chain_shown "$path" ${args[@]+"${args[@]}"}
  step "Step $CHAIN_N: $id${CHAIN_SHOWN:+ $CHAIN_SHOWN}"
  out=$CHAIN_DIR/step$CHAIN_N
  : >"$out"
  if [ "$targeted" = 1 ]; then
    # Its own target: none of the chain host's settings either.
    ( unset TARGET_HOST TARGET_PORT TARGET_USER TARGET_ALIAS TARGET_KEY TARGET_PLATFORM
      HOMELAB_RESULT_FILE=$out HOMELAB_SCRIPT_ID=${HOMELAB_PACK:+$HOMELAB_PACK:}$id exec "$path" ${args[@]+"${args[@]}"} ) || rc=$?
  else
    HOMELAB_RESULT_FILE=$out HOMELAB_SCRIPT_ID=${HOMELAB_PACK:+$HOMELAB_PACK:}$id "$path" ${args[@]+"${args[@]}"} "${CHAIN_TARGET[@]}" || rc=$?
  fi
  cat "$out" >>"$CHAIN_DIR/results"
  case "$rc" in
    0) CHAIN_DONE+=("$id${CHAIN_SHOWN:+ $CHAIN_SHOWN}") ;;
    130) _chain_stop "$CHAIN_N" "$id" "interrupted" 130 ;;
    *) _chain_stop "$CHAIN_N" "$id" "it ended with exit code $rc (failed, or declined)" "$rc" ;;
  esac
}

# chain_then "ID ARG..." -> a --then step: words split on spaces, no quoting.
chain_then() {
  local words=()
  case "$1" in *[\'\"\\\`\$]*) usage_error "--then '$1': no quotes, \$ or backslashes (words are split on spaces)" ;; esac
  read -r -a words <<<"$1"
  [ ${#words[@]} -gt 0 ] || return 0
  chain_step "${words[@]}"
}

# chain_check_then "ID ARG..." -> a usage error now, before anything runs,
# for a --then step that names no playbook.
chain_check_then() {
  local words=()
  case "$1" in *[\'\"\\\`\$]*) usage_error "--then '$1': no quotes, \$ or backslashes (words are split on spaces)" ;; esac
  read -r -a words <<<"$1"
  [ ${#words[@]} -gt 0 ] || usage_error "--then needs a playbook id"
  chain_path "${words[0]}" >/dev/null || usage_error "--then: no playbook '${words[0]}' (page/name, e.g. docker/stack)"
}

# chain_done -> the summary: each step, then what they reported.
chain_done() {
  local i k v
  step "Recipe finished: ${#CHAIN_DONE[@]} step(s)"
  for i in "${CHAIN_DONE[@]}"; do ok "$i"; done
  while IFS="$(printf '\t')" read -r k v; do
    [ -n "$k" ] || continue
    info "$k: $v"
    result "$k" "$v"
  done <<EOF
$(awk -F'\t' '{ if (!($1 in v)) o[++n] = $1; v[$1] = $2 } END { for (i = 1; i <= n; i++) print o[i] "\t" v[o[i]] }' "$CHAIN_DIR/results")
EOF
}
