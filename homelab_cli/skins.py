"""Skins: the live view's colours (STANDARD.md §5.2 rule 12).

Built in: `dark` (the default), `light`, `solarized` and `mono` (no colour,
only bold, reverse and dim). Your own go in ~/.config/h9g/skins/<name>.json
(docs/skin.example.json):

    {"base": "dark", "colors": {"logo": {"fg": 208, "attrs": ["bold"]},
                                "sel": {"fg": "black", "bg": "cyan"}}}

A colour is -1 or "default" (the terminal's), 0-255 (xterm's 256), or a
name (black red green yellow blue magenta cyan white, bright-<name>). On an
8-colour terminal a 256-colour number becomes the nearest of the 8. Slots
are uidraw.Theme.SPEC's names. An unknown slot, a bad colour or a skin that
isn't there is reported (Skin.problems) and falls back: the slot to its
base's, the skin to `dark`. Nothing here draws: uidraw.Theme.init(skin) does.
"""

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from . import paths

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
DEFAULT = "dark"
ATTRS = ("bold", "underline", "dim", "reverse")
NAMES = {"black": 0, "red": 1, "green": 2, "yellow": 3, "blue": 4, "magenta": 5, "cyan": 6, "white": 7}
SLOTS = ("logo", "border", "title", "count", "filter", "label", "value", "key", "warnkey", "desc", "head", "row",
         "dim", "bad", "warn", "sel", "crumb", "crumbnow", "ok", "text", "match")

Color = Tuple[int, int, Tuple[str, ...]]          # fg, bg (-1: the terminal's), attrs


def _c(fg: int, bg: int = -1, *attrs: str) -> Color:
    return fg, bg, tuple(attrs)


# Built-in skins: a full set of slots each (dark: uidraw's own SPEC; mono: no colour).
BUILTIN: Dict[str, Optional[Dict[str, Color]]] = {
    "dark": {},
    "light": {        # for a light terminal background
        "logo": _c(166, -1, "bold"), "border": _c(25), "title": _c(30, -1, "bold"),
        "count": _c(127, -1, "bold"), "filter": _c(166, -1, "bold"), "label": _c(130, -1, "bold"),
        "value": _c(16, -1, "bold"), "key": _c(25, -1, "bold"), "warnkey": _c(160, -1, "bold"),
        "desc": _c(238), "head": _c(16, -1, "bold"), "row": _c(24), "dim": _c(245), "bad": _c(160),
        "warn": _c(136), "sel": _c(231, 25), "crumb": _c(231, 25), "crumbnow": _c(231, 166, "bold"),
        "ok": _c(28), "text": _c(235), "match": _c(16, 220),
    },
    "solarized": {    # Solarized's accents on the terminal's background
        "logo": _c(166, -1, "bold"), "border": _c(33), "title": _c(37, -1, "bold"),
        "count": _c(125, -1, "bold"), "filter": _c(136, -1, "bold"), "label": _c(136, -1, "bold"),
        "value": _c(247, -1, "bold"), "key": _c(33, -1, "bold"), "warnkey": _c(160, -1, "bold"),
        "desc": _c(244), "head": _c(247, -1, "bold"), "row": _c(37), "dim": _c(240), "bad": _c(160),
        "warn": _c(136), "sel": _c(234, 37), "crumb": _c(234, 33), "crumbnow": _c(234, 136, "bold"),
        "ok": _c(64), "text": _c(246), "match": _c(234, 136),
    },
    "mono": None,
}


@dataclass
class Skin:
    name: str
    colors: Dict[str, Color] = field(default_factory=dict)   # slots that differ from dark's
    plain: bool = False                                        # slots it doesn't colour: no colour (mono)
    problems: List[str] = field(default_factory=list)


def folder() -> str:
    return os.path.join(paths.config_dir(), "skins")


def _file(name: str) -> str:
    return os.path.join(folder(), name + ".json")


