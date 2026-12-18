"""How the live view runs a playbook in popups instead of the terminal (STANDARD.md §5.1).

Everything comes from the playbook's own header and code, so nothing about a
particular playbook is written here:

- its actions: a group's playbooks (one file per action, @default in its
  _group; each file's own @flags, @asks, @values, @terminal); a single
  playbook is one unnamed action;
- its questions: @flags (`--driver bridge|macvlan` is a choice, `--subnet
  CIDR` a text field, `--all` a yes/no), narrowed per action by @asks:
  `# @asks: network:new driver subnet` (a `:new` name is typed; otherwise a
  name with a --list source is picked from a list);
- actions that need a terminal ($EDITOR, an interactive shell): @terminal;
- actions whose form starts from what is there now: @values. The live view runs
  `--action ID --values` (read-only): its `field<TAB>flag<TAB>one|list` and
  `option<TAB>flag` rows say which questions apply to this object, its
  `value<TAB>flag<TAB>current` rows fill them (a list: one row per item), and
  `note<TAB>text` rows show above the form;
- list flags, `[--publish SPEC]...`: given once per item (an empty value
  alone: an empty list).

Chains (STANDARD.md §5.1, §7.9): `c` on a host or guest builds a list of
Steps, each from the same questions, and runs them in order with
chain.ChainRun. A step's {key} words are values an earlier step says it
reports (@results) or the context the chain starts with (the host, the
guest); chain_steps turns the steps into what ChainRun runs.

The live view runs the action without a terminal. A playbook without --yes in @flags
(read-only: debug) and the default action (read-only, STANDARD.md §5) run as
they are; any other action asks Run/Cancel first and runs with --yes. An @values edit runs with --yes on Save: its plan and result show in
the pane.
"""

import re
import shlex
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, List, Set, Tuple

if TYPE_CHECKING:
    from .chain import ChainStep

# Flags the live view fills itself or never offers: the target, the action, the modes.
SKIP = {"action", "host", "port", "user", "ssh-alias", "yes", "list", "help", "kind", "values"}
GUEST_FLAGS = {"guest", "vmid", "container"}      # their values are the host's guests
ASK_RE = re.compile(r"^[a-z][a-z0-9-]*(:new)?$")
KEY_RE = re.compile(r"\{([a-z][a-z0-9-]*)\}")       # {vmid} in a chain step's words


@dataclass
class Flag:
    name: str
    kind: str                       # "text", "choice", "toggle" or "list"
    choices: List[str] = field(default_factory=list)
    placeholder: str = ""


def parse_flags(text: str) -> "OrderedDict[str, Flag]":
    """@flags -> its flags. `[--a x|y]` choice, `[--b NAME]` text, `[--c]`
    toggle, `[--d SPEC]...` a list (the flag once per item)."""
    toks = text.replace("[", " ").replace("]", " ").split()
    out: "OrderedDict[str, Flag]" = OrderedDict()
    i = 0
    while i < len(toks):
        tok = toks[i]
        if tok.startswith("--") and len(tok) > 2:
            name, value = tok[2:], None
            if i + 1 < len(toks) and not toks[i + 1].startswith("-") and toks[i + 1] != "|":
                value = toks[i + 1]
                i += 1
            j = i + 1
            while j < len(toks) and not toks[j].startswith("--"):
                if toks[j] == "...":
                    break
                j += 1
            listed = j < len(toks) and toks[j] == "..."
            if value is None:
                flag = Flag(name, "toggle")
            elif listed:
                flag = Flag(name, "list", placeholder=value)
            elif "|" in value and all(w and w == w.lower() for w in value.split("|")):
                flag = Flag(name, "choice", value.split("|"))
            else:
                flag = Flag(name, "text", placeholder=value)
            out.setdefault(name, flag)
        i += 1
    return out


