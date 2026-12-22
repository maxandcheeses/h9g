#!/usr/bin/env bash
# updates list: one row per pending package, from the lists the host has.
set -euo pipefail
# shellcheck source=_lib.sh
source "$(dirname "$0")/_lib.sh"
case "$MANAGER" in
  apt) cmd="apt list --upgradable 2>/dev/null" ;;
  dnf) cmd="dnf -q -C check-update 2>/dev/null; true" ;;
  apk) cmd="apk version -l '<' 2>/dev/null" ;;
esac
n=0
while IFS= read -r line; do
  read -r a b c rest <<<"$line" || true
  case "$MANAGER" in
    apt)  # pkg/suite 1.2-3 amd64 [upgradable from: 1.2-2]
      case "$line" in */*" [upgradable from: "*) ;; *) continue ;; esac
      old=${line##*from: }; old=${old%]}; name=${a%%/*} new=$b src=${a#*/} ;;
    dnf)  # pkg.arch 1.2-3.fc41 updates
      case "$a" in *.*) ;; *) continue ;; esac
      [ -n "$c" ] && [ -z "$rest" ] || continue
      name=${a%.*} old="" new=$b src=$c ;;
    apk)  # pkg-1.2-r0 < 1.3-r0
      [ "$b" = "<" ] || continue
      name=$(printf '%s' "$a" | sed 's/-[0-9][^-]*-r[0-9]*$//')
      old=${a#"$name"-} new=$c src=apk ;;
  esac
  reboot=""; [[ ! "$name" =~ $REBOOT_RE ]] || reboot=yes
  h9g_row "$name" "$old" "$new" "$src" "$reboot"
  n=$((n + 1))
done <<OUT
$(ssh_run "$cmd")
OUT
note=$(pve_repo_note); [ -z "$note" ] || warn "$note"
if [ "$n" = 0 ]; then echo "No pending updates in the package lists ${SSH_DEST} has (refresh fetches new ones)."; fi
if ssh_run "[ -f /var/run/reboot-required ]" 2>/dev/null; then warn "${SSH_DEST} needs a reboot (/var/run/reboot-required)"; fi
