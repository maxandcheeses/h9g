#!/usr/bin/env bash
# files pull: a file or folder there (H9G_IN_FROM) to this machine
# (H9G_IN_TO, mounted by h9g). Into an existing folder it keeps its name. A
# file here is replaced (the plan says so); a folder here is never merged.
# The bytes come through ssh_run: `cat` for a file, `tar` for a folder.
set -euo pipefail
# shellcheck source=_lib.sh
source "$(dirname "$0")/_lib.sh"
src=$H9G_IN_FROM
[ "$src" = / ] || src=${src%/}
there=$(remote_kind "$src")
case "$there" in
  none|noparent) h9g_refuse "--from: no such file or folder on $WHERE: $src" ;;
  other)         h9g_refuse "--from: $src on $WHERE is neither a file nor a folder" ;;
esac
[ "$src" != / ] || h9g_refuse "--from: not the whole of /"
name=$(basename "$src")
dest=$H9G_IN_TO shown=${H9G_LOCAL_TO:-$H9G_IN_TO}
[ "$dest" = / ] || dest=${dest%/}
if [ -d "$dest" ]; then dest="$dest/$name" shown="${shown%/}/$name"; fi
kind=${there%% *} size=${there#* }
if [ "$kind" = dir ]; then size=$((size * 1024)); fi
if [ -d "$dest" ]; then
  h9g_refuse "--to: $shown is already a folder here (folders are never merged): name a new path, or remove it first"
elif [ -e "$dest" ] || [ -L "$dest" ]; then
  [ "$kind" = file ] && [ -f "$dest" ] && [ ! -L "$dest" ] \
    || h9g_refuse "--to: $shown is already here and isn't a file to replace: name a new path"
  read -r _ had _ <<<"$("${XFER[@]}" info "$dest")"
  now="replacing the file here ($(human "$had"))"
else
  now="new"
fi
if [ "$kind" = file ]; then
  cmd="cat $(q "$src")"
  what="the file $src ($(human "$size"))"
else
  ssh_run "command -v tar >/dev/null 2>&1" || h9g_refuse "$WHERE has no tar, which copying a folder needs (a single file needs only cat)"
  cmd="COPYFILE_DISABLE=1 tar -cf - -C $(q "$(dirname "$src")") $(q "$name")"   # a Mac's tar: no ._ files
  what="the folder $src (about $(human "$size"))"
fi
if h9g_planning; then
  echo "Copy $what from $WHERE to $shown ($now)"
  h9g_plan "$cmd   > $shown"
  exit 0
fi
step "Copying $what from $WHERE to $shown"
exec 3>&1
if [ "$kind" = file ]; then
  ssh_run "$cmd" | "${XFER[@]}" recv-file "$dest" "$size"
else
  ssh_run "$cmd" | "${XFER[@]}" recv-dir "$dest" "$name" "$size"
fi
ok "copied to $shown"
