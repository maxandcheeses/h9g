"""What the live view's action menu (`a`) offers: every action for the selected
row, as Entry rows for uiform.ActionMenu.

An Entry says what it does (a playbook's action, or something the live view
does itself, like editing a host) and how to run it. Everything shown about a
playbook, the menu's `d` included, comes from its header: the script never runs
for it. Only `h` runs something, the playbook's own --help, which never touches
a host (STANDARD.md §5).
"""

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from . import discovery, manifest, playform
from . import hosts as H
from . import route

# The guest verbs in the menu, with the source's action behind each (describe
# is its info), and the table key that does the same (a manifest-style key:
# `u`, `ctrl-k`; none: only here and in `:`).
GUEST_VERBS = [("describe", "info", "d"), ("logs", "logs", "l"), ("shell", "shell", "s"), ("edit", "edit", "e"),
               ("start", "start", "u"), ("shutdown", "shutdown", "x"), ("stop", "stop", "ctrl-k"),
               ("reboot", "reboot", "r"), ("reset", "reset", ""), ("update", "update", ""),
               ("attach", "attach", "ctrl-t")]   # where it has them
POWER = ("start", "shutdown", "stop", "reboot", "reset")   # the menu's power tab
SHELL_INPUTS = manifest.SHELL_INPUTS                    # shell as: what it asks


@dataclass
class Entry:
    id: str                                        # what you type to find it: "debug logs"
    description: str
    run: Callable[[], None]                        # in the live view, after the menu closed
    changes: bool = False
    key: str = ""                                  # the table key that does the same
    script: Optional[discovery.Script] = None      # the playbook (for a group, the action's)
    words: List[str] = field(default_factory=list)   # more words the filter matches (@tags)
    section: str = ""                              # its tab: its playbook's name ("": the menu's first)

    @property
    def mark(self) -> str:
        return "changes" if self.changes else "read-only"

    @property
    def name(self) -> str:
        """What its row says under its tab: "updates upgrade" is "upgrade"."""
        lead = self.section + " "
        return self.id[len(lead):] if self.section and self.id.startswith(lead) else self.id


def menu_name(label: str) -> str:
    """An action's label as a menu row, like the verbs beside it: "Take a
    snapshot" -> "take a snapshot" (an acronym stays: "PVE services")."""
    if len(label) > 1 and label[0].isupper() and not label[1].isupper():
        return label[0].lower() + label[1:]
    return label


def changes(script: discovery.Script) -> bool:
    return not script.read_only


def book_entries(books: Dict[str, discovery.Script], run: Callable[[str, str], None],
                 skip: Callable[[str, str], bool] = lambda name, action: False,
                 host: Optional[H.Host] = None, inside: bool = False) -> List[Entry]:
    """One Entry per action of each playbook (a single playbook is one), in the
    order of `books`. run(name, action) runs it; action is "" for a single one.
    With a host (or inside a context), only actions it has a connection for
    (route.reachable, STANDARD.md §16)."""
    out: List[Entry] = []
    for name, s in books.items():
        if not s.is_group:
            out.append(Entry(name, s.description, _call(run, name, ""), changes(s), script=s, words=list(s.tags),
                             section=name))
            continue
        default = s.default                         # type: ignore[attr-defined]
        acts = s.allowed_actions()                  # type: ignore[attr-defined]
        for action in sorted(acts, key=lambda a: a != default):      # the default first
            if skip(name, action):
                continue
            a = acts[action]
            if a.hidden:                            # runs by id only (a v3 playbook's check)
                continue
            if (host is not None or inside) and not route.reachable(a, None if inside else host):
                continue
            out.append(Entry(f"{name} {action}", a.description or a.name, _call(run, name, action), changes(a),
                             script=a, words=list(s.tags) + list(a.tags), section=name))
    return out


NATIVE, DEBUG = "native", "debug"    # NATIVE: what `:<host> native` still means (its platform's domain)


def native(host: H.Host) -> str:
    """The domain of the core's and the platform's own actions: the platform's name (proxmox, linux)."""
    return host.platform or "linux"


