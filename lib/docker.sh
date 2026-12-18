# shellcheck shell=bash
# Docker on a remote host, shared by the docker page's playbooks and Unraid
# (lib/dockerguests.sh). Source it after lib/common.sh and call the dk_*
# functions after choose_ssh_target.
#
#   dk_valid_name NAME      container/network/volume/stack names: [A-Za-z0-9_.-]
#   dk_valid_image REF      image references: [A-Za-z0-9_.:/@-]
#   dk_valid_cidr / dk_valid_ip / dk_valid_size / dk_valid_number
#   dk_require              stop unless docker answers on SSH_DEST
#   dk_compose_require      stop unless `docker compose` (v2) is there
#   dk_change DESC CMD      show CMD, confirm (default no), run it
#   dk_*_list_script        remote sh scripts behind each --list (see STANDARD.md §9)
#
# Every value that reaches a remote command is checked with a dk_valid_*
# function first, so it can sit inside single quotes as is.

dk_valid_name()   { case "$1" in ''|-*|*[!A-Za-z0-9_.-]*) return 1 ;; esac; }
dk_valid_image()  { case "$1" in ''|-*|*[!A-Za-z0-9_.:/@-]*) return 1 ;; esac; }
dk_valid_cidr()   { case "$1" in ''|*[!0-9A-Fa-f.:/]*|*/*/*) return 1 ;; */*) return 0 ;; *) return 1 ;; esac; }
dk_valid_ip()     { case "$1" in ''|*[!0-9A-Fa-f.:]*) return 1 ;; esac; }
dk_valid_size()   { case "$1" in ''|*[!0-9kKmMgGbB]*|[!0-9]*) return 1 ;; esac; }
dk_valid_number() { case "$1" in ''|*[!0-9.]*|.*) return 1 ;; esac; }

dk_require() {
  [ -n "$SSH_INNER" ] || ssh_run true 2>/dev/null || die "can't SSH to ${DK_WHERE:-$SSH_DEST}${SSH_PORT:+:$SSH_PORT} (host down, wrong port, or key not authorized)"
  ssh_run 'docker version --format "{{.Server.Version}}"' >/dev/null 2>&1 \
    || { [ -z "$SSH_INNER" ] && ssh_run 'command -v pct' >/dev/null 2>&1 \
           && usage_error "${SSH_DEST} is a Proxmox host: pass --vmid ID of a container with Docker (proxmox/ct-docker install)"; } \
    || die "docker doesn't answer on ${DK_WHERE:-$SSH_DEST} (not installed, daemon down, or this user can't use it)"
}

dk_compose_require() {
  ssh_run 'docker compose version' >/dev/null 2>&1 \
    || die "no 'docker compose' (v2) on ${DK_WHERE:-$SSH_DEST}: install the compose plugin first"
}

# dk_change DESC CMD -> the one way a docker playbook changes something: say
# what, show the exact command, confirm and run.
dk_change() {
  step "$1"
  info "  $2"
  if ! confirm "Run it on ${DK_WHERE:-$SSH_DEST}?"; then
    info "Nothing changed (unattended runs need --yes)."
    exit 1
  fi
  ssh_run "$2"
}

# ------------------------------------------------------------------ --list scripts
# Each prints a remote POSIX sh script for ssh_script. Fields are tab-separated;
# lists inside a field are comma-separated. They only read.

