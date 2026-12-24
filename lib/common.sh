# shellcheck shell=bash
# Shared helpers for shell scripts. Source it at the top of a script:
#
#   source "${HOMELAB_LIB:-$(dirname "$0")/../../lib}/common.sh"
#
# Written for bash 3.2 (macOS /bin/bash): no associative arrays or mapfile.

if [ -t 1 ]; then
  _c_reset=$'\033[0m'; _c_bold=$'\033[1m'; _c_dim=$'\033[2m'
  _c_red=$'\033[31m'; _c_green=$'\033[32m'; _c_yellow=$'\033[33m'; _c_cyan=$'\033[36m'
else
  _c_reset=; _c_bold=; _c_dim=; _c_red=; _c_green=; _c_yellow=; _c_cyan=
fi

# Ctrl-C stops the script, even if the command it was running (ssh, curl...)
# handled the interrupt itself and exited normally. Exit code 130 tells h9g
# the user stopped it. Scripts may set their own INT trap after sourcing.
trap 'printf "\n" >&2; exit 130' INT

# interrupt_handled -> tells the h9g CLI this playbook handled Ctrl-C
# itself (e.g. stopped following a log), so it shouldn't stop the playbook.
# Call it from your own INT trap. Two quick Ctrl-C still force a stop.
interrupt_handled() { [ -t 2 ] && printf '\033]777;homelab-interrupt-handled\007' >&2; return 0; }

# on_interrupt_return CMD... -> runs CMD; Ctrl-C stops CMD and returns here
# (status 130) instead of ending the playbook.
on_interrupt_return() {
  local rc=0
  trap 'interrupt_handled' INT
  "$@" || rc=$?
  trap 'printf "\n" >&2; exit 130' INT
  return "$rc"
}

step()  { printf '%s==>%s %s%s%s\n' "$_c_cyan" "$_c_reset" "$_c_bold" "$*" "$_c_reset"; }
info()  { printf '    %s\n' "$*"; }
ok()    { printf '    %s✓%s %s\n' "$_c_green" "$_c_reset" "$*"; }
warn()  { printf '    %s!%s %s\n' "$_c_yellow" "$_c_reset" "$*" >&2; }
error() { printf '    %s✗%s %s\n' "$_c_red" "$_c_reset" "$*" >&2; }
die()   { error "$*"; exit 1; }

# log_journal_args SINCE TIMESTAMPS PREVIOUS: journalctl's arguments for a
# logs action's inputs (docs/STANDARD.md §7.1): --since 5m is -S -5min, 1h
# -S -1h (all and "" add nothing), --timestamps -o short-iso-precise,
# --previous -b -1 (the boot before this one). SINCE was checked by its
# input's pattern ([1-9][0-9]*[mh] or all) before the script started.
log_journal_args() {
  local out=""
  case "$1" in
    '' | all) ;;
    *m) out="-S -${1%m}min" ;;
    *h) out="-S -${1%h}h" ;;
    *) usage_error "--since: 5m, 1h or all, not '$1'" ;;
  esac
  if [ "$2" = 1 ]; then out="$out -o short-iso-precise"; fi
  if [ "$3" = 1 ]; then out="$out -b -1"; fi
  printf '%s' "${out# }"
}
# usage_error MESSAGE -> exits 2: the arguments were wrong (docs/STANDARD.md §4).
usage_error() { error "$*"; exit 2; }
dim()   { printf '%s%s%s\n' "$_c_dim" "$*" "$_c_reset"; }

# ------------------------------------------------------------------ prompts
# Convention: ask about unknowns instead of assuming. Offer the configured
# value as the default, and keep a flag for every prompt so scripts also run
# without a terminal. Prompts go to stderr so they never pollute captured
# output. Without a terminal (or with HOMELAB_ASSUME_YES=1) prompts take
# their default; scripts must stop if there is none.

