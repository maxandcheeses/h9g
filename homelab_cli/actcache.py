"""h9g's cache of read-only actions' output (docs/STANDARD.md §15 `cache`).

An action with `"cache": "6h"` (a registry check, anything slow or rate
limited) runs at most once in that time for the same arguments, context
and target: while its last good output (exit 0) is fresh, h9g prints that
instead of running it, so nothing connects anywhere. The live view's
Ctrl-R (and `--h9g-fresh 1`) runs it anyway. A run of a playbook's `changes`
action (not the live view's plan step alone) forgets what its cached actions said.

The cache is h9g's, not the playbook's: kept in the cache folder
(~/.cache/h9g/actions/<playbook>/, folders 0700, files 0600), written here
by h9g's own process around the run, so a pack's sandbox gains nothing.

This file is also the small wrapper that does it, run as a script
(`python3 -I actcache.py keep FILE -- ARGV...` or `cat FILE`): standard
library only, nothing imported from h9g.
"""

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

FOLDER = "actions"
LIMIT = 4 * 1024 * 1024                 # bigger outputs aren't kept


def _folder(script_id: str) -> str:
    from . import paths
    group = script_id.rsplit("/", 1)[0]            # the playbook (pack:name), every action of it
    return os.path.join(paths.cache_dir(), FOLDER, re.sub(r"[^A-Za-z0-9_.-]", "_", group))


def key(script_id: str, settings) -> str:
    """What makes two runs the same: the action, its inputs, the row and
    context it runs on (H9G_*) and the host it reaches (TARGET_*)."""
    items = sorted((k, v) for k, v in settings.items()
                   if ((k.startswith("H9G_") and k != "H9G_FRESH") or k.startswith("TARGET_"))
                   and k != "TARGET_API_TOKEN_FILE")         # a new copy each run (connect.py)
    return hashlib.sha256(json.dumps([script_id, items]).encode()).hexdigest()


def _path(script_id: str, k: str) -> str:
    return os.path.join(_folder(script_id), k)


def fresh(script_id: str, k: str, ttl: int):
    """The kept output's file while it is younger than ttl seconds, else None."""
    p = _path(script_id, k)
    try:
        age = time.time() - os.stat(p).st_mtime
    except OSError:
        return None
    return p if 0 <= age < ttl else None


def forget(script_id: str) -> None:
    """Drop every kept output of this action's playbook."""
    shutil.rmtree(_folder(script_id), ignore_errors=True)


def replay(path: str):
    """An Invocation that prints a kept output."""
    from .runtime import Invocation
    return Invocation(argv=[sys.executable, "-I", os.path.abspath(__file__), "cat", path],
                      env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})


def keep(inv, script_id: str, k: str):
    """The Invocation `inv` run through the wrapper, which keeps its output
    when it exits 0."""
    from .runtime import Invocation
    folder = _folder(script_id)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    for d in (folder, os.path.dirname(folder)):
        os.chmod(d, 0o700)
    return Invocation(argv=[sys.executable, "-I", os.path.abspath(__file__), "keep", os.path.join(folder, k), "--",
                            *inv.argv], env=inv.env, cwd=inv.cwd, name=inv.name, engine=inv.engine,
                      files=list(inv.files))


# ------------------------------------------------------------------ the wrapper

def _cat(path: str) -> int:
    try:
        with open(path, "rb") as fh:
            shutil.copyfileobj(fh, sys.stdout.buffer)
    except OSError as exc:
        sys.stderr.write(f"h9g: the kept output is gone ({exc}): run it again\n")
        return 1
    sys.stdout.buffer.flush()
    return 0


def _keep(path: str, argv) -> int:
    # Ctrl-C reaches the whole group: the action decides, this passes its exit on.
    # (A handler, not SIG_IGN, so the action starts with the default again.)
    signal.signal(signal.SIGINT, lambda *_: None)
    tmp = f"{path}.{os.getpid()}.part"
    out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    size = 0
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, bufsize=0)
        fd = proc.stdout.fileno()
        while True:
            try:
                chunk = os.read(fd, 65536)
            except InterruptedError:
                continue
            if not chunk:
                break
            os.write(1, chunk)                     # as it comes (rows, a log)
            size += len(chunk)
            if size <= LIMIT:
                os.write(out, chunk)
        rc = proc.wait()
    finally:
        os.close(out)
    if rc == 0 and size <= LIMIT:
        os.replace(tmp, path)
    else:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return rc if rc >= 0 else 128 - rc


def _main(argv) -> int:
    if len(argv) == 2 and argv[0] == "cat":
        return _cat(argv[1])
    if len(argv) >= 4 and argv[0] == "keep" and argv[2] == "--":
        return _keep(argv[1], argv[3:])
    sys.stderr.write("usage: actcache.py cat FILE | keep FILE -- ARGV...\n")
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