def names() -> List[str]:
    """Every skin you can pick: the built-in ones, then your files (valid names only)."""
    try:
        files = sorted(f[:-5] for f in os.listdir(folder()) if f.endswith(".json"))
    except OSError:
        files = []
    return list(BUILTIN) + [n for n in files if NAME_RE.match(n) and n not in BUILTIN]


def color(v: Any) -> Optional[int]:
    """A colour as -1..255, or None when it isn't one."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v if -1 <= v <= 255 else None
    if not isinstance(v, str):
        return None
    v = v.strip().lower()
    if v == "default":
        return -1
    if v.startswith("bright-") and v[7:] in NAMES:
        return NAMES[v[7:]] + 8
    return NAMES.get(v)


def to8(c: int) -> int:
    """The nearest of the 8 basic colours (-1 stays the terminal's own)."""
    if c < 0:
        return -1
    if c < 16:
        return c % 8
    if c >= 232:                                  # the grey ramp
        return 0 if c < 244 else 7
    c -= 16
    r, g, b = c // 36, (c // 6) % 6, c % 6
    return (1 if r >= 3 else 0) | (2 if g >= 3 else 0) | (4 if b >= 3 else 0)


def _entry(slot: str, raw: Any, where: str, problems: List[str]) -> Optional[Color]:
    if not isinstance(raw, dict):
        problems.append(f"{where}: {slot}: expected an object ({{\"fg\", \"bg\", \"attrs\"}})")
        return None
    bad = sorted(set(raw) - {"fg", "bg", "attrs"})
    if bad:
        problems.append(f"{where}: {slot}: unknown key {', '.join(bad)}")
    fg, bg = color(raw.get("fg", -1)), color(raw.get("bg", -1))
    attrs = raw.get("attrs", [])
    if fg is None or bg is None:
        problems.append(f"{where}: {slot}: a colour is -1/\"default\", 0-255 or a name ({', '.join(NAMES)})")
        return None
    if not isinstance(attrs, list) or not all(a in ATTRS for a in attrs):
        problems.append(f"{where}: {slot}: attrs is a list of {', '.join(ATTRS)}")
        return None
    return fg, bg, tuple(attrs)


def load(name: str) -> Skin:
    """The skin called `name`: built in, else ~/.config/h9g/skins/<name>.json.
    Anything wrong is in .problems; what can't be used falls back."""
    if name in BUILTIN:
        got = BUILTIN[name]
        return Skin(name, dict(got or {}), plain=got is None)
    where = paths.shown(_file(name)) if NAME_RE.match(name or "") else repr(name)
    if not NAME_RE.match(name or ""):
        return Skin(DEFAULT, problems=[f"skin {where}: a name is a-z, 0-9, _ and -; using {DEFAULT}"])
    try:
        with open(_file(name), encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return Skin(DEFAULT, problems=[f"skin '{name}' isn't built in and {where} doesn't exist; using {DEFAULT}"])
    except (OSError, ValueError) as exc:
        return Skin(DEFAULT, problems=[f"{where}: {exc}; using {DEFAULT}"])
    if not isinstance(data, dict):
        return Skin(DEFAULT, problems=[f"{where}: expected a JSON object; using {DEFAULT}"])
    problems: List[str] = []
    bad = sorted(set(data) - {"base", "colors", "$schema"})
    if bad:
        problems.append(f"{where}: unknown key {', '.join(bad)}")
    base = data.get("base", DEFAULT)
    if base not in BUILTIN:
        problems.append(f"{where}: base: one of {', '.join(BUILTIN)}; using {DEFAULT}")
        base = DEFAULT
    out = load(base)
    out.name = name
    colors = data.get("colors", {})
    if not isinstance(colors, dict):
        problems.append(f"{where}: colors: expected an object of slots")
        colors = {}
    for slot, raw in colors.items():
        if slot not in SLOTS:
            problems.append(f"{where}: unknown slot '{slot}' (slots: {', '.join(SLOTS)})")
            continue
        got = _entry(slot, raw, where, problems)
        if got is not None:
            out.colors[slot] = got
    out.problems = problems
    return out