# Guest rows (STANDARD.md §9): docker id status name host - - - - image addresses.
# Docker states other than running/paused/restarting count as stopped. Uses
# $h (the hostname) when the script before it set one.
dk_guest_list_script() {
  cat <<'REMOTE'
h=${h:-$(hostname)}
if command -v docker >/dev/null 2>&1; then
  {
    ids=$(docker ps -aq 2>/dev/null)
    [ -z "$ids" ] || docker inspect -f 'I{{"\t"}}{{.Name}}{{"\t"}}{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}{{"\t"}}{{.State.Pid}}{{"\t"}}{{.Config.Image}}{{"\t"}}{{.Image}}' $ids 2>/dev/null
    docker images --no-trunc --format 'G{{"\t"}}{{.Repository}}:{{.Tag}}{{"\t"}}{{.ID}}' 2>/dev/null
    # Unraid's own update check (its Docker page): an image whose status is "false" has a newer one.
    f=/var/lib/docker/unraid-update-status.json
    if [ -r "$f" ] && command -v php >/dev/null 2>&1; then
      php -r '$s = json_decode((string) file_get_contents($argv[1]), true);
              foreach ((array) $s as $k => $v) if (is_array($v) && ($v["status"] ?? "") === "false") echo "N\t$k\n";' "$f" 2>/dev/null
    fi
    docker ps -a --format 'P{{"\t"}}{{.Names}}{{"\t"}}{{.State}}{{"\t"}}{{.Image}}' 2>/dev/null
    up=$(docker ps -q 2>/dev/null)
    [ -z "$up" ] || docker stats --no-stream --format 'S{{"\t"}}{{.Name}}{{"\t"}}{{.CPUPerc}}{{"\t"}}{{.MemUsage}}' $up 2>/dev/null
    printf 'U\t%s\t%s\n' "$(cut -d' ' -f1 /proc/uptime 2>/dev/null)" "$(getconf CLK_TCK 2>/dev/null || echo 100)"
  } | awk -F'\t' -v h="$h" '
    function bytes(s,   u, m) { u = s; sub(/^[0-9.]+ */, "", u); m = 1
      if (u ~ /^Ki/) m = 1024; else if (u ~ /^Mi/) m = 1048576; else if (u ~ /^Gi/) m = 1073741824
      else if (u ~ /^Ti/) m = 1099511627776; else if (u ~ /^[kK]/) m = 1e3; else if (u ~ /^M/) m = 1e6
      else if (u ~ /^G/) m = 1e9; else if (u ~ /^T/) m = 1e12
      return sprintf("%.0f", (s + 0) * m) }
    # How long a process has run: the system uptime less its start (field 22 of
    # /proc/PID/stat, counted after the ")" that ends its name), in clock ticks.
    function age(pid,   line, rest, f) { if (pid + 0 <= 0 || boot == "") return ""
      line = ""; if ((getline line < ("/proc/" pid "/stat")) <= 0) return ""
      close("/proc/" pid "/stat"); rest = substr(line, match(line, /\)[^)]*$/) + 2)
      split(rest, f, " "); return sprintf("%.0f", boot - f[20] / tick) }
    # An image named without a tag is :latest (how docker images and Unraid name it).
    function tagged(i) { return (i ~ /@/ || i ~ /:[^\/]*$/) ? i : i ":latest" }
    $1 == "I" { n = $2; sub(/^\//, "", n); a = $3; gsub(/ +$/, "", a); gsub(/ +/, ",", a); addr[n] = a; pid[n] = $4
                ref[n] = tagged($5); runs[n] = $6; if ($5 != "") made[n] = $5; next }
    $1 == "G" { tagid[$2] = $3; next }
    $1 == "N" { newer[tagged($2)] = 1; next }
    $1 == "P" { order[++np] = $2; st[$2] = $3; img[$2] = ($2 in made) ? made[$2] : $4; next }
    $1 == "S" { c = $3; sub(/%$/, "", c); cpu[$2] = c; split($4, m, " / "); mem[$2] = bytes(m[1]); max[$2] = bytes(m[2]); next }
    $1 == "U" { boot = $2; tick = ($3 + 0 > 0) ? $3 : 100 }
    END { for (i = 1; i <= np; i++) { n = order[i]; s = st[n]
            if (s != "running" && s != "paused" && s != "restarting") s = "stopped"
            # Updates: a newer image upstream (Unraid knows), or one pulled that it does not run yet.
            if (newer[ref[n]]) img[n] = img[n] " [update available]"
            else if (ref[n] in tagid && runs[n] != "" && tagid[ref[n]] != runs[n]) img[n] = img[n] " [new image pulled]"
            printf "docker\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n", n, s, n, h, cpu[n], mem[n], max[n],
                   (s == "stopped") ? "" : age(pid[n]), img[n], addr[n] } }'
fi
REMOTE
}

