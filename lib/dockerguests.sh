# shellcheck shell=bash
# The guest verbs of a Docker platform (the unraid and docker packs'
# guests/ groups: one playbook per verb, docs/STANDARD.md §7.1): list,
# describe, logs, shell, power and edits for containers, and for VMs (virsh)
# where DG_KINDS has vm. The group's _lib.sh sources lib/common.sh,
# lib/docker.sh and lib/edit.sh, sets these, then sources this file, which
# parses the action's flags (those its @flags lists), checks them and
# connects; the action then calls one dg_* function:
#
#   DG_WHERE    what the host is called in questions ("Unraid server")
#   DG_HOST DG_PORT DG_USER   the configured host, its ssh port and user
#   DG_TIMEOUT  default seconds a graceful stop waits
#   DG_KINDS    "docker vm" or "docker"
#
# Each action's flags are documented in its own header.

GUEST='' KIND_ONLY='' ACTION=${ACTION:-}'' TIMEOUT=$DG_TIMEOUT FORCE=0 LIST=0 LINES=100 FOLLOW=0
VALUES=0 DROP=0 THEN_RESTART=0
# shellcheck disable=SC2034  # TARGET_* are read by choose_ssh_target
while [ $# -gt 0 ]; do
  flag_ok "$1" || usage_error "unknown argument: $1 (try --help)"
  case "$1" in
    --list) LIST=1 ;;
    --guest) need_value "$@"; shift; GUEST=$1 ;;
    --kind) need_value "$@"; shift; KIND_ONLY=$1 ;;
    --timeout) need_value "$@"; shift; TIMEOUT=$1 ;;
    --force) FORCE=1 ;;
    --lines) need_value "$@"; shift; LINES=$1 ;;
    --follow|-f) FOLLOW=1 ;;
    --name|--image|--command|--entrypoint|--restart|--cpus|--memory|--publish|--env|--mount|--net|--label|\
--hostname|--run-as|--device|--cap-add|--cap-drop|--privileged|--log-driver|--log-opt|--health-cmd|\
--vcpus|--autostart|--nic|--resize)
      need_arg "$@"; edit_flag "${1#--}" "$2"; shift ;;
    --values) VALUES=1 ;;
    --drop) DROP=1 ;;
    --then-restart) THEN_RESTART=1 ;;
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
# Names reach remote commands inside single quotes: no quotes or specials.
case "$GUEST" in -*|*[!A-Za-z0-9\ _.-]*) usage_error "not a container or VM name: $GUEST" ;; esac
case "$TIMEOUT" in ''|*[!0-9]*) usage_error "--timeout must be a number of seconds: $TIMEOUT" ;; esac
case " $DG_KINDS " in *" ${KIND_ONLY:-${DG_KINDS%% *}} "*) ;; *) usage_error "--kind must be one of: $DG_KINDS ($KIND_ONLY)" ;; esac
case "$LINES" in ''|*[!0-9]*) usage_error "--lines must be a number: $LINES" ;;
esac
if [ "$ACTION" != list ] && ! is_interactive && [ -z "$GUEST" ]; then
  usage_error "which guest? without a terminal pass --guest NAME"
fi
require_cmd ssh

choose_ssh_target "$DG_WHERE" "$DG_HOST" "$DG_PORT" "$DG_USER"
[ "$LIST" = 1 ] || [ "$ACTION" = list ] || info "using ${SSH_DEST}${SSH_PORT:+ port $SSH_PORT}"
ssh_run true 2>/dev/null || die "can't SSH to ${SSH_DEST}${SSH_PORT:+:$SSH_PORT} (host down, wrong port, or key not authorized)"

# ------------------------------------------------------------------ guests