# is_interactive -> 0 when a person can answer prompts.
is_interactive() { [ -t 0 ] && [ "${HOMELAB_ASSUME_YES:-0}" != 1 ]; }

# confirm "Question?" -> 0 for yes. Non-interactive: HOMELAB_ASSUME_YES=1 is
# yes, anything else is no.
confirm() {
  if [ "${HOMELAB_ASSUME_YES:-0}" = 1 ]; then return 0; fi
  [ -t 0 ] || return 1
  local reply
  printf '    %s [y/N] ' "$1" >&2
  read -r reply || return 1
  case "$reply" in y|Y|yes|YES) return 0 ;; *) return 1 ;; esac
}

# ask VAR "Question" [default] -> sets VAR. Enter keeps the default.
ask() {
  local _var=$1 _q=$2 _def=${3:-} _reply=
  if is_interactive; then
    if [ -n "$_def" ]; then printf '    %s [%s]: ' "$_q" "$_def" >&2; else printf '    %s: ' "$_q" >&2; fi
    read -r _reply || _reply=
  fi
  printf -v "$_var" '%s' "${_reply:-$_def}"
}

# choose VAR "Title" "option 1" "option 2" ... -> sets VAR to the 1-based
# number picked. Answer with the number or a name: the whole option, a word in
# it (e.g. "pve-ha" for "192.0.2.21 (pve-ha)") or the start of a word ("force"
# for "force stop"); ambiguous answers list the matches and ask again. Non-interactive: option 1.
# With CHOOSE_FREE=1, text that matches no option sets VAR to 0 and leaves it
# in CHOOSE_TEXT for the caller (e.g. a host name typed at a host question).
# shellcheck disable=SC2034  # read by callers using CHOOSE_FREE
CHOOSE_TEXT=''
_choose_match() { # input option... -> index, "?a, b" if ambiguous, or nothing
  local input=$1; shift
  printf '%s\n' "$@" | awk -v q="$input" '
    { opt[NR] = $0; low = tolower($0)
      if (low == tolower(q)) exact[++ne] = NR
      n = split(low, w, /[[:space:](),:@]+/)
      for (i = 1; i <= n; i++) if (w[i] != "" && w[i] == tolower(q)) { word[++nw] = NR; break }
      for (i = 1; i <= n; i++) if (w[i] != "" && index(w[i], tolower(q)) == 1) { pre[++np] = NR; break } }
    function pick(arr, k,   i, s) { if (k == 1) { print arr[1]; return 1 }
      if (k > 1) { s = "?"; for (i = 1; i <= k; i++) s = s (i > 1 ? ", " : "") opt[arr[i]]; print s; return 1 }
      return 0 }
    END { if (pick(exact, ne)) exit; if (pick(word, nw)) exit; pick(pre, np) }'
}

# shellcheck disable=SC2034  # CHOOSE_TEXT is read by callers
choose() {
  local _var=$1 _title=$2 _i=1 _reply='' _m=''; shift 2
  CHOOSE_TEXT=''
  if ! is_interactive; then printf -v "$_var" '%s' 1; return 0; fi
  printf '    %s%s%s\n' "$_c_bold" "$_title" "$_c_reset" >&2
  for _opt in "$@"; do printf '      %s%d)%s %s\n' "$_c_bold" "$_i" "$_c_reset" "$_opt" >&2; _i=$((_i + 1)); done
  while :; do
    printf '    choice [1]: ' >&2
    read -r _reply || _reply=1
    _reply=${_reply:-1}
    case "$_reply" in
      *[!0-9]*)
        _m=$(_choose_match "$_reply" "$@")
        case "$_m" in
          '?'*) printf '    %s"%s" matches several: %s%s\n' "$_c_yellow" "$_reply" "${_m#?}" "$_c_reset" >&2; continue ;;
          '') if [ "${CHOOSE_FREE:-0}" = 1 ]; then CHOOSE_TEXT=$_reply; printf -v "$_var" '%s' 0; return 0; fi ;;
          *) printf -v "$_var" '%s' "$_m"; return 0 ;;
        esac ;;
      *) if [ "$_reply" -ge 1 ] && [ "$_reply" -le $# ]; then printf -v "$_var" '%s' "$_reply"; return 0; fi ;;
    esac
    printf '    %spick a number from 1 to %d, or type a name%s\n' "$_c_yellow" $# "$_c_reset" >&2
  done
}