# network name id driver scope subnets gateways containers
dk_network_list_script() {
  cat <<'REMOTE'
ids=$(docker network ls -q)
[ -n "$ids" ] && docker network inspect -f '{{.Name}}{{"\t"}}{{.Id}}{{"\t"}}{{.Driver}}{{"\t"}}{{.Scope}}{{"\t"}}{{range .IPAM.Config}}{{index . "Subnet"}} {{end}}{{"\t"}}{{range .IPAM.Config}}{{with index . "Gateway"}}{{.}} {{end}}{{end}}{{"\t"}}{{range .Containers}}{{.Name}} {{end}}' $ids \
  | awk -F'\t' -v OFS='\t' '{ for (i = 5; i <= 7; i++) { gsub(/ +$/, "", $i); gsub(/ +/, ",", $i) }
                             print "network", $1, substr($2, 1, 12), $3, $4, $5, $6, $7 }'
REMOTE
}

# volume name driver mountpoint used-by
dk_volume_list_script() {
  cat <<'REMOTE'
{
  docker ps -a --no-trunc --format 'M{{"\t"}}{{.Names}}{{"\t"}}{{.Mounts}}'
  ids=$(docker volume ls -q)
  [ -z "$ids" ] || docker volume inspect -f 'V{{"\t"}}{{.Name}}{{"\t"}}{{.Driver}}{{"\t"}}{{.Mountpoint}}' $ids
} | awk -F'\t' -v OFS='\t' '
    $1 == "M" { n = split($3, v, ","); for (i = 1; i <= n; i++) used[v[i]] = (used[v[i]] ? used[v[i]] "," : "") $2; next }
    $1 == "V" { print "volume", $2, $3, $4, used[$2] }'
REMOTE
}

