"""The live view's tables for v3 resources (docs/STANDARD.md §15): a kind a
playbook declares under `resources` (`update`, later `network`, `backup`...)
is a view on the hosts the playbook is for. Its rows come from the
resource's `list` action (`::h9g row` lines); its actions (`on` the kind, or
on nothing) get their `key` there and rows in the action menu; Enter and `d`
run its `describe` action on the row. No curses here: ui.py draws it."""
from dataclasses import dataclass
from typing import Dict, List, Optional

from . import discovery, protocol, route
from . import hosts as H


@dataclass
class Kind:
    """One v3 resource on one host: the view's name is its `title`."""
    view: str                        # "updates"
    kind: str                        # "update"
    book: str                        # the playbook's name on the host
    script: discovery.Script         # its Group (script.v3 is the Manifest)
    columns: List[str]
    id_col: str
    list_action: str
    describe: str = ""

    def actions(self) -> List[discovery.Script]:
        """The actions offered on this view, in order: those `on` its kind
        (they get the row) and those on nothing (refresh, create). The list
        action and the ones access rules deny are left out."""
        acts = self.script.allowed_actions()         # type: ignore[attr-defined]
        out = [s for name, s in acts.items()
               if s.v3 is not None and name != self.list_action and not s.v3.hidden
               and s.v3.on in (self.kind, "")]
        return sorted(out, key=lambda s: (s.v3.order, s.v3.name))

    def on_row(self, action: discovery.Script) -> bool:
        return action.v3 is not None and action.v3.on == self.kind

    def row_args(self, cells: List[str]) -> List[str]:
        """What an action `on` the kind gets for a row: H9G_TARGET (its id
        column) and H9G_ROW_<COLUMN> (every column)."""
        out = ["--h9g-target", self.cell(cells, self.id_col)]
        for col, cell in zip(self.columns, cells):
            out += ["--h9g-row", f"{col}={cell}"]
        return out

    def cell(self, cells: List[str], col: str) -> str:
        i = self.columns.index(col) if col in self.columns else 0
        return cells[i] if i < len(cells) else ""

    @property
    def resource(self):
        """Its manifest.Resource."""
        return self.script.v3.resources[self.kind]   # type: ignore[attr-defined]

    def entry_word(self, cells: List[str]) -> str:
        """`kind/id` for a row that can be entered (STANDARD.md §7.10), else
        "" (no `enter` for its kind, or its `when` doesn't hold)."""
        r = self.resource
        kind = self.cell(cells, "KIND") if "KIND" in self.columns else self.kind
        e = r.enter.get(kind) or r.enter.get("*")
        if e is None:
            return ""
        row = dict(zip(self.columns, cells))
        if any(row.get(c, "") != v for c, v in e.when.items()):
            return ""
        return f"{kind}/{self.cell(cells, self.id_col)}"


def host_kinds(root: str, host: H.Host, taken: List[str] = ()) -> Dict[str, Kind]:
    """The v3 resource views on a host, by title, in playbook order. A title
    already `taken` (guests, the Docker views) or claimed by an earlier
    playbook is skipped, and so is a resource whose list action is denied."""
    out: Dict[str, Kind] = {}
    for name, s in route.listed_playbooks(root, host).items():
        m = getattr(s, "v3", None)
        if m is None or not getattr(s, "is_group", False):
            continue
        if not set(m.platforms) & (set(host.caps) | {host.platform}):
            continue                                  # only there for its guests (guest:ct): not the host's
        allowed = s.allowed_actions()                 # type: ignore[attr-defined]
        for kind, r in m.resources.items():
            if r.guests or r.title in out or r.title in taken or r.list not in allowed:   # guests: the guests table
                continue
            out[r.title] = Kind(r.title, kind, name, s, list(r.columns), r.id, r.list, r.describe)
    return out


def context_kinds(root: str, ctx: "route.Context") -> Dict[str, Kind]:
    """The resource views inside a context (STANDARD.md §7.10), by title, in
    playbook order: every resource of the playbooks for its capabilities
    (guests too: a CT's containers are a table here)."""
    out: Dict[str, Kind] = {}
    for name, s in ctx.books(root).items():
        m = getattr(s, "v3", None)
        if m is None or not getattr(s, "is_group", False) or s.denied:
            continue
        allowed = s.allowed_actions()                 # type: ignore[attr-defined]
        for kind, r in m.resources.items():
            if r.title in out or r.list not in allowed:
                continue
            out[r.title] = Kind(r.title, kind, name, s, list(r.columns), r.id, r.list, r.describe)
    return out


def load(env, host: H.Host, k: Kind, ctx: Optional["route.Context"] = None, fresh: bool = False) -> List[List[str]]:
    """The rows of a resource view: its list action, run read-only (in ctx,
    when given; fresh: not from h9g's cache, STANDARD.md §15 `cache`)."""
    rc, out, err = env.capture(k.script.id, ["--action", k.list_action, *(ctx.args() if ctx else []),
                                             *(["--h9g-fresh", "1"] if fresh else [])],
                               ctx.settings(env) if ctx else host.settings(env.settings()))
    got = protocol.parse(out)
    if rc != 0:
        why = (err.strip() or "\n".join(got.logs).strip()).splitlines()
        raise route.RouteError(why[-1] if why else f"{k.book} {k.list_action}: exit {rc}", code=1)
    return got.rows


def key_code(key: str) -> Optional[int]:
    """A manifest `key` as a curses key code: a letter or digit, or ctrl-X."""
    if len(key) == 1:
        return ord(key)
    if key.startswith("ctrl-") and len(key) == 6 and key[5].isalpha():
        return ord(key[5].lower()) & 31
    return None


def key_label(key: str) -> str:
    """How the footer shows a manifest key: `r`, `^D`."""
    return f"^{key[5].upper()}" if key.startswith("ctrl-") and len(key) == 6 else key


def row_text(k: Kind, cells: List[str]) -> str:
    """A row as a describe pane, when the resource has no describe action."""
    width = max((len(c) for c in k.columns), default=0)
    return "\n".join(f"{col:<{width}}  {cells[i] if i < len(cells) else ''}" for i, col in enumerate(k.columns))


def kv_text(out: str) -> str:
    """A describe action's output for a pane: kv lines as `KEY  value`, the
    rest as it came."""
    got = protocol.parse(out)
    width = max((len(key) for key in got.kv_order), default=0)
    lines = [f"{key:<{width}}  {got.kv[key]}" for key in got.kv_order]
    rest = [line for line in got.logs if line.strip()]
    return "\n".join(lines + ([""] if lines and rest else []) + rest)