def parse_asks(text: str) -> Dict[str, List[Tuple[str, bool]]]:
    """`hostname:new cores` (a playbook's bare list) -> {"": [(flag, new)]};
    the older `create=network:new driver; rm=network` form gives one entry
    per action. Raises ValueError on a malformed entry (lint reports it)."""
    out: Dict[str, List[Tuple[str, bool]]] = {}
    parts = [p.strip() for p in text.split(";") if p.strip()]
    for part in parts:
        if "=" not in part:
            if len(parts) > 1:
                raise ValueError(f"'{part}': expected action=flag flag ... (a bare flag list is the only entry)")
            part = "=" + part
        action, flags = (s.strip() for s in part.split("=", 1))
        if action == "" and len(parts) == 1:
            pass
        elif not re.match(r"^[a-z0-9-]+$", action):
            raise ValueError(f"'{action}' isn't an action id")
        names = []
        for word in flags.replace(",", " ").split():
            if not ASK_RE.match(word):
                raise ValueError(f"'{word}' isn't a flag name (without --; :new for a typed name)")
            names.append((word.split(":")[0], word.endswith(":new")))
        out[action] = names
    return out


def parse_list(text: str) -> Set[str]:
    return {w.strip() for w in text.replace(",", " ").split() if w.strip()}


@dataclass
class Spec:
    actions: List[Tuple[str, str]]          # (id, label)
    default: str
    flags: "OrderedDict[str, Flag]"
    asks: Dict[str, List[Tuple[str, bool]]]
    terminal: Set[str]
    kind: str
    values: Set[str] = field(default_factory=set)
    results: List[str] = field(default_factory=list)
    secrets: Set[str] = field(default_factory=set)   # @secrets: flags whose values the live view never shows
    usage_only: bool = False                # @usage and no @flags: raw arguments
    action_flags: Dict[str, "OrderedDict[str, Flag]"] = field(default_factory=dict)   # a group's, per action

    def flags_for(self, action: str) -> "OrderedDict[str, Flag]":
        return self.action_flags.get(action, self.flags)

    def read_only(self, action: str, edit: bool = False) -> bool:
        """Runs without Run/Cancel: an action without --yes (it changes
        nothing), or a single playbook's read-only default."""
        if self.action_flags:
            return "yes" not in self.flags_for(action) and not edit
        return "yes" not in self.flags or bool(self.actions and action == self.default and not edit)

    @property
    def has_list(self) -> bool:
        return "list" in self.flags

    @property
    def runs_inside(self) -> bool:
        """The live view runs it in popups: everything but a shell, a free-form command
        and a playbook that takes raw arguments (@usage, no @flags). A single
        playbook is one unnamed action: its @asks, or every @flags question."""
        return self.kind not in ("shell", "command") and not self.usage_only

    def chain_actions(self) -> List[Tuple[str, str]]:
        """The actions a chain step can be: not the ones that need a terminal,
        nor @values edits (their form reads an object that may not exist
        yet). [("", "")] for a single playbook (not a group)."""
        if not self.actions:
            return [("", "")] if self.runs_inside else []
        return [(a, label) for a, label in self.actions if a not in self.terminal and a not in self.values]

    def questions(self, action: str, on_guest: bool = False) -> List[Tuple[Flag, bool]]:
        """The (flag, new) an action asks. Without @asks: every flag the live view
        doesn't fill itself."""
        flags = self.flags_for(action)
        if self.asks:
            wanted = self.asks.get(action, [])
        else:
            wanted = [(n, False) for n in flags if n not in SKIP]
        out = []
        for name, new in wanted:
            if name in SKIP or (on_guest and name in GUEST_FLAGS) or name not in flags:
                continue
            out.append((flags[name], new))
        return out


def action_label(s) -> str:
    """How an action is offered: "Overview: OS, uptime, memory, disks" (its
    @name, then its @description unless that already starts with the name)."""
    name, desc = s.name.strip(), s.description.strip()
    if not desc or desc.lower().startswith(name.lower()):
        return desc or name
    return f"{name}: {desc}"


