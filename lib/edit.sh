# shellcheck shell=bash
# Edits (docs/STANDARD.md §7.8): playbooks fetch what something is now into
# local files, the pack's plans module (EDIT_PY, built on lib/edit.py) turns
# that and the requested fields into a plan and
# a remote script, and edit_apply shows the plan, confirms
# and runs it. Source after lib/common.sh.
#
#   edit_flag FLAG VALUE   record a requested field (a list flag: once per item;
#                          an empty value alone means an empty list)
#   edit_values KIND ARGS  the field/value rows (--values)
#   edit_ask KIND ARGS     at a terminal without field flags: ask every field,
#                          starting from what it is now
#   edit_apply KIND DESC ARGS   plan, show, confirm, run
#
# KIND and ARGS are $EDIT_PY's (dkedit.py: container, network, volume, image;
# pveedit.py: ct, vm; vmedit.py: libvirt), and the files they read.

EDIT_WANT=()
EDIT_DIR=''
# shellcheck disable=SC2034  # read by the playbooks: offer the restart
EDIT_PENDING=0

# edit_dir -> EDIT_DIR, a private scratch folder removed on exit.
edit_dir() {
  if [ -z "$EDIT_DIR" ]; then
    EDIT_DIR=$(mktemp -d "${TMPDIR:-/tmp}/homelab-edit.XXXXXX")
    # shellcheck disable=SC2064  # expand now: the folder is fixed
    trap "rm -rf '$EDIT_DIR'" EXIT
  fi
}

edit_flag() { EDIT_WANT+=("$1"$'\t'"$2"); }

# edit_has_fields -> 0 when any field flag was given.
edit_has_fields() { [ ${#EDIT_WANT[@]} -gt 0 ]; }

# EDIT_PY: the pack's plans module, built on lib/edit.py (the docker pack's
# lib/dkedit.py, proxmox's lib/pveedit.py, unraid's lib/vmedit.py).
edit_py() { python3 "${EDIT_PY:?no EDIT_PY: the pack sets it to its edit plans module}" "$@"; }

edit_values() {
  local kind=$1; shift
  edit_py values "$kind" "$@"
}

# edit_ask KIND ARGS -> fills EDIT_WANT from the terminal: each field shows
# what it is now; Enter keeps it. Lists show their items; answer y to type the
# whole list again, one item per line, an empty line to finish.
edit_ask() {
  local kind=$1 rows f k line items now answer
  shift
  is_interactive || usage_error "edit needs the fields to change as flags (try --help)"
  rows=$(edit_values "$kind" "$@") || exit $?
  while IFS=$'\t' read -r _ f k <&3; do
    now=$(printf '%s\n' "$rows" | awk -F'\t' -v f="$f" '$1 == "value" && $2 == f { print $3 }')
    if [ "$k" = list ]; then
      printf '    %s: %s\n' "$f" "$(printf '%s\n' "$now" | awk 'NF' | paste -sd ' ' - | sed 's/ /  /g')" >&2
      [ -n "$now" ] || printf '      (none)\n' >&2
      confirm "Change $f?" || continue
      items=0
      printf '      one per line, an empty line to finish:\n' >&2
      while IFS= read -r line && [ -n "$line" ]; do edit_flag "$f" "$line"; items=$((items + 1)); done
      [ "$items" -gt 0 ] || edit_flag "$f" ''
    else
      ask answer "$f" "$now"
      [ "$answer" = "$now" ] || edit_flag "$f" "$answer"
    fi
  done 3< <(printf '%s\n' "$rows" | awk -F'\t' '$1 == "field"')
}

# edit_apply KIND DESC ARGS -> 0 once done (EDIT_PENDING=1 when changes wait
# for a restart), or exits: 0 for nothing to change, 2 refused.
edit_apply() {
  local kind=$1 desc=$2 rc out line
  shift 2
  edit_dir
  : >"$EDIT_DIR/want"
  for line in "${EDIT_WANT[@]+"${EDIT_WANT[@]}"}"; do printf '%s\n' "$line" >>"$EDIT_DIR/want"; done
  set +e
  out=$(edit_py plan "$kind" --want "$EDIT_DIR/want" --script "$EDIT_DIR/script.sh" "$@" 2>"$EDIT_DIR/err")
  rc=$?
  set -e
  case $rc in
    0) ;;
    3) info "Nothing to change: $out"; exit 0 ;;
    2) usage_error "$(tail -n 1 "$EDIT_DIR/err")" ;;
    *) cat "$EDIT_DIR/err" >&2; die "couldn't plan the edit" ;;
  esac
  step "$desc"
  printf '%s\n' "$out" | sed 's/^/    /'
  if ! confirm "Run it on ${SSH_DEST}?"; then
    info "Nothing changed (unattended runs need --yes)."
    exit 1
  fi
  out=$(ssh_script <"$EDIT_DIR/script.sh") || { printf '%s\n' "$out" | grep -v '^PENDING$' || true; die "the edit stopped (above)"; }
  [ -z "$out" ] || printf '%s\n' "$out" | grep -v '^PENDING$' || true
  # shellcheck disable=SC2034
  case "$out" in *PENDING*) EDIT_PENDING=1 ;; esac
  return 0
}

# edit_rollback ARGS -> $EDIT_PY rollback container: the same show / confirm / run.
edit_rollback() {
  local rc out
  edit_dir
  set +e
  out=$(edit_py rollback container --script "$EDIT_DIR/script.sh" "$@" 2>"$EDIT_DIR/err")
  rc=$?
  set -e
  [ "$rc" = 0 ] || { [ "$rc" = 2 ] && usage_error "$(tail -n 1 "$EDIT_DIR/err")"; cat "$EDIT_DIR/err" >&2; die "couldn't plan the rollback"; }
  step "Rollback"
  printf '%s\n' "$out" | sed 's/^/    /'
  confirm "Run it on ${SSH_DEST}?" || { info "Nothing changed (unattended runs need --yes)."; exit 1; }
  ssh_script <"$EDIT_DIR/script.sh"
}

