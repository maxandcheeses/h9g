"""The live view (`h9g`): a full-screen view of hosts and guests in the style of k9s: a
header (info, key hints, logo), a framed table that refreshes in the
background, and breadcrumbs. Describe and logs open as panes inside the UI;
shell, `x` and the power keys leave the screen and run the same playbooks as
the command line, so state changes still confirm in the terminal.

Keys (? shows them on screen):
  tables  ↑/↓ j/k PgUp/PgDn g/G move   / filter
          : command (:hosts :<host> [guests|playbooks|info|logs|shell|KIND/NAME [verb]] :q);
            under a host it starts there (unraid: networks, unraid: docker/plex reboot)
            Tab/→ completes, Shift-Tab cycles, ↑/↓ history
          o sort by the next column    O reverse  ^R refresh  ^E header  ^L redraw
          , settings (:settings): the refresh rate (H9G_REFRESH in config/local.env;
            a popup, then the change, written only with Write)
          ? help
          Esc/b back                   q quit
  hosts   Enter guests   d describe   l logs (follow)   s shell
          p playbooks for the host
          n add (its first field picks a Host from ~/.ssh/config)   e edit   X remove   (a popup asks, a second
            shows the changes to config/local.env; nothing is written without Write)
  guests  Enter/d describe   l logs (follow)   s shell   a all cluster members
          p playbooks for the guest (those whose @guests: has its kind)
          S start  D shutdown  K stop (hard)  R reboot  E reset   (asks y/n)
  playbooks  Enter run (popups ask, never the terminal, except shell/command; Run/Cancel)   d its --help
          c chain: add playbook runs (n), each asked like Enter, then r runs them in
            order on this host or guest; later steps use {vmid}, {address}... from earlier ones
  docker  :networks :volumes :images :stacks (on a Docker or Unraid host)
          Enter/d describe   n new   X remove   P prune (volumes, images)
          stacks: U up   e edit   l logs   (changes leave the screen and ask y/n)
  panes   j/k PgUp/PgDn scroll   g/G top/end (G follows again)   w wrap
          / search   n/N next/prev match   ^R reload   Esc/q close
"""

import curses
import locale
import os
import socket
import sys
import threading
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple, Union

from . import hostedit, packedit, sshimport
from . import packs as P
from . import sshimport as S
from . import playform
from . import uiform as F
from . import hosts as H
from . import discovery, route, runtime
from . import uidraw as D
from .chain import ChainRun
from .uipane import TextPane

# Power keys -> guest verbs (route.POWER maps them onto the guests group).
POWER_KEYS = {ord("S"): "start", ord("D"): "shutdown", ord("K"): "stop",
              ord("R"): "reboot", ord("E"): "reset"}
ENTER = (10, 13, curses.KEY_ENTER)
BACK = (27, ord("b"), curses.KEY_LEFT, curses.KEY_BACKSPACE, 127)
CTRL_E, CTRL_L, CTRL_R = 5, 12, 18
ERRORS = (route.RouteError, H.HostError, hostedit.HostEditError, sshimport.SshImportError,
          discovery.AccessError, packedit.PackEditError, P.PackError)
# Keys on the hosts table that change config/local.env (hostedit): they leave
# the screen, ask their questions and confirm, then the table reloads.
HOST_EDIT_KEYS = {ord("n"): "add", ord("e"): "edit", ord("X"): "remove"}
# The same keys on the packs table (packedit): a form, the review, then Trust.
PACK_EDIT_KEYS = HOST_EDIT_KEYS
G = D.G   # kept for callers that used ui.G

HELP = [
    ("navigation", [("j/k", "down / up"), ("PgDn/PgUp", "page"), ("g/G", "first / last"),
                    ("Enter", "open"), ("Esc/b", "back"), ("q", "quit")]),
    ("view", [("/", "filter"), (":", "command; under a host it starts there"), ("Tab/→", "complete (in :)"), ("↑/↓", "history (in :)"), ("o", "sort by next column"),
              ("O", "reverse sort"), ("^R", "refresh"), ("^E", "toggle header"), ("^L", "redraw"), (",", "settings (refresh rate)"), ("?", "this help")]),
    ("hosts", [("Enter", "guests"), ("d", "describe"), ("l", "logs (follow)"), ("s", "shell"),
               ("p", "playbooks"),
               ("n/e/X", "add (or from ~/.ssh/config) / edit / remove host")]),
    ("guests", [("Enter/d", "describe"), ("l", "logs (follow)"), ("s", "shell"), ("p", "playbooks"),
                ("a", "all cluster members"), ("e", "edit its settings"),
                ("S", "start"), ("D", "shutdown"), ("K", "stop (hard)"), ("R", "reboot"), ("E", "reset")]),
    ("playbooks", [("Enter", "run it"), ("d", "its --help"), ("c", "chain: several in a row")]),
    ("docker", [(":networks", "networks"), (":volumes", "volumes"), (":images", "images"),
                (":stacks", "compose stacks"), ("Enter/d", "describe"), ("n", "new / pull"),
                ("e", "edit (a stack: its file)"), ("X", "remove / down"), ("P", "prune"),
                ("U/l", "stack up / logs")]),
    ("packs", [(":packs", "the packs"), ("Enter/d", "describe: repo, commits, playbooks"),
               ("n", "add (clone, review, trust)"), ("e", "edit: ref, URL, newest commit, enabled"),
               ("X", "remove")]),
    ("panes", [("j/k", "scroll"), ("g/G", "top / end + follow"), ("w", "wrap"), ("/", "search"),
               ("n/N", "next / previous"), ("^R", "reload"), ("Esc/q", "close")]),
]


# Docker resource views: name -> (playbook, --list row kind, columns, status column).
RESOURCES = {
    "networks": ("networks", "network", ["NAME", "ID", "DRIVER", "SCOPE", "SUBNET", "GATEWAY", "CONTAINERS"], None),
    "volumes": ("volumes", "volume", ["NAME", "DRIVER", "MOUNTPOINT", "USED-BY"], None),
    "images": ("images", "image", ["IMAGE", "ID", "SIZE", "CREATED", "USED-BY"], None),
    "stacks": ("stack", "stack", ["STACK", "STATUS", "SERVICES", "RUNNING", "FILE"], "STATUS"),
}


