"""A scratch copy of the repo for tests: never this checkout's config/.

copy_repo(dst) copies everything but .git and caches, then clones each pack
into the copy's packs/ at its checkout's last commit, and trusts those
commits in the copy's config/trusted-packs.json. The packs come from
$H9G_TEST_PACKS (a folder of pack checkouts: CI clones config/default-packs.json's
there), else from your packs folder (~/.local/share/h9g/packs, or this
checkout's packs/ until moved), which is only read. A pack with uncommitted
changes is copied at its last commit: commit it to test a change.

It also points the XDG config, state, data and cache folders at folders next
to the copy, so your ~/.config/h9g (inventory, trust, preferences) and the
rest are never written (your packs are read, as above). H9G_NO_MIGRATE
keeps the live view from offering to move the copy's config/ files. The copy's config/ holds the test's files,
which h9g uses as a checkout's not-yet-moved ones (paths.user_file).

SYSTEM_RUNTIME is the runtime.local.json tests use: system mode, with packs
allowed to run unsandboxed (they are this repo's own, in a scratch copy).
"""

import json
import os
import shutil
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def _pack_source() -> str:
    """Where the packs tests copy come from (read before copy_repo points
    the XDG folders at scratch ones). paths.py answers in a subprocess, so
    this process never imports the checkout's homelab_cli (tests import the
    copy's)."""
    if os.environ.get("H9G_TEST_PACKS"):
        return os.environ["H9G_TEST_PACKS"]
    code = "import sys; sys.path.insert(0, sys.argv[1]); from homelab_cli import paths; " \
           "print(paths.user_file(sys.argv[1], 'packs'))"
    return subprocess.run([sys.executable, "-c", code, REPO], capture_output=True, text=True,
                          check=True).stdout.strip()


PACK_SOURCE = _pack_source()
SYSTEM_RUNTIME = '{"mode": "system", "allow_packs_on_system": true}\n'


def copy_repo(dst: str, symlinks: bool = False) -> str:
    for var in ("H9G_CONFIG_DIR", "H9G_HOME", "H9G_REFRESH"):
        os.environ.pop(var, None)
    os.environ["H9G_NO_MIGRATE"] = "1"
    for var, name in (("XDG_CONFIG_HOME", "config"), ("XDG_STATE_HOME", "state"), ("XDG_DATA_HOME", "data"),
                      ("XDG_CACHE_HOME", "cache")):
        os.environ[var] = os.path.join(dst + "-home", name)
    shutil.copytree(REPO, dst, symlinks=symlinks,
                    ignore=shutil.ignore_patterns(".git", "__pycache__", "packs", "build", "dist", "*.egg-info"))
    trust = {}
    os.makedirs(os.path.join(dst, "packs"))
    defaults = json.load(open(os.path.join(REPO, "config", "default-packs.json")))["packs"]
    if os.path.isdir(PACK_SOURCE):
        for name in sorted(os.listdir(PACK_SOURCE)):
            src = os.path.join(PACK_SOURCE, name)
            if name.startswith(".") or not os.path.exists(os.path.join(src, ".git")):
                continue
            to = os.path.join(dst, "packs", name)
            subprocess.run(["git", "clone", "-q", "--no-hardlinks", src, to], check=True)
            head = subprocess.run(["git", "-C", to, "rev-parse", "HEAD"], capture_output=True, text=True,
                                  check=True).stdout.strip()
            trust[name] = {"commit": head, "trusted_at": "2026-01-01T00:00:00Z"}
            if name in defaults:
                trust[name]["url"] = defaults[name]["url"]
    with open(os.path.join(dst, "config", "trusted-packs.json"), "w") as fh:
        json.dump({"packs": trust}, fh, indent=2)
    write_dev(dst)
    return dst


def write_dev(dst: str) -> str:
    """`h9g-dev` in a copy: the engine as a command line (homelab_cli/engine.py),
    which the tests drive; `h9g-dev ui FLAGS` is the launcher. Never in the repo."""
    path = os.path.join(dst, "h9g-dev")
    with open(path, "w") as fh:
        fh.write('#!/bin/sh\nroot=$(cd "$(dirname "$0")" && pwd)\n'
                 'exec "${HOMELAB_PYTHON:-python3}" -c \'import sys; sys.path.insert(0, sys.argv[1]); '
                 'from homelab_cli.engine import main; sys.exit(main(sys.argv[2:]))\' "$root" "$@"\n')
    os.chmod(path, 0o755)
    return path


def pack_book(work: str, page: str, name: str) -> str:
    """A pack playbook's path in a copy: packs/<page>/playbooks/<page>/<name>.sh,
    or its group's folder packs/<page>/playbooks/<page>/<name> (each
    platform's pack is named after its page). run_book runs either."""
    folder = os.path.join(work, "packs", page, "playbooks", page, name)
    return folder if os.path.isdir(folder) else folder + ".sh"


def book_argv(path: str, args) -> list:
    """The command line for a playbook (a file), or for a group (a folder):
    the action its arguments pick, as discovery.pick_action does it
    (--action ID, a first word naming an action, --list -> list, else the
    _group's @default)."""
    args = list(args)
    if not os.path.isdir(path):
        return [path] + args
    actions = {os.path.splitext(f)[0]: os.path.join(path, f) for f in os.listdir(path)
               if not f.startswith(("_", ".")) and os.access(os.path.join(path, f), os.X_OK)}
    action = ""
    for i, a in enumerate(args):
        if a == "--action" and i + 1 < len(args):
            action = args[i + 1]
            del args[i:i + 2]
            break
    if not action and args and not args[0].startswith("-") and args[0] in actions:
        action = args.pop(0)
    if not action and "--list" in args and "list" in actions:
        action = "list"
    if not action:
        with open(os.path.join(path, "_group"), encoding="utf-8") as fh:
            action = next((l.split(":", 1)[1].strip() for l in fh if l.startswith("# @default:")), "")
    if action not in actions:
        raise SystemExit(f"{path}: no action '{action}'")
    return [actions[action]] + args


def run_book(path: str, *args, **kw):
    """subprocess.run of book_argv(path, args); kw as for subprocess.run."""
    return subprocess.run(book_argv(path, args), **kw)