def domain(script: discovery.Script, host: H.Host) -> str:
    """The action menu's domain of a host's playbook: debug for the debug
    kind, a pack's name for a pack that isn't the host's platform's (docker
    on Unraid), else the platform's (native(): the core's and its own)."""
    if (script.meta.get("kind", "") or "").strip() == "debug":
        return DEBUG
    if script.pack is not None and script.pack.name != host.page:
        return script.pack.name
    return native(host)


def _call(run: Callable[[str, str], None], name: str, action: str) -> Callable[[], None]:
    return lambda: run(name, action)


# ------------------------------------------------------------------ d: the description

def describe(e: Entry, where: str) -> str:
    """The `d` pane: what the header says about it."""
    lines = [e.id, f"  {e.description}", ""]

    def row(label: str, text: str) -> None:
        if text:
            lines.append(f"  {label:<10} {text}")
    row("on", where)
    row("does", "changes something: it shows what will run, and runs after you pick Run" if e.changes
        else "read-only: it changes nothing and runs without asking")
    row("key", e.key)
    s = e.script
    if s is None:
        row("from", "the live view itself")
        return "\n".join(lines)
    row("kind", s.meta.get("kind", ""))
    row("id", s.id)
    row("from", f"pack {s.pack.name}" if s.pack is not None else "the core")
    row("guests", ", ".join(H.KIND_LABEL.get(k, k) for k in route.guest_kinds(s)))
    flags = playform.parse_flags(s.meta.get("flags", ""))
    asked = playform.spec(s).questions("")
    if asked:
        lines += ["", "Asks for:"]
        for f, new in asked:
            what = {"toggle": "yes or no", "list": f"a list of {f.placeholder}"}.get(f.kind) \
                or (" | ".join(f.choices) if f.kind == "choice" else f.placeholder)
            hint = playform.field_hint(f)
            more = f": {hint}" if hint and hint != f.placeholder else ""
            lines.append(f"  --{f.name:<16} {what}{' (new)' if new else ''}{more}")
    elif "yes" not in flags:
        lines += ["", "Asks for nothing."]
    lines += ["", "Gets:"]
    if s.pack is None:
        lines.append("  every setting (it is the core's own)")
    else:
        lines.append(f"  settings   {', '.join(s.settings) or 'none'}")
        lines.append(f"  mounts     {', '.join(s.mounts) or 'none'}")
    return "\n".join(lines)


def arrange(entries: List[Entry], first: str) -> List[Entry]:
    """The entries tab by tab: `first` (those of no playbook), then each
    playbook in its order. A playbook with one row gets no tab: it joins the
    first, under its whole name."""
    count: Dict[str, int] = {}
    for e in entries:
        count[e.section] = count.get(e.section, 0) + 1
    for e in entries:
        if count[e.section] == 1 or not e.section:
            e.section = first
    order = [first] + [s for s in count if s != first]
    return sorted(entries, key=lambda e: order.index(e.section))


# ------------------------------------------------------------------ the filter

def rank(e: Entry, query: str) -> Optional[int]:
    """How well an entry matches what was typed (lower is better), None when it
    doesn't. Every word must match: the start of its name, then anywhere in its
    name, then its description or tags, then its name's letters in order
    (`dlg` finds `debug logs`)."""
    name, more = e.id.lower(), f"{e.description} {e.mark} {' '.join(e.words)}".lower()
    text = " ".join(query.lower().split())
    if not text or name.startswith(text):
        return 0
    worst = 0
    for word in text.split():
        if word in name:
            got = 1
        elif word in more:
            got = 2
        elif _letters(word, name):
            got = 3
        else:
            return None
        worst = max(worst, got)
    return worst


def _letters(word: str, text: str) -> bool:
    rest = iter(text)
    return all(c in rest for c in word)


def matching(entries: List[Entry], query: str) -> List[Entry]:
    """The entries that match, best first, else in their own order."""
    if not " ".join(query.split()):
        return list(entries)
    found = [(r, i, e) for i, e in enumerate(entries) for r in [rank(e, query)] if r is not None]
    return [e for _, _, e in sorted(found, key=lambda x: x[:2])]
