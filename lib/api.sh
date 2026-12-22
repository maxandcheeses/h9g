# shellcheck shell=bash
# API calls for actions that run over a host's API connection (docs/STANDARD.md
# §16; H9G_VIA=api). h9g gives the run TARGET_API_URL, TARGET_API_PIN or
# TARGET_API_CA, and TARGET_API_TOKEN_FILE (a copy of the token made for this
# run). The pack's lib says how the token becomes a header, once:
#
#   api_header 'Authorization: PVEAPIToken=%s'
#   api_get /api2/json/version
#   api_post /api2/json/nodes/pve/qemu/101/status/start '{}'
#   api_delete /api2/json/...
#
# The token is read into this shell only: each call hands curl its header
# through a pipe (-H @<(...)), never on a command line, in the environment,
# in a file or in output. https is verified by the pin (curl's
# --pinnedpubkey, which is the whole check) or the CA (--cacert; "system":
# the system's store); plain http only when h9g allowed it (<PREFIX>_API_PLAIN).
# Answers are JSON on stdout; a failure says METHOD PATH and the status on
# stderr and returns 1.

API_TIMEOUT=${API_TIMEOUT:-20}
_API_PRE='' _API_POST='' _API_SET=0
_API_TOKEN=''

api_ready() { [ "${H9G_VIA:-}" = api ] && [ -n "${TARGET_API_URL:-}" ] && [ -r "${TARGET_API_TOKEN_FILE:-}" ]; }

# api_header FORMAT: the auth header, FORMAT with %s for the token.
api_header() {
  case "$1" in *%s*) ;; *) echo "api_header: the format needs a %s for the token" >&2; return 2 ;; esac
  api_ready || { echo "api: this run has no API connection (H9G_VIA=${H9G_VIA:-ssh})" >&2; return 1; }
  _API_PRE=${1%%"%s"*} _API_POST=${1#*"%s"} _API_SET=1
  IFS= read -r _API_TOKEN <"$TARGET_API_TOKEN_FILE" || [ -n "$_API_TOKEN" ] \
    || { echo "api: the token file is empty" >&2; return 1; }
}

# api_call METHOD PATH [BODY]: one request; the body (JSON) on stdout.
api_call() {
  local method=$1 path=$2 body=${3-} out code tls proto data
  case "$path" in /*) ;; *) echo "api: a path starts with /: $path" >&2; return 2 ;; esac
  case "$path" in *[!A-Za-z0-9._~%/+=\&?:@,-]*) echo "api: bad characters in $path" >&2; return 2 ;; esac
  [ "$_API_SET" = 1 ] || { echo "api: api_header first" >&2; return 2; }
  proto='=https'
  case "$TARGET_API_URL" in http://*) proto='=http' ;; esac
  tls=() data=()
  [ -z "$body" ] || data=(-H 'Content-Type: application/json' --data-binary @-)
  if [ -n "${TARGET_API_PIN:-}" ]; then tls=(--insecure --pinnedpubkey "$TARGET_API_PIN")   # the pin is the check
  elif [ -n "${TARGET_API_CA:-}" ] && [ "$TARGET_API_CA" != system ]; then tls=(--cacert "$TARGET_API_CA")
  fi
  out=$(printf '%s' "$body" | curl -q --silent --show-error --proto "$proto" --proto-redir "$proto" \
          --connect-timeout 5 --max-time "$API_TIMEOUT" ${tls[@]+"${tls[@]}"} \
          -X "$method" -H @<(printf '%s%s%s\n' "$_API_PRE" "$_API_TOKEN" "$_API_POST") \
          -H 'Accept: application/json' \
          ${data[@]+"${data[@]}"} \
          -w '\n%{http_code}' -- "${TARGET_API_URL}${path}") || {
    echo "api: $method $path: no answer from ${TARGET_API_URL} (curl $?)" >&2; return 1; }
  code=${out##*$'\n'}
  out=${out%$'\n'*}
  case "$code" in
    2??) printf '%s\n' "$out" ;;
    *) echo "api: $method $path answered $code: $(printf '%s' "$out" | head -c 300)" >&2; return 1 ;;
  esac
}

api_get() { api_call GET "$1"; }
api_post() { api_call POST "$1" "${2-}"; }
api_delete() { api_call DELETE "$1"; }
