# shellcheck shell=bash
# Read-only debugging actions shared by the debug groups (linux/debug/,
# proxmox/debug/, ...: one playbook per action, docs/STANDARD.md §8). Source
# after common.sh; an action parses its flags with dbg_flags, connects
# (dbg_connect), then runs one dbg_* function. Each dbg_* function is a complete action: it asks what it needs
# (lines, mode, service) with defaults, honours DBG_LINES / DBG_UNIT set from
# flags, and only reads: no restarts, no writes.
#
# Values that reach the remote command are checked against strict patterns
# first, so nothing typed at a prompt can inject a command.

DBG_LINES=${DBG_LINES:-}
DBG_UNIT=${DBG_UNIT:-}
DBG_LOG_MODE=${DBG_LOG_MODE:-}   # errors | unit | recent | follow (--mode / --follow)
DBG_DMESG=${DBG_DMESG:-}         # errors | all (--dmesg)

# dbg_flags "NAME..." ARG... -> a debug action's flags: the target (--host
# --port --user --ssh-alias), -h/--help, and of the debug flags (lines unit
# mode follow dmesg) only the NAMEs its @flags lists; anything else is a
# usage error (exit 2). Checks the values too (dbg_check_flags).
dbg_flags() {
  local ok=" $1 "
  shift
  # shellcheck disable=SC2034  # TARGET_* are read by choose_ssh_target
  while [ $# -gt 0 ]; do
    case "$1" in
      --lines|--unit|--mode|--dmesg|--follow|-f)
        case "$ok" in *" $(printf '%s' "${1#--}" | sed 's/^-f$/follow/') "*) ;;
          *) usage_error "unknown argument: $1 (try --help)" ;; esac ;;
    esac
    case "$1" in
      --host) need_value "$@"; shift; TARGET_HOST=$1 ;;
      --port) need_value "$@"; shift; TARGET_PORT=$1 ;;
      --user) need_value "$@"; shift; TARGET_USER=$1 ;;
      --ssh-alias) need_value "$@"; shift; TARGET_ALIAS=$1 ;;
      --lines) need_value "$@"; shift; DBG_LINES=$1 ;;
      --unit) need_value "$@"; shift; DBG_UNIT=$1 ;;
      --mode) need_value "$@"; shift; DBG_LOG_MODE=$1 ;;
      --follow|-f) DBG_LOG_MODE=follow ;;
      --dmesg) need_value "$@"; shift; DBG_DMESG=$1 ;;
      -h|--help) show_help "$0"; exit 0 ;;
      *) usage_error "unknown argument: $1 (try --help)" ;;
    esac
    shift
  done
  dbg_check_flags
}

# dbg_connect "LABEL" HOST PORT USER -> picks the target (choose_ssh_target,
# the configured values as defaults) and checks ssh reaches it.
dbg_connect() {
  require_cmd ssh
  choose_ssh_target "$1" "$2" "$3" "$4"
  info "using ${SSH_DEST}${SSH_PORT:+ port $SSH_PORT}"
  ssh_run true 2>/dev/null || die "can't SSH to ${SSH_DEST}${SSH_PORT:+:$SSH_PORT} (host down, wrong port, or key not authorized)"
}

# dbg_check_flags -> after the flag loop: a usage error (exit 2) for a bad
# --lines, --unit, --mode or --dmesg value, before anything connects.
dbg_check_flags() {
  case "$DBG_LINES" in ''|[0-9]|[0-9][0-9]|[0-9][0-9][0-9]|[0-9][0-9][0-9][0-9]) ;;
    *) usage_error "--lines must be a number up to 5000: $DBG_LINES" ;; esac
  [ -z "$DBG_LINES" ] || [ "$DBG_LINES" -le 5000 ] || usage_error "--lines must be a number up to 5000: $DBG_LINES"
  case "$DBG_UNIT" in ''|[A-Za-z0-9]*) ;; *) usage_error "not a service name: '$DBG_UNIT'" ;; esac
  case "$DBG_UNIT" in *[!A-Za-z0-9@._:-]*) usage_error "not a service name: '$DBG_UNIT' (letters, digits, @ . _ : - only)" ;; esac
  case "$DBG_LOG_MODE" in ''|errors|unit|recent|follow) ;; *) usage_error "unknown --mode '$DBG_LOG_MODE' (errors unit recent follow)" ;; esac
  case "$DBG_DMESG" in ''|errors|all) ;; *) usage_error "unknown --dmesg '$DBG_DMESG' (errors all)" ;; esac
}

# dbg_lines VAR "what" -> asks how many lines (default 50, or --lines).
dbg_lines() {
  local _v=''
  if [ -n "$DBG_LINES" ]; then _v=$DBG_LINES; else ask _v "How many lines of $2?" 50; fi
  case "$_v" in ''|*[!0-9]*) die "not a number: $_v" ;; esac
  [ "$_v" -le 5000 ] || die "at most 5000 lines"
  printf -v "$1" '%s' "$_v"
}