# ------------------------------------------------------------------ ssh target
# choose_ssh_target "what" CONFIGURED_HOST CONFIGURED_PORT CONFIGURED_USER
#
# Asks which machine to SSH into: the configured one (default), a host/IP the
# user types, or a Host alias from their ssh config (which works in the
# container too: ~/.ssh is copied in). Flags win over prompts: set
# TARGET_ALIAS, or TARGET_HOST (+ TARGET_PORT, TARGET_USER) before calling.
# Sets SSH_DEST (user@host or alias), SSH_PORT (empty = from ssh config) and
# SSH_HOSTNAME (the real host name, for non-SSH checks such as HTTP).
SSH_DEST='' SSH_PORT='' SSH_HOSTNAME=''

ssh_config_aliases() {
  [ -f "$HOME/.ssh/config" ] || return 0
  awk 'tolower($1) == "host" { for (i = 2; i <= NF; i++) if ($i !~ /[*?!]/ && !seen[$i]++) print $i }' "$HOME/.ssh/config"
}

# known_hostnames -> "host|where" lines, one per host: the values of *_HOST
# settings, then HostName lines in ~/.ssh/config (labelled with their alias).
# A host found in several places is listed once with all its labels.
known_hostnames() {
  {
    env | awk -F= '/^[A-Z][A-Z0-9_]*_HOST=./ && $1 !~ /^HOMELAB_/ { print $2 "|" $1 }'
    if [ -f "$HOME/.ssh/config" ]; then
      awk 'tolower($1) == "host" { n = 0; for (i = 2; i <= NF; i++) if ($i !~ /[*?!]/) a[++n] = $i; next }
           tolower($1) == "match" { n = 0; next }
           tolower($1) == "hostname" && n > 0 { for (i = 1; i <= n; i++) print $2 "|" a[i]; n = 0 }' "$HOME/.ssh/config"
    fi
  } | awk -F'|' '$1 != "" { if (!($1 in w)) { order[++k] = $1; w[$1] = $2 } else if (index(", " w[$1] ", ", ", " $2 ", ") == 0) w[$1] = w[$1] ", " $2 }
                 END { for (i = 1; i <= k; i++) print order[i] "|" w[order[i]] }'
}

# resolve_hostname NAME -> the address ssh would connect to: an ssh config
# alias (e.g. HA_HOST=haos) becomes its HostName; anything else is unchanged.
resolve_hostname() {
  local h=''
  case "$1" in -*) printf '%s\n' "$1"; return 0 ;; esac
  if command -v ssh >/dev/null 2>&1; then
    h=$(ssh -G -- "$1" 2>/dev/null | awk '$1 == "hostname" && !found++ { print $2 }')
  fi
  printf '%s\n' "${h:-$1}"
}

_set_dest_host() { # host port user
  SSH_HOSTNAME=$(resolve_hostname "$1"); SSH_PORT=$2
  SSH_DEST=${3:+$3@}$1
}

# shellcheck disable=SC2034  # SSH_HOSTNAME is read by playbooks
_set_dest_alias() {
  SSH_DEST=$1; SSH_PORT=''
  SSH_HOSTNAME=$(resolve_hostname "$1")
}

