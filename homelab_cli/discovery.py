"""Find runnable playbooks: v3 playbook folders (docs/STANDARD.md §15).

A playbook is a folder with a playbook.json (manifest.py), right under
playbooks/ in the core or under a trusted pack's playbooks folder
(docs/PACKS.md; a pack's as committed at its trusted commit). Each is
offered as a Group of its actions (v3_scripts), with the headers the rest
of h9g reads made from the manifest (@flags from its inputs, --yes for an
action that changes things...). Ids are "<playbook>/<action>", a pack's
"<pack>:<playbook>/<action>". runner.prepare picks the action
(pick_action). Folders starting with "_" or "." are ignored.

discover_all() returns the core's, then every usable pack's, with the access
rules of config/access.local.json applied (access.py).
"""

import os
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

MANIFEST_FILE = "playbook.json"
TRUE_VALUES = {"1", "true", "yes", "on"}


def is_true(value: str) -> bool:
    return str(value).strip().lower() in TRUE_VALUES


def words(value: str) -> List[str]:
    """`a, b c` -> [a, b, c]."""
    return [w for w in re.split(r"[\s,]+", value or "") if w]


@dataclass
class Script:
    id: str
    path: str
    category: str                   # its page ("" = none)
    name: str
    description: str = ""
    usage: str = ""
    tags: List[str] = field(default_factory=list)
    meta: Dict[str, str] = field(default_factory=dict)
    pack: Optional[Any] = None      # packs.Pack for scripts from a script pack
    group: str = ""                 # the group folder it is an action of ("" = none)
    denied: str = ""                # why config/access.local.json refuses it ("" = allowed)
    v3: Any = None                  # a v3 playbook's manifest.Manifest, or an action's manifest.Action

    is_group = False

    @property
    def page(self) -> str:
        return self.category

    @property
    def short(self) -> str:
        """Its name as a command: the file name without the extension (in a
        group, the action; a v3 action: its name in the manifest)."""
        if self.v3 is not None and not self.is_group:
            return self.v3.name
        return os.path.splitext(os.path.basename(self.path))[0]

    @property
    def platforms(self) -> Optional[List[str]]:
        """A v3 playbook's `for` platforms (None: an old one, on its page)."""
        if self.v3 is None:
            return None
        return self.v3.platforms if self.is_group else None

    @property
    def source(self) -> str:
        """Where it comes from: "core", or the pack's name."""
        return self.pack.name if self.pack is not None else "core"

    @property
    def hidden(self) -> bool:
        """`@hidden: true`: runs by id (the live view, host commands) but isn't
        listed in `help` or the live view's action menu."""
        return is_true(self.meta.get("hidden", ""))

    @property
    def read_only(self) -> bool:
        """It changes nothing: no --yes in its @flags (STANDARD.md §5); a
        v3 action: no "changes"."""
        if self.v3 is not None and not self.is_group:
            return not self.v3.changes
        return not re.search(r"--yes\b", self.meta.get("flags", ""))

    @property
    def settings(self) -> List[str]:
        """@settings: the manifest settings a pack playbook gets (docs/PACKS.md)."""
        return words(self.meta.get("settings", ""))

    @property
    def mounts(self) -> List[str]:
        """@mounts: the runtime mounts a pack playbook gets, by name (ssh)."""
        return words(self.meta.get("mounts", ""))

    def matches(self, text: str) -> bool:
        text = text.lower()
        haystack = " ".join([self.id, self.name, self.description] + self.tags).lower()
        return all(word in haystack for word in text.split())


@dataclass
class Group(Script):
    """A folder of one-action playbooks, standing where one playbook would.
    `actions` are its files by action name, `default` the read-only action a
    run without one gets (`@default:` in its _group)."""
    actions: "OrderedDict[str, Script]" = field(default_factory=OrderedDict)
    default: str = ""

    is_group = True

    @property
    def short(self) -> str:
        return os.path.basename(self.path)

    @property
    def read_only(self) -> bool:
        return all(a.read_only for a in self.actions.values())

    def allowed_actions(self) -> "OrderedDict[str, Script]":
        """Its actions the access rules allow."""
        return OrderedDict((n, s) for n, s in self.actions.items() if not s.denied)


class AccessError(ValueError):
    """config/access.local.json can't be read: a usage error (exit 2)."""
    code = 2


