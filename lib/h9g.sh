# shellcheck shell=bash
# What a v3 playbook prints for h9g (docs/STANDARD.md, the protocol): one
# `::h9g KIND<TAB>field...` line each. Fields lose tabs and newlines (they
# become spaces), so a value can never start a line of its own. Everything
# else a script prints is its log.
#
# A script gets its inputs as H9G_IN_<NAME> (a list: one item per line), the
# row it acts on as H9G_TARGET and H9G_ROW_<COLUMN>, and, for an action with
# "changes": true, H9G_PHASE=plan (print what it would run with h9g_plan;
# exit 0 = a plan, 3 = nothing to change, 2 = refused) then H9G_PHASE=apply.

_h9g_field() {
  local v=$1
  v=${v//$'\t'/ }
  v=${v//$'\r'/ }
  printf '%s' "${v//$'\n'/ }"
}

_h9g_line() {
  local kind=$1 sep=$'\t' f
  shift
  printf '::h9g %s' "$kind"
  for f in "$@"; do printf '%s%s' "$sep" "$(_h9g_field "$f")"; done
  printf '\n'
}

# h9g_row V1 V2 ...      a row, in the resource's column order
h9g_row() { _h9g_line row "$@"; }
# h9g_kv KEY VALUE       a describe line, or a value an edit form starts from
h9g_kv() { _h9g_line kv "$1" "${2-}"; }
# h9g_progress N OF TEXT step N of OF
h9g_progress() { _h9g_line progress "$1" "$2" "${3-}"; }
# h9g_plan TEXT          a command the apply phase will run
h9g_plan() { _h9g_line plan "$*"; }
# h9g_result KEY VALUE   something it made, for later recipe steps
h9g_result() { _h9g_line result "$1" "$2"; }
# h9g_check ok|warn|fail TEXT [TARGET]
h9g_check() { _h9g_line check "$1" "$2" ${3+"$3"}; }

# h9g_phase -> plan, apply, or run (an action without "changes")
h9g_phase() { printf '%s' "${H9G_PHASE:-run}"; }
# h9g_planning -> true in the plan phase
h9g_planning() { [ "${H9G_PHASE:-}" = plan ]; }

# h9g_nothing TEXT -> says nothing would change and ends the plan phase (exit 3)
h9g_nothing() { printf '%s\n' "${1:-Nothing to change.}"; exit 3; }
# h9g_refuse TEXT -> refuses (exit 2), naming what is wrong
h9g_refuse() { printf 'h9g: %s\n' "$1" >&2; exit 2; }

# h9g_change DESC CMD [RUN] -> one remote command, the v3 way: the plan
# phase prints DESC and CMD (h9g_plan) and ends it (exit 0); the apply phase
# says DESC and runs CMD with RUN (default ssh_run, from lib/common.sh).
# Everything before it runs in both phases, so check and refuse there.
h9g_change() {
  if h9g_planning; then
    printf '%s\n' "$1"
    h9g_plan "$2"
    exit 0
  fi
  if command -v step >/dev/null 2>&1; then step "$1"; else printf '==> %s\n' "$1"; fi
  "${3:-ssh_run}" "$2"
}