# machine_list -> the --list format (see the header). Docker states other
# than running/paused/restarting count as "stopped"; so does a shut-off VM.
machine_list() {
  {
    cat <<'REMOTE'
h=$(hostname)
printf '#host\t%s\n' "$h"
REMOTE
    dk_guest_list_script
    case " $DG_KINDS " in *" vm "*) cat <<'REMOTE'
if command -v virsh >/dev/null 2>&1; then
  virsh list --all --name 2>/dev/null | while IFS= read -r n; do
    [ -n "$n" ] || continue
    st=$(virsh domstate "$n" 2>/dev/null | head -n 1)
    case "$st" in "shut off"|"") st=stopped ;; esac
    # Memory (KiB in dominfo) and, while it runs, how long its qemu process has run.
    mem=$(virsh dominfo "$n" 2>/dev/null | awk -F': *' -v on="$st" '/^Used memory/ { u = $2 + 0 } /^Max memory/ { m = $2 + 0 }
          END { if (on != "running") u = 0; printf "%.0f\t%.0f", u * 1024, m * 1024 }')
    up=''
    if [ "$st" = running ] && [ -r "/var/run/libvirt/qemu/$n.pid" ]; then
      up=$(awk -v t="$(getconf CLK_TCK 2>/dev/null || echo 100)" -v b="$(cut -d' ' -f1 /proc/uptime)" \
        '{ r = substr($0, match($0, /\)[^)]*$/) + 2); split(r, f, " "); printf "%.0f", b - f[20] / t }' \
        "/proc/$(cat "/var/run/libvirt/qemu/$n.pid")/stat" 2>/dev/null) || up=''
    fi
    printf 'vm\t%s\t%s\t%s\t%s\t\t%s\t%s\t\t\n' "$n" "$st" "$n" "$h" "${mem:-$(printf '\t')}" "$up"
  done
fi
REMOTE
    esac
  } | ssh_script
}

kind_word() { case "$1" in vm) echo VM ;; docker) echo container ;; *) echo "container or VM" ;; esac; }
# kind_rows -> machine_list rows of --kind's kind.
kind_rows() { machine_list | awk -F'\t' -v k="$KIND_ONLY" '!/^#/ && NF && (k == "" || $1 == k)'; }

# dg_list -> the guests (--list: the machine format, for `h9g <host> guests`).
dg_list() {
  if [ "$LIST" = 1 ]; then machine_list; return 0; fi
  printf '%-28s %-10s %s\n' NAME KIND STATUS
  kind_rows | while IFS=$'\t' read -r k id st _; do printf '%-28s %-10s %s\n' "$id" "$(kind_word "$k")" "$st"; done
}

KIND='' STATUS='' WHAT=''

guest_status() {
  if [ "$KIND" = docker ]; then
    ssh_run "docker inspect -f '{{.State.Status}}' '$GUEST'" | awk '{ print ($1 == "running" || $1 == "paused" || $1 == "restarting") ? $1 : "stopped" }'
  else
    ssh_run "virsh domstate '$GUEST'" | head -n 1 | awk '{ print ($0 == "shut off") ? "stopped" : $0 }'
  fi
}

pick_guest() {
  local rows=() labels=() line k id st pick kind_label matches=0
  while IFS= read -r line; do
    case "$line" in ''|'#'*) continue ;; esac
    rows+=("$line")
    IFS=$'\t' read -r k id st _ <<<"$line"
    if [ "$k" = vm ]; then kind_label=VM; else kind_label=container; fi
    labels+=("$(printf '%-24s %-10s %s' "$id" "$kind_label" "$st")")
  done <<GUESTS
