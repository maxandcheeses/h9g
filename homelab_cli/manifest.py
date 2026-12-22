"""v3 playbooks: a folder with playbook.json and the scripts it runs
(docs/STANDARD.md, the manifest; docs/playbook.schema.json).

    playbooks/<name>/playbook.json        (the core's, or a pack's playbooks folder)

load_dir() reads one from disk (the core); load_text() checks one whose
text came from git at a pack's trusted commit (discovery reads packs that
way, never from the working tree). Either returns (Manifest, problems):
a manifest with any problem is not offered at all, and lint shows why.

Checked here, per manifest: its shape and types, names, that every `run`
file exists and is executable (for a pack: committed 100755), `values`
naming a read-only `kv` action of the same playbook, keys unique per kind,
watches read-only, input defaults reading only granted settings. Checks
across manifests (an `on` or `ref` kind nobody declares) are lint's.
"""

import json
import os
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from . import inputs as I

FILE = "playbook.json"
SCHEMA = "https://h9g.dev/schema/playbook-v3.json"
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
SETTING_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
FOR_RE = re.compile(r"^(guest:)?[a-z][a-z0-9-]*$")
KEY_RE = re.compile(r"^([a-z]|ctrl-[a-z])$")   # Shift+letter sorts, digits pick hosts (STANDARD.md §5.2)
DURATION_RE = re.compile(r"^[1-9][0-9]*[smhd]$")


