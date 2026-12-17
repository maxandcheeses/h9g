#!/usr/bin/env bash
# Run tests/smoke.sh in the supported Linux distros: Debian, Alpine, Fedora
# (needs docker or podman).
# Usage: tests/distros.sh [image ...]
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
ENGINE=$(command -v docker || command -v podman) || { echo "needs docker or podman"; exit 1; }

# image|install command (python3, bash, iproute2, curl, ssh client)
DISTROS=(
  "debian:12|apt-get update -qq && apt-get install -y -qq python3 iproute2 curl openssh-client >/dev/null"
  "alpine:3.20|apk add -q python3 bash curl openssh-client"
  "fedora:41|dnf install -y -q python3 iproute openssh-clients >/dev/null"
)

pass=0; fail=0; failed=()
for entry in "${DISTROS[@]}"; do
  image=${entry%%|*}; install=${entry#*|}
  if [ $# -gt 0 ] && ! printf '%s\n' "$@" | grep -qx "$image"; then continue; fi
  printf '%-22s ' "$image"
  log=$("$ENGINE" run --rm -v "$PWD:/src:ro" "$image" sh -c "
      $install && cp -R /src /tmp/w && rm -rf /tmp/w/.git && sh /tmp/w/tests/smoke.sh /tmp/w" 2>&1)
  if printf '%s' "$log" | grep -q SMOKE-OK; then
    pass=$((pass + 1)); echo "ok   $(printf '%s' "$log" | grep -m1 '^version:' | sed 's/^version: //') | $(printf '%s' "$log" | grep -m1 '  os ' | sed 's/^ *os *//')"
  else
    fail=$((fail + 1)); failed+=("$image"); echo "FAIL"; printf '%s\n' "$log" | tail -15 | sed 's/^/    /'
  fi
done
echo "passed $pass, failed $fail${failed:+: ${failed[*]}}"
[ "$fail" = 0 ]