# edit_text FILE VALIDATE_FN -> edit a local copy of FILE in $VISUAL/$EDITOR
# until VALIDATE_FN FILE accepts it; 1 when nothing changed or the user gave
# up. The edited copy is "$FILE.new".
edit_text() {
  local file=$1 check=$2 ed
  [ -t 0 ] && [ -t 1 ] || usage_error "raw opens an editor: it needs a terminal"
  cp "$file" "$file.new"
  ed=${VISUAL:-${EDITOR:-vi}}
  command -v "${ed%% *}" >/dev/null 2>&1 || { warn "editor '$ed' isn't available here: using vi"; ed='vi'; }
  while :; do
    # shellcheck disable=SC2086  # "code -w" is a command and its flag
    $ed "$file.new"
    if cmp -s "$file" "$file.new"; then info "No changes: nothing saved."; return 1; fi
    if "$check" "$file.new"; then break; fi
    warn "it was rejected (above)"
    confirm "Edit it again?" || { info "Nothing saved."; return 1; }
  done
  step "Changes"
  diff -u "$file" "$file.new" | sed '1,2d' || true
  confirm "Save it on ${SSH_DEST}?" || { info "Nothing saved."; return 1; }
}

# ------------------------------------------------------------------ v3 edits
# A v3 edit action (docs/STANDARD.md §15) gets its fields as inputs, runs
# twice (plan, then apply) and never asks: these replace edit_ask/edit_apply.
#
#   edit3_want FIELD...        the fields given (H9G_IN_<FIELD> set, even
#                              empty: an empty value clears) into EDIT_WANT
#   edit3_values KIND ARGS     $EDIT_PY's values as kv lines (the `values`
#                              action an edit's form starts from; a list field
#                              once empty, then once per item); its notes as log
#   edit3_apply KIND DESC ARGS plan phase: the plan (h9g_plan), exit 0, 3
#                              (nothing to change) or 2 (refused); apply: runs it
#   edit3_rollback DESC ARGS   the same for a container's rollback
# Source lib/h9g.sh too.

edit3_want() {
  local f var val line
  for f in "$@"; do
    var=H9G_IN_$(printf '%s' "$f" | tr 'a-z-' 'A-Z_')
    [ -n "${!var+set}" ] || continue
    val=${!var}
    if [ -z "$val" ]; then edit_flag "$f" ''; continue; fi
    while IFS= read -r line; do edit_flag "$f" "$line"; done <<EOF2
$val
EOF2
  done
}

edit3_values() {
  local kind=$1; shift
  edit_py values "$kind" "$@" | while IFS=$'\t' read -r what f v; do
    case "$what" in
      value) h9g_kv "$f" "$v" ;;
      field) [ "$v" != list ] || h9g_kv "$f" '' ;;   # a list field, even empty: the form offers it
      note) printf '%s\n' "$f" ;;
    esac
  done
}

edit3_apply() {
  local kind=$1 desc=$2 rc out line
  shift 2
  edit_dir
  : >"$EDIT_DIR/want"
  for line in "${EDIT_WANT[@]+"${EDIT_WANT[@]}"}"; do printf '%s\n' "$line" >>"$EDIT_DIR/want"; done
  [ ${#EDIT_WANT[@]} -gt 0 ] || h9g_nothing "Nothing to change: no field was given."
  set +e
  out=$(edit_py plan "$kind" --want "$EDIT_DIR/want" --script "$EDIT_DIR/script.sh" "$@" 2>"$EDIT_DIR/err")
  rc=$?
  set -e
  case $rc in
    0) ;;
    3) h9g_nothing "Nothing to change: $out" ;;
    2) h9g_refuse "$(tail -n 1 "$EDIT_DIR/err")" ;;
    *) cat "$EDIT_DIR/err" >&2; die "couldn't plan the edit" ;;
  esac
  if h9g_planning; then
    printf '%s\n' "$desc"
    while IFS= read -r line; do [ -z "$line" ] || h9g_plan "$line"; done <<EOF2
$out
EOF2
    exit 0
  fi
  step "$desc"
  out=$(ssh_script <"$EDIT_DIR/script.sh") || { printf '%s\n' "$out" | grep -v '^PENDING$' || true; die "the edit stopped (above)"; }
  [ -z "$out" ] || printf '%s\n' "$out" | grep -v '^PENDING$' || true
  # shellcheck disable=SC2034
  case "$out" in *PENDING*) EDIT_PENDING=1 ;; esac
  return 0
}

# edit3_rollback DESC ARGS -> $EDIT_PY rollback container, the v3 way:
# the plan phase prints it (exit 0; 2 refused), apply runs it.
edit3_rollback() {
  local desc=$1 rc out line
  shift
  edit_dir
  set +e
  out=$(edit_py rollback container --script "$EDIT_DIR/script.sh" "$@" 2>"$EDIT_DIR/err")
  rc=$?
  set -e
  case $rc in
    0) ;;
    2) h9g_refuse "$(tail -n 1 "$EDIT_DIR/err")" ;;
    *) cat "$EDIT_DIR/err" >&2; die "couldn't plan the rollback" ;;
  esac
  if h9g_planning; then
    printf '%s\n' "$desc"
    while IFS= read -r line; do [ -z "$line" ] || h9g_plan "$line"; done <<EOF2
$out
EOF2
    exit 0
  fi
  step "$desc"
  ssh_script <"$EDIT_DIR/script.sh"
}
