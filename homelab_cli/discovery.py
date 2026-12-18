"""Find runnable playbooks under playbooks/ and read their metadata headers.

A playbook is any executable file under playbooks/ (any language). The folder
under playbooks/ is its page; its id is its path relative to playbooks/
without the extension: playbooks/linux/shell.sh -> linux/shell.

A folder on a page is a **group** (docs/STANDARD.md §3): one playbook per
action, `<page>/<group>/<action>`, with the group's own header in
`<group>/_group` (never run) and shared code in `<group>/_lib.sh`. A Group
stands for the folder where a playbook would (a command, a row in the live
view); runner.prepare picks the action's file when it runs (pick_action).

Metadata lives in comment lines near the top of the file:

    # @name: Unblock Home Assistant boot
    # @description: One-line summary shown next to its name
    # @flags: [--share NAME] [--yes]
    # @tags: ha, recovery

Comment prefixes #, // and -- are accepted. Unknown keys are kept in
`Script.meta`, so new keys can be introduced without touching this file.
Files and folders starting with "_" or "." are ignored.

A folder with a playbook.json is a **v3 playbook** (manifest.py): it is
offered as a Group of its actions (v3_scripts), with headers made from the
manifest, so everything that lists and runs groups runs it too while both
formats live together. Its `for` says which hosts get it, not a page.

Trusted packs (packs/<name>, docs/PACKS.md) add playbooks the same way: their
playbooks folder holds pages, and their ids are "<pack>:<page>/...".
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
HEADER_LINES = 40
META_RE = re.compile(r"^\s*(?:#|//|--)\s*@([A-Za-z][\w-]*)\s*:\s*(.*?)\s*$")
TRUE_VALUES = {"1", "true", "yes", "on"}
GROUP_FILE = "_group"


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


def parse_metadata(path: str) -> Dict[str, str]:
    meta: Dict[str, str] = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for _, line in zip(range(HEADER_LINES), fh):
                m = META_RE.match(line)
                if m:
                    meta[m.group(1).lower()] = m.group(2)
    except OSError:
        pass
    return meta


def _skip(name: str) -> bool:
    return name.startswith("_") or name.startswith(".")


def discover(playbooks_dir: str) -> Tuple[List[Script], List[str]]:
    """Return (scripts, warnings): the playbooks and groups. Warnings name files that look like scripts
    (they have a metadata header) but are not executable."""
    warnings: List[str] = []
    if not os.path.isdir(playbooks_dir):
        return [], [f"playbooks folder not found: {playbooks_dir}"]
    found: List[Tuple[str, str]] = []
    groups: List[Tuple[str, str]] = []
    v3: List[Script] = []
    for root, dirs, files in os.walk(playbooks_dir):
        dirs[:] = sorted(d for d in dirs if not _skip(d))
        if root == playbooks_dir:
            for d in [d for d in dirs if os.path.isfile(os.path.join(root, d, MANIFEST_FILE))]:
                dirs.remove(d)
                got, problems = v3_core(os.path.join(root, d))
                v3 += got
                warnings += problems
        for fname in sorted(files):
            path = os.path.join(root, fname)
            rel = os.path.relpath(path, playbooks_dir).replace(os.sep, "/")
            if fname == GROUP_FILE:
                groups.append((os.path.dirname(rel), path))
                continue
            if _skip(fname):
                continue
            if not os.access(path, os.X_OK):
                if parse_metadata(path):
                    warnings.append(f"{rel} has a metadata header but is not executable (chmod +x it)")
                continue
            found.append((rel, path))
    scripts, more = build_all(found, groups, playbooks_dir)
    return sorted(scripts + v3, key=sort_key), warnings + more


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
        v3_dirs = packs.v3_folders(pack, books)
        exes = [(rel, full) for rel, full in packs.executables_under(pack, books)
                if rel.split("/", 1)[0] not in v3_dirs]
        groups = [(rel, full) for rel, full in packs.group_files_under(pack, books)
                  if rel.split("/", 1)[0] not in v3_dirs]
        got, more = build_all(exes, groups, os.path.join(pack.path, books), id_prefix=f"{pack.name}:", pack=pack)
        for d in v3_dirs:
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


def build_all(found: List[Tuple[str, str]], groups: List[Tuple[str, str]], books: str,
              id_prefix: str = "", pack: Optional[Any] = None) -> Tuple[List[Script], List[str]]:
    """Scripts and Groups from executables (path relative to the playbooks
    folder, absolute path) and _group files (group folder, absolute path).
    A file at <page>/<group>/<action> is an action of its group; deeper ones
    are skipped (lint deep-folder)."""
    warnings: List[str] = []
    heads = {rel: parse_metadata(path) for rel, path in groups}
    plain: List[Script] = []
    members: "OrderedDict[str, List[Script]]" = OrderedDict()
    for rel, path in found:
        parts = rel.split("/")
        if len(parts) > 3:
            warnings.append(f"{rel}: playbooks go at most one folder below a page (page/group/action)")
            continue
        meta = parse_metadata(path)
        if len(parts) == 3:
            folder = "/".join(parts[:2])
            gmeta = heads.get(folder, {})
            if gmeta.get("kind"):
                meta.setdefault("kind", gmeta["kind"])
            s = build_script(path, rel, meta, id_prefix, pack)
            s.category, s.group = parts[0], parts[1]
            members.setdefault(folder, []).append(s)
        else:
            plain.append(build_script(path, rel, meta, id_prefix, pack))
    for folder in [f for f, _ in groups if f not in members and f.count("/") == 1]:
        members[folder] = []
    out = plain
    for folder, actions in members.items():
        out.append(build_group(folder, heads.get(folder, {}), actions,
                               os.path.join(books, *folder.split("/")), id_prefix, pack))
        out += actions
    out.sort(key=sort_key)
    return out, warnings


def build_script(path: str, rel: str, meta: Dict[str, str], id_prefix: str = "",
                 pack: Optional[Any] = None) -> Script:
    """Script for `path`, whose path relative to its playbooks folder is `rel`.
    Its first folder there is its page, in core and in a pack alike: a pack's
    playbooks/proxmox/ adds to Proxmox hosts. Packs pass id_prefix "<pack>:"."""
    base = os.path.splitext(rel)[0]
    category = rel.split("/")[0] if "/" in rel else ""
    return Script(
        id=id_prefix + base,
        path=path,
        category=category,
        name=meta.get("name") or os.path.basename(base),
        description=meta.get("description", ""),
        usage=meta.get("usage", ""),
        tags=[t.strip() for t in meta.get("tags", "").split(",") if t.strip()],
        meta=meta,
        pack=pack,
    )


def build_group(folder: str, head: Dict[str, str], actions: List[Script], path: str,
                id_prefix: str = "", pack: Optional[Any] = None) -> Group:
    """The Group for `folder` (page/group): its _group header, and what its
    actions say together (@guests, @results, @values, @terminal)."""
    page, name = folder.split("/", 1)
    acts = OrderedDict((a.short, a) for a in sorted(actions, key=sort_key))
    meta = dict(head)

    def union(key: str) -> str:
        seen: List[str] = []
        for a in acts.values():
            seen += [w for w in words(a.meta.get(key, "")) if w not in seen]
        return ", ".join(seen)

    for key in ("guests", "results"):
        if key not in meta and union(key):
            meta[key] = union(key)
    for key in ("values", "terminal"):
        meta[key] = ", ".join(n for n, a in acts.items() if is_true(a.meta.get(key, "")))
        if not meta[key]:
            del meta[key]
    return Group(
        id=id_prefix + folder, path=path, category=page,
        name=meta.get("name") or name, description=meta.get("description", ""),
        tags=[t.strip() for t in meta.get("tags", "").split(",") if t.strip()],
        meta=meta, pack=pack, actions=acts, default=meta.get("default", "").strip(),
    )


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