$(kind_rows)
GUESTS
  [ ${#rows[@]} -gt 0 ] || die "no $(kind_word "$KIND_ONLY")s on ${SSH_DEST}"
  if [ -n "$GUEST" ]; then
    for line in "${rows[@]}"; do
      IFS=$'\t' read -r k id st _ <<<"$line"
      if [ "$id" = "$GUEST" ]; then KIND=$k STATUS=$st; matches=$((matches + 1)); fi
    done
    [ "$matches" -gt 0 ] || die "no $(kind_word "$KIND_ONLY") named '$GUEST' on ${SSH_DEST}"
    [ "$matches" = 1 ] || die "both a container and a VM are named '$GUEST'"
    return 0
  fi
  choose pick "Which $(kind_word "$KIND_ONLY")?" "${labels[@]}"
  IFS=$'\t' read -r KIND GUEST STATUS _ <<<"${rows[$((pick - 1))]}"
}

# ------------------------------------------------------------------ actions

vm_shutdown() { # -> 0 once shut off
  local waited=0
  ssh_run "virsh shutdown '$GUEST'" >/dev/null || return 1
  while [ "$waited" -lt "$TIMEOUT" ]; do
    [ "$(guest_status)" = stopped ] && return 0
    sleep 3; waited=$((waited + 3))
  done
  return 1
}

stop_guest() { # -> 0 once stopped
  info "Stopping (waiting up to ${TIMEOUT}s)..."
  if [ "$KIND" = docker ]; then
    ssh_run "docker stop -t $TIMEOUT '$GUEST'" >/dev/null && [ "$(guest_status)" = stopped ] && { ok "$WHAT is stopped"; return 0; }
  else
    vm_shutdown && { ok "$WHAT is shut off"; return 0; }
  fi
  warn "$WHAT didn't stop within ${TIMEOUT}s"
  if [ "$FORCE" = 1 ] || { is_interactive && confirm "Force-stop it (hard power-off)?"; }; then
    if force_stop; then ok "$WHAT force-stopped"; return 0; fi
  fi
  error "$WHAT is still $(guest_status)"
  return 1
}

force_stop() {
  if [ "$KIND" = docker ]; then ssh_run "docker kill '$GUEST'" >/dev/null; else ssh_run "virsh destroy '$GUEST'" >/dev/null; fi
}

start_guest() {
  if [ "$KIND" = docker ]; then ssh_run "docker start '$GUEST'" >/dev/null; else ssh_run "virsh start '$GUEST'" >/dev/null; fi
}

do_action() {
  case "$1" in
    start)      start_guest && ok "$WHAT started" ;;
    stop)       stop_guest ;;
    restart)
      if [ "$KIND" = docker ]; then ssh_run "docker restart -t $TIMEOUT '$GUEST'" >/dev/null; else ssh_run "virsh reboot '$GUEST'" >/dev/null; fi \
        && ok "$WHAT restarted" ;;
    stop-start) stop_guest && start_guest && ok "$WHAT started again" ;;
    force-stop) force_stop && ok "$WHAT force-stopped" ;;
    force-restart) force_stop && start_guest && ok "$WHAT force-stopped and started" ;;
    describe)
      step "$WHAT on ${SSH_DEST}"
      if [ "$KIND" = docker ]; then
        dk_describe "$GUEST"
      else
        ssh_run "virsh dominfo '$GUEST'"
      fi ;;
  esac
}

# ------------------------------------------------------------------ edits (STANDARD.md §7.8)

VM_ARGS=()
# vm_fetch -> VM_ARGS: lib/edit.py's arguments for the VM: its definition,
# its disks (device, path, capacity in bytes), state and autostart.
vm_fetch() {
  local auto
  edit_dir
  ssh_run "virsh dumpxml --inactive '$GUEST'" >"$EDIT_DIR/vm.xml" || die "can't read $WHAT's definition"
  { printf "g='%s'\n" "$GUEST"; cat <<'REMOTE'
t=$(printf '\t')
virsh domblklist --details "$g" 2>/dev/null | awk 'NR > 2 && $2 == "disk" && $4 != "-" { dev = $3; $1 = $2 = $3 = ""; sub(/^ +/, ""); print dev "\t" $0 }' |
while IFS="$t" read -r dev path; do
  cap=$(virsh domblkinfo "$g" "$dev" 2>/dev/null | awk '/^Capacity/ { print $2 }')
  printf '%s\t%s\t%s\n' "$dev" "$path" "$cap"
done
REMOTE
  } | ssh_script >"$EDIT_DIR/disks"
  auto=$(ssh_run "virsh dominfo '$GUEST'" | awk -F': *' '/^Autostart/ { print $2 }')
  VM_ARGS=(--xml "$EDIT_DIR/vm.xml" --disks "$EDIT_DIR/disks" --state "$STATUS" --autostart "$([ "$auto" = enable ] && echo yes || echo no)")
}

# offer_restart -> after an edit whose changes wait for the next start: a
# shutdown and start, only when asked (--then-restart, or y at the prompt).
offer_restart() {
  [ "$EDIT_PENDING" = 1 ] && [ "$(guest_status)" = running ] || return 0
  if [ "$THEN_RESTART" = 1 ] || { is_interactive && confirm "Shut $WHAT down and start it again now, so they apply?"; }; then
    stop_guest && start_guest && ok "$WHAT started again"
  else
    info "They apply when $WHAT next starts from shut off (--then-restart does it now)."
  fi
}

vm_edit() {
  vm_fetch
  if [ "$VALUES" = 1 ]; then edit_values libvirt "${VM_ARGS[@]}"; return 0; fi
  edit_has_fields || edit_ask libvirt "${VM_ARGS[@]}"
  edit_has_fields || { info "Nothing changed."; return 0; }
  edit_apply libvirt "Edit $WHAT on ${SSH_DEST}" "${VM_ARGS[@]}"
  offer_restart
}