# image ref id size created used-by (containers using it)
dk_image_list_script() {
  cat <<'REMOTE'
{
  ids=$(docker ps -aq)
  [ -z "$ids" ] || docker inspect -f 'U{{"\t"}}{{.Image}}{{"\t"}}{{.Name}}' $ids
  docker image ls --no-trunc --format 'I{{"\t"}}{{.Repository}}:{{.Tag}}{{"\t"}}{{.ID}}{{"\t"}}{{.Size}}{{"\t"}}{{.CreatedSince}}'
} | awk -F'\t' -v OFS='\t' '
    $1 == "U" { n = $3; sub(/^\//, "", n); used[$2] = (used[$2] ? used[$2] "," : "") n; next }
    $1 == "I" { id = $3; sub(/^sha256:/, "", id); print "image", $2, substr(id, 1, 12), $4, $5, used[$3] }'
REMOTE
}

# dk_describe NAME -> a container's settings, readable: image, state, restart
# policy, limits, every network with its IP, ports, mounts, compose project.
dk_describe() {
  dk_valid_name "$1" || die "not a container name: $1"
  ssh_run "docker inspect -f 'Name:     {{.Name}}
Image:    {{.Config.Image}}
State:    {{.State.Status}} (since {{.State.StartedAt}}){{with index .State \"Health\"}}, health {{.Status}}{{end}}
Restart:  {{.HostConfig.RestartPolicy.Name}}
Networks:{{range \$n, \$v := .NetworkSettings.Networks}}
  {{\$n}}: {{if \$v.IPAddress}}{{\$v.IPAddress}}/{{\$v.IPPrefixLen}} via {{\$v.Gateway}}{{else}}(no address){{end}}{{if \$v.MacAddress}}  mac {{\$v.MacAddress}}{{end}}{{end}}
Ports:{{range \$p, \$b := .NetworkSettings.Ports}}
  {{\$p}}{{if \$b}} <- {{range \$b}}{{.HostIp}}:{{.HostPort}} {{end}}{{else}} (not published){{end}}{{end}}
Mounts:{{range .Mounts}}
  {{with index . \"Name\"}}{{.}}{{else}}{{.Source}}{{end}} -> {{.Destination}} ({{.Type}}{{if not .RW}}, read-only{{end}}){{end}}
Compose:  {{with index .Config.Labels \"com.docker.compose.project\"}}{{.}}{{else}}-{{end}}' '$1' && docker inspect -f '{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}' '$1' | awk '{ printf \"Limits:   cpus %s, memory %s\\n\", (\$1 > 0 ? \$1 / 1e9 : \"-\"), (\$2 > 0 ? int(\$2 / 1048576) \"M\" : \"-\") }'"
}

# dk_pick VAR WHAT REMOTE_CMD -> VAR = one of the names REMOTE_CMD prints (one
# per line), asked with choose. Without a terminal: a usage error naming WHAT.
dk_pick() {
  local _var=$1 _what=$2 _cmd=$3 _names=() _line _pick
  is_interactive || usage_error "which $_what? pass it (try --help)"
  while IFS= read -r _line; do [ -n "$_line" ] && _names+=("$_line"); done <<EOF2
$(ssh_run "$_cmd")
EOF2
  [ ${#_names[@]} -gt 0 ] || die "no ${_what}s on ${DK_WHERE:-$SSH_DEST}"
  choose _pick "Which $_what?" "${_names[@]}"
  printf -v "$_var" '%s' "${_names[$((_pick - 1))]}"
}

# dk_table HEADER... < rows -> the --list rows (kind word dropped) as an aligned
# table; empty fields show as "-".
dk_table() {
  awk -F'\t' -v hdr="$*" '
    BEGIN { nh = split(hdr, H, " "); for (i = 1; i <= nh; i++) w[i] = length(H[i]) }
    NF { n++; for (i = 2; i <= NF; i++) { v = ($i == "") ? "-" : $i; R[n, i - 1] = v; if (length(v) > w[i - 1]) w[i - 1] = length(v) } }
    END { for (i = 1; i <= nh; i++) printf "%-*s%s", w[i], H[i], (i < nh ? "   " : "\n")
          for (r = 1; r <= n; r++) for (i = 1; i <= nh; i++) printf "%-*s%s", w[i], R[r, i], (i < nh ? "   " : "\n")
          if (!n) print "(none)" }'
}

# dk_target -> choose the Docker host (TARGET_* from host commands, or asked)
# and make sure docker answers there.
dk_target() {
  require_cmd ssh
  choose_ssh_target "Docker host" "" "${DOCKER_SSH_PORT:-22}" "${DOCKER_SSH_USER:-}"
  [ -z "${DK_VMID:-}" ] || dk_in_ct "$DK_VMID"
  dk_require
}

# dk_in_ct VMID -> the remote commands run inside Proxmox container VMID on
# SSH_DEST, through `pct exec` (STANDARD.md §7.2.3). It must be running.
DK_VMID='' DK_WHERE=''    # the playbook sets DK_VMID from --vmid
dk_in_ct() {
  local st
  case "$1" in ''|*[!0-9]*) usage_error "--vmid must be a number: $1" ;; esac
  ssh_run 'command -v pct' >/dev/null 2>&1 || usage_error "--vmid: ${SSH_DEST} isn't a Proxmox host (no pct)"
  st=$(ssh_run "pct status $1" 2>/dev/null) || die "no container $1 on ${SSH_DEST}"
  case "$st" in *running*) ;; *) die "container $1 isn't running ($st): h9g <host> ct/$1 start" ;; esac
  SSH_INNER="pct exec $1 --"
  DK_WHERE="CT $1 on ${SSH_DEST}"
}

# dk_valid_path PATH -> an absolute path that can sit inside single quotes.
dk_valid_path() { case "$1" in /*) ;; *) return 1 ;; esac; case "$1" in *[!A-Za-z0-9_./\ -]*|*..*) return 1 ;; esac; }

# dk_upload LOCAL REMOTE -> copies a local file to REMOTE (a checked path) on SSH_DEST.
dk_upload() {
  dk_valid_path "$2" || die "not a safe path: $2"
  ssh_pipe "cat > '$2'" <"$1"
}

# Stack rows (STANDARD.md §7.2, §9): stack name status services running file.
# Projects docker compose knows (up or stopped), then compose files in
# directories under STACKS_DIR (arg 1, may be empty) that aren't up yet.
dk_stack_list_script() {
  printf "d='%s'\n" "$1"
  cat <<'REMOTE'
{
  docker compose ls -a --format json 2>/dev/null | awk '{ gsub(/\},\{/, "}\n{"); print }' | sed 's/^/C /'
  if [ -n "$d" ] && [ -d "$d" ]; then
    for dir in "$d"/*/; do
      for f in compose.yaml compose.yml docker-compose.yaml docker-compose.yml; do
        [ -f "$dir$f" ] || continue
        printf 'D\t%s\t%s\n' "$(basename "$dir" | tr 'A-Z' 'a-z')" "$dir$f"
        break
      done
    done
  fi
} | awk '
  function field(k,   r) { if (match($0, "\"" k "\":\"[^\"]*\"")) { r = substr($0, RSTART, RLENGTH); sub(/^"[^"]*":"/, "", r); sub(/"$/, "", r); return r } return "" }
  /^C / { n = field("Name"); if (n == "") next
    st = field("Status"); f = field("ConfigFiles"); sub(/,.*/, "", f)
    run = 0; all = 0; s = st
    while (match(s, /[a-z]+\([0-9]+\)/)) { part = substr(s, RSTART, RLENGTH); c = part; gsub(/[^0-9]/, "", c)
      all += c; if (part ~ /^running/) run += c; s = substr(s, RSTART + RLENGTH) }
    known[n] = 1
    printf "stack\t%s\t%s\t%d\t%d\t%s\n", n, (run > 0 ? "running" : "stopped"), all, run, f; next }
  /^D\t/ { split($0, p, "\t"); if (!(p[2] in known)) printf "stack\t%s\tdown\t0\t0\t%s\n", p[2], p[3] }'
REMOTE
}

# ------------------------------------------------------------------ stacks (STANDARD.md §7.2, §7.2.2)
# Playbooks working on a stack set DIR (--dir) and STACK before these.

# dk_stacks_dir -> DIR: --dir, else <PREFIX>_STACKS_DIR of the host's setting
# (TARGET_KEY NAS_HOST -> NAS_STACKS_DIR), else the platform's
# (TARGET_PLATFORM unraid -> UNRAID_STACKS_DIR, any other -> DOCKER_STACKS_DIR);
# never guessed. A pack gets only the settings it declares, so for one the
# platform's is what reaches it. A usage error for an unsafe path.
dk_stacks_dir() {
  local var
  if [ -z "$DIR" ] && [ -n "$DK_VMID" ]; then
    # In a Proxmox container: <PREFIX>_CT_STACKS_DIR, else PVE_CT_STACKS_DIR.
    var="${TARGET_KEY:+${TARGET_KEY%HOST}CT_STACKS_DIR}"
    case "$var" in *[!A-Z0-9_]*) var='' ;; esac
    [ -z "$var" ] || DIR=${!var:-}
    DIR=${DIR:-${PVE_CT_STACKS_DIR:-}}
  fi
  if [ -z "$DIR" ] && [ -z "$DK_VMID" ] && [ -n "${TARGET_KEY:-}" ]; then
    var="${TARGET_KEY%HOST}STACKS_DIR"
    case "$var" in *[!A-Z0-9_]*) var='' ;; esac
    [ -z "$var" ] || DIR=${!var:-}
  fi
  if [ -z "$DIR" ] && [ -z "$DK_VMID" ]; then
    case "${TARGET_PLATFORM:-}" in
      unraid) DIR=${UNRAID_STACKS_DIR:-} ;;
      *) DIR=${DOCKER_STACKS_DIR:-} ;;   # docker, and hosts given the docker pack (<PREFIX>_PACKS)
    esac
  fi
  DIR=${DIR%/}
  [ -z "$DIR" ] || dk_valid_path "$DIR" || usage_error "--dir must be an absolute path without quotes or '..': $DIR"
}

# dk_need_dir -> dies naming the setting when there's no stacks directory.
dk_need_dir() {
  if [ -n "$DK_VMID" ]; then
    [ -n "$DIR" ] || die "no compose projects folder: set PVE_CT_STACKS_DIR in your local.env (~/.config/h9g), or pass --dir"
  fi
  local platform=''
  case "${TARGET_PLATFORM:-}" in unraid) platform=' (or UNRAID_STACKS_DIR)' ;; *) platform=' (or DOCKER_STACKS_DIR)' ;; esac
  [ -n "$DIR" ] || die "no compose projects folder: set ${TARGET_KEY:+${TARGET_KEY%HOST}}STACKS_DIR$platform in your local.env (~/.config/h9g), or pass --dir"
}

# dk_override_name FILE -> the override Compose pairs with FILE:
# docker-compose.yaml -> docker-compose.override.yaml (compose.yml -> compose.override.yml).
dk_override_name() { local b=${1%.*}; printf '%s.override.%s\n' "$b" "${1##*.}"; }

# shellcheck disable=SC2034  # WORK and OVERRIDE are for the caller
# dk_need_stack -> STACK (asked when empty), FILE (its compose file), WORK (its
# directory) and OVERRIDE (FILE's override when there is one, else empty).
dk_need_stack() {
  local all names=() line pick o
  all=$(dk_stack_list_script "$DIR" | ssh_script)
  if [ -z "$STACK" ]; then
    is_interactive || usage_error "which stack? pass it (try --help)"
    while IFS=$'\t' read -r _ n st _ _ _; do [ -n "$n" ] && names+=("$(printf '%-24s %s' "$n" "$st")"); done <<<"$all"
    [ ${#names[@]} -gt 0 ] || die "no compose projects on ${DK_WHERE:-$SSH_DEST}${DIR:+ (or in $DIR)}"
    choose pick "Which stack?" "${names[@]}"
    STACK=$(printf '%s\n' "$all" | sed -n "${pick}p" | cut -f2)
  fi
  line=$(printf '%s\n' "$all" | awk -F'\t' -v s="$STACK" '$2 == s')
  [ -n "$line" ] || die "no compose project '$STACK' on ${DK_WHERE:-$SSH_DEST}${DIR:+ (or in $DIR)}"
  FILE=$(printf '%s\n' "$line" | cut -f6)
  dk_valid_path "$FILE" || die "compose project '$STACK' has an unusual compose file path ($FILE): use docker compose there by hand"
  WORK=$(dirname "$FILE")
  o=$(dk_override_name "$FILE")
  OVERRIDE=''
  if ssh_run "[ -f '$o' ]"; then OVERRIDE=$o; fi
}

# dk_compose_files -> "-f 'FILE'" and, when there is one, "-f 'OVERRIDE'".
dk_compose_files() { printf '%s' "-f '$FILE'"; [ -z "$OVERRIDE" ] || printf '%s' " -f '$OVERRIDE'"; }

# ------------------------------------------------------------------ edits (STANDARD.md §7.8)
# Need lib/edit.sh sourced too. The field flags are recorded with edit_flag.

# dk_fetch NAME -> DK_ARGS: lib/edit.py's arguments for container NAME: its
# inspect, its image, and its Unraid template or compose file when it has one.
DK_ARGS=()
dk_fetch() {
  local name=$1 d meta files wd file
  edit_dir
  d=$EDIT_DIR
  ssh_run "docker inspect '$name'" >"$d/inspect.json" 2>/dev/null || die "no container '$name' on ${DK_WHERE:-$SSH_DEST}"
  ssh_run "docker image inspect \"\$(docker inspect -f '{{.Image}}' '$name')\"" >"$d/image.json" 2>/dev/null \
    || echo '[]' >"$d/image.json"
  DK_ARGS=(--inspect "$d/inspect.json" --image "$d/image.json")
  if ssh_run "cat '/boot/config/plugins/dockerMan/templates-user/my-$name.xml'" >"$d/template.xml" 2>/dev/null \
      && [ -s "$d/template.xml" ]; then
    DK_ARGS+=(--template "$d/template.xml")
    return 0
  fi
  meta=$(ssh_run "docker inspect -f '{{index .Config.Labels \"com.docker.compose.project.config_files\"}}|{{index .Config.Labels \"com.docker.compose.project.working_dir\"}}' '$name'")
  files=${meta%%|*} wd=${meta#*|}
  [ -n "$files" ] || return 0
  file=${files%%,*}
  case "$file" in /*) ;; *) file="$wd/$file" ;; esac
  { dk_valid_path "$file" && dk_valid_path "$wd"; } || die "'$name' comes from a compose file at an unusual path ($file): edit it by hand"
  ssh_run "cat '$file'" >"$d/compose.yaml" 2>/dev/null || die "'$name' comes from $file, which isn't on ${DK_WHERE:-$SSH_DEST} any more"
  DK_ARGS+=(--compose-file "$d/compose.yaml" --compose-path "$file" --compose-dir "$wd" --compose-files "$files")
}

# dk_edit_values NAME -> the --values rows for container NAME.
dk_edit_values() { dk_fetch "$1"; edit_values container "${DK_ARGS[@]}"; }

# dk_edit NAME [--drop] -> edit container NAME with the recorded fields (asked
# at a terminal when there are none).
dk_edit() {
  local name=$1
  shift
  dk_fetch "$name"
  edit_has_fields || edit_ask container "${DK_ARGS[@]}"
  edit_has_fields || { info "Nothing changed."; exit 0; }
  edit_apply container "Edit container '$name' on ${DK_WHERE:-$SSH_DEST}" "${DK_ARGS[@]}" "$@"
}

# dk_rollback NAME -> swap container NAME and the NAME-homelab-old an edit kept.
dk_rollback() {
  local name=$1 d
  edit_dir
  d=$EDIT_DIR
  ssh_run "docker inspect '$name'" >"$d/inspect.json" 2>/dev/null || die "no container '$name' on ${DK_WHERE:-$SSH_DEST}"
  ssh_run "docker inspect '$name-homelab-old'" >"$d/kept.json" 2>/dev/null || echo '[]' >"$d/kept.json"
  edit_rollback --inspect "$d/inspect.json" --kept "$d/kept.json"
}

# dk_edit_flag FLAG VALUE -> 0 if FLAG is one of the container fields (and records it).
dk_edit_flag() {
  case "$1" in
    --name|--image|--command|--entrypoint|--restart|--cpus|--memory|--publish|--env|--mount|--net|--label|\
--hostname|--run-as|--device|--cap-add|--cap-drop|--privileged|--log-driver|--log-opt|--health-cmd)
      edit_flag "${1#--}" "$2" ;;
    *) return 1 ;;
  esac
}

# dk_compose_of NAME -> sets DK_PROJECT and DK_COMPOSE_FILE (the first of its
# compose files, as the docker host sees it) for a container compose made;
# returns 1 for one it didn't (plain and Unraid template containers).
dk_compose_of() {
  local labels
  labels=$(ssh_run "docker inspect -f '{{index .Config.Labels \"com.docker.compose.project\"}}|{{index .Config.Labels \"com.docker.compose.project.config_files\"}}' '$1'" 2>/dev/null) \
    || die "no container '$1' on ${DK_WHERE:-$SSH_DEST}"
  DK_PROJECT=${labels%%|*}
  DK_COMPOSE_FILE=${labels#*|}
  DK_COMPOSE_FILE=${DK_COMPOSE_FILE%%,*}
  [ -n "$DK_PROJECT" ] || return 1
  dk_valid_name "$DK_PROJECT" || die "unusual compose project name: $DK_PROJECT"
  [ -n "$DK_COMPOSE_FILE" ] || die "'$1' is in compose project '$DK_PROJECT', but its compose file isn't recorded (labels)"
  dk_valid_path "$DK_COMPOSE_FILE" || die "not a safe path: $DK_COMPOSE_FILE"
}

# dk_show_compose NAME -> prints the compose file container NAME comes from.
dk_show_compose() {
  dk_compose_of "$1" || usage_error "'$1' isn't defined by a compose file (no compose project): container info shows its settings"
  step "$DK_COMPOSE_FILE (compose project $DK_PROJECT)"
  ssh_run "cat '$DK_COMPOSE_FILE'" || die "can't read $DK_COMPOSE_FILE on ${DK_WHERE:-$SSH_DEST}"
}

# dk_raw NAME -> edits the text that defines container NAME: a compose
# container's compose file, in $EDITOR, checked by docker compose on the
# host, diffed and confirmed before it is saved (dk_write_compose, as
# stack edit does). Nothing is deployed: stack up does that. Plain and
# template containers have no text of their own: edit takes every setting.
dk_raw() {
  local start
  dk_compose_of "$1" || usage_error "'$1' isn't defined by a file (compose): edit takes every setting"
  start=$(mktemp "${TMPDIR:-/tmp}/homelab-orig.XXXXXX")
  ssh_run "cat '$DK_COMPOSE_FILE'" >"$start" || { rm -f "$start"; die "can't read $DK_COMPOSE_FILE"; }
  if dk_write_compose "$DK_COMPOSE_FILE" "$start"; then
    info "deploy it with: compose up $DK_PROJECT (U on the compose view)"
  fi
  rm -f "$start"
}

# dk_write_compose REMOTE_FILE START -> edit START (a local file) in $EDITOR
# until docker compose accepts it on the host, show the diff, ask, then save
# it (the old one kept as REMOTE_FILE.homelab-bak). Returns 1 when nothing
# was saved.
dk_write_compose() {
  local remote=$1 start=$2 work tmp dir check
  [ -t 0 ] && [ -t 1 ] || usage_error "${ACTION:-edit} opens an editor: it needs a terminal"
  dk_valid_path "$remote" || die "not a safe path: $remote"
  work=$(mktemp -d "${TMPDIR:-/tmp}/homelab-stack.XXXXXX")
  tmp="$work/compose.yaml"
  cp "$start" "$tmp"
  dir=$(dirname "$remote")
  check="$dir/.homelab-check.yaml"
  local ed=${VISUAL:-${EDITOR:-vi}}
  command -v "${ed%% *}" >/dev/null 2>&1 || { warn "editor '$ed' isn't available here: using vi"; ed='vi'; }
  while :; do
    # shellcheck disable=SC2086  # "code -w" is a command and its flag
    $ed "$tmp"
    if cmp -s "$start" "$tmp"; then info "No changes: nothing saved."; rm -rf "$work"; return 1; fi
    ssh_run "mkdir -p '$dir'"
    dk_upload "$tmp" "$check"
    if ssh_run "cd '$dir' && docker compose -f '$check' config --quiet"; then
      ssh_run "rm -f '$check'"
      break
    fi
    ssh_run "rm -f '$check'"
    warn "docker compose rejected it (above)"
    confirm "Edit it again?" || { info "Nothing saved."; rm -rf "$work"; return 1; }
  done
  step "Changes to $remote"
  diff -u "$start" "$tmp" | sed '1,2d' || true
  if ! confirm "Save it on ${DK_WHERE:-$SSH_DEST}?"; then info "Nothing saved."; rm -rf "$work"; return 1; fi
  ssh_run "[ ! -f '$remote' ] || cp '$remote' '$remote.homelab-bak'"
  dk_upload "$tmp" "$remote"
  rm -rf "$work"
  ok "saved $remote (the old one is $remote.homelab-bak)"
}