# dbg_valid_unit NAME -> dies unless NAME looks like a service/unit name.
dbg_valid_unit() {
  case "$1" in
    ''|-*|*[!A-Za-z0-9@._:-]*) die "not a service name: '$1' (letters, digits, @ . _ : - only)" ;;
  esac
}

# dbg_show CMD -> runs CMD on the target; says "(nothing found)" if it prints
# nothing, so an empty result doesn't look like a failure.
dbg_show() {
  ssh_run "out=\$( { $1 ; } 2>&1 ); if [ -n \"\$out\" ]; then printf '%s\n' \"\$out\"; else echo '(nothing found)'; fi"
}

# dbg_remote_has CMD -> 0 if the target has CMD.
dbg_remote_has() { ssh_run "command -v $1 >/dev/null 2>&1"; }

dbg_overview() {
  step "Overview of ${SSH_DEST}"
  ssh_script <<'REMOTE'
printf 'host:     %s\n' "$(hostname)"
if [ -r /etc/unraid-version ]; then
  . /etc/unraid-version; printf 'os:       Unraid %s\n' "$version"
elif [ -r /etc/os-release ]; then
  . /etc/os-release; printf 'os:       %s\n' "$PRETTY_NAME"
fi
printf 'kernel:   %s\n' "$(uname -r)"
printf 'uptime:   %s\n' "$(uptime | sed 's/^ *//')"
echo
echo "memory:"
free -h 2>/dev/null || free
echo
echo "disks (real filesystems):"
df -h -x tmpfs -x devtmpfs -x overlay -x squashfs 2>/dev/null || df -h
if command -v systemctl >/dev/null 2>&1; then
  echo
  printf 'failed services: %s\n' "$(systemctl --failed --no-legend 2>/dev/null | wc -l | tr -d ' ')"
fi
REMOTE
}

dbg_dmesg() {
  local mode n
  case "$DBG_DMESG" in
    errors) mode=1 ;; all) mode=2 ;;
    '') choose mode "Which kernel messages?" "errors and warnings" "everything" ;;
    *) usage_error "unknown --dmesg '$DBG_DMESG' (errors all)" ;;
  esac
  dbg_lines n "kernel messages"
  step "Kernel messages (dmesg, last $n)"
  if [ "$mode" = 1 ]; then
    dbg_show "dmesg -T --level=emerg,alert,crit,err,warn 2>/dev/null | tail -n $n || dmesg | grep -iE 'error|fail|warn|crit' | tail -n $n"
  else
    ssh_run "dmesg -T 2>/dev/null | tail -n $n || dmesg | tail -n $n"
  fi
}

# dbg_follow CMD -> runs CMD until Ctrl-C, then returns to the action menu
# instead of ending the playbook.
dbg_follow() {
  info "Following; press Ctrl-C to stop and return to the actions."
  on_interrupt_return ssh_run "$1" || true
  echo
}

dbg_logs() {
  local mode n unit=$DBG_UNIT journal=1
  dbg_remote_has journalctl || journal=0
  local src="system journal"; [ "$journal" = 1 ] || src="/var/log/syslog (no systemd journal)"
  case "$DBG_LOG_MODE" in
    '') mode='' ;;
    errors) mode=1 ;; unit) mode=2 ;; recent) mode=3 ;; follow) mode=4 ;;
    *) die "unknown log mode '$DBG_LOG_MODE' (errors unit recent follow)" ;;
  esac
  if [ -n "$mode" ]; then
    :
  elif [ -n "$unit" ]; then
    mode=2
  else
    choose mode "Which part of the $src?" "errors since boot" "one service" "the most recent lines" "follow live (Ctrl-C to stop)"
  fi
  if [ "$mode" = 2 ] && [ -z "$unit" ]; then ask unit "Service name (e.g. sshd, pveproxy, nginx)" ""; fi
  if [ "$mode" = 2 ]; then dbg_valid_unit "$unit"; fi
  if [ "$mode" != 4 ]; then dbg_lines n "log"; fi
  case "$mode:$journal" in
    1:1) step "Errors since boot (journal, last $n)"; dbg_show "journalctl -b -p err --no-pager -n $n -q" ;;
    1:0) step "Errors in /var/log/syslog (last $n)"; dbg_show "grep -iE 'error|fail|crit|panic' /var/log/syslog | tail -n $n" ;;
    2:1) step "Journal for $unit (last $n)"; dbg_show "journalctl -u '$unit' --no-pager -n $n -q" ;;
    2:0) step "/var/log/syslog lines mentioning $unit (last $n)"; dbg_show "grep -i -- '$unit' /var/log/syslog | tail -n $n" ;;
    3:1) step "Journal (last $n)"; ssh_run "journalctl --no-pager -n $n" ;;
    3:0) step "/var/log/syslog (last $n)"; ssh_run "tail -n $n /var/log/syslog" ;;
    4:1) step "Journal, live"; dbg_follow "journalctl -f -n 20" ;;
    4:0) step "/var/log/syslog, live"; dbg_follow "tail -n 20 -f /var/log/syslog" ;;
  esac
}