# vm_xml_ok FILE -> 0 when FILE is XML with the same <name> and <uuid> as the
# definition (a changed one would define a second VM on the same disks).
vm_xml_ok() {
  python3 - "$EDIT_DIR/vm.xml" "$1" <<'PY'
import sys, xml.etree.ElementTree as ET
try:
    old, new = ET.parse(sys.argv[1]).getroot(), ET.parse(sys.argv[2]).getroot()
except ET.ParseError as exc:
    sys.exit(f"    not valid XML: {exc}")
for tag in ("name", "uuid"):
    if (old.findtext(tag) or "").strip() != (new.findtext(tag) or "").strip():
        sys.exit(f"    <{tag}> changed: rename with edit --name, never here")
PY
}

vm_raw() {
  edit_dir
  ssh_run "virsh dumpxml --inactive '$GUEST'" >"$EDIT_DIR/vm.xml" || die "can't read $WHAT's definition"
  edit_text "$EDIT_DIR/vm.xml" vm_xml_ok || exit 0
  dk_upload "$EDIT_DIR/vm.xml.new" /tmp/homelab-vm.xml
  ssh_run "mkdir -p ~/.homelab && virsh dumpxml --inactive '$GUEST' > ~/.homelab/'vm-$GUEST.xml' && virsh define /tmp/homelab-vm.xml >/dev/null; rc=\$?; rm -f /tmp/homelab-vm.xml; exit \$rc" \
    || die "virsh define refused it (above): nothing changed"
  ok "defined; the old definition is in ~/.homelab/vm-$GUEST.xml on ${SSH_DEST}"
  [ "$STATUS" != running ] || info "$WHAT is running: the new definition applies when it next starts from shut off."
}

# dg_guest -> picks the guest (--guest, or asks) and says what it is.
dg_guest() {
  pick_guest
  if [ "$KIND" = vm ]; then WHAT="VM '$GUEST'"; else WHAT="container '$GUEST'"; fi
  [ "$VALUES" = 1 ] || info "$WHAT is $STATUS"
}

dg_describe() { dg_guest; do_action describe; }

dg_edit() {
  dg_guest
  if [ "$KIND" = vm ]; then vm_edit
  elif [ "$VALUES" = 1 ]; then dk_edit_values "$GUEST"
  elif [ "$DROP" = 1 ]; then dk_edit "$GUEST" --drop
  else dk_edit "$GUEST"; fi
}

dg_rollback() {
  dg_guest
  [ "$KIND" = docker ] || usage_error "a VM edit keeps no old copy to go back to (raw shows its definition; ~/.homelab keeps raw's last one)"
  dk_rollback "$GUEST"
}

dg_raw() {
  dg_guest
  if [ "$KIND" = vm ]; then vm_raw; else dk_raw "$GUEST"; fi
}

dg_shell() {
  dg_guest
  [ "$KIND" = docker ] || die "VMs have no console over SSH here: use the $DG_WHERE's web UI (VNC)"
  [ "$STATUS" = running ] || die "$WHAT isn't running"
  info "shell in $WHAT (exit or Ctrl-D to come back)"
  ssh_shell "docker exec -it '$GUEST' sh -c 'command -v bash >/dev/null && exec bash || exec sh'"
}

dg_logs() {
  dg_guest
  [ "$KIND" = docker ] || die "VMs have no log over SSH: use the $DG_WHERE's web UI"
  if [ "$FOLLOW" = 1 ]; then
    info "Following; Ctrl-C to stop."
    on_interrupt_return ssh_run "docker logs --tail 20 -f '$GUEST'" || true
  else
    ssh_run "docker logs --tail $LINES '$GUEST'"
  fi
}

# dg_power ACTION -> a power action, only if it fits the guest's status
# (start a stopped one; stop or restart a running one). Confirms first.
dg_power() {
  local ids i fits=0
  dg_guest
  if [ "$STATUS" = running ]; then ids=(stop restart stop-start force-stop force-restart); else ids=(start); fi
  for i in "${ids[@]}"; do [ "$i" = "$1" ] && fits=1; done
  [ "$fits" = 1 ] || die "can't $1 $WHAT: it is $STATUS"
  step "$1: $WHAT on ${SSH_DEST}"
  if ! confirm "Run '$1' on $WHAT (${SSH_DEST})?"; then
    info "Nothing changed (unattended runs need --yes)."
    exit 1
  fi
  do_action "$1"
  info "$WHAT is now $(guest_status)"
}
