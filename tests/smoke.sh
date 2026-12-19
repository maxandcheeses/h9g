#!/bin/sh
# Smoke test of the launcher and the engine in system mode on whatever OS runs it.
# Usage: tests/smoke.sh [path-to-repo-copy]
# It changes config/ and playbooks/, so it never runs on this checkout: with no
# argument it copies the repo to a temporary folder first.
set -eu
if [ $# -eq 0 ]; then
  src=$(cd "$(dirname "$0")/.." && pwd)
  tmp=$(mktemp -d "${TMPDIR:-/tmp}/homelab-smoke.XXXXXX")
  trap 'rm -rf "$tmp"' EXIT
  cp -R "$src" "$tmp/copy" && rm -rf "$tmp/copy/.git"
  set -- "$tmp/copy"
fi
# A copy has no .git; a checkout does. Never modify a checkout's config.
if [ -e "$1/.git" ]; then echo "refusing to run on a git checkout ($1); pass a copy without .git" >&2; exit 2; fi
cd "$1"
./h9g --version | sed "s/^/version: /"
printf '{"mode":"system"}\n' > config/runtime.local.json
rm -f config/local.env

echo "== no terminal: usage, exit 2"
rc=0; out=$(./h9g </dev/null 2>&1) || rc=$?
if [ "$rc" -eq 2 ] && printf '%s\n' "$out" | grep -q 'h9g \[flags\]'; then echo "usage ok"
else echo "FAIL: usage (exit $rc)"; exit 1; fi
echo "== the launcher takes no host commands (like k9s)"
if ./h9g smoke hello </dev/null >/dev/null 2>&1; then echo "FAIL: a host command ran"; exit 1; fi
./h9g info | grep '^Config:' >/dev/null && echo "info ok"
# The engine behind the live view, as tests drive it (never part of h9g).
eng() { "${HOMELAB_PYTHON:-python3}" -c 'import sys; sys.path.insert(0, "."); from homelab_cli.engine import main; sys.exit(main(sys.argv[1:]))' "$@"; }
# A playbook every host gets (for linux), on a placeholder host: it never sshes.
mkdir -p playbooks/hello
printf '{"name": "hello", "description": "smoke test", "for": ["linux"], "actions": {"run": {"run": "run.sh", "description": "says done"}}}\n' > playbooks/hello/playbook.json
# shellcheck disable=SC2016  # literal $ for the generated script
printf '#!/usr/bin/env bash\nsource "$HOMELAB_LIB/common.sh"\nok "done 1"\n' > playbooks/hello/run.sh
chmod +x playbooks/hello/run.sh
printf 'SMOKE_HOST=192.0.2.10\nSMOKE_PLATFORM=linux\n' > config/local.env
echo "== host command"
if eng smoke hello </dev/null | grep 'done 1' >/dev/null; then echo "ran it"; else echo "FAIL: host command"; exit 1; fi
echo "== host help"
if eng smoke </dev/null | grep 'hello' >/dev/null; then echo "help lists it"; else echo "FAIL: host help"; exit 1; fi
echo "== no host is refused"
if eng haos recovery </dev/null >/dev/null 2>&1; then echo "FAIL: ran without a Home Assistant host"; exit 1; fi
echo "refused as expected"
echo SMOKE-OK
