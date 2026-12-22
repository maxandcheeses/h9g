"""The live view's preferences: ~/.config/h9g/config.json, like k9s keeps its
own. They are about you, not about a host, so they live outside the repo (the
repo's config/ holds hosts and runtime settings).

    {"refresh": 5, "logs_full": false, "mouse": true, "sort": "NAME", "sort_reverse": false,
     "playbook_order": ["linux/debug", "proxmox:create"], "watches": true, "readonly": false,
     "skin": "dark", "columns": {"docker:images/image": ["IMAGE", "SIZE", "ID:wide", "USED-BY:hidden"]},
     "tag_order": ["prod", "lab"], "events": true, "pack_indexes": ["https://example.invalid/h9g-packs.json"]}

The folder is $H9G_CONFIG_DIR, else $XDG_CONFIG_HOME/h9g, else ~/.config/h9g.
docs/config.example.json shows every key. A wrong value falls back to its
default and is reported (Prefs.problems); keys h9g doesn't know are kept.

Like hostedit, changes are two layers: plan() builds a Plan without prompting,
the live view shows Plan.lines() in a Confirm, and write() applies it
(atomically, mode 0600).
"""

import json
import os
import re
import tempfile
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import paths

REFRESH_MIN, REFRESH_MAX, REFRESH_DEFAULT = 1, 3600, 5
DEFAULTS: Dict[str, Any] = {"refresh": REFRESH_DEFAULT, "logs_full": False, "mouse": True, "sort": "",
                            "sort_reverse": False, "playbook_order": [], "watches": True,
                            "readonly": False, "skin": "dark", "columns": {}, "tag_order": [], "events": True,
                            "pack_indexes": []}
# The columns `sort` can name: a table that has it starts sorted by it ("" or
# one it lacks: as listed). A click on a header still sorts that table.
SORT_COLUMNS = ("NAME", "STATUS", "ID", "KIND", "PLATFORM", "STATE", "CPU", "MEM", "UPTIME", "IP", "SIZE")
ID_RE = re.compile(r"^[a-z0-9:/_-]{1,200}$")      # [pack:]page/name
COLUMNS_KEY_RE = re.compile(r"^[a-z0-9:_-]{1,100}/[a-z0-9_-]{1,40}$")   # <playbook id>/<resource kind>
COLUMN_RE = re.compile(r"^([^:\s]{1,40})(?::(wide|hidden))?$")         # NAME, NAME:wide, NAME:hidden
LEGACY_REFRESH = "H9G_REFRESH"                    # config/local.env, before there were preferences


class PrefsError(Exception):
    """A value or a file that can't be used: exit 2."""


# ------------------------------------------------------------------ where

def folder() -> str:
    return paths.config_dir()


def path() -> str:
    return os.path.join(folder(), "config.json")


def state_folder() -> str:
    """What h9g remembers by itself (the `:` history, questions already asked)."""
    return paths.state_dir()


def shown_path() -> str:
    """path() with the home folder as ~, for messages."""
    home = os.path.expanduser("~")
    p = path()
    return "~" + p[len(home):] if p.startswith(home + os.sep) else p


# ------------------------------------------------------------------ checks
# Each returns an error message, or "" when the value is fine.

def check_refresh(v: Any) -> str:
    """The live view's refresh rate: whole seconds (an int, or typed text)."""
    text = str(v).strip() if isinstance(v, (int, str)) and not isinstance(v, bool) else ""
    good = text.isascii() and text.isdigit() and len(text) <= 5 and REFRESH_MIN <= int(text) <= REFRESH_MAX
    return "" if good else f"whole seconds, {REFRESH_MIN}-{REFRESH_MAX}"


def host_refresh(host_key: str, settings: Dict[str, str]) -> Optional[int]:
    """A host's own refresh rate: <PREFIX>_REFRESH in your local.env (NAS_HOST
    -> NAS_REFRESH), when it is a valid one; None otherwise."""
    from .sshimport import group_prefix
    v = settings.get(group_prefix(host_key) + "REFRESH", "").strip()
    return int(v) if v and not check_refresh(v) else None