def seconds(duration: str) -> int:
    """A DURATION_RE interval in seconds: 10m -> 600."""
    return int(duration[:-1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[duration[-1]]
OUTPUTS = ("text", "rows", "kv", "checks")
MOUNTS = ("ssh", "kube")
KINDS = ("shell", "command", "debug", "guests", "actions", "stack", "create", "script")
BUILTIN_KINDS = ("host",)            # resource kinds the core itself has
# Keys the live view keeps for itself on every row (help, menu, describe, filter, back...).
# The live view's own keys on every table (STANDARD.md §5.2): an action can't
# have one. u x r n e l ctrl-k ctrl-d are for actions, in their usual meaning.
TAKEN_KEYS = {"a", "b", "c", "d", "f", "g", "h", "j", "k", "o", "q", "s", "y",
              "ctrl-a", "ctrl-c", "ctrl-e", "ctrl-f", "ctrl-g", "ctrl-h", "ctrl-i", "ctrl-j", "ctrl-l", "ctrl-m",
              "ctrl-p", "ctrl-r", "ctrl-s", "ctrl-t", "ctrl-w", "ctrl-y", "ctrl-z"}

PLAYBOOK_KEYS = {"$schema", "name", "description", "for", "kind", "settings", "mounts", "resources",
                 "actions", "tags", "aliases", "hidden", "order", "default", "check", "uses"}
ACTION_KEYS = {"lang", "run", "recipe", "label", "description", "on", "output", "changes", "key", "inputs", "values", "marked",
               "terminal", "settings", "mounts", "watch", "hidden", "order", "interrupt", "results", "events", "cache",
               "snapshot", "uses"}
SNAPSHOT_MODES = ("offer", "always")   # an action's safety snapshot (STANDARD.md §7.7 rule 3)
# The guest verbs (docs/STANDARD.md §7.1): on a resource of guests, the
# actions of these names are what `h9g <host> <kind/id> <verb>` and the live
# view's guest keys run.
GUEST_VERBS = ("start", "shutdown", "stop", "reboot", "reset", "info", "shell", "logs", "edit",
               "raw", "rollback", "update", "attach")
# shell may take these inputs (STANDARD.md §7.1): the live view's "shell as"
# asks them, `s` passes what you picked last for that guest.
SHELL_INPUTS = ("shell", "user")
RESOURCE_KEYS = {"title", "list", "id", "columns", "describe", "guests", "enter", "id_pattern", "probe", "age", "view"}
PROBE_KEYS = {"run", "when"}
ENTRY_KEYS = {"exec", "tty", "ssh", "is", "when", "open"}
TEMPLATE_RE = re.compile(r"\{([A-Z][A-Z0-9_-]*)\}")
EXEC_WORD_RE = re.compile(r"^(?:[A-Za-z0-9_./:=@+-]|\{[A-Z][A-Z0-9_-]*\})+$")   # a constant word, or with {COLUMN}s
DEFAULT_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:@-]*$"
INPUT_KEYS = {"name", "type", "label", "help", "required", "default", "pattern", "choices", "of", "item",
              "min", "max", "local"}
LOCAL_ACCESS = ("read", "write")     # an input's `local`: a path on this machine, mounted for the run (§7.13)


@dataclass
class Resource:
    kind: str
    title: str
    list: str                        # the action whose rows list it
    id: str                          # the column that names a row
    columns: List[str]
    describe: str = ""               # the action Enter/d runs on a row
    wide: List[str] = field(default_factory=list)    # columns the live view shows only in wide mode (Ctrl-W)
    guests: List[str] = field(default_factory=list)   # its rows are the host's guests of these kinds
    enter: Dict[str, "Entry"] = field(default_factory=dict)   # KIND (or "*") -> how to enter a row (§7.10)
    id_pattern: str = DEFAULT_ID_PATTERN             # what a {COLUMN} value must match before it reaches a command
    probe: Dict[str, "Probe"] = field(default_factory=dict)   # capability -> a read-only check inside a row
    age: str = ""                    # a column with a created/started time: the live view shows it as AGE
    view: str = ""                   # the read-only text action `y` shows a row in (its definition)


@dataclass
class Probe:
    """A capability a row has when a read-only command, run through its entry, exits 0."""
    run: str
    when: Dict[str, str] = field(default_factory=dict)


@dataclass
class Entry:
    """How a row of a resource is entered (docs/STANDARD.md §7.10): an exec
    prefix (its words, {COLUMN}s from the row), an ssh step to an address
    column, or neither (a part of the place it is in: a compose project),
    the capabilities inside, and when it can be."""
    exec: List[str] = field(default_factory=list)
    tty: List[str] = field(default_factory=list)     # the words for a terminal action (default exec)
    ssh: str = ""                                    # "{ADDRESSES}": a VM (stage 4)
    is_: List[str] = field(default_factory=list)
    when: Dict[str, str] = field(default_factory=dict)
    open: str = ""                                   # the resource kind `o` opens inside (container)


@dataclass
class Action:
    name: str
    run: str                         # relative to the playbook folder
    path: str                        # absolute
    label: str = ""
    description: str = ""
    on: str = "host"                 # a resource kind, or "" (on nothing: create)
    output: str = "text"
    changes: bool = False
    key: str = ""
    inputs: List[I.Input] = field(default_factory=list)
    values: str = ""
    marked: str = ""                 # the list input the live view fills with the marked rows' ids
    terminal: bool = False
    settings: List[str] = field(default_factory=list)   # the playbook's and its own
    mounts: List[str] = field(default_factory=list)
    watch: str = ""
    hidden: bool = False
    order: int = 100
    interrupt: str = ""
    results: List[str] = field(default_factory=list)
    lang: str = ""                   # output text: how the view pane (y) colours it (syntax.LANGS)
    events: bool = False             # an events source (STANDARD.md §7.12): rows TIME KIND OBJECT EVENT LEVEL MESSAGE
    cache: str = ""                  # how long h9g keeps its output (STANDARD.md §15: "6h"); "" never
    snapshot: str = ""               # offer or always: a safety snapshot of its guest first (STANDARD.md §7.7)
    uses: List[str] = field(default_factory=lambda: ["ssh"])   # its connections, first preferred (STANDARD.md §16)
    recipe: list = field(default_factory=list)       # recipe.StepSpec: steps instead of a script

    @property
    def read_only(self) -> bool:
        return not self.changes


@dataclass
class Manifest:
    name: str
    folder: str
    description: str = ""
    platforms: List[str] = field(default_factory=list)   # `for` without guest: ones
    guests: List[str] = field(default_factory=list)      # `for: guest:<kind>`
    kind: str = ""
    settings: List[str] = field(default_factory=list)
    mounts: List[str] = field(default_factory=list)
    resources: Dict[str, Resource] = field(default_factory=dict)
    actions: Dict[str, Action] = field(default_factory=dict)
    tags: List[str] = field(default_factory=list)
    aliases: List[str] = field(default_factory=list)
    uses: List[str] = field(default_factory=lambda: ["ssh"])   # its actions' connections unless they say (§16)
    hidden: bool = False
    order: int = 100
    default: str = ""                # the action a run without one gets
    check: str = ""                  # a read-only action: exit 0 when it applies to the host (or guest)


def _entries(raw, where: str, cols: List[str], p: List[str]) -> Dict[str, "Entry"]:
    """A resource's `enter`: KIND (or "*") -> Entry, each checked."""
    if not isinstance(raw, dict):
        p.append(f"{where}: an object of entries by KIND (or \"*\")")
        return {}
    out = {}
    for k, e in raw.items():
        at = f"{where}.{k}"
        if k != "*" and not NAME_RE.match(k):
            p.append(f"{at}: a KIND value, or \"*\"")
            continue
        if not isinstance(e, dict):
            p.append(f"{at}: an object")
            continue
        _unknown(e, ENTRY_KEYS, at, p)
        ent = Entry(is_=_strs(e.get("is"), f"{at}.is", p, NAME_RE))
        if not ent.is_:
            p.append(f"{at}.is: the capabilities inside (linux...)")
        if "exec" in e and "ssh" in e:
            p.append(f"{at}: exec or ssh, not both (neither: a part of the place it is in)")
        for key in ("exec", "tty"):
            if key in e:
                words = e[key]
                if not isinstance(words, list) or not words or not all(isinstance(w, str) and EXEC_WORD_RE.match(w)
                                                                       for w in words):
                    p.append(f"{at}.{key}: a list of words (letters, digits, _./:=@+-, {{COLUMN}})")
                    words = []
                setattr(ent, key, list(words))
        if ent.tty and not ent.exec:
            p.append(f"{at}.tty: only with exec")
        if "ssh" in e:
            ent.ssh = e["ssh"] if isinstance(e["ssh"], str) else ""
            if not re.fullmatch(r"\{[A-Z][A-Z0-9_-]*\}", ent.ssh):
                p.append(f"{at}.ssh: one column, \"{{ADDRESSES}}\"")
        when = e.get("when", {})
        if not isinstance(when, dict) or not all(isinstance(v, str) for v in when.values()):
            p.append(f"{at}.when: an object of COLUMN: value")
            when = {}
        ent.when = dict(when)
        if "open" in e:
            ent.open = e["open"] if isinstance(e["open"], str) and NAME_RE.match(e["open"]) else ""
            if not ent.open:
                p.append(f"{at}.open: a resource kind (container)")
        used = [c for w in ent.exec + ent.tty + [ent.ssh] for c in TEMPLATE_RE.findall(w)] + list(ent.when)
        for c in used:
            if c not in cols:
                p.append(f"{at}: {{{c}}}/when names a column the resource hasn't")
        out[k] = ent
    return out


def _probes(raw, where: str, cols: List[str], p: List[str]) -> Dict[str, "Probe"]:
    """A resource's `probe`: capability -> Probe, each checked."""
    if not isinstance(raw, dict):
        p.append(f"{where}: an object of probes by capability")
        return {}
    out = {}
    for word, e in raw.items():
        at = f"{where}.{word}"
        if not NAME_RE.match(word):
            p.append(f"{at}: a capability is ^[a-z][a-z0-9_-]*$")
            continue
        if not isinstance(e, dict) or not isinstance(e.get("run"), str) or not e["run"].strip() or "\n" in e["run"]:
            p.append(f"{at}: {{\"run\": \"one read-only command line\"}}")
            continue
        _unknown(e, PROBE_KEYS, at, p)
        when = e.get("when", {})
        if not isinstance(when, dict) or not all(isinstance(v, str) for v in when.values()):
            p.append(f"{at}.when: an object of COLUMN: value")
            when = {}
        for c in when:
            if c not in cols:
                p.append(f"{at}.when: names a column the resource hasn't: {c}")
        out[word] = Probe(e["run"], dict(when))
    return out


def _strs(v, where: str, problems: List[str], pattern: Optional[re.Pattern] = None) -> List[str]:
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        problems.append(f"{where}: a list of strings")
        return []
    if pattern is not None:
        for x in v:
            if not pattern.match(x):
                problems.append(f"{where}: '{x}' isn't allowed here")
    return list(v)


COLUMN_RE = re.compile(r"^[A-Z][A-Z0-9_-]*$")


def _columns(v, where: str, problems: List[str]) -> Tuple[List[str], List[str]]:
    """A resource's columns, each "NAME" or {"name": "NAME", "wide": true}
    (shown only in the live view's wide mode): (names, the wide ones)."""
    if v is None:
        return [], []
    if not isinstance(v, list):
        problems.append(f"{where}: a list of column names")
        return [], []
    names, wide = [], []
    for x in v:
        if isinstance(x, dict):
            _unknown(x, {"name", "wide"}, where, problems)
            name, is_wide = x.get("name"), x.get("wide", False)
            if not isinstance(is_wide, bool):
                problems.append(f"{where}: 'wide' is true or false")
                is_wide = False
        else:
            name, is_wide = x, False
        if not isinstance(name, str) or not COLUMN_RE.match(name):
            problems.append(f"{where}: '{name}' isn't allowed here (^[A-Z][A-Z0-9_-]*$)")
            continue
        if name in names:
            problems.append(f"{where}: '{name}' twice")
            continue
        names.append(name)
        if is_wide:
            wide.append(name)
    return names, wide


def _unknown(d: dict, allowed: set, where: str, problems: List[str]) -> None:
    for k in d:
        if k not in allowed:
            problems.append(f"{where}: unknown key '{k}'")


def parse(data, folder: str, is_runnable: Callable[[str], bool]) -> Tuple[Optional[Manifest], List[str]]:
    """A Manifest from parsed JSON. `is_runnable(rel)` says whether a `run`
    file exists and may run (executable; for a pack: committed 100755)."""
    p: List[str] = []
    if not isinstance(data, dict):
        return None, ["playbook.json: an object"]
    _unknown(data, PLAYBOOK_KEYS, "playbook", p)
    name = data.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        p.append("name: required, ^[a-z][a-z0-9_-]*$")
        name = os.path.basename(folder)
    elif name != os.path.basename(folder.rstrip("/")):
        p.append(f"name: '{name}' must be its folder's name ({os.path.basename(folder)})")
    desc = data.get("description", "")
    if not isinstance(desc, str) or not desc.strip():
        p.append("description: required, one line")
        desc = ""
    fors = _strs(data.get("for"), "for", p, FOR_RE)
    if not fors:
        p.append("for: required: platforms (linux = every host) or guest:<kind>")
    kind = data.get("kind", "")
    if kind and kind not in KINDS:
        p.append(f"kind: one of {', '.join(KINDS)}")
    settings = _strs(data.get("settings"), "settings", p, SETTING_RE)
    mounts = _strs(data.get("mounts"), "mounts", p)
    for m in mounts:
        if m not in MOUNTS:
            p.append(f"mounts: '{m}' isn't a mount h9g has ({', '.join(MOUNTS)})")
    m = Manifest(name=name, folder=folder, description=desc.strip(),
                 platforms=[f for f in fors if not f.startswith("guest:")],
                 guests=[f.split(":", 1)[1] for f in fors if f.startswith("guest:")],
                 kind=kind if isinstance(kind, str) else "", settings=settings, mounts=mounts,
                 tags=_strs(data.get("tags"), "tags", p),
                 aliases=_strs(data.get("aliases"), "aliases", p, NAME_RE),
                 hidden=data.get("hidden") is True, order=_order(data.get("order"), "order", p),
                 uses=_uses(data.get("uses"), "uses", ["ssh"], p))

    acts = data.get("actions")
    if not isinstance(acts, dict) or not acts:
        p.append("actions: required, an object of actions by name")
        acts = {}
    for aname, raw in acts.items():
        a = _action(aname, raw, m, folder, is_runnable, p)
        if a is not None:
            m.actions[aname] = a

    res = data.get("resources", {})
    if not isinstance(res, dict):
        p.append("resources: an object of resources by kind")
        res = {}
    for kname, raw in res.items():
        where = f"resources.{kname}"
        if not NAME_RE.match(kname):
            p.append(f"{where}: a kind is ^[a-z][a-z0-9_-]*$")
            continue
        if not isinstance(raw, dict):
            p.append(f"{where}: an object")
            continue
        _unknown(raw, RESOURCE_KEYS, where, p)
        cols, wide = _columns(raw.get("columns"), f"{where}.columns", p)
        r = Resource(kind=kname, title=str(raw.get("title") or kname + "s"), list=str(raw.get("list", "")),
                     id=str(raw.get("id") or (cols[0] if cols else "")), columns=cols,
                     describe=str(raw.get("describe", "")), wide=wide, view=str(raw.get("view", "")))
        if r.id in wide:
            p.append(f"{where}.columns: '{r.id}' names the rows, so it can't be wide")
        if "age" in raw:
            r.age = str(raw["age"])
            if r.age not in cols:
                p.append(f"{where}.age: '{r.age}' isn't one of its columns")
            elif r.age == r.id:
                p.append(f"{where}.age: '{r.age}' names the rows, so it can't be an age")
        r.guests = _strs(raw.get("guests", []), f"{where}.guests", p, NAME_RE)
        if "id_pattern" in raw:
            r.id_pattern = str(raw["id_pattern"])
            try:
                re.compile(r.id_pattern)
            except re.error as exc:
                p.append(f"{where}.id_pattern: not a regular expression ({exc})")
        r.enter = _entries(raw.get("enter", {}), f"{where}.enter", cols, p)
        r.probe = _probes(raw.get("probe", {}), f"{where}.probe", cols, p)
        if r.probe and not r.enter:
            p.append(f"{where}.probe: only with enter (a probe runs inside the row)")
        if r.guests:
            if len(r.guests) > 1 and "KIND" not in cols:
                p.append(f"{where}.columns: a resource of several guest kinds needs a KIND column")
            if "STATUS" not in cols:
                p.append(f"{where}.columns: guests need a STATUS column")
            for verb in GUEST_VERBS:
                ga = m.actions.get(verb)
                if ga is not None and ga.on != kname:
                    p.append(f"actions.{verb}: a guest verb, so it must be on {kname}")
            for verb in ("shell", "attach"):            # a terminal of its own, and read-only
                ga = m.actions.get(verb)
                if ga is not None and (not ga.terminal or ga.changes):
                    p.append(f"actions.{verb}: a guest verb run in a terminal: \"terminal\": true and no changes")
            sh = m.actions.get("shell")
            if sh is not None:
                odd = [i.name for i in sh.inputs if i.name not in SHELL_INPUTS or i.required]
                if odd:
                    p.append(f"actions.shell: its inputs are optional {' and '.join(SHELL_INPUTS)} only"
                             f" (not {', '.join(odd)})")
        if not cols:
            p.append(f"{where}.columns: required")
        elif r.id not in cols:
            p.append(f"{where}.id: '{r.id}' isn't one of its columns")
        la = m.actions.get(r.list)
        if la is None:
            p.append(f"{where}.list: '{r.list}' isn't one of its actions")
        elif la.output != "rows" or la.changes:
            p.append(f"{where}.list: '{r.list}' must be read-only with \"output\": \"rows\"")
        if r.describe:
            da = m.actions.get(r.describe)
            if da is None or da.changes or da.on != kname:
                p.append(f"{where}.describe: '{r.describe}' must be a read-only action on {kname}")
        if r.view:
            va = m.actions.get(r.view)
            if va is None or va.changes or va.on != kname or va.output != "text" or va.terminal or va.inputs:
                p.append(f"{where}.view: '{r.view}' must be a read-only action on {kname} with \"output\": \"text\", "
                         "no inputs and no terminal")
        m.resources[kname] = r

    keys: Dict[Tuple[str, str], str] = {}
    for a in m.actions.values():
        if a.values:
            va = m.actions.get(a.values)
            if va is None or va.changes or va.output != "kv":
                p.append(f"actions.{a.name}.values: '{a.values}' must be a read-only action with \"output\": \"kv\"")
        if a.key:
            # On a table, the actions on its kind and those on nothing share its keys.
            same = [(on, n) for (on, k), n in keys.items() if k == a.key and
                    (on == a.on or (a.on == "" and on in m.resources) or (on == "" and a.on in m.resources))]
            if same:
                p.append(f"actions.{a.name}.key: '{a.key}' is also {same[0][1]}'s (on {same[0][0] or 'nothing'})")
            keys[(a.on, a.key)] = a.name

    default = data.get("default", "")
    if default:
        if default not in m.actions or m.actions[default].changes:
            p.append(f"default: '{default}' must be one of its read-only actions")
        m.default = default
    else:
        ro = [n for n, a in m.actions.items() if not a.changes and not a.inputs]
        m.default = "list" if "list" in m.actions and not m.actions["list"].changes else \
            (ro[0] if len(ro) == 1 else "")
    check = data.get("check", "")
    if check:
        ca = m.actions.get(check) if isinstance(check, str) else None
        if ca is None or ca.changes or ca.inputs or ca.on != "host":
            p.append(f"check: '{check}' must be one of its read-only actions on the host, without inputs")
        else:
            m.check = check
    return (m if not p else None), p


def _order(v, where: str, p: List[str]) -> int:
    if v is None:
        return 100
    if isinstance(v, bool) or not isinstance(v, int):
        p.append(f"{where}: a whole number")
        return 100
    return v


def _action(aname: str, raw, m: Manifest, folder: str, is_runnable, p: List[str]) -> Optional[Action]:
    where = f"actions.{aname}"
    if not NAME_RE.match(aname):
        p.append(f"{where}: an action's name is ^[a-z][a-z0-9_-]*$")
        return None
    if not isinstance(raw, dict):
        p.append(f"{where}: an object")
        return None
    _unknown(raw, ACTION_KEYS, where, p)
    run = raw.get("run")
    steps = []
    if "recipe" in raw:                      # a recipe: other actions, no script of its own (recipe.py)
        from . import recipe as R
        steps = R.parse_steps(raw["recipe"], f"{where}.recipe", p)
        for k in ("run", "output", "terminal", "values", "watch", "marked", "interrupt", "results", "events", "cache"):
            if k in raw:
                p.append(f"{where}.{k}: a recipe has no {k} (its steps do)")
        run = ""
        raw_in = raw.get("inputs") if isinstance(raw.get("inputs"), list) else []
        own = {i.get("name") for i in raw_in if isinstance(i, dict)} | set(R.CONTEXT_KEYS)
        for n, st in enumerate(steps, 1):       # the first step can only use what the recipe has
            if n == 1:
                for k in R.keys_in(st):
                    if k not in own:
                        p.append(f"{where}.recipe[0]: {{{k}}} isn't one of the recipe's inputs")
    elif not isinstance(run, str) or not run or run.startswith(("/", ".", "_")) or ".." in run.split("/") \
            or not re.match(r"^[A-Za-z0-9_./-]+$", run):
        p.append(f"{where}.run: a script in its folder (relative, no '..')")
        run = ""
    elif not is_runnable(run):
        p.append(f"{where}.run: {run} doesn't exist or isn't executable (chmod 755; a pack's: committed 100755)")
    output = raw.get("output", "text")
    if output not in OUTPUTS:
        p.append(f"{where}.output: one of {', '.join(OUTPUTS)}")
    lang = raw.get("lang", "")
    if lang:
        from .syntax import LANGS
        if lang not in LANGS:
            p.append(f"{where}.lang: one of {', '.join(LANGS)}")
            lang = ""
        elif output != "text":
            p.append(f"{where}.lang: only with \"output\": \"text\"")
    changes = raw.get("changes", False)
    if not isinstance(changes, bool):
        p.append(f"{where}.changes: true or false")
        changes = True                   # never treat a malformed action as read-only
    on = raw.get("on", "host")
    if on is None:
        on = ""
    if not isinstance(on, str) or (on and not NAME_RE.match(on)):
        p.append(f"{where}.on: a resource kind, or null")
        on = "host"
    key = raw.get("key", "")
    if key and (not isinstance(key, str) or not KEY_RE.match(key)):
        p.append(f"{where}.key: a lowercase letter or ctrl-<letter> (Shift+letter sorts, digits pick hosts)")
        key = ""
    elif key in TAKEN_KEYS:
        p.append(f"{where}.key: '{key}' is one of the live view's own keys")
    watch = raw.get("watch", "")
    if watch:
        if not isinstance(watch, str) or not DURATION_RE.match(watch):
            p.append(f"{where}.watch: an interval like 10m, 1h")
        if changes:
            p.append(f"{where}.watch: only read-only actions are watches")
        if output != "checks":
            p.append(f"{where}.watch: a watch has \"output\": \"checks\"")
        if on != "host":
            p.append(f"{where}.watch: a watch is on the host (no \"on\")")
        elif DURATION_RE.match(str(watch)) and seconds(str(watch)) < 60:
            p.append(f"{where}.watch: at least 1m")
    cache = raw.get("cache", "")
    if cache:                                       # h9g keeps its output (runner, actcache.py)
        if not isinstance(cache, str) or not DURATION_RE.match(cache) or seconds(cache) < 60 or seconds(cache) > 7 * 86400:
            p.append(f"{where}.cache: how long, 1m to 7d (6h)")
            cache = ""
        if changes or raw.get("terminal") is True or raw.get("events") is True:
            p.append(f"{where}.cache: only a read-only action without a terminal (and not an events source) is cached")
    snap = raw.get("snapshot", "")
    if snap and (snap not in SNAPSHOT_MODES or not changes):
        p.append(f"{where}.snapshot: \"offer\" or \"always\", on an action with changes")
        snap = ""
    interrupt = raw.get("interrupt", "")
    if interrupt not in ("", "passthrough"):
        p.append(f"{where}.interrupt: only \"passthrough\"")
    settings = list(dict.fromkeys(m.settings + _strs(raw.get("settings"), f"{where}.settings", p, SETTING_RE)))
    mounts = list(dict.fromkeys(m.mounts + _strs(raw.get("mounts"), f"{where}.mounts", p)))
    for mt in mounts:
        if mt not in MOUNTS:
            p.append(f"{where}.mounts: '{mt}' isn't a mount h9g has ({', '.join(MOUNTS)})")
    ins: List[I.Input] = []
    raw_ins = raw.get("inputs", [])
    if not isinstance(raw_ins, list):
        p.append(f"{where}.inputs: a list")
        raw_ins = []
    seen = set()
    for n, ri in enumerate(raw_ins):
        inp = _input(ri, f"{where}.inputs[{n}]", settings, p)
        if inp is None:
            continue
        if inp.name in seen:
            p.append(f"{where}.inputs: '{inp.name}' twice")
        seen.add(inp.name)
        ins.append(inp)
    values = raw.get("values", "")
    if values and not changes:
        p.append(f"{where}.values: only an action with changes starts its form from values")
    marked = raw.get("marked", "")
    if marked:
        target = next((i for i in ins if i.name == marked), None)
        if target is None or target.type != "list":
            p.append(f"{where}.marked: must name one of its list inputs")
        if on not in ("",):
            p.append(f"{where}.marked: only an action on nothing (\"on\": null) takes the marked rows")
    for k in ("terminal", "hidden", "events"):
        if k in raw and not isinstance(raw[k], bool):
            p.append(f"{where}.{k}: true or false")
    if raw.get("events") is True:                   # an events source (§7.12): it follows until stopped
        if changes or output != "rows" or on != "host" or raw.get("terminal") is True or watch \
                or any(i.required for i in ins):
            p.append(f"{where}.events: an events source is read-only, on the host, \"output\": \"rows\","
                     " with no required inputs, no terminal and no watch")
    for k in ("label", "description"):
        if k in raw and not isinstance(raw[k], str):
            p.append(f"{where}.{k}: a string")
    return Action(name=aname, run=run, path=os.path.join(folder, *run.split("/")) if run else "",
                  label=str(raw.get("label", "")), description=str(raw.get("description", "")),
                  on=on, output=output if output in OUTPUTS else "text", changes=changes, key=key or "",
                  inputs=ins, values=str(values or ""), marked=str(marked or ""), terminal=raw.get("terminal") is True,
                  settings=settings, mounts=mounts, watch=str(watch or ""), hidden=raw.get("hidden") is True,
                  order=_order(raw.get("order"), f"{where}.order", p), interrupt=interrupt or "",
                  results=_strs(raw.get("results"), f"{where}.results", p, NAME_RE), recipe=steps, lang=str(lang or ""),
                  events=raw.get("events") is True, cache=str(cache or ""), snapshot=str(snap or ""),
                  uses=_uses(raw.get("uses"), f"{where}.uses", m.uses, p))


def _uses(raw, where: str, default: List[str], p: List[str]) -> List[str]:
    """`uses` (STANDARD.md §16): ["ssh"], ["api"] or ["api", "ssh"], first preferred."""
    if raw is None:
        return list(default)
    from .connect import CONNECTIONS
    if (not isinstance(raw, list) or not raw or len(set(raw)) != len(raw)
            or not all(isinstance(c, str) and c in CONNECTIONS for c in raw)):
        p.append(f"{where}: a list of connections, first preferred: ssh, api")
        return list(default)
    return list(raw)


def _input(raw, where: str, settings: List[str], p: List[str]) -> Optional[I.Input]:
    if not isinstance(raw, dict):
        p.append(f"{where}: an object")
        return None
    _unknown(raw, INPUT_KEYS, where, p)
    name = raw.get("name")
    if not isinstance(name, str) or not I.NAME_RE.match(name):
        p.append(f"{where}.name: required, ^[a-z][a-z0-9_-]*$")
        return None
    where = f"{where} ({name})"
    if name in I.RESERVED or name.startswith("h9g") or name.startswith("no-"):
        p.append(f"{where}.name: '{name}' is h9g's own")
    typ = raw.get("type", "text")
    if typ not in I.TYPES:
        p.append(f"{where}.type: one of {', '.join(I.TYPES)}")
        return None
    if typ == "choice":
        ch = raw.get("choices")
        if not isinstance(ch, list) or not ch or not all(isinstance(c, str) and c for c in ch):
            p.append(f"{where}.choices: a choice needs a list of strings")
    elif "choices" in raw:
        p.append(f"{where}.choices: only for a choice")
    if typ == "ref" and not (isinstance(raw.get("of"), str) and NAME_RE.match(raw["of"])):
        p.append(f"{where}.of: a ref names the resource kind it picks from")
    if typ == "list" and raw.get("item", "text") not in [t for t in I.TYPES if t not in ("list", "bool", "secret")]:
        p.append(f"{where}.item: the type of each item")
    if "pattern" in raw:
        try:
            re.compile(raw["pattern"])
        except (re.error, TypeError):
            p.append(f"{where}.pattern: not a regular expression")
    d = raw.get("default")
    if isinstance(d, dict):
        s = d.get("setting")
        if set(d) != {"setting"} or not isinstance(s, str) or not SETTING_RE.match(s):
            p.append(f"{where}.default: a value, or {{\"setting\": \"NAME\"}}")
        elif s not in settings:
            p.append(f"{where}.default: {s} isn't one of its settings (add it to \"settings\")")
    if "local" in raw and (typ != "path" or raw["local"] not in LOCAL_ACCESS):
        p.append(f"{where}.local: read or write, on a path input")
    for k in ("min", "max"):
        if k in raw and (isinstance(raw[k], bool) or not isinstance(raw[k], int)):
            p.append(f"{where}.{k}: a whole number")
    try:
        inp = I.from_json(raw)
    except (TypeError, ValueError, AttributeError):
        p.append(f"{where}: malformed")
        return None
    if inp.default is not None and not isinstance(d, dict):
        try:
            I.check(inp, inp.default)
        except I.InputError as exc:
            p.append(f"{where}.default: {exc}")
    if typ == "secret" and inp.default is not None:
        p.append(f"{where}.default: a secret has no default in the manifest (use a setting)")
    return inp


def load_text(text: str, folder: str, is_runnable: Callable[[str], bool]) -> Tuple[Optional[Manifest], List[str]]:
    try:
        data = json.loads(text)
    except ValueError as exc:
        return None, [f"playbook.json: not JSON ({exc})"]
    return parse(data, folder, is_runnable)


def load_dir(folder: str) -> Tuple[Optional[Manifest], List[str]]:
    """The core's: playbook.json in `folder`, its run files executable on disk."""
    path = os.path.join(folder, FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        return None, [f"playbook.json: {exc.strerror}"]

    def runnable(rel: str) -> bool:
        full = os.path.join(folder, *rel.split("/"))
        return os.path.isfile(full) and not os.path.islink(full) and os.access(full, os.X_OK)

    return load_text(text, folder, runnable)
