"""Hotkeys (docs/STANDARD.md §5.2 rule 7): your own keys for actions,
~/.config/h9g/hotkeys.json, like k9s keeps its hotkeys and plugins.

    {"container": {"p": "containers/pause"}, "host": {"ctrl-u": "updates/upgrade"}}

A key on a resource kind (or `host`, the hosts table) runs an action: the
playbook that declares the kind (by its name, an alias or `<pack>:<name>`)
and one of its actions `on` that kind. It runs like any action: its form,
its plan and confirm, its sandbox and the access rules. Nothing else: no
free-form commands. A key follows the manifest rule (a lowercase letter or
`ctrl-x`) and can't be one of the live view's own keys, the view's keys for
that kind, or one an action on the kind already has.

load() reads the file (its shape only); check() holds it against the
playbooks (lint `bad-hotkey`: `python3 -m homelab_cli.lint --hotkeys`). A
broken file is reported, never fatal: what is wrong is left out.
"""

import json
import os
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import manifest, paths

# The view's own keys for a kind, besides manifest.TAKEN_KEYS: the hosts
# table's, and a guests table's (the guest verbs and e l s).
HOST_KEYS = {"n", "e", "l", "s", "ctrl-d"}
GUEST_KEYS = {"u", "x", "ctrl-k", "r", "e", "l", "s"}


@dataclass
class Hotkey:
    kind: str           # a resource kind, or "host"
    key: str            # as in a manifest: "p", "ctrl-u"
    book: str           # the playbook: its name, an alias, or <pack>:<name>
    action: str

    @property
    def ref(self) -> str:
        return f"{self.book}/{self.action}"

    def __str__(self) -> str:
        return f"{self.kind}.{self.key} -> {self.ref}"


def path() -> str:
    return os.path.join(paths.config_dir(), "hotkeys.json")


def parse(data: Any) -> Tuple[List[Hotkey], List[str]]:
    """The hotkeys in a parsed file, and what is wrong with its shape."""
    out: List[Hotkey] = []
    problems: List[str] = []
    if not isinstance(data, dict):
        return [], ["the file: an object of resource kinds"]
    for kind, keys in data.items():
        if kind.startswith("_"):
            continue                                  # "_comment" and the like
        if not isinstance(kind, str) or not manifest.NAME_RE.match(kind):
            problems.append(f"{kind!r}: a resource kind (like container) or host")
            continue
        if not isinstance(keys, dict):
            problems.append(f"{kind}: an object of keys, {{\"p\": \"playbook/action\"}}")
            continue
        for key, ref in keys.items():
            where = f"{kind}.{key}"
            if not isinstance(key, str) or not manifest.KEY_RE.match(key):
                problems.append(f"{where}: a lowercase letter or ctrl-<letter> (Shift+letter sorts, digits pick hosts)")
                continue
            if key in manifest.TAKEN_KEYS:
                problems.append(f"{where}: '{key}' is one of the live view's own keys")
                continue
            if kind == "host" and key in HOST_KEYS:
                problems.append(f"{where}: '{key}' is the hosts table's own key")
                continue
            if not isinstance(ref, str) or ref.count("/") != 1 or not all(ref.split("/")):
                problems.append(f"{where}: \"playbook/action\", not {ref!r}")
                continue
            book, action = ref.split("/")
            out.append(Hotkey(kind, key, book, action))
    return out, problems


def load(file: Optional[str] = None) -> Tuple[List[Hotkey], List[str]]:
    """The file's hotkeys and its problems; no file is no hotkeys."""
    file = file or path()
    try:
        with open(file, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return [], []
    except (OSError, ValueError) as exc:
        return [], [f"{paths.shown(file)}: {exc}"]
    keys, problems = parse(data)
    return keys, [f"{paths.shown(file)}: {p}" for p in problems]


def names(script: Any, on_host: str = "") -> set:
    """What a hotkey may call a playbook: its name on the host, its id, its
    manifest name and aliases."""
    m = script.v3
    return {n for n in (on_host, script.id, getattr(m, "name", ""), *getattr(m, "aliases", [])) if n}


def action_of(hk: Hotkey, script: Any, on_host: str = "") -> Optional[Any]:
    """The hotkey's action in this playbook (a Group), if it names this
    playbook and that action is `on` the hotkey's kind and allowed."""
    if hk.book not in names(script, on_host):
        return None
    a = script.allowed_actions().get(hk.action)
    return a if a is not None and a.v3 is not None and a.v3.on == hk.kind else None


def check(keys: List[Hotkey], groups: Iterable[Any]) -> List[str]:
    """Each hotkey against every playbook (the core's and the packs'): the
    playbook declares the kind (host: any playbook), the action is `on` it,
    and the key is free on that kind."""
    groups = [g for g in groups if getattr(g, "is_group", False) and g.v3 is not None]
    problems: List[str] = []
    seen: Dict[Tuple[str, str], str] = {}
    for hk in keys:
        if (hk.kind, hk.key) in seen:
            problems.append(f"{hk.kind}.{hk.key}: bound twice ({seen[hk.kind, hk.key]} and {hk.ref})")
            continue
        seen[hk.kind, hk.key] = hk.ref
        books = [g for g in groups if hk.book in names(g)]
        if not books:
            problems.append(f"{hk}: no playbook {hk.book}")
            continue
        books = [g for g in books if hk.kind == "host" or hk.kind in g.v3.resources]
        if not books:
            problems.append(f"{hk}: {hk.book} has no '{hk.kind}' resource")
            continue
        acts = [g.v3.actions.get(hk.action) for g in books]
        acts = [a for a in acts if a is not None]
        if not acts:
            problems.append(f"{hk}: {hk.book} has no action {hk.action}")
            continue
        if not any(a.on == hk.kind for a in acts):
            problems.append(f"{hk}: {hk.ref} isn't on '{hk.kind}' (it is on {acts[0].on or 'nothing'})")
            continue
        for g in books:
            res = g.v3.resources.get(hk.kind)
            taken = {a.key: n for n, a in g.v3.actions.items() if a.key and a.on in (hk.kind, "")}
            if res is not None and res.guests and hk.key in GUEST_KEYS:
                problems.append(f"{hk}: '{hk.key}' is a guests table's own key")
                break
            if hk.key in taken:
                problems.append(f"{hk}: '{hk.key}' is {g.v3.name}/{taken[hk.key]}'s key on that table")
                break
    return problems


def by_kind(keys: List[Hotkey]) -> Dict[str, Dict[str, Hotkey]]:
    out: Dict[str, Dict[str, Hotkey]] = {}
    for hk in keys:
        out.setdefault(hk.kind, {}).setdefault(hk.key, hk)
    return out