def check_order(v: Any) -> str:
    if not isinstance(v, list) or not all(isinstance(i, str) and ID_RE.match(i) for i in v):
        return "a list of playbook ids ([pack:]page/name)"
    return "" if len(set(v)) == len(v) else "a playbook id is in the list twice"


def check_bool(v: Any) -> str:
    return "" if isinstance(v, bool) else "true or false"


def check_sort(v: Any) -> str:
    return "" if v == "" or v in SORT_COLUMNS else f"\"\" (as listed) or one of {', '.join(SORT_COLUMNS)}"


def check_skin(v: Any) -> str:
    from . import skins
    return "" if isinstance(v, str) and skins.NAME_RE.match(v) else "a skin's name (a-z, 0-9, _ and -)"


def check_columns(v: Any) -> str:
    """{"<playbook id>/<kind>": ["NAME", "NAME:wide", "NAME:hidden", ...]}:
    a resource table's columns in your order, each shown, wide-only or hidden."""
    err = "an object of \"<playbook id>/<kind>\": [\"COLUMN\", \"COLUMN:wide\", \"COLUMN:hidden\", ...]"
    if not isinstance(v, dict):
        return err
    for key, cols in v.items():
        if not COLUMNS_KEY_RE.match(str(key)) or not isinstance(cols, list) \
                or not all(isinstance(c, str) and COLUMN_RE.match(c) for c in cols):
            return err
        names = [COLUMN_RE.match(c).group(1) for c in cols]   # type: ignore[union-attr]
        if len(set(names)) != len(names):
            return f"{key}: a column is in its list twice"
    return ""


def check_tag_order(v: Any) -> str:
    """The order of the hosts' tags (1-9 go to the first nine)."""
    from .hosts import TAG_RE
    if not isinstance(v, list) or not all(isinstance(t, str) and TAG_RE.match(t) for t in v):
        return "a list of tags (a-z, 0-9, _ and -)"
    return "" if len(set(v)) == len(v) else "a tag is in the list twice"


def check_indexes(v: Any) -> str:
    from . import packindex
    if not isinstance(v, list) or any(packindex.check_url(u) for u in v) or len(v) > 20:
        return "a list of at most 20 https:// URLs (pack indexes, docs/PACKS.md)"
    return "" if len(set(v)) == len(v) else "an index is in the list twice"


CHECKS = {"refresh": check_refresh, "logs_full": check_bool, "mouse": check_bool, "sort": check_sort,
          "sort_reverse": check_bool, "playbook_order": check_order,
          "watches": check_bool, "readonly": check_bool, "skin": check_skin, "columns": check_columns,
          "tag_order": check_tag_order, "events": check_bool, "pack_indexes": check_indexes}


# ------------------------------------------------------------------ reading

@dataclass
class Prefs:
    values: Dict[str, Any]                         # every key, defaults filled in
    saved: Dict[str, Any]                          # the valid keys the file sets
    problems: List[str] = field(default_factory=list)

    def __getitem__(self, key: str) -> Any:
        return self.values[key]


def _read() -> Tuple[Dict[str, Any], str]:
    """(the file's object, why it can't be used)."""
    try:
        with open(path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}, ""
    except (OSError, ValueError) as exc:
        return {}, f"{shown_path()}: {exc}"
    return (data, "") if isinstance(data, dict) else ({}, f"{shown_path()}: expected a JSON object")


def load() -> Prefs:
    data, problem = _read()
    out = Prefs(json.loads(json.dumps(DEFAULTS)), {}, [problem] if problem else [])
    for key, check in CHECKS.items():
        if key not in data:
            continue
        err = check(data[key])
        if err:
            out.problems.append(f"{shown_path()}: {key}: expected {err}")
        else:
            out.values[key] = out.saved[key] = int(data[key]) if key == "refresh" else data[key]
    return out


def refresh(settings: Dict[str, str], prefs: Optional[Prefs] = None) -> int:
    """Seconds between reloads: $H9G_REFRESH (this run), the preference, the
    old H9G_REFRESH setting in config/local.env until it is moved, else 5."""
    prefs = prefs or load()
    shell = os.environ.get(LEGACY_REFRESH, "")
    if shell and not check_refresh(shell):
        return int(shell)
    if "refresh" in prefs.saved:
        return prefs["refresh"]
    old = settings.get(LEGACY_REFRESH, "")
    return int(old) if old and not check_refresh(old) else REFRESH_DEFAULT