class History:
    """The `:` prompt's earlier commands, newest last. Kept between runs in
    $H9G_HISTORY, else $XDG_STATE_HOME/h9g/ui_history (default
    ~/.local/state/...): outside the repo, mode 0600. H9G_HISTORY="" keeps it
    in memory only. Read and write errors only cost the history."""

    MAX = 200

    def __init__(self) -> None:
        path = os.environ.get("H9G_HISTORY")
        if path is None:
            state = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
            path = os.path.join(state, "h9g", "ui_history")
        self.path = path
        self.items: List[str] = []
        if path:
            try:
                with open(path, encoding="utf-8") as fh:
                    self.items = [l.rstrip("\n") for l in fh if l.strip()][-self.MAX:]
            except (OSError, UnicodeDecodeError):
                pass

    def add(self, text: str) -> None:
        text = " ".join(text.split())
        if not text or text in ("q", "quit", "exit") or not text.isprintable():
            return
        if text in self.items:
            self.items.remove(text)      # once, at its newest place
        self.items = (self.items + [text])[-self.MAX:]
        if not self.path:
            return
        try:
            os.makedirs(os.path.dirname(self.path) or ".", mode=0o700, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("".join(i + "\n" for i in self.items))
        except OSError:
            pass


@dataclass
class Res:
    """A row of a Docker resource view: the --list fields after the kind word."""
    fields: List[str]

    @property
    def name(self) -> str:
        """What the playbook takes: the name, or an untagged image's id."""
        n = self.fields[0] if self.fields else ""
        return self.fields[1] if n.startswith("<none>") and len(self.fields) > 1 else n


@dataclass
class Book:
    """A row of the playbooks view."""
    name: str
    script: object             # discovery.Script

    @property
    def status(self) -> str:
        return self.script.meta.get("kind", "") or "-"

    @property
    def changes(self) -> str:
        """Whether running it can change things: "no" (no --yes anywhere),
        "yes", or for a group whose actions differ "some"."""
        s = self.script
        if getattr(s, "is_group", False):
            ro = [a.read_only for a in s.allowed_actions().values()]
            return "no" if all(ro) else "yes" if not any(ro) else "some"
        return "no" if s.read_only else "yes"

    @property
    def pack(self) -> str:
        """The pack it comes from, or "-" for the core's own."""
        return self.script.pack.name if self.script.pack is not None else "-"


def args_of(script) -> str:
    """The ARGS column: @args, or a group's actions."""
    if getattr(script, "is_group", False):
        return "[" + "|".join(script.allowed_actions()) + "]"
    return script.meta.get("args", "")


@dataclass
class Asked:
    """What play_ask got: the action, the form's answers and the arguments
    they make. `terminal`: the action needs the terminal (it wasn't asked)."""
    action: str
    values: Dict[str, object]
    args: List[str]
    title: str
    where: str
    terminal: bool = False
    follow: bool = False
    read_only: bool = False
    edit: bool = False


def fill_fields(fields: List["F.Field"], values: Dict[str, object]) -> None:
    """Put a chain step's earlier answers back into its form."""
    for f in fields:
        if f.key not in values:
            continue
        val = values[f.key]
        if f.kind == "choice":
            if val not in [k for k, _ in f.options]:
                f.options.append((str(val), str(val)))
            f.set_choice(str(val))
        elif f.kind == "toggle":
            f.value = bool(val)
        elif f.kind == "list":
            f.value = list(val) if isinstance(val, list) else ([val] if val else [])
        else:
            f.value = "" if val is None else str(val)


class View:
    """A table: all hosts, one host's guests, or the playbooks for a host or
    one of its guests."""

    def __init__(self, kind: str, host: Optional[H.Host] = None, guest: Optional[H.Guest] = None):
        self.kind = kind           # "hosts", "packs", "guests", "playbooks" or a RESOURCES name
        self.host = host
        self.guest = guest         # playbooks view: run on this guest, not the host
        self.rows: List = []       # Host or Guest objects
        self.status = {}           # hosts view: name -> (up, address)
        self.local = ""
        self.selected = 0
        self.selected_key = None   # keeps the selection on the same row across refreshes
        self.filter = ""
        self.everywhere = False    # guests on every cluster member
        self.sort: Optional[str] = None   # column name, None = as listed
        self.reverse = False
        self.loaded_at = 0.0
        self.error = ""
        self.loading = False

    def crumbs(self) -> List[str]:
        if self.kind == "packs":
            return ["packs"]
        if self.kind in RESOURCES:
            return [self.host.name, self.kind]
        if self.kind == "playbooks":
            return [self.guest.name, "playbooks"] if self.guest else [self.host.name, "playbooks"]
        return ["hosts"] if self.kind == "hosts" else [self.host.name, "guests"]

    def title(self, count: int):
        if self.kind in ("hosts", "packs"):
            parts = [(self.kind, D.T("title"))]
        elif self.kind in RESOURCES:
            parts = [(self.kind, D.T("title")), (f"({self.host.name})", D.T("title"))]
        elif self.kind == "playbooks":
            scope = f"{self.host.name}/{self.guest.name}" if self.guest else self.host.name
            parts = [("playbooks", D.T("title")), (f"({scope})", D.T("title"))]
        else:
            scope = f"{self.host.name}, all members" if self.everywhere else self.host.name
            parts = [("guests", D.T("title")), (f"({scope})", D.T("title"))]
        parts.append((f"[{count}]", D.T("count")))
        if self.filter:
            parts.append((f" </{self.filter}>", D.T("filter")))
        return parts

    @staticmethod
    def key_of(row) -> str:
        if isinstance(row, Res):
            return "res:" + "\t".join(row.fields[:2])
        if isinstance(row, Book):
            return f"book:{row.name}"
        if isinstance(row, packedit.Info):
            return f"pack:{row.name}"
        return row.name if isinstance(row, H.Host) else f"{row.kind}:{row.id}"

    def visible(self) -> List:
        rows = self.rows
        if self.kind == "guests" and not self.everywhere and self.local:
            rows = [g for g in rows if not g.host or g.host == self.local]
        if self.filter:
            f = self.filter.lower()
            if self.kind == "hosts":
                rows = [h for h in rows if f in f"{h.name} {h.platform} {h.value}".lower()]
            elif self.kind == "packs":
                rows = [p for p in rows if f in f"{p.name} {p.state} {p.ref} {p.url} {p.description}".lower()]
            elif self.kind == "playbooks":
                rows = [b for b in rows if f in f"{b.name} {b.status} {b.pack} {b.script.description} "
                        f"{' '.join(b.script.tags)}".lower()]   # @tags: extra words / matches
            elif self.kind in RESOURCES:
                rows = [r for r in rows if f in " ".join(r.fields).lower()]
            else:
                rows = [g for g in rows if f in f"{g.id} {g.name} {g.kind} {g.status} {g.info} {g.addresses}".lower()]
        if self.sort:
            rows = sorted(rows, key=lambda r: sort_key(self, r, self.sort), reverse=self.reverse)
        return rows


def _num(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return 0.0


def sort_key(v: View, row, col: str):
    """A comparable value for a column: numbers where it makes sense."""
    if v.kind == "hosts":
        if col == "STATUS":
            up = v.status.get(row.name, (None, ""))[0]
            return (0 if up else 1 if up is None else 2, row.name)
        if col == "ADDRESS":
            return v.status.get(row.name, (None, row.value))[1].lower()
        return {"NAME": row.name, "PLATFORM": row.platform}.get(col, row.name).lower()
    if v.kind in RESOURCES:
        cols = RESOURCES[v.kind][2]
        val = row.fields[cols.index(col)] if col in cols and cols.index(col) < len(row.fields) else ""
        if col == "SIZE":   # 129MB, 1.2GB
            units = {"B": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}
            num = val.rstrip("KMGTB") or "0"
            return _num(num) * units.get(val[len(num):], 1)
        return (0, int(val), "") if val.isdigit() else (1, 0, val.lower())
    if v.kind == "packs":
        return {"STATE": row.state, "COMMIT": row.commit, "REF": row.ref, "PLAYBOOKS": f"{row.playbooks:06d}",
                "REPOSITORY": row.url, "DESCRIPTION": row.description}.get(col, row.name).lower()
    if v.kind == "playbooks":
        return {"NAME": row.name, "KIND": row.status, "ARGS": args_of(row.script),
                "CHANGES": row.changes, "PACK": row.pack,
                "DESCRIPTION": row.script.description}.get(col, row.name).lower()
    if col == "ID":
        return (0, int(row.id), "") if row.id.isdigit() else (1, 0, row.id.lower())
    if col == "CPU":
        return _num(row.cpu)
    if col == "MEM":
        return row.mem
    if col == "UPTIME":
        return row.uptime
    if col == "IP":   # numerically, by the first address
        first = row.addresses.split(",")[0]
        return tuple(int(p) for p in first.split(".")) if first.replace(".", "").isdigit() else (999,)
    return {"NAME": row.name, "KIND": row.kind, "STATUS": row.status, "ON": row.host,
            "INFO": row.info}.get(col, row.name).lower()


def columns(v: View, rows):
    if v.kind == "packs":
        headers = ["NAME", "STATE", "COMMIT", "REF", "PLAYBOOKS", "REPOSITORY", "DESCRIPTION"]
        return headers, [[p.name, p.state, (p.commit or p.head)[:12] or "-", p.ref or "(default)",
                          str(p.playbooks) if p.state != "missing" else "-",
                          (p.url or "-") + (" (submodule)" if p.submodule else ""), p.description or "-"]
                         for p in rows]
    if v.kind == "hosts":
        headers = ["NAME", "PLATFORM", "STATUS", "ADDRESS"]
        cells = []
        for h in rows:
            up, addr = v.status.get(h.name, (None, D.G["dots"]))
            cells.append([h.name, h.platform, D.G["dots"] if up is None else "up" if up else "unreachable", addr])
        return headers, cells
    if v.kind in RESOURCES:
        cols = RESOURCES[v.kind][2]
        return cols, [[(r.fields[i] if i < len(r.fields) else "") or "-" for i in range(len(cols))] for r in rows]
    if v.kind == "playbooks":
        # On a guest the playbook gets the guest; on a host, its own words (ARGS).
        headers = ["NAME", "KIND"] + ([] if v.guest else ["ARGS"]) + ["CHANGES", "PACK", "DESCRIPTION"]
        return headers, [[b.name, b.status] + ([] if v.guest else [args_of(b.script) or "-"])
                         + [b.changes, b.pack, b.script.description or "-"] for b in rows]
    same = bool(rows) and all(g.id == g.name for g in rows)
    ips = any(g.addresses for g in rows)
    headers = ([] if same else ["ID"]) + ["NAME", "KIND", "STATUS"] + (["ON"] if v.everywhere else []) \
        + (["IP"] if ips else []) + ["CPU", "MEM", "UPTIME", "INFO"]
    cells = []
    for g in rows:
        mem = f"{H.human_bytes(g.mem)}/{H.human_bytes(g.maxmem)}" if g.maxmem else "-"
        cells.append(([] if same else [g.id]) + [g.name, H.KIND_LABEL.get(g.kind, g.kind), g.status]
                     + ([g.host] if v.everywhere else [])
                     + ([g.addresses or "-"] if ips else [])
                     + [f"{g.cpu}%" if g.cpu else "-", mem, H.human_age(g.uptime), g.info or "-"])
    return headers, cells


GUEST_WORDS = tuple(route.GUEST_ACTIONS) + ("playbooks",)   # after a guest in `:`


def host_words(host: H.Host) -> List[str]:
    """What can follow a host in `:` (or start a line, in that host's context)."""
    return (["guests"] if host.has_guests else []) + ["playbooks", "info", "logs", "shell"] \
        + (list(RESOURCES) if host.has_docker else [])


def suggestions(text: str, hosts: List[H.Host], here: Optional[H.Host] = None,
                refs: List[str] = ()) -> List[str]:
    """Completions for the `:` prompt, as whole command lines.

    Without context the first word is `hosts`, `quit` or a host; after a host
    come its words (host_words) and, for the host in view, its guests as
    kind/name; after a guest, GUEST_WORDS. With `here` (the host in view) the
    line starts in that host: its words and guests come first, then the global
    words. Case-insensitive prefix matches, else substring matches."""
    def match(word: str, options: List[str]) -> List[str]:
        w = word.lower()
        pre = [o for o in options if o.lower().startswith(w)]
        return pre or [o for o in options if w in o.lower()]

    words = text.split(" ")
    names = [h.name for h in hosts]
    *done, cur = words
    if not done:
        local = host_words(here) + list(refs) if here is not None else []
        return match(cur, local + ["hosts", "packs", "settings", "quit"] + [n for n in names if n not in local])
    if here is not None and context_word(here, done[0]):
        host, rest = here, done                       # unraid: docker/plex <verb>
    else:
        host, rest = H.find(hosts, done[0]), done[1:]
        if done[0] == "hosts" and len(done) == 1:   # :hosts NAME (a host named like a word)
            return [f"hosts {n}" for n in match(cur, names)]
    if host is None:
        return []
    lead = " ".join(done) + " "
    if not rest:
        own = list(refs) if host is here else []
        return [lead + o for o in match(cur, host_words(host) + own)]
    if len(rest) == 1 and "/" in rest[0]:
        return [lead + o for o in match(cur, list(GUEST_WORDS))]
    return []


def context_word(host: H.Host, word: str) -> bool:
    """A word that, typed first, means "in this host": its words or a guest."""
    return word in host_words(host) or route.is_guest_ref(host, word)


Item = Union[View, TextPane]


class App:
    def __init__(self, env: route.Env, refresh: Optional[int] = None):
        self.env = env
        # --refresh for this run, else H9G_REFRESH (the live view's settings), else 5.
        self.refresh = max(hostedit.REFRESH_MIN, refresh if refresh is not None
                           else hostedit.ui_refresh(env.settings()))
        self.stack: List[Item] = []
        self._guest_books: Dict[Tuple[str, str], bool] = {}
        self.lock = threading.Lock()
        self.history = History()
        self.flash = ""
        self.flash_bad = False
        self.flash_at = 0.0
        self.interrupts = 0
        self.show_header = True
        self.prompting = None      # (label, text) while a / or : prompt is open
        self.popup = None          # a uiform widget while one is open
        self.machine = socket.gethostname().split(".")[0]
        try:
            self.runtime = runtime.load_config(env.root).mode
        except Exception:
            self.runtime = "?"

    # -------------------------------------------------------------- data
    @property
    def top(self) -> Item:
        return self.stack[-1]

    @property
    def table(self) -> View:
        """The view under any open panes."""
        return next(i for i in reversed(self.stack) if isinstance(i, View))

    def message(self, text: str, bad: bool = False) -> None:
        self.flash, self.flash_bad, self.flash_at = text, bad, time.time()

    def load(self, view: View) -> None:
        """Fetch a view's rows (in a thread; the first load runs before curses)."""
        view.loading = True
        try:
            settings = self.env.settings()
            if view.kind == "packs":
                rows = packedit.list_packs(self.env.root)
                with self.lock:
                    view.rows, view.error = rows, ""
            elif view.kind == "hosts":
                hs = H.all_hosts(settings)
                st = H.status(hs, settings)
                with self.lock:
                    view.rows, view.status, view.error = hs, st, ""
            elif view.kind in RESOURCES:
                book, word, _, _ = RESOURCES[view.kind]
                call = (route.host_playbooks(self.env.root, view.host)[book].id, ["--list"],
                        view.host.settings(settings))
                rc, out, err = self.env.capture(*call)
                if rc != 0:
                    msg = (err or out).strip().splitlines()
                    raise route.RouteError(msg[-1] if msg else f"{book} --list: exit {rc}", code=1)
                res = [Res(line.split("\t")[1:]) for line in out.splitlines() if line.startswith(word + "\t")]
                with self.lock:
                    view.rows, view.error = res, ""
            elif view.kind == "playbooks":
                books = (route.guest_playbooks(self.env.root, view.host, view.guest.kind) if view.guest
                         else route.listed_playbooks(self.env.root, view.host))
                with self.lock:
                    view.rows, view.error = [Book(n, s) for n, s in books.items()], ""
            else:
                local, guests = route.list_guests(self.env, view.host)
                with self.lock:
                    view.rows, view.local, view.error = guests, local, ""
        except ERRORS as exc:
            with self.lock:
                view.error = str(exc)
        except Exception as exc:  # keep the screen alive; show what broke
            with self.lock:
                view.error = f"{type(exc).__name__}: {exc}"
        finally:
            view.loaded_at = time.time()
            view.loading = False

    def load_async(self, view: View) -> None:
        if not view.loading:
            view.loading = True
            threading.Thread(target=self.load, args=(view,), daemon=True).start()

    def push(self, item: Item, sync: bool = False) -> None:
        self.stack.append(item)
        if isinstance(item, View):
            if sync:
                self.load(item)
            else:
                self.load_async(item)

    def pop(self) -> None:
        item = self.stack.pop()
        if isinstance(item, TextPane):
            item.stop()
            if getattr(item, "on_close", None):
                item.on_close()

    def close_all(self) -> None:
        for item in self.stack:
            if isinstance(item, TextPane):
                item.stop()

    # -------------------------------------------------------------- drawing
    def info(self) -> list:
        hv = self.stack[0]
        up = sum(1 for ok, _ in hv.status.values() if ok)
        v = self.table
        age = int(time.time() - v.loaded_at) if v.loaded_at else 0
        state = f"loading{D.G['dots']}" if v.loading else f"{age}s ago"
        where = "all hosts" if v.kind == "hosts" else "packs" if v.kind == "packs" \
            else f"{v.host.name} ({v.host.platform})"
        if v.kind == "playbooks" and v.guest:
            where = f"{v.host.name}/{v.guest.name} ({H.KIND_LABEL.get(v.guest.kind, v.guest.kind)})"
        return [("Machine", self.machine), ("Runtime", self.runtime),
                ("Hosts", f"{len(hv.rows)} ({up} up)"), ("Context", where),
                ("Refresh", f"every {self.refresh}s, {state}")]

    def hints(self) -> list:
        item = self.top
        if isinstance(item, TextPane):
            return item.hints()
        common = [("/", "filter", False), ("o", "sort", False), (":", "jump", False), (",", "settings", False),
                  ("?", "help", False)]
        if item.kind == "hosts":
            # Greyed out ("off"): keys that do nothing for the selected row.
            host = self.selected()
            guests = "off" if host is not None and not host.has_guests else False
            return [("enter", "guests", guests), ("d", "describe", False), ("l", "logs", False),
                    ("s", "shell", False), ("p", "playbooks", False),
                    ("n", "add host", False), ("e", "edit host", True), ("X", "remove host", True)] + common
        if item.kind == "packs":
            return [("d", "describe", False), ("n", "add pack", False), ("e", "edit pack", True),
                    ("X", "remove pack", True), ("b", "back", False)] + common
        if item.kind == "playbooks":
            return [("enter", "run", False), ("d", "help", False), ("c", "chain", False),
                    ("b", "back", False)] + common
        if item.kind in RESOURCES:
            new = {"images": "pull", "stacks": "new"}.get(item.kind, "create")
            out = [("d", "describe", False), ("n", new, False), ("b", "back", False)] + common + \
                [("e", "edit", True)]
            if item.kind == "stacks":
                out += [("l", "logs", False), ("U", "up", True), ("X", "down", True)]
            else:
                out += [("X", "remove", True)] + ([("P", "prune", True)] if item.kind in ("volumes", "images") else [])
            return out
        edit = [("e", "edit", True)]
        g = self.selected()
        books = "off" if g is not None and not self.has_guest_playbooks(item.host, g.kind) else False
        return [("d", "describe", False), ("l", "logs", False), ("s", "shell", False),
                ("p", "playbooks", books), ("a", "all members", False), ("b", "back", False)] + common + edit + \
            [("S", "start", True), ("D", "shutdown", True), ("K", "stop", True),
             ("R", "reboot", True), ("E", "reset", True)]

    def has_guest_playbooks(self, host: H.Host, kind: str) -> bool:
        """Whether p offers anything for this kind of guest (cached: the header
        is drawn often and finding playbooks reads files)."""
        key = (host.name, kind)
        if key not in self._guest_books:
            self._guest_books[key] = bool(route.guest_playbooks(self.env.root, host, kind))
        return self._guest_books[key]

    def draw(self, scr) -> None:
        scr.erase()
        h, w = scr.getmaxyx()
        y = D.header(scr, self.info(), self.hints()) if self.show_header else 0
        if self.prompting:
            prompt_y = y
            y += 3
        bottom = h - 1                       # breadcrumbs row
        item = self.top
        if isinstance(item, TextPane):
            item.draw(scr, y, bottom - y)
        else:
            v = item
            with self.lock:
                rows = v.visible()
                headers, cells = columns(v, rows)
            if v.selected_key is not None:
                keys = [View.key_of(r) for r in rows]
                if v.selected_key in keys:
                    v.selected = keys.index(v.selected_key)
            v.selected = min(v.selected, max(0, len(rows) - 1))
            v.selected_key = View.key_of(rows[v.selected]) if rows else None
            sort_col = headers.index(v.sort) if v.sort in headers else None
            empty = (f"loading{D.G['dots']}" if v.loading else
                     "nothing matches the filter" if v.filter else "nothing here")
            D.table(scr, y, bottom - y, v.title(len(rows)), headers, cells, v.selected,
                    headers.index("STATUS") if "STATUS" in headers and (v.kind not in RESOURCES
                                                                        or RESOURCES[v.kind][3]) else None,
                    sort_col, v.reverse,
                    "" if v.error else empty)
            if v.error:
                D.put(scr, bottom - 2, 2, f"{D.G['bad']} {v.error}", D.T("bad"))
        names = [c for i in self.stack for c in (i.crumbs() if isinstance(i, View) else [i.kind])]
        flash = self.flash if (self.flash_bad or time.time() - self.flash_at < 3) else ""
        D.crumbs(scr, names, flash, self.flash_bad)
        if self.prompting:
            D.prompt_box(scr, prompt_y, *self.prompting)
        if self.popup is not None:
            cursor = self.popup.draw(scr)
            try:
                curses.curs_set(1 if cursor else 0)
                if cursor:
                    scr.move(*cursor)
            except curses.error:
                pass
        scr.refresh()

    # -------------------------------------------------------------- actions
    def outside(self, scr, fn) -> None:
        """Leave the screen, run fn (attached to the terminal), come back."""
        curses.def_prog_mode()
        curses.endwin()
        print()
        try:
            rc = fn()
            if rc not in (0, None):
                print(f"\n(exit {rc})")
        except ERRORS as exc:
            print(f"h9g: {exc}")
        except KeyboardInterrupt:
            print("\ncancelled")
        except SystemExit:
            pass   # argparse errors already printed
        try:
            input(f"\nPress Enter to return to h9g{D.G['dots']} ")
        except (EOFError, KeyboardInterrupt):
            pass
        curses.reset_prog_mode()
        scr.clear()
        self.load_async(self.table)

    def selected(self):
        v = self.table
        rows = v.visible()
        # Clamped: a reload can shrink the table before the cursor catches up
        # (the header asks for the selected row on every draw).
        return rows[max(0, min(v.selected, len(rows) - 1))] if rows else None

    def capture_text(self, call, before: str = "") -> str:
        rc, out, err = self.env.capture(*call)
        text = before + out
        if rc != 0:
            text += ("\n" if text and not text.endswith("\n") else "") + err + f"\n[exit {rc}]"
        return text

    def describe(self, v: View, row) -> TextPane:
        env = self.env
        if v.kind == "hosts":
            host = row

            def run() -> str:
                line = H.render_hosts([host], H.status([host], env.settings()), "wide")
                return self.capture_text(route.host_action_call(env, host, "info", []), line + "\n\n")
            return TextPane("describe", host.name, capture=run)
        host, g = v.host, row
        return TextPane("describe", f"{host.name}/{g.name}",
                        capture=lambda: self.capture_text(route.guest_action_call(env, host, g.ref, "info", [])))

    def logs(self, v: View, row) -> TextPane:
        env = self.env
        if env.stream is None:
            raise route.RouteError("this CLI can't stream logs", code=1)
        if v.kind == "hosts":
            call = route.host_action_call(env, row, "logs", ["-f"])
            subject = row.name
        else:
            call = route.guest_action_call(env, v.host, row.ref, "logs", ["-f"])
            subject = f"{v.host.name}/{row.name}"
        return TextPane("logs", subject, start_stream=lambda: env.stream(*call))

    def act(self, scr, key: int) -> None:
        v, row, env = self.table, self.selected(), self.env
        if row is None:
            return
        if v.kind == "playbooks":
            self.book_key(scr, v, row, key)
            return
        if v.kind == "packs":
            if key in ENTER + (curses.KEY_RIGHT, ord("d"), ord("i")):
                root, name = self.env.root, row.name
                self.push(TextPane("describe", f"pack {name}",
                                   capture=lambda: "\n".join(packedit.show(root, name))))
            return
        if v.kind in RESOURCES:
            self.res_key(scr, v, row, key)
            return
        if v.kind == "hosts":
            host = row
            if key in ENTER + (curses.KEY_RIGHT,):
                if host.has_guests:
                    self.push(View("guests", host))
                else:                            # haos, linux: stay on the table; d describes
                    self.message(f"{host.name} has no guests (d describes it)", bad=True)
            elif key in (ord("d"), ord("i")):
                self.push(self.describe(v, host))
            elif key == ord("l"):
                self.push(self.logs(v, host))
            elif key == ord("s"):
                self.outside(scr, lambda: route.run_host_action(env, host, "shell", []))
            elif key == ord("p"):
                self.push(View("playbooks", host), sync=True)
            return
        host, g = v.host, row
        if key in ENTER + (curses.KEY_RIGHT, ord("d"), ord("i")):
            self.push(self.describe(v, g))
        elif key == ord("l"):
            self.push(self.logs(v, g))
        elif key == ord("s"):
            self.outside(scr, lambda: route.run_guest_action(env, host, g.ref, "shell", []))
        elif key == ord("p"):
            if not route.guest_playbooks(env.root, host, g.kind):
                kind = H.KIND_LABEL.get(g.kind, g.kind)
                self.message(f"no playbooks for {kind} guests on {host.name} (they need @guests: {g.kind})",
                             bad=True)
            else:
                self.push(View("playbooks", host, g), sync=True)
        elif key == ord("e"):
            self.guest_edit(scr, host, g)
        elif key in POWER_KEYS:
            self.power(scr, host, g.ref, g.name, POWER_KEYS[key])

    def guest_edit(self, scr, host: H.Host, g: H.Guest) -> None:
        """e on a guest: the edit guest verb (guests/edit) in
        popups, its form starting from the guest's values (STANDARD.md §7.8)."""
        books = route.host_playbooks(self.env.root, host)
        if "guests" not in books:
            self.message(f"{host.name} has no guests playbook", bad=True)
            return
        base = route.ref_args(host, g.ref)
        self.play(scr, View("playbooks", host, g), Book("guests", books["guests"]), "edit", base=base)

    def power(self, scr, host: H.Host, ref: str, name: str, verb: str) -> None:
        """A guest power verb in popups: y/n, then the guests group with --yes, its
        output in a pane."""
        env = self.env
        try:
            script_id, args, settings = route.guest_power_call(env, host, ref, verb)
        except route.RouteError as exc:
            self.message(str(exc), bad=True)
            return
        where = f"{host.name}/{name}"
        if self.modal(scr, F.Confirm(f"{verb} {where}", [f"{verb} {where}"], ok=verb.capitalize(),
                                     heading="It will:")) != "ok":
            self.message("cancelled: nothing changed")
            return
        pane = TextPane("logs", f"{where} {verb}", start_stream=lambda: env.stream(script_id, args + ["--yes"], settings)) \
            if env.stream is not None else TextPane("describe", f"{where} {verb}",
                                                    capture=lambda: self.capture_text((script_id, args + ["--yes"], settings)))
        pane.on_close = lambda: self.load_async(self.table)
        self.push(pane)

    # -------------------------------------------------------------- popups
    def modal(self, scr, widget) -> str:
        """Run a popup (uiform) over the current view until it answers "ok"
        or "cancel". The view keeps refreshing behind it."""
        self.popup = widget
        scr.timeout(200)
        try:
            while True:
                self.draw(scr)
                try:
                    ch = scr.get_wch()
                except curses.error:
                    if getattr(widget, "answer", None):
                        return widget.answer      # Wait: the work finished
                    continue                      # timeout: redraw (the table may have reloaded)
                except KeyboardInterrupt:
                    return "cancel"
                if ch == "\x0c":
                    scr.clear()
                    continue
                answer = widget.key(ch)
                if answer:
                    return answer
        finally:
            self.popup = None
            curses.curs_set(0)

    def ask_plan(self, scr, form: "F.Form", make) -> None:
        """Show form until make(values) gives a hostedit.Plan (its errors show
        in the form), then the changes in a Confirm, then write."""
        while True:
            if self.modal(scr, form) != "ok":
                self.message("cancelled: nothing written")
                return
            try:
                plan = make(form.values())
                break
            except ERRORS as exc:
                form.error = str(exc)
        self.confirm_plan(scr, plan)

    def confirm_plan(self, scr, plan) -> None:
        if plan.empty:
            self.message(f"{plan.title}: nothing to change")
            return
        if self.modal(scr, F.Confirm(plan.title, plan.lines(), plan.notes)) != "ok":
            self.message("cancelled: nothing written")
            return
        hostedit.write(plan)
        self.message(f"{plan.title}: wrote config/local.env")
        self.load_async(self.stack[0])

    def settings(self, scr) -> None:
        """`,` / :settings: the live view's own settings in a popup (the refresh rate),
        then the change to config/local.env in a Confirm; Write saves it and
        the view uses it at once."""
        root = self.env.root
        form = F.Form("Settings", [
            F.Field("refresh", "Refresh (seconds)", value=str(self.refresh), check=hostedit.check_refresh,
                    hint=f"how often tables reload, {hostedit.REFRESH_MIN}-{hostedit.REFRESH_MAX} "
                         f"(default {hostedit.REFRESH_DEFAULT}); saved as H9G_REFRESH")])
        while True:
            if self.modal(scr, form) != "ok":
                self.message("cancelled: nothing written")
                return
            try:
                plan = hostedit.plan_ui(root, form.values()["refresh"])
                break
            except ERRORS as exc:
                form.error = str(exc)
        wanted = int(form.values()["refresh"])
        if plan.empty:
            self.refresh = wanted          # same as saved (--refresh may have overridden it for this run)
            self.message(f"refresh every {wanted}s: nothing to change in config/local.env")
            return
        if self.modal(scr, F.Confirm(plan.title, plan.lines(), plan.notes)) != "ok":
            self.message("cancelled: nothing written")
            return
        hostedit.write(plan)
        self.refresh = wanted
        self.message(f"refresh every {wanted}s: wrote config/local.env")

    def host_edit(self, scr, verb: str, host: Optional[H.Host]) -> None:
        """n/e/X on the hosts table: a popup asks, a second one shows the
        changes to config/local.env, and nothing is written without Write."""
        root = self.env.root
        if verb in ("edit", "remove") and host is None:
            self.message("no host selected", bad=True)
            return
        platforms = [(p, f"{p}  {hostedit.PLATFORM_HELP[p]}") for p in H.PLATFORMS]
        if verb == "add":
            # ~/.ssh/config Hosts: picking one fills in the rest (what `hosts import` does).
            choices = hostedit.ssh_choices()

            def follow(form: "F.Form", f: "F.Field") -> None:
                plat = form.field("platform")
                if f.key == "name" and not plat.touched:   # pve2 -> proxmox, until you pick one
                    plat.set_choice(hostedit.name_platform(f.value))
                if f.key == "ssh" and f.get():
                    alias = f.get()
                    name, address = form.field("name"), form.field("address")
                    if not name.touched or not name.value:
                        name.value = alias.lower()
                    if not plat.touched:
                        plat.set_choice(hostedit.import_platform(root, alias))
                    address.value = alias              # ssh takes its HostName, port and user from there
                    form.field("port").value = form.field("user").value = ""
            ssh = ([F.Field("ssh", "From ssh config", "choice", "",
                            [("", "(none: type it below)")]
                            + [(n, f"{n}  {S._describe(choices[n])}") for n in choices])] if choices else [])
            form = F.Form("Add host", ssh + [
                F.Field("name", "Name", check=lambda v: hostedit.check_name(root, v),
                        hint="what you type: h9g NAME ..."),
                F.Field("platform", "Platform", "choice", "linux", platforms),
                F.Field("address", "Address", check=hostedit.check_value, hint="hostname, IP or ssh config Host"),
                F.Field("port", "ssh port", check=hostedit.check_port, hint="empty: the platform's or ssh's default"),
                F.Field("user", "ssh user", check=hostedit.check_user, hint="empty: the platform's or ssh's default"),
            ], ok="Next", on_change=follow,
                intro="pick a Host from ~/.ssh/config to fill it in, or type it" if choices else "")
            self.ask_plan(scr, form, lambda v: hostedit.plan_add(
                root, v["name"], v["platform"], v["address"], v["port"], v["user"]))
        elif verb == "edit":
            now = hostedit.current(root, host.name)
            form = F.Form(f"Edit host {host.name}", [
                F.Field("name", "Name", value=host.name,
                        check=lambda v: "" if v == host.name else hostedit.check_name(root, v),
                        hint="renaming moves its settings to the new name"),
                F.Field("platform", "Platform", "choice", now["platform"], platforms),
                F.Field("address", "Address", value=now["address"], check=hostedit.check_value,
                        hint="hostname, IP or ssh config Host"),
                F.Field("port", "ssh port", value=now["port"], check=hostedit.check_port,
                        hint=f"{now['port_key']}; empty removes it"),
                F.Field("user", "ssh user", value=now["user"], check=hostedit.check_user,
                        hint=f"{now['user_key']}; empty removes it"),
            ], ok="Save", intro=f"{host.key}={host.value}")
            self.ask_plan(scr, form, lambda v: hostedit.plan_edit(
                root, host.name, v["platform"], v["address"], v["port"], v["user"], v["name"]))
        elif verb == "remove":
            rest = hostedit.removal(root, host.name)["rest"]
            purge = False
            if rest:
                form = F.Form(f"Remove host {host.name}", [
                    F.Field("purge", "Also remove", "toggle", False, hint=", ".join(rest))],
                    ok="Next", intro=f"its other settings: {', '.join(rest)}")
                if self.modal(scr, form) != "ok":
                    self.message("cancelled: nothing written")
                    return
                purge = bool(form.values()["purge"])
            self.confirm_plan(scr, hostedit.plan_remove(root, host.name, purge))

    def pack_edit(self, scr, verb: str, info: Optional["packedit.Info"]) -> None:
        """n/e/X on the packs table: a form, then (after fetching) everything
        the change would trust in a Confirm; only Trust changes the pack.
        Cancel drops what was fetched."""
        root = self.env.root
        if verb in ("edit", "remove") and info is None:
            self.message("no pack selected", bad=True)
            return
        if verb == "remove":
            self.confirm_pack(scr, packedit.plan_remove(root, info.name))
            return
        if verb == "add":
            form = F.Form("Add pack", [
                F.Field("url", "Repository", check=packedit.check_url,
                        hint="https://host/path, ssh://user@host/path or user@host:path"),
                F.Field("ref", "Tag, branch or commit", check=packedit.check_ref, hint="empty: its default branch"),
                F.Field("name", "Name", hint="empty: what its manifest calls it (it must match)"),
            ], ok="Next", intro="it is cloned and shown to you; nothing is trusted until you pick Trust")

            def make(v):
                return packedit.plan_add(root, v["url"], v["ref"], v["name"])
        else:
            form = F.Form(f"Edit pack {info.name}", [
                F.Field("url", "Repository", value=info.url, check=packedit.check_url,
                        hint="another repository: a fork or a mirror"),
                F.Field("ref", "Tag, branch or commit", value=info.ref, check=packedit.check_ref,
                        hint="empty: its default branch"),
                F.Field("update", "Newest commit", "toggle", False, hint="fetch the newest commit of that ref"),
                F.Field("enabled", "Enabled", "toggle", info.state != "disabled",
                        hint="off: its playbooks are hidden and never run"),
            ], ok="Next", intro=f"{info.state}; trusted {info.commit[:12] or '-'}"
                                + ("; not here yet: Next fetches it" if info.state == "missing" else ""))

            def make(v):
                enable = None
                if not v["enabled"]:
                    enable = False
                elif info.state in ("disabled", "untrusted", "changed"):
                    enable = True
                url = v["url"] if v["url"] != info.url else None
                ref = v["ref"] if v["ref"] != info.ref else None
                return packedit.plan_edit(root, info.name, url, ref, bool(v["update"]), enable)
        while True:
            if self.modal(scr, form) != "ok":
                self.message("cancelled: nothing changed")
                return
            try:
                plan = self.wait(scr, form.title, f"fetching and reading it{D.G['dots']}",
                                 lambda: make(form.values()))
            except ERRORS as exc:
                form.error = str(exc)
                continue
            if plan is None:
                self.message("cancelled: nothing changed")
                return
            break
        self.confirm_pack(scr, plan)

    def confirm_pack(self, scr, plan: "packedit.Plan") -> None:
        if plan.empty:
            packedit.discard(plan)
            self.message(f"{plan.title}: nothing to change" + (f" ({plan.notes[0]})" if plan.notes else ""))
            return
        ok = "Trust" if plan.review else "Remove" if plan.remove else "OK"
        if self.modal(scr, F.Confirm(plan.title, plan.all_lines(), plan.notes, ok=ok,
                                     heading="It will:")) != "ok":
            packedit.discard(plan)
            self.message("cancelled: nothing changed")
            return
        try:
            done = self.wait(scr, plan.title, f"applying{D.G['dots']}", lambda: packedit.apply(plan))
            self.message(done or f"{plan.title}: still running")
        except ERRORS as exc:
            self.message(str(exc), bad=True)
        self.load_async(self.table)

    def res_call(self, v: View, words: List[str]):
        """(playbook id, args, settings) for a docker resource playbook."""
        book = RESOURCES[v.kind][0]
        script = route.host_playbooks(self.env.root, v.host)[book]
        return script.id, words, v.host.settings(self.env.settings())

    def res_key(self, scr, v: View, row: "Res", key: int) -> None:
        """Keys on a networks/volumes/images/stacks row. Reads open panes;
        changes run in popups (play): their questions, then Run."""
        env, kind, name = self.env, v.kind, row.name
        stacks = kind == "stacks"
        if key in ENTER + (curses.KEY_RIGHT, ord("d"), ord("i")):
            call = self.res_call(v, ["status" if stacks else "inspect", name])
            self.push(TextPane("describe", f"{v.host.name}/{name}", capture=lambda: self.capture_text(call)))
        elif key == ord("l") and stacks:
            if env.stream is None:
                raise route.RouteError("this CLI can't stream logs", code=1)
            call = self.res_call(v, ["logs", name, "--follow"])
            self.push(TextPane("logs", f"{v.host.name}/{name}", start_stream=lambda: env.stream(*call)))
        else:
            words = {ord("n"): ["new" if stacks else "pull" if kind == "images" else "create"],
                     ord("X"): ["down" if stacks else "rm", name]}.get(key)
            if key == ord("P") and kind in ("volumes", "images"):
                words = ["prune"]
            elif key in (ord("U"), ord("e")) and (stacks or key == ord("e")):
                words = ["up" if key == ord("U") else "edit", name]
            if words:
                book = RESOURCES[v.kind][0]
                script = route.host_playbooks(env.root, v.host)[book]
                self.play(scr, v, Book(book, script), words[0], words[1] if len(words) > 1 else "")

    def book_key(self, scr, v: View, book: Book, key: int) -> None:
        """Enter runs the playbook in popups (play); a shell, a free-form
        command, a pack or an @terminal action leaves the screen. d shows its
        --help in a pane."""
        env, host = self.env, v.host
        if key in ENTER + (curses.KEY_RIGHT,) and playform.spec(book.script).runs_inside:
            self.play(scr, v, book)
        elif key in ENTER + (curses.KEY_RIGHT,):
            if v.guest:
                call = route.guest_playbook_call(env, host, v.guest, book.name)
                self.outside(scr, lambda: env.run(*call))
            else:
                self.outside(scr, lambda: route.run_host_action(env, host, book.name, []))
        elif key == ord("c"):
            self.chain(scr, v)
        elif key in (ord("d"), ord("i")):
            settings = host.settings(env.settings())
            self.push(TextPane("describe", f"{book.name} --help",
                               capture=lambda: self.capture_text((book.script.id, ["--help"], settings))))

    # ----------------------------------------------------- playbooks in popups
    def wait(self, scr, title: str, text: str, fn):
        """Run fn in a thread behind a Wait popup; None if Esc was pressed."""
        w = F.Wait(title, text, fn)
        if self.modal(scr, w) != "ok":
            return None
        if w.error is not None:
            raise w.error
        return w.result

    def play(self, scr, v: View, book: Book, action: Optional[str] = None, subject: str = "",
             base: Optional[List[str]] = None) -> None:
        """A playbook in popups (STANDARD.md §5.1): pick the action, answer its
        questions, Run it with --yes (the default action, read-only, runs as is).
        `action` skips the action popup; `subject` answers the action's first
        name question (the row a docker view key was pressed on); `base`
        replaces the guest's arguments (the guests group takes --kind and --vmid or
        --guest, not a @guests playbook's)."""
        env = self.env
        asked = self.play_ask(scr, v, book, action, subject, base)
        if asked is None:
            return
        settings = v.host.settings(env.settings())
        if asked.terminal:
            self.outside(scr, lambda: env.run(book.script.id, asked.args, settings))
            self.load_async(self.table)
            return
        title, where, args = asked.title, asked.where, asked.args
        if asked.follow or asked.read_only:         # no y/n
            self.play_output(title, where, book, args, settings, stream=asked.follow)
            return
        if not asked.edit:                          # an edit's Save was the yes
            shown = [f"{book.name} {' '.join(playform.masked(args, playform.spec(book.script).secrets))}"]
            if self.modal(scr, F.Confirm(f"{title} on {where}", shown, ok="Run", heading="It will run:")) != "ok":
                self.message("cancelled: nothing changed")
                return
        pane = self.play_output(title, where, book, args + ["--yes"], settings, stream=True)
        pane.on_close = lambda: self.load_async(self.table)

    def play_ask(self, scr, v: View, book: Book, action: Optional[str] = None, subject: str = "",
                 base: Optional[List[str]] = None, chain=None, initial=None) -> Optional["Asked"]:
        """play's questions: the action (a list popup), then its form. Nothing
        runs. With `chain` (the {key}s a chain step can use: playform.chain_keys)
        it asks for a chain step: only the actions a step can be, the {key}s
        offered in its fields, `initial` the step's earlier answers. None when
        cancelled."""
        env, host = self.env, v.host
        sp = playform.spec(book.script)
        settings = host.settings(env.settings())
        if base is None:
            base = route.guest_playbook_call(env, host, v.guest, book.name)[1] if v.guest else []
        where = f"{host.name}/{v.guest.name}" if v.guest else host.name
        choices = sp.chain_actions() if chain is not None else sp.actions
        preset = action is not None
        default = sp.default if any(a == sp.default for a, _ in choices) else (choices[0][0] if choices else "")
        action = action if preset else default
        if not preset and len(choices) > 1:
            pick = F.Pick(f"{book.name} on {where}", choices, default, filtering=len(choices) > 8)
            if self.modal(scr, pick) != "ok":
                self.message("cancelled")
                return None
            action = pick.value
        title = action if book.name == "guests" else (f"{book.name} {action}" if action else book.name)
        if action in sp.terminal:
            return Asked(action, {}, base + ["--action", action], title, where, terminal=True)
        questions = sp.questions(action, on_guest=bool(v.guest))
        answered: Dict[str, object] = {}
        if subject:
            first = next((f for f, _ in questions if f.kind == "text"), None)
            if first is not None:
                answered[first.name] = subject
                questions = [(f, n) for f, n in questions if f.name != first.name]
        fields = self.play_fields(scr, sp, book, host, settings, base, questions, title, chain=chain)
        if fields is None:
            return None
        edit = action in sp.values and chain is None
        intro = ""
        if edit:
            got = self.play_values(scr, sp, book, base, settings, action, answered, questions, fields, title, where)
            if got is None:
                return None
            fields, intro, where = got
        if initial:
            fill_fields(fields, initial)
        if chain is not None:
            ok = "Save" if initial is not None else "Add"
            have = " ".join("{" + k + "}" for k in chain)
            intro = f"A chain step. {have} take what the context or an earlier step reports." if have else \
                "A chain step."
        else:
            ok = "Save" if edit else "Next"       # an edit's form saves; others go on to Run
        form = F.Form(f"{title} on {where}", fields, ok=ok, intro=intro) if fields else None
        values: Dict[str, object] = dict(answered)
        if form is not None:
            if self.modal(scr, form) != "ok":
                self.message("cancelled: nothing changed")
                return None
            values.update(form.values())
        args = base + playform.argv(action, values, sp.flags, every=edit)
        follow = bool(values.get("follow") or values.get("mode") == "follow")
        read_only = sp.read_only(action, edit)
        return Asked(action, values, args, title, where, follow=follow, read_only=read_only, edit=edit)

    # ------------------------------------------------------------- chains
    def chain_context(self, v: View) -> "Dict[str, str]":
        """What a chain knows before its first step: the host, and in a
        guest's playbooks view the guest (STANDARD.md §7.9)."""
        out: Dict[str, str] = {"host": v.host.name}
        g = v.guest
        if g is not None:
            if g.kind in ("ct", "vm"):
                out["vmid"] = g.id
            out["guest"] = g.ref
            out["name"] = g.name
            addr = next((a for a in g.addresses.split(",") if a.strip()), "")
            if addr:
                out["address"] = addr.strip()
        return {k: val for k, val in out.items() if val and "\t" not in val and "\n" not in val}

    def chain(self, scr, v: View) -> None:
        """c in a playbooks view: build a chain of playbook runs in a popup
        (n add, Enter edit, X remove, J/K move, r run), then run them in
        order on this host (or guest) after a Run/Cancel listing every step
        (STANDARD.md §5.1, §7.9). chain.ChainRun runs each step through the
        runner, so a pack's step stays in its pack's sandbox."""
        env, host = self.env, v.host
        books = [b for b in self.table.visible() or v.rows if playform.spec(b.script).chain_actions()]
        if not books:
            self.message("no playbook here can be a chain step (they need ACTIONS or @asks)", bad=True)
            return
        by_name = {b.name: b for b in v.rows}
        seeds = self.chain_context(v)
        where = f"{host.name}/{v.guest.name}" if v.guest else host.name
        context = [f"Runs on {where}" + (f": each step gets {' '.join(route.guest_args(host, v.guest.id))}"
                                         if v.guest else "") + ", one step after another.",
                   "Context: " + "  ".join(f"{{{k}}}={val}" for k, val in seeds.items())]
        steps: List[playform.Step] = []
        w = F.ChainEdit(f"chain on {where}", context)
        while True:
            w.items = [(st.line(), ("→ " + " ".join("{" + k + "}" for k in st.results)) if st.results else "")
                       for st in steps]
            w.index = min(w.index, len(steps))
            answer = self.modal(scr, w)
            if answer == "cancel":
                self.message("chain cancelled: nothing ran")
                return
            i = w.index
            if answer == "add":
                pick = F.Pick(f"add a step on {where}", [(b.name, b.script.description) for b in books],
                              books[0].name, filtering=len(books) > 8)
                if self.modal(scr, pick) != "ok":
                    continue
                st = self.chain_step(scr, v, by_name[pick.value], seeds, steps, len(steps))
                if st is not None:
                    steps.append(st)
                    w.index = len(steps)
            elif answer == "edit" and i < len(steps):
                old = steps[i]
                st = self.chain_step(scr, v, by_name[old.name], seeds, steps, i, old)
                if st is not None:
                    steps[i] = st
            elif answer == "remove" and i < len(steps):
                del steps[i]
            elif answer in ("down", "up"):
                j = i + 1 if answer == "down" else i - 1
                if 0 <= j < len(steps):
                    steps[i], steps[j] = steps[j], steps[i]
                    w.index = j
            elif answer == "run":
                missing = playform.missing_keys(seeds, steps)
                if missing:
                    n, k = missing[0]
                    w.index = n - 1
                    w.error = f"step {n} uses {{{k}}}: neither the context nor an earlier step reports it"
                    continue
                lines = [f"{n + 1}. {st.line()}" for n, st in enumerate(steps)]
                notes = [f"On {where}. {{key}}s are filled from the context and earlier steps' results.",
                         "Each step runs with --yes; a step that fails stops the chain (what ran stays)."]
                if self.modal(scr, F.Confirm(f"chain on {where}", lines, notes, ok="Run",
                                             heading="It will run, in order:")) != "ok":
                    continue                              # back to the steps
                if env.stream is None:
                    self.message("chains need streamed runs, which this setup lacks", bad=True)
                    return
                run_steps = playform.chain_steps(steps)
                settings = host.settings(env.settings())
                pane = TextPane("logs", f"{where} chain",
                                start_stream=lambda: ChainRun(run_steps, seeds, settings, env.stream, where))
                pane.on_close = lambda: self.load_async(self.table)
                self.push(pane)
                return

    def chain_step(self, scr, v: View, book: Book, seeds, steps, i: int,
                   old: Optional["playform.Step"] = None) -> Optional["playform.Step"]:
        """Ask for step i: the playbook's action and form, with the {key}s the
        context and steps before i report. None when cancelled."""
        keys = playform.chain_keys(seeds, steps, i)
        asked = self.play_ask(scr, v, book, action=old.action if old else None, chain=keys,
                              initial=old.values if old else None)
        if asked is None or asked.terminal:
            return None
        sp = playform.spec(book.script)
        return playform.Step(book.name, book.script.id, asked.action, asked.values, asked.args,
                             sp.results, sp.secrets)

    def play_values(self, scr, sp, book: Book, base, settings, action: str, answered, questions, fields,
                    title: str, where: str):
        """@values (STANDARD.md §5.1): fill the form from what is there now,
        `--action ID --values`. A name picked from a list (the guest, from
        the host's playbooks) is asked first, on its own: the values are its.
        (fields, intro, where), or None when cancelled or it failed."""
        env = self.env
        if fields and questions and questions[0][0].kind == "text" and not questions[0][1] \
                and fields[0].key == questions[0][0].name and fields[0].key not in answered:
            first = fields[0]
            if self.modal(scr, F.Form(f"{title} on {where}", [first], ok="Next")) != "ok":
                self.message("cancelled: nothing changed")
                return None
            answered[first.key] = first.get()
            fields = fields[1:]
            where = f"{where}/{first.get()}"
        args = base + playform.argv(action, answered, sp.flags) + ["--values"]
        got = self.wait(scr, title, f"reading it on {where}...",
                        lambda: env.capture(book.script.id, args, settings))
        if got is None:
            self.message("cancelled: nothing changed")
            return None
        rc, out, err = got
        if rc != 0:
            said = [l for l in (err + "\n" + out).splitlines() if l.strip()]
            self.message(f"{title} on {where}: {said[-1].strip() if said else f'exit {rc}'}", bad=True)
            return None
        got = playform.parse_values(out)
        if got.applies:                             # only the questions this object has, in their order
            order = {k: i for i, k in enumerate(got.applies)}
            fields = sorted((f for f in fields if f.key in order), key=lambda f: order[f.key])
        for f in fields:
            if f.key not in got.now:
                continue
            cur = got.now[f.key]
            if f.kind == "choice":
                if cur in [k for k, _ in f.options]:
                    f.options = [o for o in f.options if o[0] != ""]   # an edit has no "(default)"
                    f.index = 0
                f.set_choice(cur)
            elif f.kind == "toggle":
                f.value = cur in ("yes", "true", "1", "on")
            elif f.kind == "list":
                f.value = list(cur) if isinstance(cur, list) else ([cur] if cur else [])
            else:
                f.value = cur if isinstance(cur, str) else ", ".join(cur)
        return fields, "\n".join(got.notes), where

    def play_output(self, title: str, where: str, book: Book, args, settings, stream: bool) -> TextPane:
        env = self.env
        if stream and env.stream is not None:
            pane = TextPane("logs", f"{where} {title}", start_stream=lambda: env.stream(book.script.id, args, settings))
        else:
            pane = TextPane("describe", f"{where} {title}",
                            capture=lambda: self.capture_text((book.script.id, args, settings)))
        self.push(pane)
        return pane

    def play_fields(self, scr, sp, book: Book, host: H.Host, settings, base, questions, title, chain=None):
        """Form fields for an action's questions. The first name question picks
        from the playbook's --list, a guest question from the host's guests
        (--vmid by id), a :new name is typed (STANDARD.md §5.1). For a chain
        step (`chain`: key -> where it comes from) the {key}s are offered too:
        {flag} first when a key has the flag's name, the others after the
        listed names, and named in a typed field's hint."""
        env = self.env
        fields = []
        first_text = True
        for flag, new in questions:
            label = flag.name.replace("-", " ").capitalize()
            if flag.kind == "toggle":
                fields.append(F.Field(flag.name, label, "toggle", False))
            elif flag.kind == "list":
                fields.append(F.Field(flag.name, label, "list", [], hint=flag.placeholder))
            elif flag.kind == "choice":
                fields.append(F.Field(flag.name, label, "choice", "", [("", "(default)")] + [(c, c) for c in flag.choices]))
            else:
                opts: Optional[List] = None
                if not new and flag.name in playform.GUEST_FLAGS:
                    rows = self.guest_rows(host)
                    if not rows:
                        got = self.wait(scr, title, f"listing guests on {host.name}...",
                                        lambda: route.list_guests(env, host)[1])
                        if got is None:
                            self.message("cancelled")
                            return None
                        rows = got
                    kinds = route.guest_kinds(book.script)   # only the guests it runs on (@guests)
                    rows = [g for g in rows if not kinds or g.kind in kinds]
                    if flag.name == "vmid":                # Proxmox: the id, shown with its name
                        opts = [(g.id, f"{g.id}  {g.name}") for g in rows if g.kind in ("ct", "vm")]
                    else:
                        names = [g.name for g in rows if g.kind == "docker"] or [g.name for g in rows]
                        opts = [(n, n) for n in names]
                elif not new and first_text and sp.has_list:
                    got = self.wait(scr, title, f"listing on {host.name}...",
                                    lambda: env.capture(book.script.id, base + ["--list"], settings))
                    if got is None:
                        self.message("cancelled")
                        return None
                    rc, out, _ = got
                    opts = [(n, n) for n in playform.list_names(out)] if rc == 0 else None
                first_text = False                 # only the action's first name is listed
                if chain and opts is not None:
                    mine = [("{" + k + "}", f"{{{k}}}  ({src})") for k, src in chain.items() if k == flag.name]
                    rest = [("{" + k + "}", f"{{{k}}}  ({src})") for k, src in chain.items() if k != flag.name]
                    opts = mine + opts + rest
                if opts:
                    fields.append(F.Field(flag.name, label, "choice", opts[0][0], opts, listed=True))
                else:
                    hint = flag.placeholder
                    if chain:
                        hint = (hint + "  " if hint else "") + "or " + " ".join("{" + k + "}" for k in chain)
                    fields.append(F.Field(flag.name, label, "text", "", hint=hint))
                    fields[-1].masked = flag.name in sp.secrets
        return fields

    def prompt(self, scr, label: str, initial: str = "", live=None, complete=None,
               history: Optional[List[str]] = None) -> Optional[str]:
        """A framed one-line input under the header. `live(text)` runs on every
        change (the filter applies as you type). `complete(text)` returns whole
        lines that could follow: the chosen one shows dimmed after the cursor,
        Tab/→ takes it, Shift-Tab picks another, and Enter on a unique prefix
        runs it. `history` (oldest first): ↑/↓ (or ^P/^N) step through it, and
        ↓ past the newest brings back what was being typed. Esc cancels."""
        text, pick = initial, 0
        past = history or []
        back, draft = 0, text        # back: how far into the history (0 = typing)
        curses.curs_set(1)
        scr.timeout(-1)
        try:
            while True:
                found = complete(text) if complete else []
                pick = pick % len(found) if found else 0
                best = found[pick] if found else ""
                ghost = best[len(text):] if best.lower().startswith(text.lower()) else ""
                count = f"{pick + 1}/{len(found)}" if len(found) > 1 else ""
                self.prompting = (label, text, ghost, count)
                self.draw(scr)
                try:
                    ch = scr.get_wch()
                except KeyboardInterrupt:
                    return None
                if ch in ("\n", "\r", curses.KEY_ENTER):
                    if len(found) == 1 and text.strip() and best.lower().startswith(text.strip().lower()):
                        return best
                    return text
                if ch == "\x1b":
                    return None
                if ch == "\x0c":          # ^L: repaint everything
                    scr.clear()
                    continue
                if complete and ch in ("\t", curses.KEY_RIGHT):
                    if best:
                        text = best
                        # A host can take a second word: leave room for it.
                        if " " not in best and complete(best + " "):
                            text += " "
                        pick = 0
                    continue
                if complete and ch == getattr(curses, "KEY_BTAB", -1):
                    pick += 1
                    continue
                if ch in (curses.KEY_UP, curses.KEY_DOWN, "\x10", "\x0e"):
                    older = ch in (curses.KEY_UP, "\x10")
                    if back == 0:
                        draft = text
                    back = min(back + 1, len(past)) if older else max(back - 1, 0)
                    text = past[-back] if back else draft
                    pick = 0
                    if live:
                        live(text)
                    continue
                if ch in ("\x7f", "\b", curses.KEY_BACKSPACE):
                    text = text[:-1]
                elif isinstance(ch, str) and ch.isprintable():
                    text += ch
                else:
                    continue
                pick, back = 0, 0
                if live:
                    live(text)
        finally:
            self.prompting = None
            curses.curs_set(0)
            scr.timeout(200)

    def here(self) -> Optional[H.Host]:
        """The host the `:` prompt works in: the one in view, if any."""
        return self.table.host if self.table.kind != "hosts" else None


    def absolute(self, text: str) -> str:
        """A `:` line with its context spelled out (`networks` on unraid ->
        `unraid networks`), so the history works from anywhere."""
        words, here = text.split(), self.here()
        if words and here is not None and context_word(here, words[0]):
            words = [here.name] + words
        return " ".join(words)

    def relative(self, line: str) -> str:
        """absolute()'s inverse for the host in view: `unraid networks` shows
        as `networks` at the `unraid:` prompt. Other hosts' lines stay whole
        (a host name works in any context)."""
        words, here = line.split(), self.here()
        if here is not None and len(words) > 1 and words[0] == here.name and context_word(here, words[1]):
            return " ".join(words[1:])
        return line

    def command(self, text: str, scr=None) -> bool:
        """`:` commands. Returns False to quit. A line starts with `hosts`,
        `q`, or a host; in a host's context (any view under a host) it can
        also start with that host's words or a guest (kind/name)."""
        words = self.absolute(text).split()
        if not words:
            return True
        cmd = words[0]
        if cmd in ("q", "quit", "exit"):
            return False
        if cmd == "settings" and len(words) == 1:
            if scr is not None:
                self.settings(scr)
            return True
        if cmd == "packs" and len(words) == 1:
            while len(self.stack) > 1:
                self.pop()
            self.push(View("packs"), sync=True)
            return True
        forms = ":hosts [HOST], :packs, :settings, :<host> [guests|playbooks|info|logs|shell|networks|...|KIND/NAME [verb]], :q"
        all_hosts = H.all_hosts(self.env.settings())
        if cmd == "hosts":
            if len(words) == 1:
                self.goto_host(None, "")
                return True
            words = words[1:]
            cmd = words[0]
        host = H.find(all_hosts, cmd)
        what = words[1] if len(words) > 1 else ""
        extra = words[2:]
        if host is None:
            self.message(f"no host '{cmd}' ({forms})", bad=True)
        elif route.is_guest_ref(host, what):
            self.guest_command(scr, host, what, extra)
        elif extra or what not in ("",) + tuple(host_words(host)):
            self.message(f"not a command on {host.name}: '{' '.join(words[1:])}' ({forms})", bad=True)
        elif what == "info":                     # a pane over what's in view
            self.push(self.describe(self.stack[0], host))
        elif what == "logs":
            self.push(self.logs(self.stack[0], host))
        elif what == "shell":
            self.outside(scr, lambda: route.run_host_action(self.env, host, "shell", []))
        else:
            self.goto_host(host, what or ("guests" if host.has_guests else "describe"))
        return True

    def guest_command(self, scr, host: H.Host, ref: str, words: List[str]) -> None:
        """`:<host> kind/name [verb]` (or `:kind/name [verb]` on that host):
        describe (the default), logs, playbooks, or a verb run outside."""
        verb = words[0] if words else "info"
        if len(words) > 1 or verb not in GUEST_WORDS:
            self.message(f"after a guest: {' '.join(GUEST_WORDS)}", bad=True)
            return
        try:
            route.ref_args(host, ref)            # checks the kind before anything opens
        except route.RouteError as exc:
            self.message(str(exc), bad=True)
            return
        kind, _, ident = ref.rpartition("/")
        g = next((x for x in self.guest_rows(host) if x.ref == ref or (not kind and x.id == ident)), None)
        g = g or H.Guest(kind or ("vm" if host.platform == "proxmox" else "docker"), ident, "", ident)
        if host.has_guests and not (self.table.kind == "guests" and self.table.host.name == host.name):
            self.goto_host(host, "guests")
        env = self.env
        if verb == "info":
            self.push(TextPane("describe", f"{host.name}/{g.name}",
                               capture=lambda: self.capture_text(route.guest_action_call(env, host, ref, "info", []))))
        elif verb == "logs":
            call = route.guest_action_call(env, host, ref, "logs", ["-f"])
            self.push(TextPane("logs", f"{host.name}/{g.name}", start_stream=lambda: env.stream(*call)))
        elif verb == "playbooks":
            if not route.guest_playbooks(env.root, host, g.kind):
                self.message(f"no playbooks for {g.kind} guests on {host.name} (they need @guests: {g.kind})", bad=True)
            else:
                self.push(View("playbooks", host, g), sync=True)
        elif verb in route.POWER:
            self.power(scr, host, ref, g.name, verb)
        elif verb == "edit":
            self.guest_edit(scr, host, g)
        else:
            # a shell needs the terminal
            self.outside(scr, lambda: route.run_guest_action(env, host, ref, verb, []))

    def guest_rows(self, host: Optional[H.Host]) -> List[H.Guest]:
        """host's guests from a loaded guests view (no ssh)."""
        for item in self.stack:
            if isinstance(item, View) and item.kind == "guests" and host and item.host.name == host.name:
                return list(item.rows)
        return []

    def goto_host(self, host: Optional[H.Host], what: str) -> None:
        """Back to the hosts table, then open `what` for host: its guests, its
        playbooks, or (a host without guests) its describe pane."""
        while len(self.stack) > 1:
            self.pop()
        if host is None:
            self.load_async(self.table)
        elif what == "guests":
            self.push(View("guests", host))
        elif what == "playbooks":
            self.push(View("playbooks", host), sync=True)
        elif what in RESOURCES:
            self.push(View(what, host))
        else:
            self.push(self.describe(self.table, host))

    def help(self, scr) -> None:
        D.help_page(scr, HELP)
        scr.refresh()
        scr.timeout(-1)
        try:
            scr.getch()
        except KeyboardInterrupt:
            pass
        scr.timeout(200)

    # -------------------------------------------------------------- keys
    def table_key(self, scr, key: int) -> bool:
        """Keys for a table view. Returns False to quit."""
        v = self.top
        rows = v.visible()
        last = max(0, len(rows) - 1)
        moved = True
        if key == ord("q"):
            if len(self.stack) == 1:
                return False
            self.pop()
        elif key in BACK:
            if v.filter:
                v.filter = ""
            elif len(self.stack) > 1:
                self.pop()
        elif key in (curses.KEY_DOWN, ord("j")):
            v.selected = min(v.selected + 1, last)
        elif key in (curses.KEY_UP, ord("k")):
            v.selected = max(0, v.selected - 1)
        elif key == curses.KEY_NPAGE:
            v.selected = min(v.selected + 10, last)
        elif key == curses.KEY_PPAGE:
            v.selected = max(0, v.selected - 10)
        elif key in (ord("g"), curses.KEY_HOME):
            v.selected = 0
        elif key in (ord("G"), curses.KEY_END):
            v.selected = last
        else:
            moved = False
        if moved:
            if isinstance(self.top, View):
                self.top.selected_key = None
            return True
        if key in (CTRL_R, curses.KEY_F5):
            self.load_async(v)
            self.message("refreshing")
        elif key == ord("/"):
            before = v.filter

            def live(text):
                v.filter, v.selected, v.selected_key = text, 0, None
            text = self.prompt(scr, "/", v.filter, live)
            if text is None:
                v.filter = before
        elif key == ord(":"):
            here = self.here()
            refs = [g.ref for g in self.guest_rows(here)] if here else []
            text = self.prompt(scr, f"{here.name}:" if here else ":",
                               complete=lambda t: suggestions(t, self.stack[0].rows, here, refs),
                               history=[self.relative(line) for line in self.history.items])
            if text is not None:
                self.history.add(self.absolute(text))
                if not self.command(text, scr):
                    return False
        elif key in (ord("o"), ord("O")):
            headers, _ = columns(v, rows)
            if key == ord("O"):
                v.reverse = not v.reverse
                if v.sort is None:
                    v.sort = headers[0]
            else:
                i = headers.index(v.sort) + 1 if v.sort in headers else 0
                v.sort, v.reverse = (headers[i] if i < len(headers) else None), False
            self.message(f"sorted by {v.sort.lower()}{' (reversed)' if v.reverse else ''}"
                         if v.sort else "listed order")
        elif key == ord("a") and v.kind == "guests":
            v.everywhere, v.selected, v.selected_key = not v.everywhere, 0, None
        elif key == ord(","):
            self.settings(scr)
        elif key in HOST_EDIT_KEYS and v.kind == "hosts":
            self.host_edit(scr, HOST_EDIT_KEYS[key], self.selected())
        elif key in PACK_EDIT_KEYS and v.kind == "packs":
            self.pack_edit(scr, PACK_EDIT_KEYS[key], self.selected())
        elif key != curses.KEY_RESIZE:
            try:
                self.act(scr, key)
            except ERRORS as exc:
                self.message(str(exc), bad=True)
        return True

    def pane_key(self, scr, key: int) -> None:
        pane = self.top
        if key == ord("/"):
            text = self.prompt(scr, "/", pane.search)
            if text is not None:
                pane.set_search(text)
                if pane.search and not pane.match_rows:
                    self.message(f"no match for '{pane.search}'", bad=True)
            return
        if pane.key(key) == "close":
            self.pop()

    # -------------------------------------------------------------- loop
    def run(self, scr) -> int:
        curses.curs_set(0)
        D.T.init()
        scr.keypad(True)
        scr.timeout(200)
        try:
            while True:
                v = self.table
                if not v.loading and time.time() - v.loaded_at >= self.refresh:
                    self.load_async(v)
                self.draw(scr)
                try:
                    key = scr.getch()
                except KeyboardInterrupt:
                    if isinstance(self.top, TextPane):
                        self.pop()                    # Ctrl-C closes a pane (and its stream)
                        continue
                    self.interrupts += 1
                    if self.interrupts >= 2:
                        return 0
                    self.message("Ctrl-C again (or q) to quit")
                    continue
                if key == -1:
                    continue
                self.interrupts = 0
                if self.flash_bad:
                    self.flash = ""
                if key == CTRL_E:
                    self.show_header = not self.show_header
                elif key == CTRL_L:
                    scr.clear()                       # repaint everything on the next refresh
                elif key == ord("?"):
                    self.help(scr)
                elif isinstance(self.top, TextPane):
                    self.pane_key(scr, key)
                elif not self.table_key(scr, key):
                    return 0
        finally:
            self.close_all()


def main(env: route.Env, host_name: Optional[str], refresh: int) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("h9g: the live view needs a terminal (use h9g hosts / h9g <host> guests in scripts)")
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass
    # What curses can draw depends on the C library's codeset, not Python's
    # (Python's UTF-8 mode reports UTF-8 even under LANG=C).
    try:
        codeset = locale.nl_langinfo(locale.CODESET)
    except (AttributeError, ValueError):
        codeset = locale.getpreferredencoding(False)
    if codeset.upper().replace("UTF8", "UTF-8") != "UTF-8":
        D.set_ascii()
    os.environ.setdefault("ESCDELAY", "25")   # Esc reacts at once (curses waits 1 s by default)
    app = App(env, refresh)
    print(f"h9g: loading{D.G['dots']}", flush=True)
    # The first load runs before the screen opens, so an image build (container
    # mode) or an ssh host-key prompt can print normally.
    app.push(View("hosts"), sync=True)
    if host_name:
        host = H.find(H.all_hosts(env.settings()), host_name)
        if host is None or not host.has_guests:
            sys.exit(f"h9g: no Proxmox or Unraid host '{host_name}'")
        app.push(View("guests", host), sync=True)
    try:
        return curses.wrapper(app.run)
    except KeyboardInterrupt:
        return 0
