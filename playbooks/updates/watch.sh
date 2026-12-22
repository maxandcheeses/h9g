#!/usr/bin/env bash
# updates watch: a warning when security updates are pending, from the
# package lists the host has (nothing is fetched); read-only. A pending
# reboot is debug health's.
set -euo pipefail
UPDATES_WATCH=1   # read by _lib.sh: no manager, nothing to report
export UPDATES_WATCH
# shellcheck source=_lib.sh
source "$(dirname "$0")/_lib.sh"
case "$MANAGER" in
  apt) cmd="apt list --upgradable 2>/dev/null | awk '/upgradable from/ { n++; if (\$1 ~ /-security/) s++ } END { print n + 0, s + 0 }'" ;;
  dnf) cmd="n=\$(dnf -q -C check-update 2>/dev/null | grep -c '^[^ ]*\\.[^ ]* '); s=\$(dnf -q -C updateinfo list --security 2>/dev/null | grep -c .); echo \"\${n:-0} \${s:-0}\"" ;;
  apk) cmd="apk version -l '<' 2>/dev/null | grep -c ' < ' | awk '{ print \$1, 0 }'" ;;
esac
read -r n s <<<"$(ssh_run "$cmd" || echo "0 0")"
if [ "${s:-0}" -gt 0 ]; then
  h9g_check warn "$s security update(s) pending, of $n (updates upgrade)" "updates"
else
  h9g_check ok "${n:-0} update(s) pending, none for security"
fi
