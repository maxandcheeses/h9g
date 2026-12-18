"""Where h9g keeps things: the one module that knows the paths.

- **code**: the repo checkout or the installed package, read-only. Its
  `config/` holds only committed defaults and examples (defaults.env,
  runtime.json, *.example).
- **config** (`$XDG_CONFIG_HOME/h9g`, else ~/.config/h9g): your inventory
  (local.env), access.json, trusted-packs.json, runtime.json overrides and
  the live view's config.json.
- **data** (`$XDG_DATA_HOME/h9g`, else ~/.local/share/h9g): packs/, dev packs.
- **state** (`$XDG_STATE_HOME/h9g`, else ~/.local/state/h9g): history, the
  ssh mux sockets, runs.
- **cache** (`$XDG_CACHE_HOME/h9g`, else ~/.cache/h9g).

`H9G_HOME=DIR` puts all four under one folder (DIR/config, DIR/data, ...),
for tests, development and portable use. `H9G_CONFIG_DIR` still names the
config folder alone.

Until they are moved (move_legacy: the live view offers it once at start,
and Settings has it until done), a
checkout's old files are still used where they are: config/local.env,
config/access.local.json, config/runtime.local.json,
config/trusted-packs.json and packs/. A file in the new place wins once it
exists. `user_file` makes that choice; nothing else looks at the old names.
"""

import os
from typing import Dict, List, NamedTuple, Optional

HOME_VAR = "H9G_HOME"


def code_dir() -> str:
    """The checkout h9g runs from, or, installed (pip, pipx), its package's
    share/ (pyproject.toml puts lib/, playbooks/, container/... there)."""
    here = os.path.dirname(os.path.realpath(__file__))
    share = os.path.join(here, "share")
    if os.path.isdir(os.path.join(share, "lib")):
        return share
    return os.path.dirname(here)


def _xdg(var: str, *default: str) -> str:
    """An XDG base folder; the spec says to ignore relative paths."""
    value = os.environ.get(var, "")
    return value if os.path.isabs(value) else os.path.join(os.path.expanduser("~"), *default)


def _base(kind: str, var: str, *default: str) -> str:
    home = os.environ.get(HOME_VAR, "")
    if os.path.isabs(home):
        return os.path.join(home, kind)
    return os.path.join(_xdg(var, *default), "h9g")


def config_dir() -> str:
    override = os.environ.get("H9G_CONFIG_DIR", "")
    return override if os.path.isabs(override) else _base("config", "XDG_CONFIG_HOME", ".config")


def data_dir() -> str:
    return _base("data", "XDG_DATA_HOME", ".local", "share")


def state_dir() -> str:
    return _base("state", "XDG_STATE_HOME", ".local", "state")


def cache_dir() -> str:
    return _base("cache", "XDG_CACHE_HOME", ".cache")


class UserFile(NamedTuple):
    """One of your files: where it lives now, and where it used to."""
    name: str               # what it is, for messages
    new: str                # its place in the config or data folder
    legacy: str             # its old place in the checkout


def _files(root: str) -> Dict[str, UserFile]:
    c, d, cfg = config_dir(), data_dir(), os.path.join(root, "config")
    return {
        "local.env": UserFile("your hosts and settings", os.path.join(c, "local.env"),
                              os.path.join(cfg, "local.env")),
        "access": UserFile("access rules", os.path.join(c, "access.json"),
                           os.path.join(cfg, "access.local.json")),
        "runtime": UserFile("runtime overrides", os.path.join(c, "runtime.json"),
                            os.path.join(cfg, "runtime.local.json")),
        "trust": UserFile("trusted packs", os.path.join(c, "trusted-packs.json"),
                          os.path.join(cfg, "trusted-packs.json")),
        "packs": UserFile("packs", os.path.join(d, "packs"), os.path.join(root, "packs")),
    }


def user_file(root: str, key: str) -> str:
    """The path to read and write `key` (local.env, access, runtime, trust,
    packs): the new place if it exists, else the checkout's old one if that
    exists, else the new place (a fresh install never writes into the code)."""
    f = _files(root)[key]
    if os.path.exists(f.new):
        return f.new
    if os.path.exists(f.legacy):
        return f.legacy
    return f.new


def legacy_files(root: str) -> List[UserFile]:
    """Old-place files still in use: what a migration would move."""
    return [f for f in _files(root).values() if os.path.exists(f.legacy) and not os.path.exists(f.new)]


def move_legacy(files: List[UserFile]) -> List[str]:
    """Move old-place files to their new places (the live view asks first).
    A folder (packs/) moves whole; nothing is overwritten (a new place that
    appeared meanwhile is skipped). Returns what moved, as "old -> new"."""
    import shutil
    done = []
    for f in files:
        if os.path.exists(f.new) or not os.path.exists(f.legacy):
            continue
        os.makedirs(os.path.dirname(f.new), mode=0o700, exist_ok=True)
        shutil.move(f.legacy, f.new)
        if os.path.isfile(f.new) and f.new.startswith(config_dir()):
            os.chmod(f.new, 0o600)
        done.append(f"{shown(f.legacy)} -> {shown(f.new)}")
    return done


def shown(path: str, root: Optional[str] = None) -> str:
    """A path for messages: relative inside the checkout, ~ for your home."""
    root = root or code_dir()
    real = os.path.abspath(path)
    if real == root or real.startswith(root.rstrip(os.sep) + os.sep):
        return os.path.relpath(real, root)
    home = os.path.expanduser("~")
    if real.startswith(home.rstrip(os.sep) + os.sep):
        return "~" + real[len(home):]
    return real