# ------------------------------------------------------------------ playbook order

def ordered(ids: Sequence[str], order: Sequence[str]) -> List[str]:
    """ids with the ones `order` names first, in its order; the rest keep
    theirs. Names in `order` that aren't in ids are ignored."""
    have = set(ids)
    first = [i for i in order if i in have]
    return first + [i for i in ids if i not in set(first)]


def needed_order(ids: Sequence[str], default: Sequence[str]) -> List[str]:
    """The shortest order that turns `default` into `ids`: what is saved, so a
    playbook added later still lands in its default place."""
    for n in range(len(ids) + 1):
        if ordered(default, ids[:n]) == list(ids):
            return list(ids[:n])
    return list(ids)


# ------------------------------------------------------------------ changing

@dataclass
class Plan:
    """A change to config.json. A value of None removes the key (its default)."""
    title: str
    sets: "OrderedDict[str, Any]"
    before: Prefs
    notes: List[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.sets

    def lines(self) -> List[str]:
        """`key: old -> new` for each change."""
        def show(v: Any) -> str:
            if isinstance(v, bool):
                return "on" if v else "off"
            if isinstance(v, dict):
                return "; ".join(f"{k}: {', '.join(c)}" for k, c in v.items()) or "(none)"
            return ", ".join(v) if isinstance(v, list) else str(v)
        return [f"{k}: {show(self.before.saved[k]) if k in self.before.saved else '(default)'} -> "
                f"{'(default)' if v is None else show(v)}" for k, v in self.sets.items()]


def plan(title: str, **changes: Any) -> Plan:
    """The change that gives each key its value. None, an empty order, or
    a key's default value goes back to the default (out of the file); a value the file already has, or an unset key's
    default, is no change (except refresh: an old H9G_REFRESH setting may be
    what an unset one means). Raises PrefsError for a wrong value, or a config.json
    that can't be read: it is never overwritten."""
    _, problem = _read()
    if problem:
        raise PrefsError(f"{problem} (fix or remove it first)")
    now = load()
    sets: "OrderedDict[str, Any]" = OrderedDict()
    for key, value in changes.items():
        if key in ("playbook_order", "sort", "columns", "tag_order") and not value:
            value = None
        if key != "refresh" and value is not None and value == DEFAULTS[key]:
            value = None                          # its default: out of the file
        if value is None:
            if key in _read()[0]:
                sets[key] = None
            continue
        err = CHECKS[key](value)
        if err:
            raise PrefsError(f"{key}: expected {err}")
        value = int(value) if key == "refresh" else value
        if now.saved.get(key, None if key == "refresh" else DEFAULTS[key]) != value:
            sets[key] = value
    return Plan(title, sets, now)


def write(change: Plan) -> None:
    data, problem = _read()
    if problem:
        raise PrefsError(f"{problem} (fix or remove it first)")
    for key, value in change.sets.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    target = os.path.realpath(path())              # a symlinked config.json (dotfiles) stays one
    try:
        os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".config-", dir=os.path.dirname(target))   # mode 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
                fh.write("\n")
            os.replace(tmp, target)
        except BaseException:
            os.unlink(tmp)
            raise
    except OSError as exc:
        raise PrefsError(f"can't write {shown_path()}: {exc}")


# ------------------------------------------------------------------ the move from config/local.env

def _asked_file() -> str:
    return os.path.join(state_folder(), "refresh-asked")


def legacy_refresh(root: str) -> Optional[int]:
    """The H9G_REFRESH config/local.env still sets, when the live view should
    offer to move it: no refresh preference yet, and not asked before."""
    from . import config
    local = paths.user_file(root, "local.env")
    if "refresh" in load().saved or os.path.exists(_asked_file()) or not os.path.isfile(local):
        return None
    value = config.parse_env_file(local).get(LEGACY_REFRESH, "")
    return int(value) if value and not check_refresh(value) else None


def legacy_asked() -> None:
    """Don't offer it again. A failure only means it is asked once more."""
    try:
        os.makedirs(state_folder(), mode=0o700, exist_ok=True)
        with open(_asked_file(), "w", encoding="utf-8"):
            pass
    except OSError:
        pass
