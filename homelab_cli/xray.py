""":xray (docs/STANDARD.md §5.2 rule 8): everything in one collapsible tree.

    pve                 proxmox   up
      ▾ ct/105 web      ct        running
          ▸ containers  table
          ▾ networks    table
              bridge    network   -
      ▸ vm/101 db       vm        stopped
      ▸ updates         table

A host opens into its guests and its tables; a guest (or a table's row)
that can be entered (§7.10: route.enter, its probes) opens into the tables
inside it; a table opens into its rows. Each level loads only when it is
opened, in the background (Node.loading); nothing loads twice unless asked
(reload). The live view draws `flat()` as a table and keeps the keys.
"""

import threading
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from . import hosts as H
from . import route, uires


@dataclass(eq=False)
class Node:
    kind: str                        # host | guest | table | row
    name: str
    what: str                        # the KIND column: a platform, a guest kind, a resource kind, "table"
    status: str
    host: H.Host
    parent: Optional["Node"] = None
    guest: Optional[H.Guest] = None
    ctx: Optional["route.Context"] = None     # where a table (and its rows) lives; a guest's or row's, once entered
    res: Optional["uires.Kind"] = None        # a table's (and its rows') resource
    fields: List[str] = field(default_factory=list)
    word: str = ""                            # what enters it (ct/105, container/plex): a guest or a row
    children: Optional[List["Node"]] = None   # None: not loaded yet
    open: bool = False
    loading: bool = False
    error: str = ""

    @property
    def depth(self) -> int:
        return 0 if self.parent is None else self.parent.depth + 1

    @property
    def key(self) -> str:
        """Its path from the top, which stays the same across reloads."""
        return (self.parent.key + "\x1f" if self.parent else "") + f"{self.kind}:{self.name}"

    @property
    def can_open(self) -> bool:
        return self.kind in ("host", "table") or bool(self.word)


def hosts(rows: List[H.Host], status: dict, old: Optional[List[Node]] = None) -> List[Node]:
    """The top level: every host, keeping what was open under the ones still there."""
    kept = {n.name: n for n in old or []}
    out = []
    for h in rows:
        up = status.get(h.name, (None, ""))[0]
        n = kept.get(h.name) or Node("host", h.name, h.platform, "", h)
        n.host, n.what, n.status = h, h.platform, "up" if up else "unreachable" if up is False else ""
        out.append(n)
    return out


def flat(top: List[Node]) -> List[Node]:
    """The rows on screen: each node, then its children while it is open."""
    out: List[Node] = []

    def walk(ns: List[Node]) -> None:
        for n in ns:
            out.append(n)
            if n.open and n.children:
                walk(n.children)
    walk(top)
    return out


def row_status(k: "uires.Kind", cells: List[str]) -> str:
    for col in ("STATUS", "STATE"):
        if col in k.columns:
            return k.cell(cells, col)
    return ""


def tables(parent: Node, kinds: dict, ctx: Optional["route.Context"]) -> List[Node]:
    return [Node("table", title, "table", "", parent.host, parent, ctx=ctx, res=k) for title, k in kinds.items()]


def children(env, n: Node, entrable: Callable[[H.Host, H.Guest], bool]) -> List[Node]:
    """What a node opens into (it may ssh: run it in the background)."""
    root = env.root
    if n.kind == "host":
        out: List[Node] = []
        if n.host.has_guests:
            _, guests = route.list_guests(env, n.host)
            for g in guests:
                g.via = n.host
                out.append(Node("guest", f"{g.ref} {g.name}" if g.name and g.name != g.id else g.ref, g.kind,
                                g.status, n.host, n, guest=g, word=g.ref if entrable(n.host, g) else ""))
        return out + tables(n, uires.host_kinds(root, n.host, ["guests"]), None)
    if n.kind in ("guest", "row") and n.word:
        base = n.parent.ctx if n.kind == "row" and n.parent is not None and n.parent.ctx is not None \
            else route.Context(n.host)
        ctx = route.enter(env, base, n.word)
        for w in list(ctx.probes):
            route.probe(env, ctx, w)
        n.ctx = ctx
        return tables(n, uires.context_kinds(root, ctx), ctx)
    if n.kind == "table" and n.res is not None:
        k = n.res
        out = []
        for cells in uires.load(env, n.host, k, n.ctx):
            name = k.cell(cells, k.id_col)
            out.append(Node("row", name, k.kind, row_status(k, cells), n.host, n, ctx=n.ctx, res=k,
                            fields=list(cells), word=k.entry_word(cells)))
        return out
    return []


def expand(env, n: Node, entrable, done: Callable[[], None], deep: int = 0) -> None:
    """Open a node: its children load in the background the first time (then
    `done`); with `deep`, that many levels under it open too."""
    if not n.can_open:
        return
    n.open = True
    if n.children is not None:
        if deep:
            for c in n.children:
                expand(env, c, entrable, done, deep - 1)
        return
    if n.loading:
        return
    n.loading, n.error = True, ""

    def run() -> None:
        try:
            n.children = children(env, n, entrable)
        except Exception as exc:          # shown on the node, never a crash
            n.children, n.error = [], str(exc) or type(exc).__name__
        finally:
            n.loading = False
        if deep:
            for c in n.children or []:
                expand(env, c, entrable, done, deep - 1)
        done()
    threading.Thread(target=run, daemon=True).start()


def reload(env, n: Node, entrable, done) -> None:
    """Load a node's children again (^R on it)."""
    n.children, n.open = None, False
    expand(env, n, entrable, done)


def cells(n: Node, ascii_glyphs: dict) -> List[str]:
    """NAME (indented, with ▸/▾), KIND, STATUS, INFO for one node."""
    mark = ascii_glyphs["dots"] if n.loading else (("▾" if n.open else "▸") if ascii_glyphs["right"] == "▸"
                                                   else ("-" if n.open else "+")) if n.can_open else " "
    info = n.error or (f"{len(n.children)} inside" if n.children is not None and n.can_open else "")
    if n.kind == "row" and n.res is not None and not n.error:
        info = " ".join(c for i, c in enumerate(n.fields) if n.res.columns[i:i + 1] not in (
            [n.res.id_col], ["STATUS"], ["STATE"]))[:80]
    return ["  " * n.depth + f"{mark} {n.name}", n.what, n.status or "-", info or "-"]
