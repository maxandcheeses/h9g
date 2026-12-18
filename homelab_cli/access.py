"""Which playbooks may run: config/access.local.json (gitignored), yours alone.

    {"rules": [
      {"match": "home-assistant:*/recovery/unblock", "allow": "none"},
      {"match": "home-assistant:*", "allow": "read-only"}
    ]}

Each rule's `match` is an fnmatch pattern on a playbook's id (a pack's is
`<pack>:<page>/...`; the core's also answers to `core:<page>/...`), or on
its group's id (`<pack>:<page>/<group>`). The first rule that matches
decides: `all`, `read-only` (only playbooks without --yes, which change
nothing) or `none`. No rule, or no file: allowed. A denied playbook isn't
listed (help, the live view) and runner.prepare refuses it, however it is
started (docs/STANDARD.md §13.1).
"""

import fnmatch
import json
import os
from dataclasses import dataclass
from typing import List

from . import paths
from .discovery import AccessError, Script

ACCESS_FILE = "access.json"          # in ~/.config/h9g (a checkout's config/access.local.json until moved)
ALLOW = ("all", "read-only", "none")


@dataclass
class Rule:
    match: str
    allow: str
    source: str = ACCESS_FILE

    def why(self) -> str:
        return f"denied by {self.source} (\"{self.match}\": {self.allow})"


def load(root: str) -> List[Rule]:
    """The rules, in order. A file that can't be read is an AccessError (exit 2):
    guessing what you meant would run what you may have meant to deny."""
    path = paths.user_file(root, "access")
    if not os.path.exists(path):
        return []
    name = paths.shown(path, root)
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise AccessError(f"{name}: {exc}")
    rules = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(rules, list):
        raise AccessError(f"{name}: needs {{\"rules\": [{{\"match\": PATTERN, \"allow\": all|read-only|none}}, ...]}}")
    out = []
    for i, r in enumerate(rules, 1):
        if not isinstance(r, dict) or not isinstance(r.get("match"), str) or not r["match"].strip() \
                or r.get("allow") not in ALLOW or set(r) - {"match", "allow", "_comment"}:
            raise AccessError(f"{name}: rule {i} needs \"match\": PATTERN and "
                              f"\"allow\": {' | '.join(ALLOW)} (nothing else)")
        out.append(Rule(r["match"].strip(), r["allow"], name))
    return out


def ids_of(s: Script) -> List[str]:
    """What a rule can match for `s`: its id, its group's, and for the core's
    the same with `core:` in front."""
    out = [s.id]
    if s.group:
        out.append(s.id.rsplit("/", 1)[0])
    if s.pack is None:
        out += ["core:" + i for i in out]
    return out


def decide(rules: List[Rule], s: Script) -> str:
    """Why `s` is denied, or "" when it may run."""
    names = ids_of(s)
    for rule in rules:
        if any(fnmatch.fnmatchcase(n, rule.match) for n in names):
            if rule.allow == "all" or (rule.allow == "read-only" and s.read_only):
                return ""
            return rule.why()
    return ""


def apply(rules: List[Rule], scripts: List[Script]) -> None:
    """Mark every playbook with decide(); a group is denied when all its
    actions are (it still shows when any one may run)."""
    for s in scripts:
        if not s.is_group:
            s.denied = decide(rules, s) if rules else ""
    for s in scripts:
        if s.is_group:
            acts = list(s.actions.values())   # type: ignore[attr-defined]
            s.denied = acts[0].denied if acts and all(a.denied for a in acts) else \
                (decide(rules, s) if not acts and rules else "")