def group_spec(group) -> Spec:
    """A group's Spec: its playbooks (those the access rules allow) are the
    actions, each asking its own @asks (a bare list) or every @flags flag."""
    acts = group.allowed_actions()
    union: "OrderedDict[str, Flag]" = OrderedDict()
    per: Dict[str, "OrderedDict[str, Flag]"] = {}
    asks: Dict[str, List[Tuple[str, bool]]] = {}
    secrets: Set[str] = set()
    for name, s in acts.items():
        flags = parse_flags(s.meta.get("flags", ""))
        per[name] = flags
        for k, f in flags.items():
            union.setdefault(k, f)
        try:
            got = parse_asks(s.meta.get("asks", ""))
        except ValueError:
            got = {}
        # @asks: (even empty: it asks nothing), else every flag the live view doesn't fill
        asks[name] = got.get("", []) if "asks" in s.meta else [(n, False) for n in flags if n not in SKIP]
        secrets |= parse_list(s.meta.get("secrets", ""))
    default = group.default if group.default in acts else (next(iter(acts)) if acts else "")
    return Spec(actions=[(n, action_label(s)) for n, s in acts.items()], default=default,
                flags=union, asks=asks, terminal=parse_list(group.meta.get("terminal", "")),
                kind=group.meta.get("kind", ""), values=parse_list(group.meta.get("values", "")),
                results=[k.strip() for k in group.meta.get("results", "").split(",") if k.strip()],
                secrets=secrets, action_flags=per)


def spec(script) -> Spec:
    if getattr(script, "is_group", False):
        return group_spec(script)
    meta = script.meta
    try:
        asks = parse_asks(meta.get("asks", ""))
    except ValueError:
        asks = {}
    return Spec(actions=[], default="",
                flags=parse_flags(meta.get("flags", "")), asks=asks,
                terminal=parse_list(meta.get("terminal", "")), kind=meta.get("kind", ""),
                values=parse_list(meta.get("values", "")),
                results=[k.strip() for k in meta.get("results", "").split(",") if k.strip()],
                usage_only=bool(meta.get("usage", "").strip()) and not meta.get("flags", "").strip(),
                secrets=parse_list(meta.get("secrets", "")))


def argv(action: str, values: Dict[str, object], flags: "OrderedDict[str, Flag]",
         every: bool = False) -> List[str]:
    """The playbook's arguments for an action and the form's answers. A list
    is the flag once per item. `every` (an @values edit) also sends empty
    text and lists, so a cleared field clears the setting; a choice left at
    "(default)" still sends nothing."""
    out = ["--action", action] if action else []
    for name, value in values.items():
        flag = flags.get(name)
        if flag is None:
            continue
        if flag.kind == "toggle":
            if value:
                out.append(f"--{name}")
        elif flag.kind == "list":
            items = [str(v) for v in (value or [])]
            for v in items:
                out += [f"--{name}", v]
            if not items and every:
                out += [f"--{name}", ""]
        elif value not in (None, ""):
            out += [f"--{name}", str(value)]
        elif every and flag.kind == "text":
            out += [f"--{name}", ""]
    return out


def list_names(output: str) -> List[str]:
    """--list rows (STANDARD.md §9: `kind<TAB>name<TAB>...`) -> the names, in
    order; meta (#key) and other lines are ignored."""
    out: List[str] = []
    for line in output.splitlines():
        cols = line.split("\t")
        if len(cols) >= 2 and re.match(r"^[a-z]+$", cols[0]) and cols[1] and cols[1] not in out:
            out.append(cols[1])
    return out


@dataclass
class Values:
    """What --values printed: each field's current value (a list for list
    fields), the questions that apply (fields, then options; empty: no
    field rows, so every question applies) and the notes."""
    now: Dict[str, object]
    applies: List[str]
    notes: List[str]