dbg_failed() {
  step "Failed services"
  if dbg_remote_has systemctl; then
    ssh_run "out=\$(systemctl --failed --no-legend --no-pager 2>/dev/null); if [ -n \"\$out\" ]; then printf '%s\n' \"\$out\"; else echo 'none'; fi"
  else
    info "${SSH_DEST} doesn't use systemd; check the system log action instead."
  fi
}

# dbg_watch: the host's watch (docs/STANDARD.md §7.11): one h9g_check line
# per finding, read-only and quick. Disks: the real filesystems df already
# lists for overview (warn at 85% used, fail at 95%, of space or inodes);
# memory available (warn under 10%, fail under 5%); failed systemd units;
# a pending reboot (Debian's reboot-required, or a newer kernel installed
# than the running one is never guessed: only the file). Thresholds are
# DBG_WARN_PCT / DBG_FAIL_PCT. The remote side prints "state<TAB>text<TAB>target".
dbg_watch() {
  local w=${DBG_WARN_PCT:-85} f=${DBG_FAIL_PCT:-95} state text target
  case "$w$f" in *[!0-9]*|'') usage_error "warn and fail levels are percentages" ;; esac
  { printf 'w=%s; f=%s\n' "$w" "$f"; cat <<'REMOTE'
level() { if [ "$1" -ge "$f" ]; then echo fail; elif [ "$1" -ge "$w" ]; then echo warn; else echo ok; fi; }
{ df -P -x tmpfs -x devtmpfs -x overlay -x squashfs 2>/dev/null || df -P 2>/dev/null; } |
  awk 'NR > 1 && $1 !~ /^(devfs|map|tmpfs|devtmpfs|overlay|none|udev|shm)$/ { sub(/%/, "", $5); print $5 "\t" $6 }' |
  while IFS=$(printf '\t') read -r pct mnt; do
    case "$pct" in ''|*[!0-9]*) continue ;; esac
    printf '%s\t%s%% used\t%s\n' "$(level "$pct")" "$pct" "$mnt"
  done
df -Pi -x tmpfs -x devtmpfs -x overlay -x squashfs 2>/dev/null | awk 'NR > 1 { sub(/%/, "", $5); print $5 "\t" $6 }' |
  while IFS=$(printf '\t') read -r pct mnt; do
    case "$pct" in ''|*[!0-9]*) continue ;; esac
    l=$(level "$pct"); [ "$l" = ok ] || printf '%s\t%s%% of inodes used\t%s\n' "$l" "$pct" "$mnt"
  done
if [ -r /proc/meminfo ]; then
  awk '/^MemTotal:/ { t = $2 } /^MemAvailable:/ { a = $2 } END { if (t > 0 && a != "") { p = int(a * 100 / t)
         s = p < 5 ? "fail" : p < 10 ? "warn" : "ok"; printf "%s\t%d%% available\tmemory\n", s, p } }' /proc/meminfo
fi
if command -v systemctl >/dev/null 2>&1; then
  n=0
  for u in $(systemctl --failed --no-legend --plain 2>/dev/null | awk '{ print $1 }'); do
    n=$((n + 1)); printf 'fail\tfailed\t%s\n' "$u"
  done
  [ "$n" -gt 0 ] || printf 'ok\tno failed services\tservices\n'
fi
[ ! -e /var/run/reboot-required ] || printf 'warn\treboot required\treboot\n'
REMOTE
  } | ssh_script | while IFS=$(printf '\t') read -r state text target; do
    case "$state" in ok|warn|fail) h9g_check "$state" "$text" "$target" ;; esac
  done
}

dbg_top() {
  step "Top processes by CPU, then memory"
  ssh_script <<'REMOTE'
if ps aux --sort=-%cpu >/dev/null 2>&1; then
  ps aux --sort=-%cpu | head -n 11
  echo
  ps aux --sort=-%mem | head -n 11
else
  top -b -n 1 | head -n 25
fi
REMOTE
}

dbg_network() {
  step "Network"
  ssh_script <<'REMOTE'
echo "addresses:"
ip -br addr 2>/dev/null || ip addr
echo
echo "routes:"
ip route
echo
echo "listening ports:"
ss -tulpn 2>/dev/null || netstat -tulpn 2>/dev/null || echo "(no ss or netstat)"
REMOTE
}