def _skip(name: str) -> bool:
    return name.startswith("_") or name.startswith(".")


def discover(playbooks_dir: str) -> Tuple[List[Script], List[str]]:
    """(scripts, warnings): the core's v3 playbooks (folders with a
    playbook.json right under playbooks/), each a Group and its actions; a
    warning per manifest that can't be used."""
    if not os.path.isdir(playbooks_dir):
        return [], [f"playbooks folder not found: {playbooks_dir}"]
    scripts: List[Script] = []
    warnings: List[str] = []
    for d in sorted(os.listdir(playbooks_dir)):
        if not _skip(d) and os.path.isfile(os.path.join(playbooks_dir, d, MANIFEST_FILE)):
            got, problems = v3_core(os.path.join(playbooks_dir, d))
            scripts += got
            warnings += problems
    return sorted(scripts, key=sort_key), warnings


_PACK_CACHE: Dict[str, Tuple[float, List[Script], List[str]]] = {}
PACK_CACHE_SECONDS = 3.0   # the runner checks a pack again right before it runs anything


def pack_scripts(root: str) -> Tuple[List[Script], List[str]]:
    """Playbooks of every usable (trusted, unchanged) pack, and a warning per
    pack that isn't usable. Cached briefly: the live view asks often."""
    hit = _PACK_CACHE.get(root)
    if hit and time.time() - hit[0] < PACK_CACHE_SECONDS:
        return hit[1], hit[2]
    from . import packs
    scripts: List[Script] = []
    warnings: List[str] = []
    for pack in packs.all_packs(root):
        if not pack.usable:
            warnings.append(f"pack {pack.name}: {pack.state} ({pack.problem})")
            continue
        books = pack.manifest.playbooks_dir
        got: List[Script] = []
        more: List[str] = []
        for d in packs.v3_folders(pack, books):
            g, problems = v3_pack(pack, books, d)
            got += g
            more += problems
        scripts += sorted(got, key=sort_key)
        warnings += [f"pack {pack.name}: {w}" for w in more]
    _PACK_CACHE[root] = (time.time(), scripts, warnings)
    return scripts, warnings


def discover_all(root: str) -> Tuple[List[Script], List[str]]:
    """The core's playbooks (playbooks/), then every usable pack's, each
    marked with what config/access.local.json says (Script.denied)."""
    from . import access
    core, warnings = discover(os.path.join(root, "playbooks"))
    extra, pack_warnings = pack_scripts(root)
    scripts = core + extra
    access.apply(access.load(root), scripts)
    return scripts, warnings + pack_warnings


def pick_action(script: Script, args: List[str]) -> Tuple[Script, List[str]]:
    """For a Group, the action's playbook and the arguments it gets:
    `--action ID` (or the first plain word, if it names an action) picks
    it, `--list` alone its `list` action, else its @default. A plain
    playbook comes back as it is. Raises LookupError for an unknown action."""
    if not getattr(script, "is_group", False):
        return script, args
    group: Group = script  # type: ignore[assignment]
    rest = list(args)
    action = ""
    for i, a in enumerate(rest):
        if a == "--action" and i + 1 < len(rest):
            action = rest[i + 1]
            del rest[i:i + 2]
            break
        if a.startswith("--action="):
            action = a.split("=", 1)[1]
            del rest[i]
            break
    if not action and rest and not rest[0].startswith("-") and rest[0] in group.actions:
        action = rest.pop(0)
    if not action and "--list" in rest and "list" in group.actions:
        action = "list"
    action = action or group.default
    if action not in group.actions:
        names = ", ".join(group.actions) or "none"
        raise LookupError(f"{group.short}: no action '{action}' (actions: {names})" if action else
                          f"{group.short}: which action? ({names})")
    return group.actions[action], rest


def sort_key(s: "Script"):
    """Order within a page (`help`, the live view's action menu): `@order: N` (lower first,
    default 100), then name. Your own order (prefs.py) goes over it: route.listed_playbooks."""
    raw = str(s.meta.get("order", "")).strip()
    order = int(raw) if raw.lstrip("-").isdigit() else 100
    return (s.category, order, s.name.lower())


def find(scripts: List[Script], script_id: str) -> Script:
    """Look up by exact id, then by unique id suffix (e.g. 'recovery')."""
    for s in scripts:
        if s.id == script_id:
            return s
    hits = [s for s in scripts if s.id.endswith(("/" + script_id, ":" + script_id))]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise LookupError(f"'{script_id}' is ambiguous: " + ", ".join(s.id for s in hits))
    raise LookupError(f"no script with id '{script_id}'")