def parse_values(output: str) -> Values:
    """--values rows (STANDARD.md §9). Other lines are ignored."""
    now: Dict[str, object] = {}
    lists: Set[str] = set()
    applies: List[str] = []
    notes: List[str] = []
    name = re.compile(r"^[a-z][a-z0-9-]*$")
    for line in output.splitlines():
        cols = line.split("\t")
        if cols[0] == "field" and len(cols) >= 2 and name.match(cols[1]):
            applies.append(cols[1])
            if len(cols) > 2 and cols[2] == "list":
                lists.add(cols[1])
                now.setdefault(cols[1], [])
        elif cols[0] == "option" and len(cols) >= 2 and name.match(cols[1]):
            applies.append(cols[1])
        elif cols[0] == "value" and len(cols) >= 2 and name.match(cols[1]):
            v = cols[2] if len(cols) > 2 else ""
            if cols[1] in lists:
                if v:
                    now[cols[1]].append(v)
            else:
                now[cols[1]] = v
        elif cols[0] == "note" and len(cols) >= 2 and cols[1].strip():
            notes.append(cols[1].strip())
    return Values(now, applies, notes)


def v3_values(output: str, inputs) -> Values:
    """A v3 `values` action's output as Values: its kv lines by input name
    (a list input's key once per item), its log lines as notes. Only the
    inputs it names are offered (an edit has nothing else to change)."""
    from . import protocol
    lists = {i.name for i in inputs if i.type == "list"}
    names = {i.name for i in inputs}
    now: Dict[str, object] = {k: [] for k in lists}
    applies: List[str] = []
    for line in output.splitlines():
        if not line.startswith("::h9g kv\t"):
            continue
        cols = line.split("\t")
        key, val = cols[1], cols[2] if len(cols) > 2 else ""
        if key not in names:
            continue
        if key not in applies:
            applies.append(key)
        if key in lists:
            if val:
                now[key].append(val)                # type: ignore[union-attr]
        else:
            now[key] = val
    notes = [line.strip() for line in protocol.parse(output).logs if line.strip()]
    return Values(now, [i.name for i in inputs if i.name in applies or i.type == "bool"], notes)


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


MASK = "••••••"


def masked(args: List[str], secrets: Set[str]) -> List[str]:
    """args with the value after each @secrets flag hidden (STANDARD.md §3)."""
    out = list(args)
    for i in range(len(out) - 1):
        if out[i].startswith("--") and out[i][2:] in secrets and out[i + 1] != "":
            out[i + 1] = MASK
    return out


# ------------------------------------------------------------------ chains

@dataclass
class Step:
    """One step of an the live view chain: a playbook run, as its form answered it."""
    name: str                       # the playbook's name in the view (create, ct-docker)
    script_id: str                  # its id (proxmox/create)
    action: str
    values: Dict[str, object]       # the form's answers, to edit the step again
    args: List[str]                 # its arguments (the guest's first, in a guest view)
    results: List[str]              # the keys it reports (@results)
    secrets: Set[str] = field(default_factory=set)

    def line(self) -> str:
        return " ".join([self.name] + [a if a == MASK else shlex.quote(a) if a == "" or re.search(r"[^\w@%+=:,./{}-]", a) else a
                                       for a in masked(self.args, self.secrets)])


def chain_keys(seeds: Dict[str, str], steps: List[Step], upto: int) -> "OrderedDict[str, str]":
    """The {key}s step `upto` (0-based) can use -> where each comes from:
    the context first, then each earlier step's @results (a later step's
    report wins, as in lib/chain.sh)."""
    out: "OrderedDict[str, str]" = OrderedDict((k, f"context: {v}") for k, v in seeds.items())
    for i, st in enumerate(steps[:upto]):
        for k in st.results:
            out.pop(k, None)
            out[k] = f"step {i + 1}: {st.name}"
    return out


def missing_keys(seeds: Dict[str, str], steps: List[Step]) -> List[Tuple[int, str]]:
    """(step number, key) for each {key} no earlier step or the context provides."""
    out = []
    for i, st in enumerate(steps):
        have = chain_keys(seeds, steps, i)
        for a in st.args:
            out += [(i + 1, k) for k in KEY_RE.findall(a) if k not in have]
    return out


def chain_steps(steps: List[Step]) -> List["ChainStep"]:
    """What chain.ChainRun runs: each step's playbook id, how it is shown
    (secrets masked) and its words."""
    from .chain import ChainStep
    return [ChainStep(st.script_id, st.line(), list(st.args)) for st in steps]
