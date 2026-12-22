#!/usr/bin/env bash
# files push: a file or folder on this machine (H9G_IN_FROM, mounted by h9g)
# to H9G_IN_TO there. Into an existing folder it keeps its name. A file
# there is replaced (the plan says so); a folder there is never merged.
# The bytes go through ssh_pipe: `cat` for a file, `tar` for a folder.
set -euo pipefail
# shellcheck source=_lib.sh
source "$(dirname "$0")/_lib.sh"
src=$H9G_IN_FROM shown=${H9G_LOCAL_FROM:-$H9G_IN_FROM} owner=${H9G_IN_OWNER:-}
read -r kind size mode <<<"$("${XFER[@]}" info "$src")"
case "$kind" in
  none)  h9g_refuse "--from: no such file or folder here: $shown" ;;
  other) h9g_refuse "--from: $shown is neither a file nor a folder" ;;
esac
name=$(basename "$src")
to=$H9G_IN_TO
[ "$to" = / ] || to=${to%/}
there=$(remote_kind "$to")
dest=$to
case "$there" in dir*) dest="${to%/}/$name"; there=$(remote_kind "$dest") ;; esac
case "$kind:$there" in
  *:noparent)  h9g_refuse "--to: no folder $(dirname "$dest") on $WHERE" ;;
  *:other)     h9g_refuse "--to: $dest on $WHERE is neither a file nor a folder" ;;
  file:dir*)   h9g_refuse "--to: $dest is a folder on $WHERE: name a new path, or a folder to copy into" ;;
  dir:file*)   h9g_refuse "--to: $dest is a file on $WHERE: name a new path, or a folder to copy into" ;;
  dir:dir*)    h9g_refuse "--to: $dest is already a folder on $WHERE (folders are never merged): name a new path, or remove it first" ;;
esac
if [ "$kind" = file ]; then
  part="$dest.h9g-part"
  cmd="cat > $(q "$part") && chmod $mode $(q "$part") && mv -f $(q "$part") $(q "$dest")${owner:+ && chown $owner $(q "$dest")}"
  cmd="{ $cmd; } || { rm -f $(q "$part"); exit 1; }"
  what="the file $shown ($(human "$size"))"
  input="$shown"
else
  ssh_run "command -v tar >/dev/null 2>&1" || h9g_refuse "$WHERE has no tar, which copying a folder needs (a single file needs only cat)"
  part="$(dirname "$dest")/.$(basename "$dest").h9g-part"
  cmd="mkdir $(q "$part") && tar -xf - -C $(q "$part") && mv $(q "$part/$name") $(q "$dest") && rmdir $(q "$part")${owner:+ && chown -R $owner $(q "$dest")}"
  cmd="{ $cmd; } || { rm -rf $(q "$part"); exit 1; }"
  what="the folder $shown ($(human "$size"))"
  input="a tar of $shown"
fi
case "$there" in
  file*) now="replacing the file there ($(human "${there#file }"))" ;;
  *)     now="new" ;;
esac
if h9g_planning; then
  echo "Copy $what to $WHERE: $dest ($now)"
  h9g_plan "$cmd   < $input"
  exit 0
fi
step "Copying $what to $WHERE: $dest"
exec 3>&1
"${XFER[@]}" send "$src" "$size" | ssh_pipe "$cmd"
ok "copied to $dest"
