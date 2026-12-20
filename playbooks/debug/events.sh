#!/usr/bin/env bash
# debug events: playbook.json says what it is and takes (STANDARD.md §7.12).
# The journal's warnings and errors, the last ten minutes and then as they
# come, as events rows. Reading the journal writes nothing and wakes no disk.
set -euo pipefail
# shellcheck source=_lib.sh
source "$(dirname "$0")/_lib.sh"
rc=0
ssh_run "command -v journalctl >/dev/null 2>&1" || rc=$?
case "$rc" in
  0) ;;
  255) exit 255 ;;                              # ssh said why (unreachable, refused): h9g tries again later
  *) echo "no journal on $SSH_DEST (journalctl): its log has no events here"; exit 0 ;;
esac
# Each journal entry is a JSON object on its line; python3 (here, never on
# the host) turns it into TIME KIND OBJECT EVENT LEVEL MESSAGE.
ssh_follow "journalctl -p warning --since -10min -f -o json --no-pager -q" | python3 -u -c '
import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line.startswith("{"):
        continue                              # the heartbeat, or not an entry
    try:
        e = json.loads(line)
    except ValueError:
        continue
    msg = e.get("MESSAGE", "")
    if isinstance(msg, list):                 # bytes that were not text
        msg = bytes(b for b in msg if isinstance(b, int) and 0 <= b < 256).decode("utf-8", "replace")
    try:
        at = int(e.get("__REALTIME_TIMESTAMP", "0")) / 1e6
        prio = int(e.get("PRIORITY", "4"))
    except ValueError:
        at, prio = 0, 4
    who = e.get("SYSLOG_IDENTIFIER") or e.get("_COMM") or "kernel"
    cells = [f"{at:.3f}", "host", "", str(who), "error" if prio <= 3 else "warn", str(msg)]
    print("::h9g row\t" + "\t".join(c.replace("\t", " ").replace("\n", " ") for c in cells))
'