# ------------------------------------------------------------------ v3 playbooks

def v3_core(folder: str) -> Tuple[List[Script], List[str]]:
    """The core's v3 playbook in `folder`: its Group and actions, or a
    problem per line (it is then not offered)."""
    from . import manifest as M
    m, problems = M.load_dir(folder)
    name = os.path.basename(folder)
    if m is None:
        return [], [f"{name}/playbook.json: {p}" for p in problems]
    return v3_scripts(m), []


def v3_pack(pack: Any, books: str, name: str) -> Tuple[List[Script], List[str]]:
    """A pack's v3 playbook: playbook.json as committed at its trusted commit
    (git, never the working tree), its run files committed 100755."""
    from . import manifest as M
    from . import packs
    folder = os.path.join(pack.path, books, name)
    rel_dir = f"{books.rstrip('/')}/{name}"
    text = packs.read_committed(pack, f"{rel_dir}/{MANIFEST_FILE}")
    if text is None:
        return [], [f"{name}/playbook.json: can't be read at {str(pack.head)[:12]}"]
    exes = {f.path for f in pack.files if f.executable}

    def runnable(rel: str) -> bool:
        path = f"{rel_dir}/{rel}"
        return path in exes and packs.resolve_inside(pack, path) is not None

    m, problems = M.load_text(text, folder, runnable)
    if m is None:
        return [], [f"{name}/playbook.json: {p}" for p in problems]
    return v3_scripts(m, f"{pack.name}:", pack), []


def v3_scripts(m: Any, id_prefix: str = "", pack: Optional[Any] = None) -> List[Script]:
    """A Manifest as a Group (the playbook) and a Script per action, with
    the headers the rest of h9g reads (@flags from inputs, --yes for
    changes, @asks, @secrets, @terminal...)."""
    from . import inputs as I
    acts: "OrderedDict[str, Script]" = OrderedDict()
    for a in sorted(m.actions.values(), key=lambda a: (a.order, a.name)):
        label = a.label or a.name.replace("-", " ").replace("_", " ").capitalize()
        meta = {
            "name": label, "description": a.description or label,
            "flags": I.flags_text(a.inputs, a.changes), "asks": " ".join(i.name for i in a.inputs),
            "settings": " ".join(a.settings), "mounts": " ".join(a.mounts), "order": str(a.order),
        }
        if m.kind:
            meta["kind"] = m.kind
        if m.guests:
            meta["guests"] = ", ".join(m.guests)
        if a.terminal:
            meta["terminal"] = "true"
        if a.hidden:
            meta["hidden"] = "true"
        if a.interrupt:
            meta["interrupt"] = a.interrupt
        if a.results:
            meta["results"] = ", ".join(a.results)
        secrets = [i.name for i in a.inputs if i.secret]
        if secrets:
            meta["secrets"] = " ".join(secrets)
        s = Script(id=f"{id_prefix}{m.name}/{a.name}", path=a.path, category="", name=label,
                   description=meta["description"], tags=list(m.tags), meta=meta, pack=pack,
                   group=m.name, v3=a)
        acts[a.name] = s
    gmeta = {"name": m.name, "description": m.description, "order": str(m.order),
             "default": m.default, "aliases": ", ".join(m.aliases), "tags": ", ".join(m.tags)}
    if m.kind:
        gmeta["kind"] = m.kind
    if m.hidden:
        gmeta["hidden"] = "true"
    if m.guests:
        gmeta["guests"] = ", ".join(m.guests)
    term = [n for n, a in m.actions.items() if a.terminal]
    if term:
        gmeta["terminal"] = ", ".join(term)
    edits = [n for n, a in m.actions.items() if a.values]      # their forms start from `values`
    if edits:
        gmeta["values"] = ", ".join(edits)
    results = list(dict.fromkeys(r for a in m.actions.values() for r in a.results))
    if results:
        gmeta["results"] = ", ".join(results)
    group = Group(id=id_prefix + m.name, path=m.folder, category="", name=m.name,
                  description=m.description, tags=list(m.tags), meta=gmeta, pack=pack,
                  actions=acts, default=m.default, v3=m)
    return [group] + list(acts.values())