choose_ssh_target() {
  local what=$1 host=${2:-} port=${3:-} user=${4:-} pick='' h='' p='' u='' n=''
  if [ -n "${TARGET_ALIAS:-}" ]; then _set_dest_alias "$TARGET_ALIAS"; return 0; fi
  if [ -n "${TARGET_HOST:-}" ]; then _set_dest_host "$TARGET_HOST" "${TARGET_PORT:-$port}" "${TARGET_USER:-$user}"; return 0; fi

  if ! is_interactive; then
    [ -n "$host" ] || die "no $what configured (add the host in h9g: n on the hosts table, or set it in your local.env)"
    _set_dest_host "$host" "$port" "$user"; return 0
  fi

  local options=()
  [ -n "$host" ] && options+=("configured: ${user:+$user@}$host${port:+ port $port}")
  options+=("enter a host name or IP" "use a Host alias from your ssh config")
  info "(type a number, or an ssh alias / host name directly)"
  CHOOSE_FREE=1 choose pick "Which $what?" "${options[@]}"
  if [ "$pick" = 0 ]; then
    # Typed a name: an ssh config alias, else a host name or IP.
    h=$CHOOSE_TEXT
    if ssh_config_aliases | grep -qxF -- "$h"; then _set_dest_alias "$h"; return 0; fi
    case "$h" in -*|*[!A-Za-z0-9._:%@\[\]-]*) die "not an option, ssh alias or host name: '$h'" ;; esac
    ask p "SSH port" "$port"
    ask u "SSH user" "${user:-root}"
    _set_dest_host "$h" "$p" "$u"
    return 0
  fi
  [ -n "$host" ] || pick=$((pick + 1))
  case "$pick" in
    1) _set_dest_host "$host" "$port" "$user" ;;
    2)
      local known=() labels=() line
      while IFS= read -r line; do
        [ -n "$line" ] || continue
        known+=("${line%%|*}"); labels+=("$(printf '%-28s %s' "${line%%|*}" "(${line#*|})")")
      done <<EOF
$(known_hostnames)
EOF
      h=''
      if [ ${#known[@]} -gt 0 ]; then
        choose n "Which host?" "${labels[@]}" "type a host name or IP"
        if [ "$n" -le ${#known[@]} ]; then h=${known[$((n - 1))]}; fi
      fi
      if [ -z "$h" ]; then ask h "Host name or IP" ""; fi
      [ -n "$h" ] || die "no host given"
      case "$h" in -*|*[!A-Za-z0-9._:%@\[\]-]*) die "not a host name or IP: '$h'" ;; esac
      ask p "SSH port" "$port"
      ask u "SSH user" "${user:-root}"
      _set_dest_host "$h" "$p" "$u" ;;
    3)
      local aliases=()
      while IFS= read -r a; do [ -n "$a" ] && aliases+=("$a"); done <<EOF
$(ssh_config_aliases)
EOF
      if [ ${#aliases[@]} -eq 0 ]; then
        ask h "No Host aliases found in ~/.ssh/config. Alias to use" ""
        [ -n "$h" ] || die "no alias given"
        _set_dest_alias "$h"
      else
        choose n "Which ssh config Host?" "${aliases[@]}"
        _set_dest_alias "${aliases[$((n - 1))]}"
      fi ;;
  esac
}

# ssh_run CMD... -> runs on SSH_DEST, non-interactively, no stdin.
# SSH_INNER (e.g. "pct exec 103 --", set by dk_in_ct) runs the remote commands
# of ssh_run, ssh_script and ssh_pipe inside a guest of SSH_DEST instead of on it.
SSH_INNER=${SSH_INNER:-${H9G_INNER:-}}   # H9G_INNER: the context h9g entered (STANDARD.md §7.10)
SSH_INNER_TTY=${SSH_INNER_TTY:-${H9G_INNER_TTY:-}}   # the same, for a terminal (docker exec -it)

# sh_quote WORD -> WORD as one single-quoted sh word.
sh_quote() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }

# _ssh_inner CMD -> CMD, wrapped in SSH_INNER when that is set.
_ssh_inner() { if [ -n "$SSH_INNER" ]; then printf '%s sh -c %s' "$SSH_INNER" "$(sh_quote "$1")"; else printf '%s' "$1"; fi; }

# _ssh_inner_tty CMD -> CMD wrapped for a terminal: SSH_INNER_TTY, else SSH_INNER.
_ssh_inner_tty() { local SSH_INNER=${SSH_INNER_TTY:-$SSH_INNER}; _ssh_inner "$1"; }

# SSH multiplexing: h9g gives each run H9G_SSH_MUX, a folder for control
# sockets (the core's and each pack's apart), so one connection per host
# serves every ssh call of a run and, in system mode, the runs after it for
# H9G_SSH_PERSIST seconds (default 60; 0 or "no" turns it off). Skipped when
# the socket path would be too long for a Unix socket (macOS: 104 bytes,
# with ssh's 41-byte name and its 17-byte temporary suffix).
SSH_MUX=()
if [ -n "${H9G_SSH_MUX:-}" ] && [ "${#H9G_SSH_MUX}" -le 45 ] \
    && [ "${H9G_SSH_PERSIST:-60}" != 0 ] && [ "${H9G_SSH_PERSIST:-60}" != no ] \
    && (umask 077; mkdir -p "$H9G_SSH_MUX") 2>/dev/null && [ -O "$H9G_SSH_MUX" ] && chmod 700 "$H9G_SSH_MUX" 2>/dev/null; then
  SSH_MUX=(-o ControlMaster=auto -o "ControlPath=$H9G_SSH_MUX/%C" -o "ControlPersist=${H9G_SSH_PERSIST:-60}")
fi

# TARGET_JUMP (h9g's, for a VM it entered over ssh: STANDARD.md §7.10) ->
# every ssh goes through that host (ProxyJump), with keys only: a VM's
# address is reached through its host, and nothing ever asks for a password.
SSH_JUMP=()
if [ -n "${TARGET_JUMP:-}" ]; then
  case "$TARGET_JUMP" in -*|*[!A-Za-z0-9._:@%\[\]-]*) die "not a jump host: $TARGET_JUMP" ;; esac
  SSH_JUMP=(-J "$TARGET_JUMP" -o BatchMode=yes)
fi

# ssh_cmd ARG... -> ssh with the multiplexing options (for a playbook's own ssh line).
# shellcheck disable=SC2029  # the caller's words are its remote command, as with ssh itself
ssh_cmd() { ssh ${SSH_MUX[@]+"${SSH_MUX[@]}"} ${SSH_JUMP[@]+"${SSH_JUMP[@]}"} "$@"; }

ssh_run() {
  [ -z "$SSH_INNER" ] || set -- "$(_ssh_inner "$*")"
  ssh_cmd -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new \
      ${SSH_PORT:+-p "$SSH_PORT"} "$SSH_DEST" "$@" </dev/null
}

# ssh_follow CMD -> runs a never-ending CMD (journalctl -f, docker events)
# on SSH_DEST (or in SSH_INNER), its output here as it comes, and makes sure
# it ends there too once this side has gone: every 15 s the remote end
# writes an empty line (readers skip them), and when that fails it stops its
# whole session (sshd gives each its own process group: kill 0). Ends with
# CMD's exit status.
ssh_follow() {
  local cmd=$1
  [ -z "$SSH_INNER" ] || cmd=$(_ssh_inner "$cmd")
  # shellcheck disable=SC2016  # $p and $! are the remote shell's
  ssh_cmd -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new \
      ${SSH_PORT:+-p "$SSH_PORT"} "$SSH_DEST" \
      "{ $cmd; } & p=\$!; (trap '' PIPE; while sleep 15 >/dev/null; do echo || break; done; kill 0) 2>/dev/null &
       wait \$p; r=\$?; kill \$! 2>/dev/null; exit \$r" </dev/null
}

# ssh_pipe CMD <FILE -> runs CMD on SSH_DEST (or in SSH_INNER) with this stdin (uploads).
ssh_pipe() {
  ssh_cmd -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new \
      ${SSH_PORT:+-p "$SSH_PORT"} "$SSH_DEST" "$(_ssh_inner "$1")"
}

# ssh_shell [CMD] -> an interactive login shell (or CMD, e.g. `pct enter 101`)
# on SSH_DEST (inside SSH_INNER when set), attached to this terminal. Pair with `@interrupt: passthrough` so Ctrl-C reaches the shell.
ssh_shell() {
  # Ctrl-C belongs to the remote shell: don't let it end this playbook too
  # (a no-op trap, unlike an ignored signal, isn't inherited by ssh).
  trap ':' INT
  local cmd=${1:-}
  if [ -n "$SSH_INNER" ]; then   # inside a context: its login shell (bash where it has one)
    cmd=$(_ssh_inner_tty "${cmd:-if command -v bash >/dev/null 2>&1; then exec bash -l; else exec sh -l; fi}")
  fi
  ssh_cmd -t -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new \
      ${SSH_PORT:+-p "$SSH_PORT"} "$SSH_DEST" ${cmd:+"$cmd"}
}

# ssh_script <<'EOF' ... EOF -> runs a POSIX sh script (from stdin) on SSH_DEST.
ssh_script() {
  ssh_cmd -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new \
      ${SSH_PORT:+-p "$SSH_PORT"} "$SSH_DEST" "${SSH_INNER:+$SSH_INNER }sh -s"
}

# require_cmd ssh curl ... -> dies naming the first missing command.
require_cmd() {
  local cmd
  for cmd in "$@"; do
    command -v "$cmd" >/dev/null 2>&1 || die "required command not found: $cmd"
  done
}


# wait_until <timeout-seconds> <interval-seconds> <description> <command...>
# Re-runs the command until it succeeds; prints a dot per try. 1 on timeout.
wait_until() {
  local timeout=$1 interval=$2 what=$3; shift 3
  local start now
  start=$(date +%s)
  printf '    waiting for %s ' "$what"
  while :; do
    if "$@" >/dev/null 2>&1; then
      now=$(date +%s); printf ' %sdone%s (%ss)\n' "$_c_green" "$_c_reset" "$((now - start))"
      return 0
    fi
    now=$(date +%s)
    if [ $((now - start)) -ge "$timeout" ]; then
      printf ' %stimed out%s after %ss\n' "$_c_red" "$_c_reset" "$timeout"
      return 1
    fi
    printf '.'
    sleep "$interval"
  done
}

# http_ok <url> -> 0 if the URL answers 2xx within 5 s.
http_ok() {
  local code
  code=$(curl -s -o /dev/null -m 5 -w '%{http_code}' "$1") || return 1
  case "$code" in 2??) return 0 ;; *) return 1 ;; esac
}

# shell_inputs: a guest shell's inputs (STANDARD.md §7.1), checked again
# here as the manifest's patterns do: H9G_IN_SHELL a shell's name (bash sh
# ash zsh) or absolute path, H9G_IN_USER a user name or uid. Both may be empty.
shell_inputs() {
  case "${H9G_IN_SHELL:-}" in
    ''|bash|sh|ash|zsh) ;;
    /*) case "$H9G_IN_SHELL" in *[!A-Za-z0-9._/-]*|*..*) die "not a shell: '$H9G_IN_SHELL'" ;; esac ;;
    *) die "not a shell: '$H9G_IN_SHELL' (bash, sh, ash, zsh or a path)" ;;
  esac
  case "${H9G_IN_USER:-}" in
    '') ;;
    -*|.*|*[!A-Za-z0-9_.-]*) die "not a user: '$H9G_IN_USER' (letters, digits, _ . - only)" ;;
  esac
}
