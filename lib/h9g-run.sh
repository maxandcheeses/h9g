#!/bin/sh
# h9g-run.sh SCRIPT: how h9g runs a v3 action's script (runner.prepare).
#
# An action without "changes" runs once, H9G_PHASE=run. One with "changes"
# runs twice (docs/STANDARD.md, the phases):
#   H9G_PHASE=plan   prints what it would run (h9g_plan); exit 0 = a plan,
#                    3 = nothing to change, 2 = refused, anything else failed
#   then a confirm:  --yes (HOMELAB_ASSUME_YES=1) skips it; without a
#                    terminal and without --yes nothing is applied (exit 1)
#   H9G_PHASE=apply  makes the change
# H9G_ONLY_PLAN=1 stops after the plan, exit 3 when there is nothing to
# change (the live view shows the plan in a confirm, then runs again with
# --yes, which plans again right before applying).
script=$1
shift
if [ "${H9G_CHANGES:-}" != 1 ]; then
  H9G_PHASE=run; export H9G_PHASE
  exec "$script" "$@"
fi
H9G_PHASE=plan; export H9G_PHASE
"$script" "$@"
rc=$?
case $rc in
  0) ;;
  3) echo "Nothing to change."; [ "${H9G_ONLY_PLAN:-}" != 1 ] || exit 3; exit 0 ;;
  *) exit "$rc" ;;
esac
[ "${H9G_ONLY_PLAN:-}" != 1 ] || exit 0
if [ "${HOMELAB_ASSUME_YES:-}" != 1 ]; then
  if [ -t 0 ] && [ -t 1 ]; then
    printf 'Apply this plan? [y/N] '
    read -r answer || answer=''
    case $answer in
      y|Y|yes|YES) ;;
      *) echo "Nothing changed."; exit 1 ;;
    esac
  else
    echo "Nothing changed: run it again with --yes to apply this plan." >&2
    exit 1
  fi
fi
H9G_PHASE=apply; export H9G_PHASE
exec "$script" "$@"
