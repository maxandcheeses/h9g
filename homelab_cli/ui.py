"""The live view (`h9g`): a full-screen view of hosts and guests in the style of k9s: a
header (info, key hints, logo), a framed table that refreshes in the
background, and breadcrumbs. Describe and logs open as panes inside the UI;
everything else runs in popups (a form, what will run, Run), except a shell,
which leaves the screen.

Keys (? shows them on screen):
  tables  ↑/↓ j/k PgUp/PgDn g/G move   ←/→ scroll columns (Shift: a screen; Home: back)
          / filter (regex words ANDed, !word, col=value)   Shift+letter sort   ^Z bad rows   ^W wide
          Enter open   a actions (j/k, Enter, d describe, h help, / filter)
          : go to (:hosts :packs :settings :<host> [guests|networks|...|KIND/NAME] :q);
            under a host it starts there (unraid: networks)
            Tab/→ completes, Shift-Tab cycles, ↑/↓ history
          0 guests of every host (again: one host)   ^R refresh  ^E header  ^L redraw
          [ ] the view before / after   - the last view   :runs what you ran (r again)
          ^A aliases: every : word here with its other names and key (Enter goes there)
          , settings (:settings): ~/.config/h9g/config.json (prefs.py), shown
            as a change first and written only with Write; packs, playbook order
          ? help   Esc/b/Backspace back   q quit
  hosts   Enter guests (no guests: describe)   d describe   l logs (follow)   s shell
          n add (from ~/.ssh/config too)   e edit   ^D remove
  guests  Enter/d describe   l logs   s shell   e edit   a actions (reset, update...)
          u start  x shutdown  ^K stop (hard)  r reboot   (Run/Cancel first)
  docker  :networks :volumes :images :compose (on a Docker or Unraid host)
          Enter/d describe   n new   e edit   ^D remove   a prune...
          compose (projects): Enter its file  d status  e edit  u up  r restart  ^D down  l logs
  keys    k9s style (STANDARD.md §5.2): Shift+letter only sorts, Ctrl deletes or kills
  panes   j/k PgUp/PgDn scroll   g/G top/end (G follows again)   ←/→ sideways (Shift: half
          a screen; 0 / $: start / end)   w wrap   f full view   s autoscroll
          / search   n/N next/prev match   ^R reload   Esc/q close
  mouse   click selects (double-click opens), a column header sorts, a key hint or a
          breadcrumb works like it; the wheel scrolls (Shift: sideways)
"""

import csv
import curses
import io
import json
import locale
import os
import re
import signal
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple, Union

from . import hostedit, packedit, packindex, paths, prefs, sshimport
from . import uimenu as M
from . import metrics
from . import events as EV
from . import packs as P
from . import sshimport as S
from . import playform
from . import uiform as F
from . import hosts as H
from . import bulk, discovery, doctor, forward, hotkeys, keeper, notify, pulse, route, runner, runs, runtime, seen, skins, uires, watch, xray
from . import uidraw as D
from .uipane import LogPane, MergedStream, TextPane, osc52, save_private
from .uiterm import TermPane

# Power keys -> guest verbs (the actions of those names of the guest's v3
# source), k9s style: lowercase, the hard stop on Ctrl (reset: the a menu).
CTRL_A, CTRL_D, CTRL_E, CTRL_K, CTRL_L, CTRL_R, CTRL_W, CTRL_Z = 1, 4, 5, 11, 12, 18, 23, 26
CTRL_F, CTRL_G, CTRL_P, CTRL_S, CTRL_T, CTRL_Y = 6, 7, 16, 19, 20, 25


class Bye(SystemExit):
    """SIGTERM or SIGHUP: leave (after the forwards stopped), whatever runs."""
CTRL_SPACE = 0                 # Ctrl-Space arrives as NUL
POWER_KEYS = {ord("u"): "start", ord("x"): "shutdown", CTRL_K: "stop", ord("r"): "reboot"}
ENTER = (10, 13, curses.KEY_ENTER)
BACK = (27, ord("b"), curses.KEY_BACKSPACE, 127)
ERRORS = (route.RouteError, H.HostError, hostedit.HostEditError, sshimport.SshImportError,
          discovery.AccessError, packedit.PackEditError, P.PackError, prefs.PrefsError)
# The mouse wheel's "down": button 5 where curses has it. Older curses (macOS's)
# has no button 5 and reports the wheel going down as a mouse move, or as an
# event getmouse() can't read.
V1_MOUSE = getattr(curses, "BUTTON4_PRESSED", 0) == 0x80000
WHEEL_UP = getattr(curses, "BUTTON4_PRESSED", 0)
WHEEL_DOWN = getattr(curses, "BUTTON5_PRESSED", 0 if V1_MOUSE else 0x200000) \
    | (curses.REPORT_MOUSE_POSITION if V1_MOUSE else 0)
CLICK = getattr(curses, "BUTTON1_PRESSED", 0) | getattr(curses, "BUTTON1_CLICKED", 0)
RELEASE = getattr(curses, "BUTTON1_RELEASED", 0)        # a click when curses lost its press
DOUBLE = getattr(curses, "BUTTON1_DOUBLE_CLICKED", 0)   # when curses pairs the clicks itself
SHIFT = getattr(curses, "BUTTON_SHIFT", 0)
DOUBLE_CLICK = 0.4      # seconds between the clicks of a double-click
# Keys on the hosts table that change config/local.env (hostedit): they leave
# the screen, ask their questions and confirm, then the table reloads.
HOST_EDIT_KEYS = {ord("n"): "add"}   # edit (and remove, in its popup): the action menu's "edit host"
# The same keys on the packs table (packedit): a form, the review, then Trust.
PACK_EDIT_KEYS = {ord("n"): "add", ord("e"): "edit", CTRL_D: "remove"}
G = D.G   # kept for callers that used ui.G

# `?`: h9g's own keys (they work everywhere), then each context's (its view's
# keys, shown first: the context in view). STANDARD.md §5.2.
H9G_HELP = [
    ("navigation", [("j/k", "down / up"), ("PgDn/PgUp", "page"), ("g/G", "first / last"),
                    ("←/→", "scroll columns"), ("Shift-←/→", "a screen of columns"), ("Home", "first column"),
                    ("Enter", "open"), ("Esc/b", "back"), ("q", "back; on hosts: quit (asks)"),
                    ("[ / ]", "the view before / after"), ("-", "the last view (again: back)")]),
    ("h9g", [("a", "actions on the row (/ filters)"), (":", "anything a key does (:pve vm/101 reboot)"),
             ("^A", "aliases: every : word here"), ("^G", "switch host, keeping the kind of view"), ("Tab", "complete (in :; → at the end too)"),
             ("↑/↓", "history (in :)"), (",", "settings"), ("^R", "refresh"), ("^E", "toggle header"),
             ("^L", "redraw"), ("?", "this help"), ("^C ^C", "quit without asking")]),
    ("every table", [("/", "filter: regex words, !word, col=value"),
                     ("A-Z", "sort by its underlined letter"),
                     ("^Z", "only bad rows"), ("^W", "wide columns"),
                     ("c / ^Y", "copy the row as you'd type it (marked: every one) / the whole row"),
                     ("^S", "save the rows in view: CSV or JSON in ~/.local/state/h9g/tables/"),
                     ("^R / ^P", "reload now / freeze (no reloads; FROZEN in the title)")]),
    ("typing", [("←/→", "move the cursor (in :, / and forms)"), ("Home/End ^A/^E", "the start / end"),
                ("Backspace/Del", "before / at the cursor"), ("^U/^K", "cut to the start / end"),
                ("^W", "the word before")]),
    ("mouse", [("click", "select; a header sorts"), ("double-click", "open"), ("wheel", "scroll"),
               ("Shift-wheel", "sideways")]),
]
HEADER_KEYS = 10     # the most of a view's keys the header shows (your hotkeys and tags come on top); `?` has them all
HERE_HELP = {
    "hosts": [("Enter", "guests (or describe)"), ("d", "describe"), ("l", "logs (follow)"), ("s", "shell (a pane; ^] closes)"),
              ("0", "guests of every host"), ("^F", "port-forward one of its ports here (:pf)"), ("n", "add (or from ~/.ssh/config)"),
              ("a", "edit host (or remove it) is in its actions; :<host> edit host")],
    "guests": [("Enter", "enter it (a context), else describe"), ("o", "enter it and open its first table"),
               ("d", "describe"), ("y", "view its definition (config, XML, inspect); e there edits it"),
               ("l", "logs (follow)"), ("s", "shell (a shell as, in a, sets which shell and user)"),
               ("^T", "attach: its console or main process (the pane says how to detach)"),
               ("^W", "TREND: its CPU over the last refreshes (d shows CPU and memory)"),
               ("e", "edit its settings"),
               ("u", "start"), ("x", "shutdown"), ("^K", "stop (hard)"), ("r", "reboot"),
               ("Space/^Space", "mark / clear (a key then runs on all)"),
               ("a", "reset, update its image..."), ("^F", "port-forward one of its ports here (:pf)"),
               ("0", "every host's guests (again: one host)")],
    "actions": [("Enter", "run"), ("d", "describe"), ("h", "its --help"), ("Tab", "the context's next view"),
                ("a", "the menu: domains (its platform's, debug, docker...), / searches every action")],
    "tables": [(":compose :networks", "a host's tables (:updates, :volumes, :images...); Tab: the next"),
               ("Enter/d", "describe the row (or enter it)"), ("o", "enter it and open its first table"),
               ("y", "view the row's definition (inspect, compose file...); e there edits it"),
               ("Space/^Space", "mark the row / clear the marks: a key then runs on every marked row"),
               ("^F", "a row with PORTS: port-forward one here (:pf)")],
    "doctor": [("Enter/d", "the finding and its fix"), ("^R", "check again"),
               (":<host> doctor", "a host step by step: address, DNS, port, ssh, guests")],
    "checks": [("Enter/d", "that run's output"), ("^R", "run every watch now"), ("t", "send a test notification")],
    "events": [("Enter", "open its object's row"), ("d", "the whole event"), ("^Z", "only warnings and errors"),
               ("", "newest first, the last 1000; sources run while it is open (STANDARD.md §7.12)")],
    "pf": [("d/Enter", "its ssh command"), ("^D", "stop it"),
           ("", "^F on a host, guest or a row with ports opens one; quitting stops them all")],
    "pulse": [("Enter", "the host's guests (or describe)"), ("d", "describe the host"), ("l/s", "logs / shell"),
              ("", "CPU is the load per CPU; refreshes with the view (, settings)")],
    "runs": [("Enter/d", "its output (one still running: live, ^K there stops it; quitting doesn't)"), ("r", "run it again (its plan and confirm again)"),
             ("u", "undo it: roll back to the safety snapshot it took first (UNDO u)")],
    "xray": [("Enter/→/+", "open (loads it the first time)"), ("←/-", "close, or up to its parent"),
             ("*", "open it and three levels under it"), ("d", "describe"), ("o", "its own view (all its keys)"),
             ("l/s", "logs / shell (a host or guest)"), ("^R", "load the selected node again")],
    "packs": [("Enter/d", "describe: repo, commits, playbooks"), ("n", "add (clone, review, trust)"),
              ("e", "edit: ref, URL, newest commit, enabled"), ("^D", "remove")],
    "aliases": [("Enter", "go there"), ("^A", "close it")],
    "panes": [("j/k", "scroll"), ("g/G", "top / end + follow"), ("←/→", "sideways"), ("0/$", "start / end"),
              ("w", "wrap"), ("f", "full view"), ("s", "autoscroll"), ("/", "search"),
              ("n/N", "next / previous"), ("^R", "reload"), ("c", "copy the lines in view, or the match (OSC 52)"),
              ("^S", "save the text to ~/.local/state/h9g/<pane>/ (0600)"), ("Esc/q", "close")],
    "logs": [("0-9", "time range: 0 the last lines, 1 1m, 2 5m, 3 15m, 4 30m, 5 1h ... 8 24h, 9 all"),
             ("t", "timestamps"), ("p", "the previous run (boot)"), ("m", "a marker line"),
             ("l (marked)", "every marked guest's logs, merged")],
    "shell": [("^]", "close it (every other key is the shell's)"), ("Shift-PgUp/PgDn", "scroll back")],
}


# The checkout the live view runs from, for the v3 resource views a host has
# (uires.host_kinds); None outside the live view (tests of suggestions()).
V3_ROOT: Optional[str] = None
# Whether a playbook applies to a host (its `check` action, run by the App in
# the background); None outside the live view: every playbook does.
APPLIES: Optional[Callable[[H.Host, "discovery.Script"], bool]] = None
_KINDS: Dict[Tuple[str, str], Tuple[float, Dict[str, "uires.Kind"]]] = {}
# Whether a guest can be entered (STANDARD.md §7.10): "" when nothing enters
# its kind, else the guests table's ENTER cell; None outside the live view.
ENTRY: Optional[Callable[[H.Guest], str]] = None
# A host's watch state for the hosts table's CHECKS column (STANDARD.md
# §7.11): "" when nothing is watched; None outside the live view.
CHECKS_CELL: Optional[Callable[[str], str]] = None
SEEN_AT: Optional[Callable[[str], Optional[float]]] = None   # a host's last answer (seen.Seen.last)
# A host's open port-forwards for :pulse's FORWARDS column ("" when none).
FORWARDS_CELL: Optional[Callable[[str], str]] = None


def own_keys() -> None:
    """While the screen is open the terminal hands h9g the keys it would
    otherwise keep (STANDARD.md §5.2): Ctrl-S/Ctrl-Q (IXON off), Ctrl-Z
    (VSUSP), Ctrl-Y (VDSUSP), Ctrl-T (VSTATUS) and Ctrl-V/Ctrl-O (IEXTEN
    off). Ctrl-C stays an interrupt. curses puts the terminal back as it
    was when it leaves the screen (endwin: on exit, and for a terminal
    action), and its noraw() turns IXON on again, so run() calls this
    after each. A terminal that refuses costs only those keys."""
    try:
        import termios
    except ImportError:
        return
    try:
        fd = sys.stdin.fileno()
        attrs = termios.tcgetattr(fd)
        attrs[0] &= ~termios.IXON
        attrs[3] &= ~termios.IEXTEN
        try:
            off = max(0, os.fpathconf(fd, "PC_VDISABLE"))
        except (OSError, ValueError):
            off = 0
        for name in ("VSUSP", "VDSUSP", "VSTATUS"):
            i = getattr(termios, name, None)
            if i is not None and i < len(attrs[6]) and isinstance(attrs[6][i], bytes):
                attrs[6][i] = bytes([off & 0xFF])
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
    except (termios.error, OSError, ValueError):
        pass


def v3_kinds(host: Optional[H.Host]) -> Dict[str, "uires.Kind"]:
    """A host's v3 resource views by title (uires.host_kinds), cached a few
    seconds: `:` completion asks on every key."""
    if host is None or V3_ROOT is None:
        return {}
    key = (host.name, host.platform)
    got = _KINDS.get(key)
    if got is None or time.time() - got[0] > 5:
        taken = ["guests", "hosts", "packs", "runs", "settings"]
        try:
            kinds = uires.host_kinds(V3_ROOT, host, taken)
        except (route.RouteError, discovery.AccessError, OSError):
            kinds = {}
        got = _KINDS[key] = (time.time(), kinds)
    if APPLIES is None:
        return got[1]
    return {t: k for t, k in got[1].items() if APPLIES(host, k.script)}


class History:
    """The `:` prompt's earlier commands, newest last. Kept between runs in
    $H9G_HISTORY, else ui_history in prefs.state_folder() (default
    ~/.local/state/h9g): outside the repo, mode 0600. H9G_HISTORY="" keeps it
    in memory only. Read and write errors only cost the history."""

    MAX = 200

    def __init__(self) -> None:
        path = os.environ.get("H9G_HISTORY")
        if path is None:
            path = os.path.join(prefs.state_folder(), "ui_history")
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
class Alias:
    """A row of Ctrl-A's aliases view: a `:` word, its other names, its key."""
    name: str
    aliases: str
    key: str
    what: str
    line: str                  # the `:` line Enter runs


@dataclass
class Book:
    """A playbook as the live view runs it: its name on the host, and the playbook."""
    name: str
    script: object             # discovery.Script


@dataclass
class Safety:
    """Where a run's safety snapshot is taken (STANDARD.md §7.7 rule 3)."""
    book: str                  # the host's snapshots playbook, by its name there
    script: object             # that playbook (the group)
    guest: str                 # the guest's id (its create's --guest)
    label: str                 # ct/105
    mode: str                  # offer or always (ticked at first)
    settings: Dict[str, str]   # the host's


@dataclass
class Target:
    """Where a playbook runs: a host, one of its guests, or a context entered
    from it (STANDARD.md §7.10: its runs get ctx.args())."""
    host: H.Host
    guest: Optional[H.Guest] = None
    ctx: Optional["route.Context"] = None

    def settings(self, env) -> Dict[str, str]:
        """Its runs' settings: the context's (a VM's own TARGET_*), else the host's."""
        return self.ctx.settings(env) if self.ctx is not None else self.host.settings(env.settings())

    @property
    def where(self) -> str:
        if self.ctx is not None and self.ctx.path:
            return self.ctx.label.replace(" ", "/")
        return f"{self.host.name}/{self.guest.name}" if self.guest else self.host.name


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


class View:
    """A table: all hosts, the packs, a host's guests (or every host's), or a
    host's Docker resources."""

    def __init__(self, kind: str, host: Optional[H.Host] = None, everywhere: bool = False,
                 res: Optional["uires.Kind"] = None):
        self.kind = kind           # "hosts", "packs", "runs", "checks", "doctor", "guests" or a v3 resource's title
        self.res = res             # a v3 resource view: what lists it and acts on it
        self.host = host           # guests: the host; None with everywhere (opened with 0 on the hosts)
        self.rows: List = []       # Host, Guest, Res or packedit.Info objects
        self.status = {}           # hosts view: name -> (up, address)
        self.local = ""
        self.selected = 0
        self.selected_key = None   # keeps the selection on the same row across refreshes
        self.filter = ""
        self.everywhere = everywhere   # guests of every host (and every cluster member)
        self.sort: Optional[str] = None   # column name, None = as listed
        self.reverse = False
        self.left = 0              # columns scrolled off to the left (the first one stays)
        self.page = 1              # how many columns fit beside the first, from the last draw
        self.loaded_at = 0.0
        self.error = ""
        self.loading = False
        self.marks: Set[str] = set()   # a v3 resource view: the marked rows' ids (Space, Ctrl-A)
        self.domain = ""           # an actions view: its domain (proxmox, debug, docker...)
        self.entries: Optional[Callable[[], List["M.Entry"]]] = None   # ...and what lists its actions
        self.ctx: Optional[route.Context] = None   # inside a row entered from the host (STANDARD.md §7.10)
        self.safety_taken: Optional[Tuple[str, str]] = None   # plan_confirm's safety snapshot, for the next run
        self.bad_only = False      # Ctrl-Z: only rows that are stopped, unhealthy or failing
        self.tree: list = []       # :xray: its top-level nodes (rows: xray.flat(tree))
        self.frozen = False        # Ctrl-P: no reloads but Ctrl-R's
        self.want_row = ""         # select the row whose id (or name) this is once it has loaded (:events' Enter)
        self.seen_events = 0       # :events: the hub's version when it last loaded
        self.stale = False         # an event came while it loaded: load it again once that ends
        self.fresh = False         # Ctrl-R: its next load runs a cached list action anyway (STANDARD.md §15 cache)
        self.headers: List[str] = []   # as last drawn: Shift+letter sorts by one of them
        self.tag = ""              # hosts, every host's guests: only hosts with this tag (1-9, :hosts TAG)
        self.tag_hosts: Set[str] = set()   # ...their names (for the guests' ON)

    @property
    def label(self) -> str:
        return self.domain if self.kind == "actions" else self.kind

    def crumbs(self) -> List[str]:
        if self.kind in ("hosts", "packs", "runs", "xray", "pulse", "pf") or \
                self.kind in ("checks", "doctor", "aliases", "events") and self.host is None:
            return [self.kind]
        if self.everywhere:
            return ["all hosts", self.label]
        if self.ctx is not None and self.ctx.path:        # the view under it shows the rest of the path
            k, i = self.ctx.path[-1]
            return [f"{k}/{i}", self.label]
        return [self.host.name, self.label]

    def title(self, count: int):
        if self.kind in ("hosts", "packs", "runs", "xray", "pulse", "pf") or \
                self.kind in ("checks", "doctor", "aliases", "events") and self.host is None:
            parts = [(self.kind, D.T("title"))] + ([(f"({self.tag})", D.T("title"))] if self.tag else [])
        else:
            scope = (self.tag or "all hosts") if self.everywhere else \
                self.ctx.label.replace(" ", "/") if self.ctx is not None and self.ctx.path else self.host.name
            parts = [(self.label, D.T("title")), (f"({scope})", D.T("title"))]
        parts.append((f"[{count}]", D.T("count")))
        if self.marks:
            parts.append((f" {D.G['ok']}{len(self.marks)} marked", D.T("count")))
        if self.filter:
            parts.append((f" </{self.filter}>", D.T("filter")))
        if self.bad_only:
            parts.append((" <bad>", D.T("filter")))
        if self.frozen:
            parts.append((" FROZEN", D.T("filter")))
        return parts

    @staticmethod
    def key_of(row) -> str:
        if isinstance(row, Res):
            return "res:" + "\t".join(row.fields[:2])
        if isinstance(row, packedit.Info):
            return f"pack:{row.name}"
        if isinstance(row, H.Host):
            return row.name
        if isinstance(row, M.Entry):
            return f"act:{row.id}"
        if isinstance(row, runs.Run):
            return f"run:{row.id}"
        if isinstance(row, Alias):
            return f"alias:{row.line}"
        if isinstance(row, doctor.Finding):
            return f"doc:{row.area}|{row.text}"
        if isinstance(row, forward.Forward):
            return f"pf:{row.local}"
        if isinstance(row, pulse.Tile):
            return row.host.name
        if isinstance(row, xray.Node):
            return f"xray:{row.key}"
        if isinstance(row, EV.Event):
            return f"ev:{row.time}|{row.host}|{row.source}|{row.object}|{row.event}"
        if isinstance(row, tuple):                  # a checks row: (watch.Result, protocol.Check)
            r, c = row
            return f"chk:{r.watch.host.name}|{r.watch.id}|{c.target}|{c.text}"
        return f"{row.via.name if row.via else ''}|{row.kind}:{row.id}"

    def visible(self) -> List:
        rows = self.rows
        if self.kind == "guests" and not self.everywhere and self.local:
            rows = [g for g in rows if not g.host or g.host == self.local]
        if self.tag and self.kind == "hosts":
            rows = [h for h in rows if self.tag in h.tags]
        elif self.tag and self.kind == "guests" and self.everywhere:
            rows = [g for g in rows if g.host in self.tag_hosts]
        if self.filter or self.bad_only:
            heads, cells = columns(self, rows, every=True)
            terms = filter_terms(self.filter, sortable(self))
            keep = []
            for r, c in zip(rows, cells):
                if self.bad_only and not is_bad(self, r, heads, c):
                    continue
                text = haystack(self, r) + " " + " ".join(c)
                if all(t.matches(text, heads, c) for t in terms):
                    keep.append(r)
            rows = keep
        col, rev = self.sorting()
        if col:
            rows = sorted(rows, key=lambda r: sort_key(self, r, col), reverse=rev)
        return rows

    def sorting(self) -> Tuple[Optional[str], bool]:
        """(column, reversed): the one a header click chose, else the
        settings' default (DEFAULT_SORT) when this table has that column."""
        if self.kind == "xray":
            return None, False                      # a tree keeps its order
        if self.sort:
            return self.sort, self.reverse
        col, rev = DEFAULT_SORT
        return (col, rev) if col and col in sortable(self) else (None, False)


# The settings' default sort (prefs `sort`, `sort_reverse`), set by App.
DEFAULT_SORT: Tuple[str, bool] = ("", False)
# Ctrl-W: the tables (by label) in wide mode, for the session.
WIDE: Set[str] = set()
# The last CPU and memory samples of every guest a view listed (metrics.py,
# STANDARD.md §5.2 rule 15): memory only, gone when h9g quits.
HISTORY = metrics.History()
TREND_W = 10                                       # the guests' wide TREND column: the last samples' CPU


def guest_key(g: "H.Guest", host: Optional["H.Host"] = None) -> Tuple[str, ...]:
    """Where a guest's samples are kept: the host it was listed from, its kind and id."""
    via = g.via or host
    return (via.name if via is not None else "", g.kind, g.id)


def feed_guests(guests: List["H.Guest"], host: Optional["H.Host"] = None) -> None:
    for g in guests:
        HISTORY.add(guest_key(g, host), *metrics.guest_sample(g.cpu, g.mem, g.maxmem))


def ascii_only() -> bool:
    return D.G["right"] != "▸"
# Column views (prefs `columns`, STANDARD.md §5.2 rule 12), set by App.
COLUMN_VIEWS: Dict[str, List[str]] = {}


@dataclass
class Term:
    """One word of a `/` filter: text (a regex, else plain text), or
    COLUMN=VALUE / COLUMN!=VALUE on one column; `!` before it inverts it."""
    rx: "re.Pattern"
    col: str = ""
    negate: bool = False

    def matches(self, text: str, heads: List[str], cells: List[str]) -> bool:
        if self.col:
            hit = self.col in heads and bool(self.rx.search(cells[heads.index(self.col)]))
        else:
            hit = bool(self.rx.search(text))
        return hit != self.negate


def _rx(text: str) -> "re.Pattern":
    try:
        return re.compile(text, re.I)
    except re.error:
        return re.compile(re.escape(text), re.I)


def filter_terms(text: str, cols: Sequence[str]) -> List[Term]:
    """`/` filters (STANDARD.md §5.2): words ANDed, each a regex (plain text
    when it isn't one), `!word` inverts, `col=value` and `col!=value` match
    one column (any case: `status=stopped`)."""
    out = []
    names = {c.lower(): c for c in cols}
    if "TAGS" in cols:
        names.setdefault("tag", "TAGS")             # /tag=prod
    for word in text.split():
        negate = word.startswith("!") and len(word) > 1
        if negate:
            word = word[1:]
        m = re.match(r"^([A-Za-z][A-Za-z0-9_-]*)(!?=)(.*)$", word)
        if m and m.group(1).lower() in names:
            out.append(Term(_rx(m.group(3)), names[m.group(1).lower()], negate != (m.group(2) == "!=")))
        else:
            out.append(Term(_rx(word), "", negate))
    return out


def haystack(v: "View", row) -> str:
    """What a filter's text words search in a row besides its cells."""
    if v.kind == "hosts":
        return f"{row.name} {row.platform} {row.value} {' '.join(row.tags)}"
    if v.kind == "packs":
        return f"{row.name} {row.state} {row.ref} {row.url} {row.description}"
    if v.res is not None:
        return " ".join(row.fields)
    if v.kind == "actions":
        return f"{row.id} {row.description} {row.mark}"
    if v.kind == "runs":
        return f"{row.where} {row.book} {row.title} {' '.join(row.args)}"
    if v.kind == "xray":
        return f"{row.name} {row.what} {row.status} {' '.join(row.fields)}"
    if v.kind == "pulse":
        return f"{row.host.name} {row.host.platform} {row.error}"
    if v.kind == "pf":
        return f"{row.host} {row.what} {row.to} {row.local} {row.remote}"
    if v.kind == "events":
        return f"{row.host} {row.context} {row.kind} {row.object} {row.event} {row.level} {row.message} {row.source}"
    if v.kind == "aliases":
        return f"{row.name} {row.aliases} {row.key} {row.what}"
    if v.kind == "doctor":
        return f"{row.area} {row.state} {row.text} {row.fix}"
    if v.kind == "checks":
        r, c = row
        return f"{r.watch.host.name} {r.watch.name} {r.watch.id} {c.state} {c.text} {c.target}"
    return f"{row.id} {row.name} {row.kind} {row.status} {row.host} {row.info} {row.addresses}"


# A STATUS or STATE that isn't fine: stopped, exited, unhealthy...
def colon_usage(text: str) -> str:
    """An action's --help as the live view types it: its usage lines start
    `:` (the : bar) instead of `h9g ` (the engine's command line)."""
    return re.sub(r"(?m)^(\s*)h9g ", r"\1:", text)


BAD_STATUS = re.compile(r"stop|exit|dead|unhealthy|error|fail|paus|created|restarting|down|unreachable|warn", re.I)


def is_bad(v: "View", row, heads: List[str], cells: List[str]) -> bool:
    """Ctrl-Z's rows: stopped or unhealthy, failing, or a run that failed."""
    if v.kind == "hosts":
        up = v.status.get(row.name, (None, ""))[0]
        check = cells[heads.index("CHECKS")] if "CHECKS" in heads else ""
        return up is False or check not in ("", "-", "ok")
    if v.kind == "runs":
        return row.exit_code != 0
    if v.kind == "pf":
        return row.state != "open"
    if v.kind == "pulse":
        return row.up is False or bool(row.error) or cells[heads.index("CHECKS")] not in ("", "-", "ok")
    if v.kind == "packs":
        return row.state != "trusted"
    if v.kind == "events":
        return row.bad
    if v.kind in ("checks", "doctor"):
        return cells[heads.index("STATE")] != "ok" if "STATE" in heads else False
    for col in ("STATUS", "STATE"):
        if col in heads:
            return bool(BAD_STATUS.search(cells[heads.index(col)]))
    return False


def sort_letters(headers: List[str]) -> Dict[str, int]:
    """Each header's sort letter (Shift+it sorts): the first letter of its
    name no header before it took; never G (the last row)."""
    used, out = {"G"}, {}
    for h in headers:
        for i, ch in enumerate(h):
            if ch.isalpha() and ch.upper() not in used:
                used.add(ch.upper())
                out[h] = i
                break
    return out


def sortable(v: View) -> Tuple[str, ...]:
    """The columns a view's table can have (whether or not they show now)."""
    if v.kind == "actions":
        return ("ACTION", "DOES", "KEY", "DESCRIPTION")
    if v.kind == "packs":
        return ("NAME", "STATE", "COMMIT", "REF", "PLAYBOOKS", "REPOSITORY", "DESCRIPTION")
    if v.kind == "hosts":
        return ("NAME", "PLATFORM", "STATUS", "ADDRESS", "TAGS")
    if v.kind == "runs":
        return RUN_COLUMNS
    if v.kind == "xray":
        return XRAY_COLUMNS
    if v.kind == "pulse":
        return PULSE_COLUMNS
    if v.kind == "pf":
        return PF_COLUMNS
    if v.kind == "events":
        return EVENT_COLUMNS
    if v.kind == "doctor":
        return ("CHECK", "STATE", "DETAIL", "FIX")
    if v.kind == "aliases":
        return ("NAME", "ALIASES", "KEY", "WHAT")
    if v.kind == "checks":
        return ("HOST", "CHECK", "STATE", "TEXT", "TARGET", "AGE")
    if v.res is not None:
        return tuple(shown_columns(v.res))
    return ("ID", "NAME", "KIND", "STATUS", "ON", "IP", "CPU", "MEM", "UPTIME", "INFO", "INSIDE")


def _num(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return 0.0


def sort_key(v: View, row, col: str):
    """A comparable value for a column: numbers where it makes sense."""
    if v.kind in ("doctor", "checks", "aliases"):
        heads, cells = columns(v, [row])
        return cells[0][heads.index(col)].lower() if col in heads else ""
    if v.kind == "hosts":
        if col == "STATUS":
            up = v.status.get(row.name, (None, ""))[0]
            return (0 if up else 1 if up is None else 2, row.name)
        if col == "ADDRESS":
            return v.status.get(row.name, (None, row.value))[1].lower()
        return {"NAME": row.name, "PLATFORM": row.platform, "TAGS": ",".join(row.tags)}.get(col, row.name).lower()
    if v.res is not None:
        cols = v.res.columns
        age = v.res.resource.age
        if col == "AGE" and age:                  # by the real time: the youngest first
            at = when_of(row.fields[cols.index(age)] if cols.index(age) < len(row.fields) else "")
            return (0, -at) if at is not None else (1, 0)
        val = row.fields[cols.index(col)] if col in cols and cols.index(col) < len(row.fields) else ""
        num = metrics.number(val)                 # 12, 12.5%, 129MB, 544MiB, 1.2GB: by the number
        return (0, num, "") if num is not None else (1, 0, val.lower())
    if v.kind == "events":
        if col == "TIME":
            return row.time
        if col == "LEVEL":
            return EV.LEVELS.index(row.level) if row.level in EV.LEVELS else 0
        return event_cells(row)[EVENT_COLUMNS.index(col) if col in EVENT_COLUMNS else 0].lower()
    if v.kind == "pf":
        if col in ("LOCAL", "PORT"):
            return row.local if col == "LOCAL" else row.remote
        if col == "AGE":
            return -row.started
        return pf_cells(row)[PF_COLUMNS.index(col) if col in PF_COLUMNS else 0].lower()
    if v.kind == "pulse":
        last = {"CPU": row.cpu, "MEM": row.mem}
        if col in last:
            return last[col][-1] if last[col] else -1
        if col == "DISK":
            return -1 if row.disk is None else row.disk
        if col == "UPTIME":
            return row.uptime
        return pulse_cells(row)[PULSE_COLUMNS.index(col) if col in PULSE_COLUMNS else 0].lower()
    if v.kind == "runs":
        if col == "WHEN":
            return row.started
        if col == "TOOK":
            return row.duration
        if col == "EXIT":
            return -1 if row.exit_code is None else row.exit_code
        return run_cells(row)[RUN_COLUMNS.index(col) if col in RUN_COLUMNS else 1].lower()
    if v.kind == "actions":
        return {"DOES": row.mark, "KEY": row.key, "DESCRIPTION": row.description}.get(col, row.id).lower()
    if v.kind == "packs":
        return {"STATE": row.state, "COMMIT": row.commit, "REF": row.ref, "PLAYBOOKS": f"{row.playbooks:06d}",
                "REPOSITORY": row.url, "DESCRIPTION": row.description}.get(col, row.name).lower()
    if col == "ID":
        return (0, int(row.id), "") if row.id.isdigit() else (1, 0, row.id.lower())
    if col == "CPU":
        return _num(row.cpu)
    if col == "MEM":
        return row.mem
    if col == "UPTIME":
        return row.uptime
    if col == "TREND":   # by the last sample
        last = [c for c, _ in HISTORY.get(guest_key(row, v.host)) if c is not None]
        return last[-1] if last else -1.0
    if col == "IP":   # numerically, by the first address
        first = row.addresses.split(",")[0]
        return tuple(int(p) for p in first.split(".")) if first.replace(".", "").isdigit() else (999,)
    if col == "INSIDE":
        return (ENTRY(row) if ENTRY is not None else "").lower()
    return {"NAME": row.name, "KIND": row.kind, "STATUS": row.status, "ON": row.host,
            "INFO": row.info}.get(col, row.name).lower()


def event_text(e: "EV.Event") -> str:
    """An event in full, for d."""
    when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e.time))
    return "\n".join([f"time:    {when}", f"host:    {e.host}", f"context: {e.context or '-'}",
                      f"kind:    {e.kind or '-'}", f"object:  {e.object or '-'}", f"event:   {e.event or '-'}",
                      f"level:   {e.level}", f"source:  {e.source}", "", e.message or "(no message)"])


RUN_COLUMNS = ("WHEN", "WHERE", "ACTION", "EXIT", "TOOK", "UNDO", "ARGS")
EVENT_COLUMNS = ("TIME", "HOST", "CONTEXT", "KIND", "OBJECT", "EVENT", "LEVEL", "MESSAGE")


def event_cells(e: "EV.Event") -> List[str]:
    """An event's cells: the time of day (with the date when it isn't today)."""
    t = time.localtime(e.time)
    when = time.strftime("%H:%M:%S" if t[:3] == time.localtime()[:3] else "%m-%d %H:%M:%S", t)
    return [when, e.host, e.context or "-", e.kind or "-", e.object or "-", e.event or "-", e.level,
            e.message or "-"]


def shown_columns(k: "uires.Kind") -> List[str]:
    """A resource's column names as the live view shows them: its `age`
    column (§15) is AGE."""
    age = k.resource.age
    return ["AGE" if c == age else c for c in k.columns]


def column_key(k: "uires.Kind") -> str:
    """A resource table's name in the prefs' `columns`: <playbook id>/<kind>."""
    return f"{k.script.id}/{k.kind}"


def column_layout(k: "uires.Kind", saved: Optional[List[str]] = None) -> List[Tuple[int, str]]:
    """(index in k.columns, "shown" | "wide" | "hidden") in the order the
    table shows them: the columns your view names first, in its order, then
    the rest as the playbook lists them with its states (`wide` ones wide).
    Names it doesn't have are ignored; the id column always shows."""
    saved = COLUMN_VIEWS.get(column_key(k), []) if saved is None else saved
    default_wide = set(k.resource.wide)
    out: List[Tuple[int, str]] = []
    for entry in saved:
        m = prefs.COLUMN_RE.match(entry)
        if m is None or m.group(1) not in k.columns or any(k.columns[i] == m.group(1) for i, _ in out):
            continue
        state = m.group(2) or "shown"
        out.append((k.columns.index(m.group(1)), "shown" if m.group(1) == k.id_col else state))
    named = {i for i, _ in out}
    out += [(i, "wide" if c in default_wide else "shown") for i, c in enumerate(k.columns) if i not in named]
    return out


def column_entries(k: "uires.Kind", layout: List[Tuple[int, str]]) -> List[str]:
    """What the prefs save for a layout: the shortest list that gives it
    (nothing when it is the playbook's own)."""
    full = [k.columns[i] + ("" if st == "shown" else f":{st}") for i, st in layout]
    for n in range(len(full) + 1):
        if column_layout(k, full[:n]) == layout:
            return full[:n]
    return full


WHEN_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?")


def when_of(text: str) -> Optional[float]:
    """A created/started time as epoch seconds: digits (epoch), or ISO 8601
    (`2026-12-19T10:00:00Z`, Docker's `2026-12-19 10:00:00 +0000 UTC`;
    no zone: local time). None if it isn't one."""
    text = (text or "").strip()
    if text.isdigit():
        n = int(text)
        return n / 1000 if n > 10 ** 11 else float(n)   # milliseconds too
    m = WHEN_RE.match(text)
    if not m:
        return None
    try:
        t = time.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    zone = m.group(3)
    if zone is None:
        return time.mktime(t)
    import calendar
    secs = calendar.timegm(t)
    if zone != "Z":
        sign = 1 if zone[0] == "+" else -1
        hh, mm = int(zone[1:3]), int(zone[-2:])
        secs -= sign * (hh * 3600 + mm * 60)
    return float(secs)


def host_status(name: str, up: Optional[bool]) -> str:
    """The hosts table's STATUS: an unreachable host says when it last answered."""
    word = H.status_word(up)
    at = SEEN_AT(name) if up is False and SEEN_AT is not None else None
    return f"{word}, seen {age_text(time.time() - at)} ago" if at else word


def age_text(sec: float) -> str:
    """How long ago, k9s-style: 45s, 3m, 5h, 2d, 5w, 2y."""
    sec = max(0, int(sec))
    for unit, size in (("y", 365 * 86400), ("w", 7 * 86400), ("d", 86400), ("h", 3600), ("m", 60)):
        if sec >= size * (2 if unit in ("y", "w") else 1):
            return f"{sec // size}{unit}"
    return f"{sec}s"


def row_ref(v: "View", row) -> str:
    """What `c` copies: the row as you'd type it (a host's name, `ct/105`,
    `container/plex`), else its first cell."""
    if isinstance(row, H.Host):
        return row.name
    if isinstance(row, H.Guest):
        return row.ref
    if isinstance(row, Res) and v.res is not None:
        return f"{v.res.kind}/{v.res.cell(row.fields, v.res.id_col)}"
    if isinstance(row, packedit.Info):
        return row.name
    if isinstance(row, M.Entry):
        return row.id
    if isinstance(row, pulse.Tile):
        return row.host.name
    if isinstance(row, forward.Forward):
        return row.url
    if isinstance(row, xray.Node):
        return row.word or row.name
    _, cells = columns(v, [row])
    return cells[0][0] if cells and cells[0] else ""


def forward_text(f: "forward.Forward") -> str:
    return (f"{f.url} -> {f.what}:{f.remote} (at {f.to} from {f.host})\nstate: {f.state}\n"
            f"started: {time.strftime('%H:%M:%S', time.localtime(f.started))}\n\n$ {' '.join(f.argv)}")
XRAY_COLUMNS = ("NAME", "KIND", "STATUS", "INFO")
PULSE_COLUMNS = ("HOST", "PLATFORM", "STATUS", "CPU", "CPU HISTORY", "MEM", "MEM HISTORY", "DISK", "LOAD",
                 "UPTIME", "GUESTS", "CHECKS", "FORWARDS")


PF_COLUMNS = ("LOCAL", "HOST", "WHAT", "TO", "PORT", "STATE", "AGE")


def pf_cells(f: "forward.Forward") -> List[str]:
    return [f.url, f.host, f.what, f.to, str(f.remote), f.state, H.human_age(max(60, int(time.time() - f.started)))]


def pulse_cells(t: "pulse.Tile") -> List[str]:
    """A :pulse row: the latest numbers and their sparklines."""
    up = D.G["dots"] if t.up is None and not t.error else H.status_word(t.up)
    ascii_only = D.G["right"] != "▸"
    return [t.host.name, t.host.platform, t.error if t.error and t.up is not False else up,
            pulse.pct(t.cpu), pulse.spark(t.cpu, ascii_only=ascii_only) if t.cpu else "-",
            pulse.pct(t.mem), pulse.spark(t.mem, ascii_only=ascii_only) if t.mem else "-",
            "-" if t.disk is None else f"{t.disk}%",
            f"{t.load}/{t.cpus}" if t.load else "-", H.human_age(t.uptime) if t.uptime else "-",
            t.guests or "-", (CHECKS_CELL(t.host.name) if CHECKS_CELL is not None else "") or "-",
            (FORWARDS_CELL(t.host.name) if FORWARDS_CELL is not None else "") or "-"]


RUNNING: Set[str] = set()     # the ids of the runs still going (App.live), for their EXIT cell


def run_cells(r: "runs.Run") -> List[str]:
    """A :runs row: today's runs by the time, older ones by the date too."""
    at = time.localtime(r.started)
    when = time.strftime("%H:%M:%S" if at[:3] == time.localtime()[:3] else "%Y-%m-%d %H:%M", at)
    code = "running" if r.id in RUNNING else "?" if r.exit_code is None else str(r.exit_code)
    took = runs.took(r) if r.id not in RUNNING else runs.took(replace(r, duration=time.time() - r.started))
    return [when, r.where, r.title, code, took,
            "u" if r.snapshot else "-", " ".join(runs.shown(r.args)) or "-"]


def columns(v: View, rows, every: bool = False):
    """(headers, cells) of a table. A resource's wide columns only in wide
    mode (Ctrl-W), or with `every` (what filters look at)."""
    if v.kind == "runs":
        return list(RUN_COLUMNS), [run_cells(r) for r in rows]
    if v.kind == "xray":
        return list(XRAY_COLUMNS), [xray.cells(n, D.G) for n in rows]
    if v.kind == "pulse":
        return list(PULSE_COLUMNS), [pulse_cells(t) for t in rows]
    if v.kind == "pf":
        return list(PF_COLUMNS), [pf_cells(f) for f in rows]
    if v.kind == "events":
        return list(EVENT_COLUMNS), [event_cells(e) for e in rows]
    if v.kind == "aliases":
        return ["NAME", "ALIASES", "KEY", "WHAT"], [[a.name, a.aliases or "-", a.key or "-", a.what] for a in rows]
    if v.kind == "doctor":
        return ["CHECK", "STATE", "DETAIL", "FIX"], [[d.area, d.state, d.text, d.fix or "-"] for d in rows]
    if v.kind == "checks":
        now = time.time()
        return ["HOST", "CHECK", "STATE", "TEXT", "TARGET", "AGE"], [
            [r.watch.host.name, r.watch.name, c.state, c.text or "-", c.target or "-",
             H.human_age(max(60, int(now - r.at))) if now - r.at >= 60 else f"{int(now - r.at)}s"]
            for r, c in rows]
    if v.kind == "actions":
        return ["ACTION", "DOES", "KEY", "DESCRIPTION"], [[e.id, e.mark, e.key or "-", e.description or "-"]
                                                          for e in rows]
    if v.kind == "packs":
        headers = ["NAME", "STATE", "COMMIT", "REF", "PLAYBOOKS", "REPOSITORY", "DESCRIPTION"]
        return headers, [[p.name, p.state, (p.commit or p.head)[:12] or "-", p.ref or "(default)",
                          str(p.playbooks) if p.state not in ("missing",) + packedit.OFFERED else "-",
                          (p.url or "-") + (" (submodule)" if p.submodule else ""), p.description or "-"]
                         for p in rows]
    if v.kind == "hosts":
        checks = [CHECKS_CELL(h.name) for h in rows] if CHECKS_CELL is not None else []
        watched = any(checks)
        tagged = any(h.tags for h in v.rows)          # every host's, so it doesn't come and go with a filter
        headers = ["NAME", "PLATFORM", "STATUS", "ADDRESS"] + (["TAGS"] if tagged else []) + (["CHECKS"] if watched else [])
        cells = []
        for i, h in enumerate(rows):
            up, addr = v.status.get(h.name, (None, D.G["dots"]))
            cells.append([h.name, h.platform, host_status(h.name, up) if h.name in v.status else D.G["dots"], addr]
                         + ([",".join(h.tags) or "-"] if tagged else []) + ([checks[i] or "-"] if watched else []))
        return headers, cells
    if v.res is not None:
        show = {"shown", "wide", "hidden"} if every else {"shown", "wide"} if v.label in WIDE else {"shown"}
        at = [i for i, st in column_layout(v.res) if st in show]
        names = shown_columns(v.res)
        cols = [names[i] for i in at]
        cells = [[(r.fields[i] if i < len(r.fields) else "") or "-" for i in at] for r in rows]
        if v.res.resource.age in v.res.columns and "AGE" in cols:     # a time, shown as how long ago
            j, now = cols.index("AGE"), time.time()
            for c in cells:
                t = when_of(c[j])
                c[j] = age_text(now - t) if t is not None else c[j]
        if v.marks:                                 # marked rows: a check before the first column
            for r, c in zip(rows, cells):
                c[0] = (D.G["ok"] + " " if v.res.cell(r.fields, v.res.id_col) in v.marks else "  ") + c[0]
        return cols, cells
    same = bool(rows) and all(g.id == g.name for g in rows)
    ips = any(g.addresses for g in rows)
    trend = v.label in WIDE                         # ^W: the last samples' CPU
    enter = [ENTRY(g) for g in rows] if ENTRY is not None else [""] * len(rows)
    info = any(g.info for g in rows)                # INFO and INSIDE only when a row has one
    headers = ([] if same else ["ID"]) + ["NAME", "KIND", "STATUS"] + (["ON"] if v.everywhere else []) \
        + (["IP"] if ips else []) + ["CPU", "MEM"] + (["TREND"] if trend else []) + ["UPTIME"] \
        + (["INFO"] if info else []) + (["INSIDE"] if any(enter) else [])
    cells = []
    for g in rows:
        mem = f"{H.human_bytes(g.mem)}/{H.human_bytes(g.maxmem)}" if g.maxmem else "-"
        if trend:
            got = [c for c, _ in HISTORY.get(guest_key(g, v.host))]
            line = [metrics.spark(got, TREND_W, ascii_only()).rstrip() or "-" if any(c is not None for c in got)
                    else "-"]
        cells.append(([] if same else [g.id]) + [g.name, g.kind, g.status]   # the kind as typed: ct/200
                     + ([g.host] if v.everywhere else [])
                     + ([g.addresses or "-"] if ips else [])
                     + [f"{g.cpu}%" if g.cpu else "-", mem] + (line if trend else [])
                     + [H.human_age(g.uptime)] + ([g.info or "-"] if info else [])
                     + ([enter[len(cells)] or "-"] if any(enter) else []))
    if v.marks:                                     # marked rows: a check before the first column
        for g, c in zip(rows, cells):
            c[0] = (D.G["ok"] + " " if View.key_of(g) in v.marks else "  ") + c[0]
    return headers, cells


def host_words(host: H.Host) -> List[str]:
    """A host's views in Tab's order: guests, then its v3 resources (networks...)."""
    return (["guests"] if host.has_guests else []) + list(v3_kinds(host))


_DOMAINS: Dict[Tuple[str, str], Tuple[float, List[str]]] = {}


def domain_words(host: H.Host) -> List[str]:
    """A host's action domains (uimenu.domain: the platform's, debug, docker...) that
    have a playbook offered there; cached a few seconds (`:` asks on every key)."""
    if V3_ROOT is None:
        return []
    key = (host.name, host.platform)
    got = _DOMAINS.get(key)
    if got is None or time.time() - got[0] > 5:
        try:
            books = route.listed_playbooks(V3_ROOT, host)
        except (route.RouteError, discovery.AccessError, OSError):
            books = {}
        found = {M.domain(s, host) for s in books.values() if APPLIES is None or APPLIES(host, s)}
        found |= {M.domain(k.script, host) for k in v3_kinds(host).values()}
        first = [M.native(host), M.DEBUG]
        got = _DOMAINS[key] = (time.time(), [d for d in first + sorted(found - set(first)) if d in found])
    return got[1]


def places(host: H.Host) -> List[str]:
    """What can follow a host in `:` (or start a line in its context): its
    views, then its action domains (`:unraid docker`); a view wins a clash."""
    views = host_words(host)
    return views + [d for d in domain_words(host) if d not in views]


GLOBAL_WORDS = ["hosts", "xray", "pulse", "pf", "events", "packs", "runs", "aliases", "checks", "doctor", "settings",
                "columns",
                "add host", "switch host", "help", "quit"]
# What a host's `:` line can do besides its views and domains: the keys of
# the hosts table and its action menu's own rows.
HOST_WORDS = ["describe", "logs", "shell", "actions", "port-forward", "checks", "events", "doctor", "edit host",
              "remove host"]
GUEST_WORDS = [v for v, _, _ in M.GUEST_VERBS] + ["actions", "port-forward", "shell as"]
_ACTIONS: Dict[Tuple[str, str, str], Tuple[float, List[str]]] = {}


def action_words(host: H.Host, kind: str = "") -> List[str]:
    """A host's playbook actions as the action menu names them ("debug
    overview", "updates upgrade"), or those that run on its guests of
    `kind`; only those offered there (APPLIES). Cached a few seconds."""
    if V3_ROOT is None:
        return []
    key = (host.name, host.platform, kind)
    got = _ACTIONS.get(key)
    if got is None or time.time() - got[0] > 5:
        try:
            books = route.guest_playbooks(V3_ROOT, host, kind) if kind else route.listed_playbooks(V3_ROOT, host)
        except (route.RouteError, discovery.AccessError, OSError):
            books = {}
        books = {n: s for n, s in books.items() if kind or APPLIES is None or APPLIES(host, s)}
        got = _ACTIONS[key] = (time.time(), [e.id for e in M.book_entries(books, lambda n, a: None)])
    return got[1]


def host_options(host: H.Host, refs: List[str] = (), rows: Optional[Dict[str, Tuple[List[str], List[str]]]] = None
                 ) -> List[str]:
    """Everything a `:` line can say after a host: its views and domains, its
    own words and playbook actions, its guests (refs) and what each can do,
    and the rows of a table (rows: title -> (row ids, row actions))."""
    out = places(host) + HOST_WORDS + action_words(host)
    for ref in refs:
        kind = ref.split("/", 1)[0]
        out += [ref] + [f"{ref} {w}" for w in GUEST_WORDS + action_words(host, kind)]
    for title, (ids, acts) in (rows or {}).items():
        for i in ids:
            out += [f"{title} {i}"] + [f"{title} {i} {a}" for a in acts]
    return list(dict.fromkeys(out))


def _colors() -> int:
    """The terminal's colours, for :doctor (0 outside curses)."""
    try:
        return curses.COLORS if curses.has_colors() else 0
    except (curses.error, AttributeError):
        return 0


def suggestions(text: str, hosts: List[H.Host], here: Optional[H.Host] = None,
                refs: List[str] = (), rows: Optional[Dict[str, Tuple[List[str], List[str]]]] = None) -> List[str]:
    """Completions for the `:` prompt, as whole command lines: anything the
    live view can do. A line is a global word (hosts, packs, settings, add
    host, help, quit) or a host followed by what it can do (host_options:
    a view, a domain, describe/logs/shell/actions, a playbook action, a
    guest and its verb, a table's row and its action). With `here` (the host
    in view) a line can start with those directly, and its guests (refs)
    and the table in view (rows) are offered too. Case-insensitive prefix
    matches of the whole rest of the line, else substring matches."""
    def match(typed: str, options: List[str]) -> List[str]:
        w = typed.lower()
        pre = [o for o in options if o.lower().startswith(w)]
        return pre or [o for o in options if w in o.lower()]

    names = [h.name for h in hosts]
    first, _, rest = text.partition(" ")
    local = host_options(here, refs, rows) if here is not None else []
    if " " not in text:
        heads = list(dict.fromkeys(o.split(" ")[0] for o in local))
        return match(text, heads + [g for g in GLOBAL_WORDS if g not in heads] + [n for n in names if n not in heads])
    if first == "hosts" and " " not in rest:        # :hosts NAME (a host named like a word) or :hosts TAG
        return [f"hosts {n}" for n in match(rest, names + [t for t in H.all_tags(hosts) if t not in names])]
    host = H.find(hosts, first)
    if host is not None and (here is None or first not in [o.split(" ")[0] for o in local]):
        own = host_options(host, refs, rows) if host is here else host_options(host)
        return [f"{first} {o}" for o in match(rest, own)]
    return match(text, local + GLOBAL_WORDS)


def context_word(host: H.Host, word: str) -> bool:
    """A word that, typed first, means "in this host": its views or a guest."""
    if word in GLOBAL_WORDS or word in ("add", "q", "exit"):
        return False
    heads = {o.split(" ")[0] for o in places(host) + HOST_WORDS + action_words(host)}
    return word in heads or route.is_guest_ref(host, word)


def hint_key(label: str) -> Optional[object]:
    """The key a header hint stands for, for a click on it ("enter", "^R", "d");
    None for one that names several keys ("j/k")."""
    named = {"enter": 10, "esc": 27, "space": " ", "^space": CTRL_SPACE}
    if label in named:
        return named[label]
    if len(label) == 2 and label[0] == "^" and label[1].isalpha():
        return ord(label[1].upper()) & 31
    return ord(label) if len(label) == 1 else None


Item = Union[View, TextPane, TermPane]
PANES = (TextPane, TermPane)


class App:
    hot: Dict[str, Dict[str, "hotkeys.Hotkey"]] = {}      # kind -> key -> hotkey (none until __init__ loads them)
    hotkey_problems: Sequence[str] = ()

    def __init__(self, env: route.Env, refresh: Optional[int] = None, readonly: bool = False):
        global V3_ROOT
        V3_ROOT = env.root
        _KINDS.clear()
        _DOMAINS.clear()
        self.env = env
        self.readonly = readonly                 # --readonly: nothing that changes things
        self.prefs = prefs.load()
        # --refresh for this run, else the settings (prefs.refresh), else 5.
        self.refresh_flag = refresh is not None     # -r: this run's rate, for every view
        self._settings_at: Tuple[float, Dict[str, str]] = (0.0, {})
        self.refresh = max(prefs.REFRESH_MIN, refresh if refresh is not None
                           else prefs.refresh(env.settings(), self.prefs))
        self.full = {"logs": bool(self.prefs["logs_full"])}   # pane kind -> opens in full view (this run)
        self.use_sort()
        self.skin = skins.load(self.prefs["skin"])   # run() paints with it (STANDARD.md §5.2 rule 12)
        self.mouse_on: Optional[bool] = None   # what the terminal was last told
        self.last_click = (0.0, None)          # (when, what) for double-clicks
        self.pressed = False                   # a press seen, its release not yet
        self.stack: List[Item] = []
        # [ ] - (k9s): the views visited this session, each the stack of tables
        # it was (View objects keep their filter, sort and selection).
        self.visits: List[Tuple[View, ...]] = []
        self.visit_at = -1
        self.last_visit: Optional[Tuple[View, ...]] = None   # the one before the current: `-`
        self.lock = threading.Lock()
        self.checks: Dict[Tuple[str, str, str], Tuple[float, bool]] = {}   # applies(): (when, answer)
        self.checking: set = set()
        self.check_lock = threading.Lock()
        self.shells: Dict[Tuple[str, str], List[str]] = {}   # shell as, per (host, guest), this session
        self.entrance_cache: Dict[str, Tuple[float, Dict[str, "route.Entrance"]]] = {}   # guest_entry
        # Probe answers per guest (STANDARD.md §7.10 rule 3): (host, ref) -> (when, {word: yes}),
        # run in the background, four at a time; kept PROBE_FOR seconds or until ^R.
        self.probe_known: Dict[Tuple[str, str], Tuple[float, Dict[str, bool]]] = {}
        self.probing: Set[Tuple[str, str]] = set()
        self.probe_slots = threading.Semaphore(4)   # daemon threads: quitting never waits for a probe
        global APPLIES, ENTRY, CHECKS_CELL, SEEN_AT
        APPLIES = self.applies
        ENTRY = self.entry_cell
        CHECKS_CELL = self.checks_cell
        self.sampler = pulse.Sampler()          # :pulse's history, kept while the live view runs
        self.seen = seen.Seen()                 # when each host last answered (STATUS: "seen 3h ago")
        SEEN_AT = self.seen.last
        self.live: List[Tuple["runs.Run", object]] = []   # runs that change things in this process (H9G_RUNS=0; else keeper.py)
        self.bulks: List["bulk.BulkRun"] = []    # marked rows running, each in a process of its own
        self.forwards = forward.Forwards()      # ^F's ssh -L, stopped when the live view quits
        global FORWARDS_CELL
        FORWARDS_CELL = lambda h: str(self.forwards.open_on(h) or "")   # noqa: E731
        # Events (STANDARD.md §7.12): sources the open views need, followed in the background.
        self.hub: Optional[EV.Hub] = EV.Hub(env, on_event=self.on_event) if env.stream is not None else None
        self._events_synced = 0.0
        self._event_sources: Dict[Tuple[str, bool], Tuple[float, List["EV.Source"]]] = {}
        self._guest_kinds: Dict[str, Tuple[float, Set[str]]] = {}
        self._event_hits: Set[Tuple[str, str, str]] = set()
        self._event_due = 0.0
        # Watches (STANDARD.md §7.11): every host's, in the background; run() starts them.
        self.watcher: Optional[watch.Watcher] = None
        self.notify_problem = ""
        if self.prefs["watches"]:
            self.watcher = watch.Watcher(env, lambda: H.all_hosts(env.settings()))
            try:
                cfg = notify.load()                   # notify.json: where findings that change go (§7.11 rule 5)
                if cfg is not None and cfg.channels:
                    self.watcher.notifier = notify.Notifier(cfg)
            except notify.NotifyError as exc:
                self.notify_problem = f"notifications are off: {exc}"
        self.history = History()
        self.flash = ""
        self.flash_bad = False
        self.flash_at = 0.0
        self.interrupts = 0
        self.show_header = True
        self.show_crumbs = True    # --crumbsless: False (the bottom row keeps only messages)
        self.prompting = None      # (label, text) while a / or : prompt is open
        self.popup = None          # a uiform widget while one is open
        self.gave_up = False       # the last popup was cancelled, or its plan had nothing to do (run_from)
        self.returning: Optional[Callable[[], None]] = None   # leave(): what the main loop goes back to
        self.machine = socket.gethostname().split(".")[0]
        try:
            self.runtime = runtime.load_config(env.root).mode
        except Exception:
            self.runtime = "?"
        keys, self.hotkey_problems = hotkeys.load()        # your own keys (STANDARD.md §5.2 rule 7)
        self.hot = hotkeys.by_kind(keys)
        self._guest_kinds: Dict[str, set] = {}
        if self.prefs.problems:
            self.message(self.prefs.problems[0], bad=True)
        elif self.skin.problems:
            self.message(self.skin.problems[0], bad=True)
        elif self.hotkey_problems:
            self.message(self.hotkey_problems[0] + (f" (+{len(self.hotkey_problems) - 1} more: "
                                                    "python3 -m homelab_cli.lint --hotkeys)"
                                                    if len(self.hotkey_problems) > 1 else ""), bad=True)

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
            while True:
                everywhere = view.everywhere
                self._load(view)
                if view.everywhere == everywhere:     # not switched while it loaded
                    break
        except ERRORS as exc:
            with self.lock:
                view.error = str(exc)
        except Exception as exc:  # keep the screen alive; show what broke
            with self.lock:
                view.error = f"{type(exc).__name__}: {exc}"
        finally:
            view.loaded_at = time.time()
            view.loading = False

    def _load(self, view: View) -> None:
        settings = self.env.settings()
        if view.kind == "packs":
            fresh, view.fresh = view.fresh, False
            urls = packindex.configured()
            why = packindex.refresh(urls, force=fresh) if urls else []   # a day old (Ctrl-R: now): fetched again
            rows = packedit.list_packs(self.env.root)
            why += packedit.index_entries()[1] if urls else []
            with self.lock:
                view.rows, view.error = rows, "; ".join(why)
        elif view.kind == "hosts":
            hs = H.all_hosts(settings)
            st = H.status(hs, settings)
            self.seen.note(st)
            with self.lock:
                view.rows, view.status, view.error = hs, st, ""
                view.marks &= {h.name for h in hs}                   # a removed host: unmarked
        elif view.kind == "aliases":
            rows = self.alias_rows(view.host)
            with self.lock:
                view.rows, view.error = rows, ""
        elif view.kind == "xray":
            hs = H.all_hosts(settings)
            st = H.status(hs, settings)
            self.seen.note(st)
            with self.lock:
                view.tree = xray.hosts(hs, st, view.tree)
                view.rows, view.error = xray.flat(view.tree), ""
        elif view.kind == "pulse":
            hs = H.all_hosts(settings)
            st = H.status(hs, settings)
            self.seen.note(st)
            rows = self.sampler.sample(self.env, hs, st)
            with self.lock:
                view.rows, view.error = rows, ""
        elif view.kind == "pf":
            rows = self.forwards.rows()
            with self.lock:
                view.rows, view.error = rows, ""
        elif view.kind == "events":
            got = self.hub.events() if self.hub is not None else []
            rows = [e for e in got if view.host is None or e.host == view.host.name]
            why = "this live view can't follow events" if self.hub is None else \
                "; ".join(self.hub.problems("events"))
            with self.lock:
                view.rows, view.error, view.seen_events = rows, why, self.hub.version if self.hub else 0
        elif view.kind == "runs":
            self.live = [(r, st) for r, st in self.live if st.running]
            kept = runs.load()
            going = [r for r, _ in self.live][::-1] + [r for r in kept if r.exit_code is None and runs.alive(r.id)]
            RUNNING.clear()
            RUNNING.update(r.id for r in going)
            rows = going + [r for r in kept if r.id not in RUNNING]
            with self.lock:
                view.rows, view.error = rows, "" if runs.enabled() else "the runs history is off (H9G_RUNS=0)"
        elif view.kind == "actions":
            rows = view.entries() if view.entries is not None else []
            with self.lock:
                view.rows, view.error = rows, ""
        elif view.kind == "doctor":
            rows = (doctor.host(self.env, view.host) if view.host is not None else
                    doctor.local(self.env.root, settings, _colors()))
            with self.lock:
                view.rows, view.error = rows, ""
        elif view.kind == "checks":
            got = self.watcher.results() if self.watcher is not None else {}
            rows = watch.rows(got, view.host.name if view.host is not None else "")
            n = self.watcher.notifier if self.watcher is not None else None
            why = "watches are off (, settings)" if self.watcher is None else "; ".join(
                x for x in [self.watcher.listing_error, self.notify_problem,
                            "notifying failed: " + "; ".join(n.errors) if n is not None and n.errors else ""] if x)
            with self.lock:
                view.rows, view.error = rows, why
        elif view.res is not None:
            fresh, view.fresh = view.fresh, False
            res = [Res(cells) for cells in uires.load(self.env, view.host, view.res, view.ctx, fresh=fresh)]
            if view.res.resource.guests and "CPU" in view.res.columns:   # a guests table in a context
                where = Target(view.host, ctx=view.ctx).where
                for r in res:
                    HISTORY.add((where, view.res.kind, view.res.cell(r.fields, view.res.id_col)),
                                *metrics.row_sample(view.res.columns, r.fields))
            with self.lock:
                view.rows, view.error = res, ""
                view.marks &= {view.res.cell(r.fields, view.res.id_col) for r in res}   # gone rows: unmarked
        elif view.everywhere:
            rows, errors = self.all_guests(H.all_hosts(settings))
            feed_guests(rows)
            with self.lock:
                view.rows, view.local, view.error = rows, "", "; ".join(errors)
                view.marks &= {View.key_of(g) for g in rows}
        else:
            local, guests = route.list_guests(self.env, view.host)
            for g in guests:
                g.via = view.host
            feed_guests(guests, view.host)
            with self.lock:
                view.rows, view.local, view.error = guests, local, ""
                view.marks &= {View.key_of(g) for g in guests}

    def all_guests(self, hosts: List[H.Host]) -> Tuple[List[H.Guest], List[str]]:
        """Every host's guests, listed at once (`0`). A Proxmox host lists its
        whole cluster: a guest on another member that is a host here too
        comes from that host, and one on a member that isn't comes once. ON
        is the host it is on, or the cluster member."""
        hosts = [h for h in hosts if h.has_guests]

        def one(h: H.Host):
            try:
                return h, route.list_guests(self.env, h), ""
            except ERRORS as exc:
                return h, ("", []), f"{h.name}: {exc}"
        with ThreadPoolExecutor(max(1, min(8, len(hosts)))) as pool:
            got = list(pool.map(one, hosts))
        locals_ = {local for _, (local, _), _ in got if local}
        rows, seen, errors = [], set(), [e for _, _, e in got if e]
        for h, (local, guests), _ in got:
            for g in guests:
                mine = not g.host or g.host == local
                if not mine and g.host in locals_:
                    continue                          # its own host lists it
                key = (g.host if not mine else h.name, g.kind, g.id, g.name)
                if key in seen:
                    continue
                seen.add(key)
                g.via, g.host = h, (h.name if mine else g.host)
                rows.append(g)
        return rows, errors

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
        else:
            item.full = self.full.get(item.kind, False)

    def close_pane(self, item) -> None:
        """A pane leaves the stack: what it follows stops, except a run that
        changes things, which keeps going (:runs reopens it, ^K there stops it)."""
        if isinstance(item, TextPane) and item.close():
            self.message(f"{item.subject}: still running; :runs reopens it")
        elif isinstance(item, PANES):
            item.stop()

    def pop(self) -> None:
        item = self.stack.pop()
        if isinstance(item, PANES):
            self.close_pane(item)
            if getattr(item, "on_close", None):
                item.on_close()

    def leave(self) -> None:
        """Esc, q or the end of a shell: the top closes, and what opened it
        (the action menu) comes back, once the main loop is at it again."""
        item = self.top
        self.pop()
        self.returning = getattr(item, "back", None)

    def run_from(self, run: Callable[[], None], after: Callable[[], None]) -> bool:
        """Runs an action so that leaving the view or pane it opens goes back
        to where it was started: the same views, then after(). True when
        it opened nothing and did nothing: cancelled, refused, or failed."""
        base, start = list(self.stack), time.time()
        self.gave_up = False
        try:
            run()
        except ERRORS as exc:
            self.message(str(exc), bad=True)
        if any(self.top is i for i in base):
            return self.gave_up or (self.flash_bad and self.flash_at >= start)

        def back() -> None:
            if [id(i) for i in self.stack] != [id(i) for i in base]:     # a table opened from the hosts, not from here
                self.revisit(tuple(base))
            after()
        self.top.back = back
        return False

    VISITS = 50

    def note_visit(self) -> None:
        """Adds the tables in view to the history when they changed (the
        main loop asks before each draw). Going somewhere new drops what
        was ahead (as a browser does)."""
        views = tuple(i for i in self.stack if isinstance(i, View))
        if self.visits and self.visits[self.visit_at] == views:
            return
        if self.visits:
            self.last_visit = self.visits[self.visit_at]
        self.visits = (self.visits[:self.visit_at + 1] + [views])[-self.VISITS:]
        self.visit_at = len(self.visits) - 1

    def revisit(self, views: Tuple[View, ...]) -> None:
        """Back at an earlier view as it was left; its rows load again."""
        for item in self.stack:
            if isinstance(item, PANES):
                self.close_pane(item)
        self.stack = list(views)
        self.load_async(self.top)

    def history_key(self, key: int) -> None:
        """[ back, ] forward, - the last view (again: back where it was)."""
        if key == ord("-"):
            if self.last_visit is None or self.last_visit == self.visits[self.visit_at]:
                self.message("no last view yet")
                return
            self.revisit(self.last_visit)        # a new visit: - again comes back
            return
        at = self.visit_at + (-1 if key == ord("[") else 1)
        if not 0 <= at < len(self.visits):
            self.message("no earlier view" if key == ord("[") else "no later view")
            return
        self.last_visit, self.visit_at = self.visits[self.visit_at], at
        self.revisit(self.visits[at])

    def close_all(self) -> None:
        """Quitting: what the panes follow stops, except runs in a process of
        their own (keeper.py), which go on; :runs has them next time."""
        for b in self.bulks:
            b.detach()
        for item in self.stack:
            if isinstance(item, TextPane) and isinstance(item.stream, (keeper.Kept, bulk.BulkRun)) \
                    and getattr(item.stream, "kept", True):
                item.stream = None
            elif isinstance(item, PANES):
                item.stop()
        for _, stream in self.live:
            stream.stop()

    def kept_going(self) -> List["runs.Run"]:
        """The runs in processes of their own that still go (another h9g's too), newest first."""
        return [r for r in runs.load() if r.exit_code is None and runs.alive(r.id)]

    # -------------------------------------------------------------- drawing
    def info(self) -> list:
        hv = self.stack[0]
        up = sum(1 for ok, _ in hv.status.values() if ok)
        v = self.table
        age = int(time.time() - v.loaded_at) if v.loaded_at else 0
        state = f"loading{D.G['dots']}" if v.loading else f"{age}s ago"
        where = "all hosts" if v.kind in ("hosts", "runs", "xray", "pulse", "pf") or v.everywhere or v.kind in ("checks", "aliases", "events") and v.host is None \
            else "this machine" if v.kind == "doctor" and v.host is None \
            else "packs" if v.kind == "packs" \
            else v.ctx.label.replace(" ", "/") if v.ctx is not None and v.ctx.path \
            else f"{v.host.name} ({v.host.platform})"
        return [("Machine", self.machine), ("Runtime", self.runtime + (" · READ-ONLY" if self.readonly else "")),
                ("Hosts", f"{len(hv.rows)} ({up} up)"), ("Checks", self.checks_line()), ("Context", where),
                ("Refresh", ("on ^R" if v.kind == "doctor" else
                             f"every {self.refresh_of(v)}s{' (its own)' if self.own_refresh(v) else ''}") + f", {state}")]

    def checks_line(self) -> str:
        """The header's Checks line (STANDARD.md §7.11)."""
        if self.watcher is None:
            return "off"
        got = self.watcher.results()
        if not got:
            return f"waiting{D.G['dots']}" if self.watcher.known or not self.watcher.started \
                or time.time() - self.watcher.started < 10 else "none"
        n = watch.summary(got)
        return ", ".join(f"{n[k]} {k}" for k in ("fail", "warn", "ok") if n[k]) or "none"

    def check_text(self, host: H.Host) -> str:
        """describe's checks section: the host's findings from the watches
        (§7.11), worst first, each with its check and when it ran."""
        if self.watcher is None:
            return "checks: off (the Watches setting, ,)\n"
        found = watch.rows(self.watcher.results(), host.name)
        if not found:
            mine = [w for w in self.watcher.known if w.host.name == host.name]
            return "checks: none yet (the first run is on its way)\n" if mine else "checks: none watch this host\n"
        now = time.time()
        st = watch.host_state(self.watcher.results(), host.name)
        out = [f"checks: {st[0]}" + (f" ({st[1]})" if st and st[0] != "ok" else "") if st else "checks:"]
        width = max(len(c.target or "") for _, c in found)
        for r, c in found:
            ago = int(now - r.at)
            when = f"{ago}s ago" if ago < 60 else f"{age_text(ago)} ago"
            out.append(f"  {c.state:<5} {r.watch.name:<18} {(c.target or '-'):<{width}}  {c.text or '-'}  ({when})")
        out.append("  (:checks lists every host's; Enter there shows a run's whole output)")
        return "\n".join(out) + "\n"

    def checks_cell(self, host: str) -> str:
        """The hosts table's CHECKS cell: "" with nothing watched anywhere,
        "-" before this host's first result, else its worst state and count."""
        if self.watcher is None or not self.watcher.known:
            return ""
        st = watch.host_state(self.watcher.results(), host)
        return "-" if st is None else f"{st[0]} {st[1]}" if st[0] != "ok" else "ok"

    def test_notification(self, scr) -> None:
        """t in :checks: one test message to every channel, after a confirm."""
        n = self.watcher.notifier if self.watcher is not None else None
        if n is None:
            self.message(self.notify_problem or ("watches are off (, settings)" if self.watcher is None else
                         f"no notification channels: add them to {paths.shown(notify.config_path())}"), bad=True)
            return
        where = [c["type"] + (f" {c.get('url') or c.get('host') or ''}".rstrip()) for c in n.cfg.channels]
        if self.modal(scr, F.Confirm("Test notification", where, [], ok="Send",
                                     heading="Send a test message to:")) != "ok":
            self.message("cancelled: nothing sent")
            return
        errors = self.wait(scr, "Test notification", "sending", n.test)
        if errors is None:
            self.message("stopped waiting (it may still arrive)")
        elif errors:
            self.message("; ".join(errors), bad=True)
        else:
            self.message(f"test notification sent to {len(where)} channel(s)")

    def goto_doctor(self, host: Optional[H.Host]) -> None:
        while len(self.stack) > 1:
            self.pop()
        self.push(View("doctor", host))
        self.message(f"checking {host.name if host is not None else 'this machine'}{D.G['dots']}")

    def goto_checks(self, host: Optional[H.Host]) -> None:
        while len(self.stack) > 1:
            self.pop()
        self.push(View("checks", host), sync=True)

    # ---------------------------------------------------- events (STANDARD.md §7.12)
    def event_sources(self, ctx: "route.Context", background: bool) -> List["EV.Source"]:
        """A host's or context's events sources, looked up at most once a minute."""
        key = (ctx.label, background)
        got = self._event_sources.get(key)
        if got is None or time.time() - got[0] > 60:
            got = self._event_sources[key] = (time.time(), EV.sources(self.env.root, ctx, background_only=background))
        return got[1]

    def guest_kinds(self, host: H.Host) -> Set[str]:
        """The resource kinds a host's guests come from (container, guest, vm)."""
        got = self._guest_kinds.get(host.name)
        if got is None or time.time() - got[0] > 60:
            try:
                kinds = {gs.kind for gs in route.guest_sources(self.env.root, host).values()}
            except ERRORS:
                kinds = set()
            got = self._guest_kinds[host.name] = (time.time(), kinds)
        return got[1]

    def sync_events(self, now: bool = False) -> None:
        """Tell the hub what the open views need, once a second: `:events`
        every source of the hosts it shows; with Live events on, each open
        view's host or context its background (resource) sources."""
        if self.hub is None or (not now and time.time() - self._events_synced < 1.0):
            return
        self._events_synced = time.time()
        shown: List[H.Host] = []
        ctxs: Dict[str, "route.Context"] = {}
        for item in self.stack:
            if not isinstance(item, View):
                continue
            if item.kind == "events":
                shown += [item.host] if item.host is not None else H.all_hosts(self.env.settings())
            elif item.host is not None and self.prefs["events"]:
                ctx = item.ctx or route.Context(item.host)
                ctxs[ctx.label] = ctx
        mine = {h.name: h for h in shown}
        self.hub.want("events", [s for h in mine.values() for s in self.event_sources(route.Context(h), False)])
        self.hub.want("views", [s for c in ctxs.values() for s in self.event_sources(c, True)])

    def on_event(self, e: "EV.Event") -> None:
        """An event arrived (the hub's thread): the views it is about reload
        soon, all of them together (at most every 0.5 s)."""
        with self.lock:
            self._event_hits.add((e.host, e.context, e.kind))
            if not self._event_due:
                self._event_due = time.time() + 0.5

    def lists_kind(self, v: View, host: str, context: str, kind: str) -> bool:
        if v.everywhere:
            h = H.find(H.all_hosts(self.env.settings()), host)
            return not context and h is not None and kind in self.guest_kinds(h)
        if v.host is None or v.host.name != host or (v.ctx.name if v.ctx is not None else "") != context:
            return False
        if v.res is not None:
            return v.res.kind == kind
        return v.kind == "guests" and kind in self.guest_kinds(v.host)

    def event_reloads(self) -> None:
        """The main loop's: reload the views events were about (not frozen
        ones), and :events when the hub has more."""
        top = self.table
        if top.kind == "events" and self.hub is not None and not top.frozen and not top.loading \
                and self.hub.version != top.seen_events:
            self.load(top)
        for item in self.stack:                       # events that came during a load
            if isinstance(item, View) and item.stale and not item.loading and not item.frozen:
                item.stale = False
                self.load_async(item)
        if not self._event_due or time.time() < self._event_due:
            return
        with self.lock:
            hits, self._event_hits, self._event_due = self._event_hits, set(), 0.0
        for item in self.stack:
            if isinstance(item, View) and not item.frozen and item.kind != "events" \
                    and any(self.lists_kind(item, *h) for h in hits):
                if item.loading:                      # what it is loading may be from before the event
                    item.stale = True
                else:
                    self.load_async(item)

    def open_event(self, scr, e: "EV.Event") -> None:
        """Enter on an event: its object's table on top of :events (Esc comes
        back), the row selected once loaded; a host's event: its describe."""
        host = H.find(H.all_hosts(self.env.settings()), e.host)
        if host is None:
            self.message(f"no host {e.host} any more", bad=True)
            return
        if e.ctx is not None and e.ctx.path:
            k = next((k for k in uires.context_kinds(self.env.root, e.ctx).values() if k.kind == e.kind), None)
            if k is None:
                self.message(f"no {e.kind} table in {e.ctx.label}", bad=True)
                return
            v = self.ctx_view(scr, host, e.ctx, k.view)
        elif e.kind in ("", "host") or not e.object:
            self.push(self.describe(View("hosts"), host))
            return
        elif e.kind in self.guest_kinds(host):
            v = View("guests", host)
        else:
            k = next((k for k in v3_kinds(host).values() if k.kind == e.kind), None)
            if k is None:
                self.message(f"{host.name} has no {e.kind} table", bad=True)
                return
            v = View(k.view, host, res=k)
        v.want_row = e.object
        self.push(v)

    def goto_events(self, host: Optional[H.Host]) -> None:
        """`:events` (every host's) or `:<host> events`: its sources start now."""
        self.push(View("events", host))
        self.sync_events(now=True)

    def own_refresh(self, v: "View") -> Optional[int]:
        """The refresh rate a view's host has of its own (<PREFIX>_REFRESH),
        unless -r set one for this run."""
        if self.refresh_flag or v.host is None or v.everywhere:
            return None
        at, got = self._settings_at
        if time.time() - at > 3:                    # the main loop asks every tick: read local.env seldom
            got = self.env.settings()
            self._settings_at = (time.time(), got)
        return prefs.host_refresh(v.host.key, got)

    def refresh_of(self, v: "View") -> int:
        """How often a view reloads: its host's own rate, else the live view's.
        :doctor only on ^R (a host's logs in over ssh)."""
        if v.kind == "doctor":
            return 10 ** 9
        return max(prefs.REFRESH_MIN, self.own_refresh(v) or self.refresh)

    def hints(self) -> list:
        """The header's keys for the view in front: its main ones, HEADER_KEYS
        at most; `?` lists every key (STANDARD.md §5.2)."""
        item = self.top
        if isinstance(item, PANES):
            return item.hints()
        if item.kind == "hosts":
            return self.tag_hints() + [("enter", "open", False), ("d", "describe", False), ("l", "logs", False),
                    ("s", "shell", False), ("n", "add host", False)] + \
                self.hotkey_hints(self.view_hot_kinds(item))
        if item.kind == "doctor":
            return [("enter", "describe", False), ("^r", "check again", False)]
        if item.kind == "checks":
            return [("enter", "its output", False), ("^r", "run them now", False), ("t", "test notification", False)]
        if item.kind == "aliases":
            return [("enter", "go there", False), ("^a", "close", False)]
        if item.kind == "runs":
            return [("enter", "its output", False), ("r", "run it again", True)]
        if item.kind == "pf":
            return [("enter", "its command", False), ("^d", "stop", False)]
        if item.kind == "events":
            return [("enter", "its row", False), ("d", "describe", False), ("^z", "warnings, errors", False)]
        if item.kind == "pulse":
            return self.tag_hints() + [("enter", "open", False), ("d", "describe", False), ("l", "logs", False),
                    ("s", "shell", False)]
        if item.kind == "xray":
            return [("enter", "open", False), ("←", "close", False), ("*", "open all", False),
                    ("d", "describe", False), ("o", "its view", False), ("l", "logs", False), ("s", "shell", False),
                    ("^r", "reload node", False)]
        if item.kind == "packs":
            return [("d", "describe", False), ("n", "add pack", False), ("e", "edit pack", True),
                    ("^d", "remove pack", True)]
        if item.kind == "actions":
            return [("enter", "run", False), ("d", "describe", False), ("h", "its --help", False)] + \
                [("tab", "next view", False if item.ctx is not None else "off")]
        if item.res is not None:
            row = self.selected()
            out = [("enter", "open", False), ("d", "describe", False)]
            if item.res.resource.enter:              # greyed out on a row that can't be entered
                can = isinstance(row, Res) and item.res.entry_word(row.fields)
                out.append(("o", "open inside", False if can else "off"))
            for s in item.res.actions():
                if s.v3.key and uires.key_code(s.v3.key) is not None:
                    out.append((uires.key_label(s.v3.key), s.v3.label or s.v3.name, s.v3.changes))
            return out[:HEADER_KEYS] + self.hotkey_hints(self.view_hot_kinds(item))
        g = self.selected()
        can = False if isinstance(g, H.Guest) and self.guest_entry(self.host_of(item, g), g) else "off"
        # The same keys for every guest, in the same order: one that doesn't
        # apply to the selected guest is greyed out, so nothing moves as you go.
        return [("enter", "open", False), ("o", "open inside", can), ("d", "describe", False),
                ("l", "logs", False), ("s", "shell", False),
                ("e", "edit", True), ("u", "start", True), ("x", "shutdown", True), ("^k", "stop", True),
                ("r", "reboot", True)] + \
            self.hotkey_hints(self.view_hot_kinds(item))

    def h9g_hints(self) -> list:
        """The header's first group: h9g's main keys, the same everywhere (`?` has the rest)."""
        # Always these, in this order, in every view: the header never shifts.
        # In a pane what doesn't work there is greyed out ("off"), not left out;
        # in a shell pane every key but ^] is the shell's.
        keys = [("esc", "back"), ("a", "actions"), (":", "go to"), ("/", "filter"), ("?", "all keys")]
        if isinstance(self.top, TermPane):
            return [(k, d, "off") for k, d in keys]
        if isinstance(self.top, PANES):
            works = {"esc", "/", "?"}
            return [(k, "search" if k == "/" else d, False if k in works else "off") for k, d in keys]
        return [(k, d, False) for k, d in keys]

    def context_name(self) -> str:
        """What the header and `?` call the context in view: `guests(pve)`, `logs`."""
        item = self.top
        if isinstance(item, PANES):
            return item.kind
        crumbs = item.crumbs()
        return crumbs[-1] + (f"({crumbs[0]})" if len(crumbs) > 1 else "")

    def help_key(self) -> str:
        """The HERE_HELP group of the context in view."""
        item = self.top
        if isinstance(item, TermPane):
            return "shell"
        if isinstance(item, PANES):
            return "panes"
        if item.res is not None:
            return "tables"
        return item.kind if item.kind in HERE_HELP else "guests"

    def draw(self, scr) -> None:
        scr.erase()
        D.HITS.clear()
        h, w = scr.getmaxyx()
        item = self.top
        full = isinstance(item, TextPane) and item.full
        y = D.header(scr, self.info(), [("h9g", self.h9g_hints()), (self.context_name(), self.hints())]) \
            if self.show_header and not full else 0
        if self.prompting:
            prompt_y = y
            y += 3
        bottom = h if full else h - 1        # the breadcrumbs row, unless in full view
        if isinstance(item, PANES):
            item.draw(scr, y, bottom - y)
        else:
            v = item
            with self.lock:
                rows = v.visible()
                headers, cells = columns(v, rows)
            missing = False                               # its row isn't listed now (a reload mid-change)
            if v.selected_key is not None:
                keys = [View.key_of(r) for r in rows]
                if v.selected_key in keys:
                    v.selected = keys.index(v.selected_key)
                else:
                    missing = True
            v.selected = min(v.selected, max(0, len(rows) - 1))
            if v.want_row and rows:                       # :events' Enter: its object's row, once loaded
                hit = next((n for n, c in enumerate(cells)
                            if v.want_row in [x.strip().lstrip(D.G["ok"]).strip() for x in c[:2]]), None)
                if hit is not None:
                    v.selected, missing = hit, False
                if hit is not None or not v.loading:
                    v.want_row = ""
            if not missing:                               # else it stays wanted: back when its row is
                v.selected_key = View.key_of(rows[v.selected]) if rows else None
            col, rev = v.sorting()
            sort_col = headers.index(col) if col in headers else None
            v.headers = headers
            empty = (f"loading{D.G['dots']}" if v.loading else
                     "nothing matches the filter" if v.filter else
                     "nothing bad here (^Z shows every row)" if v.bad_only else
                     ("no hosts yet (read-only: h9g without --readonly adds them)" if self.readonly else
                      "no hosts yet: n adds one (or picks one from ~/.ssh/config); ? lists the keys")
                     if v.kind == "hosts" else "nothing here")
            shown = D.table(scr, y, bottom - y, v.title(len(rows)), headers, cells, v.selected,
                            headers.index("STATUS") if "STATUS" in headers else
                            headers.index("STATE") if v.kind in ("checks", "doctor") else
                            headers.index("LEVEL") if v.kind == "events" else None,
                            sort_col, rev, "" if v.error else empty, v.left, sort_letters(headers))
            v.left, v.page = shown
            if v.error:
                D.put(scr, bottom - 2, 2, f"{D.G['bad']} {v.error}", D.T("bad"))
        flash = self.flash if (self.flash_bad or time.time() - self.flash_at < 3) else ""
        if not full:
            names = [c for i in self.stack for c in (i.crumbs() if isinstance(i, View) else [i.kind])] \
                if self.show_crumbs else []
            D.crumbs(scr, names, flash, self.flash_bad)
        elif flash and self.flash_bad:
            D.put(scr, h - 1, 0, f"{D.G['bad']} {flash}"[:w - 1], D.T("bad"))
        if self.prompting:
            D.prompt_box(scr, prompt_y, *self.prompting)
        if self.popup is not None:
            D.HITS.clear()                   # only the popup takes clicks
            cursor = self.popup.draw(scr)
            try:
                curses.curs_set(1 if cursor else 0)
                if cursor:
                    scr.move(*cursor)
            except curses.error:
                pass
        elif isinstance(item, TermPane):     # the shell's own cursor
            try:
                curses.curs_set(1 if item.cursor else 0)
                if item.cursor:
                    scr.move(*item.cursor)
            except curses.error:
                pass
        scr.refresh()

    def crumb_items(self) -> List[int]:
        """The stack index behind each breadcrumb (a view has two or one)."""
        return [n for n, i in enumerate(self.stack) for _ in (i.crumbs() if isinstance(i, View) else [i.kind])]

    def shell(self, host: H.Host, guest: Optional[H.Guest] = None) -> None:
        """A shell on the host or guest, in a pane (uiterm): the live view
        stays, every key but Ctrl-] goes to the shell."""
        env = self.env
        if env.terminal is None:
            raise route.RouteError("this CLI can't run a shell in a pane", code=1)
        also = [f"{guest.kind}/{guest.id}", f"{guest.kind}/{guest.name}"] if guest is not None else []
        picked = self.shells.get((host.name, guest.ref)) if guest is not None else None   # shell as: this session
        call = route.shell_call(env, host, guest.ref if guest is not None else None, also, picked or [])
        where = f"{host.name}/{guest.name}" if guest is not None else host.name
        if picked:
            where += f" ({' '.join(picked[1::2])})"
        other = H.guest_host(H.all_hosts(env.settings()), host, [guest.ref] + also) if guest is not None else None
        if other is not None:
            where += f" = {other.name}"                  # <PREFIX>_GUEST_OF: that host's own shell
        self.push(TermPane(where, lambda rows, cols: env.terminal(*call, rows, cols)))

    def shell_as(self, scr, host: H.Host, g: H.Guest) -> None:
        """`a` -> shell as: the guest's shell inputs (shell, user) in a form;
        then the shell, and `s` on that guest uses them until h9g quits."""
        found = self.v3_guest(host, g)
        sh = found[0].action("shell") if found is not None else None
        if sh is None:
            self.message(f"{g.ref} has no shell", bad=True)
            return
        sp = playform.spec(found[0].script)
        fields = self.play_fields(scr, sp, Book(found[0].book, found[0].script), host,
                                  host.settings(self.env.settings()), found[1],
                                  [(f, n) for f, n in sp.questions("shell", on_guest=True)
                                   if f.name in M.SHELL_INPUTS], "shell")
        if fields is None:
            return
        last = dict(zip(self.shells.get((host.name, g.ref), [])[0::2], self.shells.get((host.name, g.ref), [])[1::2]))
        for f in fields:                                   # what you picked last for it
            if f"--{f.key}" in last:
                f.value = last[f"--{f.key}"]
        if scr is not None:
            form = F.Form(f"shell as on {host.name}/{g.name}", fields, ok="Open",
                          intro="empty: its usual (bash, else sh; its own user). s uses these until h9g quits.")
            if self.modal(scr, form) != "ok":
                self.message("cancelled")
                return
            values = form.values()
        else:
            values = {f.key: f.value for f in fields}
        picked = [w for k in M.SHELL_INPUTS if values.get(k) for w in (f"--{k}", str(values[k]))]
        if picked:
            self.shells[(host.name, g.ref)] = picked
        else:
            self.shells.pop((host.name, g.ref), None)
        self.shell(host, g)

    def attach(self, host: H.Host, g: H.Guest) -> None:
        """Ctrl-T: its console or main process (the guest's attach action), in
        a pane; how to detach is the action's first line."""
        env = self.env
        if env.terminal is None:
            self.message("this live view can't attach in a pane", bad=True)
            return
        found = self.v3_guest(host, g)
        if found is None or found[0].action("attach") is None:
            self.message(f"{g.ref}: nothing to attach to on {host.platform}", bad=True)
            return
        try:
            call = route.v3_guest_call(env, host, g.ref, "attach")
        except route.RouteError as exc:
            self.message(str(exc), bad=True)
            return
        if call is None:
            self.message(f"{g.ref}: nothing to attach to", bad=True)
            return
        self.push(TermPane(f"{host.name}/{g.name} attach", lambda rows, cols: env.terminal(*call, rows, cols)))

    # -------------------------------------------------------------- the mouse
    def set_mouse(self) -> None:
        """Mouse reports on, unless the settings say no or a pane is in full
        view (where the terminal's own selection should work)."""
        want = bool(self.prefs["mouse"]) and not (isinstance(self.top, TextPane) and self.top.full) \
            and not isinstance(self.top, TermPane)       # a shell: your terminal's selection works
        if want != self.mouse_on:
            try:
                curses.mousemask((curses.ALL_MOUSE_EVENTS | SHIFT | (curses.REPORT_MOUSE_POSITION if V1_MOUSE else 0))
                                 if want else 0)
                curses.mouseinterval(0)          # no waiting to tell clicks apart: we count them
            except curses.error:
                pass
            self.mouse_on = want

    def mouse_events(self) -> List[Tuple[str, object, bool]]:
        """Every mouse event a KEY_MOUSE brought (self.mouse each, oldest
        first). The reports one read holds (a click's press and release) are
        queued behind a single KEY_MOUSE, so the queue is emptied here: ncurses
        6.6 gives them oldest first and signals no more until the next report;
        6.4 gives them newest first (a release before its press: put back in
        order). Old curses (V1_MOUSE) get one getmouse, as before."""
        try:
            got = [curses.getmouse()]
        except curses.error:
            return [e for e in [self.mouse(None, failed=True)] if e is not None]
        if not V1_MOUSE:                       # old curses: getmouse may hand the last event back again
            for _ in range(16):
                try:
                    more = curses.getmouse()
                except curses.error:
                    break                      # the queue is empty
                if more == got[-1]:
                    break
                got.append(more)
        press = getattr(curses, "BUTTON1_PRESSED", 0)
        if len(got) > 1 and got[0][4] & RELEASE and not got[0][4] & press and got[-1][4] & press:
            got.reverse()                      # newest first: back in the order they happened
        return [e for e in (self.mouse(g) for g in got) if e is not None]

    def mouse(self, got, failed: bool = False) -> Optional[Tuple[str, object, bool]]:
        """One mouse event (a getmouse() tuple; `failed`: getmouse refused):
        ("wheel", ±1, shift), ("click", what, double) where `what` is what
        D.hit found there, or None."""
        if failed:
            return ("wheel", 1, False) if V1_MOUSE else None   # old curses: the wheel going down
        _, x, y, _, bstate = got
        shift = bool(bstate & SHIFT)
        if bstate & WHEEL_UP:
            return ("wheel", -1, shift)
        if bstate & WHEEL_DOWN:
            return ("wheel", 1, shift)
        if not bstate & (CLICK | DOUBLE):
            # A release alone: its press was seen (the click is done), or curses
            # lost it (press and release read together after another key): the click.
            if not bstate & RELEASE or self.pressed:
                self.pressed = False
                return None
        else:
            self.pressed = bool(bstate & getattr(curses, "BUTTON1_PRESSED", 0))
        what = D.hit(y, x)
        if what is None:
            return None
        when, last = self.last_click
        double = bool(bstate & DOUBLE) or (last == what and time.time() - when < DOUBLE_CLICK)
        self.last_click = (0.0, None) if double else (time.time(), what)
        return ("click", what, double)

    def click(self, scr, event) -> bool:
        """A mouse event on a table or a pane. Returns False to quit."""
        kind, what, extra = event
        item = self.top
        if kind == "wheel":
            if extra:
                keys = [curses.KEY_RIGHT if what > 0 else curses.KEY_LEFT]
            else:
                keys = [curses.KEY_DOWN if what > 0 else curses.KEY_UP] * 3
            for k in keys:
                if not self.handle(scr, k):
                    return False
            return True
        if what[0] == "key":
            code = hint_key(what[1])
            return True if code is None else self.handle(scr, ord(code) if isinstance(code, str) else code)
        if what[0] == "crumb":
            owner = self.crumb_items()[what[1]]
            while len(self.stack) > owner + 1:
                self.pop()
            return True
        if isinstance(item, View):
            if what[0] == "row":
                item.selected, item.selected_key = what[1], None
                if extra:
                    return self.handle(scr, 10)
            elif what[0] == "column":
                self.sort_by(item, what[1])
        return True

    def sort_by(self, v: View, col: str) -> None:
        """A header click or Shift+its letter: sort by it; again: reversed."""
        if v.kind == "xray":
            self.message("the tree keeps its order (/ filters it)")
            return
        now, rev = v.sorting()
        v.sort, v.reverse = col, (not rev if now == col else False)
        self.message(f"sorted by {col.lower()}{' (reversed)' if v.reverse else ''}")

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
        except Bye:
            raise
        except SystemExit:
            pass   # argparse errors already printed
        try:
            input(f"\nPress Enter to return to h9g{D.G['dots']} ")
        except (EOFError, KeyboardInterrupt):
            pass
        curses.reset_prog_mode()
        own_keys()
        self.mouse_on = None                     # tell the terminal again
        self.gave_up = True                      # it ended: back to the menu it came from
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
                return self.capture_text(route.host_action_call(env, host, "info", []),
                                         line + "\n\n" + self.check_text(host) + "\n")
            return TextPane("describe", host.name, capture=run)
        host, g = self.host_of(v, row), row
        linked = env.settings().get(route.link_key(host, g.kind, g.id), "")
        before = f"ssh entry: {linked} ({route.link_key(host, g.kind, g.id)})\n\n" if linked else ""
        def trend() -> str:                           # its samples first, as of each (re)load
            got = HISTORY.lines(guest_key(g, host), f"of {H.human_bytes(g.maxmem)}" if g.maxmem else "",
                                ascii_only())
            return "\n".join(got) + "\n\n" if got else ""
        return TextPane("describe", f"{host.name}/{g.name}",
                        capture=lambda: self.capture_text(route.guest_action_call(env, host, g.ref, "info", []),
                                                          trend() + before))

    def view_pane(self, subject: str, call, action, edit) -> TextPane:
        """`y`: a row's definition (its resource's `view` action, STANDARD.md
        §5.2 rule 14) in a text pane coloured by the action's `lang`; e there
        runs `edit` (scr) when the row has one."""
        pane = TextPane("view", subject, capture=lambda: self.capture_text(call))
        pane.lang = getattr(action.v3, "lang", "") if action is not None and action.v3 is not None else ""
        pane.on_edit = edit
        return pane

    def view_res(self, v: View, row: "Res") -> None:
        k = v.res
        acts = k.script.allowed_actions()
        view = acts.get(k.resource.view) if k.resource.view else None
        if view is None:
            self.message(f"{k.view} have no view (y): their playbook names none" if not k.resource.view else
                         f"{k.resource.view} isn't allowed here (access rules)", bad=True)
            return
        target = Target(v.host, ctx=v.ctx)
        call = (k.script.id, ["--action", view.v3.name] + k.row_args(row.fields) + (v.ctx.args() if v.ctx else []),
                target.settings(self.env))
        edit = next((s for s in k.actions() if k.on_row(s) and s.v3.name == "edit"), None)
        fields = list(row.fields)
        self.push(self.view_pane(f"{target.where}/{k.cell(fields, k.id_col)}", call, view,
                                 (lambda scr: self.res3_run(scr, v, Res(fields), edit)) if edit is not None else None))

    def view_guest(self, host: H.Host, g: H.Guest) -> None:
        found = route.v3_guest(self.env, host, g.ref)
        name = found[0].res.view if found is not None else ""
        view = found[0].action(name) if found is not None and name else None
        if view is None:
            self.message(f"{g.ref} has no view (y)" + ("" if found is None or not name else
                                                         f": {name} isn't allowed here (access rules)"), bad=True)
            return
        try:
            call = route.v3_guest_call(self.env, host, g.ref, name)
        except route.RouteError as exc:
            self.message(str(exc), bad=True)
            return
        edit = (lambda scr: self.guest_edit(scr, host, g)) if found[0].action("edit") is not None else None
        self.push(self.view_pane(f"{host.name}/{g.name}", call, view, edit))

    def logs(self, v: View, row) -> TextPane:
        env = self.env
        if env.stream is None:
            raise route.RouteError("this CLI can't stream logs", code=1)
        host = row if v.kind == "hosts" else self.host_of(v, row)
        subject = row.name if v.kind == "hosts" else f"{host.name}/{row.name}"

        def make(since: str, timestamps: bool, previous: bool):
            # The logs verb's inputs (STANDARD.md §7.1): 0-9, t and p in the pane.
            opts = (["--since", since] if since else []) + (["-t"] if timestamps else []) \
                + (["-p"] if previous else [])
            if v.kind == "hosts":
                call = route.host_action_call(env, row, "logs", ["-f"] + opts)
            else:
                call = route.guest_action_call(env, host, row.ref, "logs", ["-f"] + opts)
            return env.stream(*call)
        return LogPane(subject, make)

    def logs_marked(self, v: View) -> LogPane:
        """l with guests marked: their logs in one pane, followed, each line
        "[name] " in its colour (STANDARD.md §5.2); 0-9, t and p for every
        one of them, or for none (one that can't says so)."""
        env = self.env
        if env.stream is None:
            raise route.RouteError("this CLI can't stream logs", code=1)
        rows = [g for g in v.rows if View.key_of(g) in v.marks]
        hosts = {self.host_of(v, g).name for g in rows}

        def make(since: str, timestamps: bool, previous: bool):
            opts = (["--since", since] if since else []) + (["-t"] if timestamps else []) \
                + (["-p"] if previous else [])
            calls = [(g.name if len(hosts) == 1 else f"{self.host_of(v, g).name}/{g.name}",
                      route.guest_action_call(env, self.host_of(v, g), g.ref, "logs", ["-f"] + opts)) for g in rows]
            started: list = []
            try:
                for name, call in calls:
                    started.append((name, env.stream(*call)))
            except Exception:
                for _, stream in started:              # none left running behind the error
                    stream.stop()
                raise
            return MergedStream(started)
        return LogPane(f"{len(rows)} marked", make, merged=True)

    def host_of(self, v: View, row) -> H.Host:
        """The host a guest row belongs to (with `0`, each its own)."""
        return getattr(row, "via", None) or v.host

    def act(self, scr, key: int) -> None:
        v, row = self.table, self.selected()
        if key == ord("a"):
            self.menu(scr)
            return
        if v.kind == "actions":
            self.action_key(scr, v, row, key)
            return
        if v.kind == "checks" and key == ord("t"):        # works on an empty table too
            self.test_notification(scr)
            return
        if (v.res is not None or v.kind == "guests") and key in (ord(" "), CTRL_SPACE):
            self.mark(v, row, clear=key == CTRL_SPACE)
            return
        if row is None and v.res is not None:
            self.res3_key(scr, v, None, key)          # create/refresh work on an empty table
            return
        if row is None:
            return
        if key == CTRL_F:                                 # a port-forward (forward.py), wherever a row has one
            if v.kind == "pulse":
                v, row = View("hosts"), row.host
            elif v.kind == "xray":
                n = row
                v, row = (View("hosts"), n.host) if n.kind == "host" else (View("guests", n.host), n.guest) \
                    if n.kind == "guest" else (self.xray_table(n), Res(list(n.fields))) if n.kind == "row" \
                    else (v, None)
            if v.kind in ("hosts", "guests") or v.res is not None and row is not None:
                self.forward_start(scr, v, row)
            else:
                self.message("^F forwards a port of a host, a guest, or a row with PORTS", bad=True)
            return
        if v.res is not None:
            self.res3_key(scr, v, row, key)
            return
        if v.kind == "doctor":
            if key in ENTER + (ord("d"),):
                d = row
                self.push(TextPane("describe", f"doctor {d.area}",
                                   capture=lambda: f"{d.state}: {d.text}" + (f"\n\nfix: {d.fix}" if d.fix else "")))
            return
        if v.kind == "checks":
            if key in ENTER + (ord("d"),):
                r, c = row
                text = r.output or "(no output)"
                self.push(TextPane("describe", f"{r.watch.host.name} {r.watch.name}",
                                   capture=lambda: f"exit {r.rc}, {time.strftime('%H:%M:%S', time.localtime(r.at))}"
                                   f"\n\n{text}"))
            return
        if v.kind == "aliases":
            if key in ENTER:
                self.command(row.line, scr)
            return
        if v.kind == "xray":
            self.xray_act(scr, v, row, key)
            return
        if v.kind == "events":
            if key == ord("d"):
                e = row
                self.push(TextPane("describe", f"event {e.host} {e.event}", capture=lambda: event_text(e)))
            elif key in ENTER:
                self.open_event(scr, row)
            return
        if v.kind == "pf":
            if key in ENTER + (ord("d"),):
                f = row
                self.push(TextPane("describe", f"forward {f.url}", capture=lambda: forward_text(f)))
            elif key == CTRL_D:
                self.forwards.stop(row)
                self.message(f"stopped {row.url} -> {row.what}:{row.remote}")
                self.load_async(v)
            return
        if v.kind == "pulse":
            h = row.host
            if key in ENTER:
                self.push(View("guests", h) if h.has_guests else self.describe(View("hosts"), h), sync=h.has_guests)
            elif key == ord("d"):
                self.push(self.describe(View("hosts"), h))
            elif key == ord("l"):
                self.push(self.logs(View("hosts"), h))
            elif key == ord("s"):
                self.shell(h)
            return
        if v.kind == "runs":
            stream = next((st for r, st in self.live if r.id == row.id and st.running), None)
            if stream is None and key in ENTER + (ord("d"),) and runs.alive(row.id):
                try:
                    stream = keeper.Kept(row)
                except OSError:
                    pass                                 # it ended just now: its kept output
            if key in ENTER + (ord("d"),) and stream is not None:    # still going: its output, live
                pane = TextPane("logs", f"{row.where} {row.title}", start_stream=lambda: stream)
                pane.keep_running = True
                self.push(pane)
            elif key in ENTER + (ord("d"),):
                r = row
                self.push(TextPane("describe", f"run {r.where} {r.title}", capture=lambda: runs.describe(r)))
            elif key == ord("r"):
                self.rerun(scr, row)
            elif key == ord("u"):
                self.undo(scr, row)
            return
        if v.kind == "packs":
            if key in ENTER + (ord("d"),):
                root, name = self.env.root, row.name
                self.push(TextPane("describe", f"pack {name}",
                                   capture=lambda: "\n".join(packedit.show(root, name))))
            return
        if v.kind == "hosts":
            host = row
            if key in ENTER and host.has_guests:
                self.push(View("guests", host))
            elif key in ENTER + (ord("d"),):          # a host without guests opens its description
                self.push(self.describe(v, host))
            elif key == ord("l"):
                self.push(self.logs(v, host))
            elif key == ord("s"):
                self.shell(host)
            else:
                self.host_hotkey(scr, host, key)
            return
        host, g = self.host_of(v, row), row
        if key in ENTER + (ord("o"),) and self.guest_entry(host, g):   # a context (STANDARD.md §7.10)
            self.enter_ctx(scr, host, route.Context(host), g.ref, tables=key == ord("o"), guest=g)
        elif key == ord("o"):
            self.message(f"{g.ref} can't be entered" + (f" ({g.status})" if g.status else ""), bad=True)
        elif key in ENTER + (ord("d"),):
            self.push(self.describe(v, g))
        elif key == ord("l"):
            self.push(self.logs_marked(v) if v.marks else self.logs(v, g))
        elif key == ord("s"):
            self.shell(host, g)
        elif key == ord("e"):
            self.guest_edit(scr, host, g)
        elif key == ord("y"):
            self.view_guest(host, g)
        elif key == CTRL_T:
            self.attach(host, g)
        elif key in POWER_KEYS and v.marks:
            self.bulk_guests(scr, v, POWER_KEYS[key])
        elif key in POWER_KEYS:
            self.power(scr, host, g.ref, g.name, POWER_KEYS[key])
        else:
            self.guest_hotkey(scr, v, host, g, key)

    def save_table(self, scr, v: View, rows) -> None:
        """Ctrl-S: the rows in view (filtered, sorted, the columns shown) as CSV
        or JSON in ~/.local/state/h9g/tables/ (mode 0600)."""
        if not rows:
            self.message("nothing to save", bad=True)
            return
        if scr is None:
            fmt = "csv"
        else:
            pick = F.Pick(f"Save {v.label} ({len(rows)} rows)", [("csv", "CSV"), ("json", "JSON")], "csv",
                          intro=f"into {paths.shown(os.path.join(paths.state_dir(), 'tables'))}/ (mode 0600)")
            if self.modal(scr, pick) != "ok":
                self.message("cancelled")
                return
            fmt = pick.value
        heads, cells = columns(v, rows)
        if fmt == "json":
            text = json.dumps([dict(zip(heads, c)) for c in cells], indent=2) + "\n"
        else:
            out = io.StringIO()
            w = csv.writer(out, lineterminator="\n")
            w.writerow(heads)
            w.writerows(cells)
            text = out.getvalue()
        name = "-".join(c for c in v.crumbs() if c)
        try:
            path = save_private("tables", name, fmt, text)
        except OSError as exc:
            self.message(f"couldn't save: {exc}", bad=True)
            return
        self.message(f"saved {len(rows)} row(s) to {paths.shown(path)}")

    # -------------------------------------------------------------- port-forwards (forward.py)
    def forward_target(self, v: View, row, quiet: bool = False):
        """(TARGET_* settings, address there, its ports, host, what) for ^F on
        a row, or None (said so unless quiet): a host (its 127.0.0.1); a guest
        (its address, through the host; a Docker host's container: the ports it
        publishes there); a row with PORTS (on the host, in a VM entered over
        ssh, or in a container reached at its address)."""
        env = self.env

        def no(why: str):
            if not quiet:
                self.message(why, bad=True)
            return None
        if isinstance(row, H.Host):
            return row.settings(env.settings()), "127.0.0.1", [], row.name, row.name
        if isinstance(row, H.Guest):
            host = self.host_of(v, row)
            if row.kind == "docker":
                return host.settings(env.settings()), "127.0.0.1", forward.published(row.info), host.name, \
                    f"{row.ref}"
            addr = next((a for a in row.addresses.split(",") if a and route.ADDRESS_RE.match(a)
                         and not a.startswith("127.")), "")
            if not addr:
                return no(f"{row.ref} has no address (no guest agent?): nothing to forward to")
            return host.settings(env.settings()), addr, [], host.name, f"{row.ref} {row.name}".strip()
        if isinstance(row, Res) and v.res is not None and "PORTS" in v.res.columns:
            k, ctx = v.res, v.ctx
            ports = forward.published(k.cell(row.fields, "PORTS"))
            what = f"{k.kind} {k.cell(row.fields, k.id_col)}"
            if ctx is None or not ctx.path or ctx.target:
                tgt = ctx.settings(env) if ctx is not None else v.host.settings(env.settings())
                return tgt, "127.0.0.1", ports, v.host.name, (f"{ctx.label.replace(' ', '/')} " if ctx and ctx.path
                                                                else "") + what
            if len(ctx.path) > 1:
                return no(f"{ctx.label}: forwards reach one level in (a guest), not {ctx.name}")
            kind, ident = ctx.path[0]
            g = next((x for x in self.guest_rows(v.host) if x.kind == kind and x.id == ident), None)
            addr = next((a for a in (g.addresses if g else "").split(",") if a and route.ADDRESS_RE.match(a)
                         and not a.startswith("127.")), "")
            if not addr:
                return no(f"{kind}/{ident} has no address here (open its host's guests first)")
            return v.host.settings(env.settings()), addr, ports, v.host.name, f"{kind}/{ident} {what}"
        return no("^F forwards a port of a host, a guest, or a row with PORTS")

    def forward_start(self, scr, v: View, row) -> None:
        """^F: which port (the row's, or typed) to which local one, then ssh -N -L."""
        if self.refuse_readonly("port-forward"):
            return
        got = self.forward_target(v, row)
        if got is None or scr is None:
            return
        target, to, ports, host, what = got

        def check_port(text: str) -> str:
            try:
                forward.port(text)
            except forward.ForwardError as exc:
                return str(exc)
            return ""
        fields = [F.Field("remote", f"Port on {what}" + (f" (via {to})" if to != "127.0.0.1" else ""),
                          "choice" if ports else "text", str(ports[0]) if ports else "",
                          options=[(str(p), str(p)) for p in ports], check=None if ports else check_port,
                          hint="" if ports else "the port it listens on"),
                  F.Field("local", "Local port", check=lambda t: check_port(t) if t else "",
                          hint="empty: the same, or the next free one")]
        form = F.Form(f"Port-forward to {what}", fields, ok="Forward",
                      intro=f"h9g runs ssh -N -L on this machine through {host}; :pf lists and stops forwards")
        if self.modal(scr, form) != "ok":
            return
        vals = form.values()
        try:
            remote = forward.port(vals["remote"])
            local = forward.port(vals["local"]) if vals["local"] else forward.free(remote)
            if local < 1024 and not vals["local"]:
                local = forward.free(1024)
            argv = forward.ssh_argv(target, local, to, remote)
        except forward.ForwardError as exc:
            self.message(str(exc), bad=True)
            return
        f = forward.Forward(host, what, local, to, remote, argv)
        self.wait(scr, "forwarding", f"127.0.0.1:{local} to {what}:{remote}", lambda: self.forwards.start(f) or True)
        if f.error or f.proc is None:
            self.forwards.stop(f)
            self.message(f"port-forward failed: {f.error or 'not started'}", bad=True)
        else:
            self.message(f"forwarding {f.url} -> {what}:{remote} (:pf lists them)")

    # -------------------------------------------------------------- :xray (xray.py)
    def xray_sync(self, v: View) -> None:
        """The tree's rows again, after a node opened, closed or loaded."""
        with self.lock:
            v.rows = xray.flat(v.tree)

    def xray_tree_key(self, v: View, key: int) -> bool:
        """→ or + opens the selected node, ← or - closes it (or goes up to
        its parent), * opens it and three levels under it, ^R loads it
        again. True when the key was one of these."""
        if key not in (curses.KEY_RIGHT, curses.KEY_LEFT, ord("+"), ord("-"), ord("*"), CTRL_R, curses.KEY_F5):
            return False
        rows = v.visible()
        n = rows[v.selected] if rows and 0 <= v.selected < len(rows) else None
        if n is None:
            return True
        done = lambda: self.xray_sync(v)   # noqa: E731
        if key in (curses.KEY_RIGHT, ord("+")):
            if not n.can_open:
                self.message(f"{n.name}: nothing inside it to show")
            xray.expand(self.env, n, self.guest_entry, done)
        elif key in (curses.KEY_LEFT, ord("-")):
            if n.open:
                n.open = False
            elif n.parent is not None and n.parent in rows:
                v.selected, v.selected_key = rows.index(n.parent), None
        elif key == ord("*"):
            xray.expand(self.env, n, self.guest_entry, done, deep=3)
        else:
            if n.can_open:
                xray.reload(self.env, n, self.guest_entry, done)
        self.xray_sync(v)
        return True

    def xray_act(self, scr, v: View, n: Optional["xray.Node"], key: int) -> None:
        """A node's keys: Enter opens or closes it (a row with nothing inside:
        describes it), d describes, o opens its own view (where all its keys
        are), l and s logs and shell, and a guest's power keys."""
        if n is None:
            return
        if key in ENTER and n.can_open:
            if n.open:
                n.open = False
                self.xray_sync(v)
            else:
                xray.expand(self.env, n, self.guest_entry, lambda: self.xray_sync(v))
                self.xray_sync(v)
        elif key in ENTER + (ord("d"),):
            self.xray_describe(scr, n)
        elif key == ord("o"):
            self.xray_open(scr, n)
        elif key == ord("l") and n.kind in ("host", "guest"):
            self.push(self.logs(View("hosts"), n.host) if n.kind == "host" else self.logs(View("guests", n.host), n.guest))
        elif key == ord("s") and n.kind in ("host", "guest"):
            self.shell(n.host) if n.kind == "host" else self.shell(n.host, n.guest)
        elif key in POWER_KEYS and n.kind == "guest":
            self.power(scr, n.host, n.guest.ref, n.guest.name, POWER_KEYS[key])
        elif key in POWER_KEYS or key == ord("e"):
            self.message("o opens its own view, where its keys are", bad=False)

    def xray_table(self, n: "xray.Node") -> View:
        tv = View(n.res.view, n.host, res=n.res)
        tv.ctx = n.ctx
        return tv

    def xray_describe(self, scr, n: "xray.Node") -> None:
        if n.kind == "host":
            self.push(self.describe(View("hosts"), n.host))
        elif n.kind == "guest":
            self.push(self.describe(View("guests", n.host), n.guest))
        elif n.kind == "row":
            self.res3_key(scr, self.xray_table(n), Res(list(n.fields)), ord("d"))
        else:
            self.message(f"{n.name}: Enter opens it, o opens its own view")

    def xray_open(self, scr, n: "xray.Node") -> None:
        """o: the node's own view, as the rest of the live view has it."""
        if n.kind == "host":
            self.push(View("guests", n.host) if n.host.has_guests else self.describe(View("hosts"), n.host))
        elif n.kind == "guest" and n.word:
            self.enter_ctx(scr, n.host, route.Context(n.host), n.word, guest=n.guest)
        elif n.kind == "guest":
            gv = View("guests", n.host)
            gv.selected_key = View.key_of(n.guest)
            self.push(gv)
        else:
            tv = self.xray_table(n.parent if n.kind == "row" and n.parent is not None else n)
            if n.kind == "row":
                tv.selected_key = View.key_of(Res(list(n.fields)))
            self.push(tv)

    # -------------------------------------------------------------- hotkeys (hotkeys.py)
    def hotkey(self, kind: str, key: int) -> Optional["hotkeys.Hotkey"]:
        return next((hk for hk in self.hot.get(kind, {}).values() if uires.key_code(hk.key) == key), None)

    def guest_kinds(self, host: Optional[H.Host]) -> set:
        """The resource kinds a host's guests come from (container, guest),
        for the guests table's hotkeys; remembered per host."""
        if host is None:
            return set()
        if "_guest_kinds" not in self.__dict__:
            self._guest_kinds = {}
        if host.name not in self._guest_kinds:
            try:
                self._guest_kinds[host.name] = {src.kind for src in route.guest_sources(self.env.root, host).values()}
            except (route.RouteError, OSError, ValueError):
                self._guest_kinds[host.name] = set()
        return self._guest_kinds[host.name]

    def guest_hotkey(self, scr, v: View, host: H.Host, g: H.Guest, key: int) -> None:
        """A hotkey on a guest: its source's action, on the guest, like any action."""
        found = self.v3_guest(host, g)
        hk = self.hotkey(found[0].kind, key) if found is not None else None
        if hk is None:
            return
        src, base = found
        action = hotkeys.action_of(hk, src.script, src.book)
        if action is None:
            self.message(f"hotkey {uires.key_label(hk.key)}: {hk.ref} isn't on {g.ref} (or the access rules deny it)",
                         bad=True)
        elif v.marks:
            self.message(f"{hk.ref}: a hotkey runs on one guest; clear the marks (Ctrl-Space) first", bad=True)
        else:
            self.play(scr, Target(host, g), Book(src.book, src.script), action.v3.name, base=base)

    def host_hotkey(self, scr, host: H.Host, key: int) -> None:
        """A hotkey on the hosts table: an action `on` the host."""
        hk = self.hotkey("host", key)
        if hk is None:
            return
        books = route.host_playbooks(self.env.root, host)
        found = next(((name, s, hotkeys.action_of(hk, s, name)) for name, s in books.items()
                      if getattr(s, "is_group", False) and hotkeys.action_of(hk, s, name) is not None), None)
        if found is None:
            self.message(f"hotkey {uires.key_label(hk.key)}: {hk.ref} isn't one of {host.name}'s actions "
                         "(or the access rules deny it)", bad=True)
            return
        name, script, action = found
        self.play(scr, Target(host), Book(name, script), action.v3.name)

    def view_hot_kinds(self, v) -> set:
        """The kinds whose hotkeys work in a view: host, a table's kind, a guests table's sources'."""
        if not isinstance(v, View):
            return set()
        if v.kind == "hosts":
            return {"host"}
        if v.res is not None:
            return {v.res.kind}
        if v.kind == "guests":
            return set().union(*[self.guest_kinds(h) for h in ([v.host] if not v.everywhere else self.stack[0].rows)])
        return set()

    def hotkey_hints(self, kinds) -> list:
        """The context's hints for its hotkeys: key, the action's label, red when it changes things."""
        out = []
        for kind in sorted(kinds):
            for hk in self.hot.get(kind, {}).values():
                out.append((uires.key_label(hk.key), hk.action, True))
        return out

    # -------------------------------------------------------------- the action menu
    def menu(self, scr, widget: Optional["F.ActionMenu"] = None) -> None:
        """`a`: every action for the selected row, a tab per playbook, with a filter. Enter
        runs one; d describes it (from its header) and h shows its --help,
        each in a pane. Leaving what an action opened, or cancelling it,
        brings the menu back as it was: its tab, row and filter."""
        if widget is None:
            v, row = self.table, self.selected()
            title, entries = self.entries(scr, v, row)
            if self.readonly:                        # --readonly: only what changes nothing
                entries = [e for e in entries if not e.changes]
            if not entries:
                self.message("no actions here", bad=True)
                return
            kind = "inside" if getattr(v, "ctx", None) is not None else {"hosts": "host", "actions": "host",
                                                                         "guests": "guest"}.get(v.kind, "actions")
            widget = F.ActionMenu(title, M.arrange(entries, kind), M.matching)
            widget.gone = self.row_gone(v, row)
        while True:
            answer = self.modal(scr, widget)
            e = widget.picked
            if answer != "ok" or e is None:
                break
            if not self.run_from(e.run, lambda: self.menu(scr, widget)):
                return
        if answer == "colon":
            curses.ungetch(ord(":"))             # the table's own key, once this closed
        elif answer in ("describe", "help") and e is not None:
            where = widget.title.split(" on ", 1)[-1]
            if answer == "describe" or e.script is None:
                pane = TextPane("describe", e.id, capture=lambda: M.describe(e, where))
            else:
                call = (e.script.id, ["--help"], self.env.settings())
                pane = TextPane("describe", f"{e.id} --help", capture=lambda: colon_usage(self.capture_text(call)))
            pane.back = lambda: self.menu(scr, widget)
            self.push(pane)

    def row_gone(self, v: View, row) -> Callable[[], bool]:
        """Whether a menu's row has left its table (its action removed it):
        the menu then closes."""
        def name(r) -> str:
            return v.res.cell(r.fields, v.res.id_col) if v.res is not None else View.key_of(r)
        if row is None or v.kind == "actions":
            return lambda: False
        mine = name(row)
        return lambda: not v.loading and not v.error and all(name(r) != mine for r in v.rows)

    def host_domains(self, host: H.Host, scr=None) -> "Dict[str, List[M.Entry]]":
        """A host's playbook actions and tables by domain (uimenu.domain):
        the platform's first, then debug, then each other pack. Only those whose
        check says they apply (applies(); unknown: offered)."""
        target, root = Target(host), self.env.root
        books = route.listed_playbooks(root, host)
        out: Dict[str, List[M.Entry]] = {}
        for title, k in v3_kinds(host).items():
            out.setdefault(M.domain(k.script, host), []).append(
                M.Entry(title, f"{k.script.description or title} (a table)",
                        (lambda t: lambda: self.goto_host(host, t))(title), script=k.script, section=k.book))
        for n, s in books.items():
            if not self.applies(host, s):
                continue
            got = M.book_entries({n: s}, lambda name, a: self.run_book(scr, target, name, a), host=host)
            for e in got:
                e.key = e.key or {"shell": "s"}.get(e.id, "")
            out.setdefault(M.domain(s, host), []).extend(got)
        first = [M.native(host), M.DEBUG]
        return {d: out[d] for d in first + sorted(set(out) - set(first)) if d in out}

    def host_entries(self, scr, host: H.Host, more: list) -> Tuple[str, List["M.Entry"]]:
        """`a` on a host: the live view's own rows, then every playbook's
        actions (a tab each: M.arrange). What would be there twice isn't: the
        shell, and a table whose playbook has its name and lists it."""
        E, hv = M.Entry, self.stack[0]
        out = [E("describe", "OS, uptime, memory, disks", lambda: self.push(self.describe(hv, host)), key="d"),
               E("logs", "the system log, followed", lambda: self.push(self.logs(hv, host)), key="l"),
               E("shell", "a login shell on it, in a pane (Ctrl-] leaves the pane)", lambda: self.shell(host), key="s")]
        if host.has_guests:
            out.append(E("guests", "its guests", lambda: self.push(View("guests", host)), key="enter"))
        self.settle(scr, host, list(route.listed_playbooks(self.env.root, host).values()))   # their checks
        played = [e for es in self.host_domains(host, scr).values() for e in es]
        ids = {e.id for e in played}
        lists = {t: f"{k.book} {k.list_action}" for t, k in v3_kinds(host).items() if t == k.book}
        out += [e for e in played if e.section != "shell" and lists.get(e.id) not in ids]
        out.append(E("port-forward", "a port on it to one here (ssh -L on this machine)",
                     lambda: self.forward_start(scr, View("hosts"), host), key="^F"))
        out += [E("edit host", "its address, ssh port and user, platform, packs; or remove it",
                  lambda: self.host_edit(scr, "edit", host), True)] + more
        return f"actions on {host.name}", out

    def open_domain(self, scr, host: H.Host, domain: str) -> None:
        """A domain's actions as a view of their own: Enter runs one."""
        v = View("actions", host)
        v.domain = domain
        v.entries = lambda: [e for e in self.host_domains(host, scr).get(domain, [])
                             if not (self.readonly and e.changes)]
        self.push(v)

    def action_key(self, scr, v: View, row, key: int) -> None:
        """Keys on an actions view: Enter runs the action, d describes it, h
        shows its --help."""
        if row is None:
            return
        if key in ENTER:
            self.run_from(row.run, lambda: None)
        elif key == ord("d"):
            self.push(TextPane("describe", row.id, capture=lambda: M.describe(row, v.host.name)))
        elif key == ord("h") and row.script is not None:
            call = (row.script.id, ["--help"], self.env.settings())
            self.push(TextPane("describe", f"{row.id} --help", capture=lambda: colon_usage(self.capture_text(call))))

    def entries(self, scr, v: View, row) -> Tuple[str, List["M.Entry"]]:
        """The action menu's title and rows for the selected row."""
        E, root = M.Entry, self.env.root
        if v.kind == "actions" and v.ctx is not None:
            return f"actions in {Target(v.host, ctx=v.ctx).where}", self.ctx_entries(scr, v.host, v.ctx)
        if v.kind == "actions":
            return self.host_entries(scr, v.host, [])
        if v.kind == "runs":
            if row is None:
                return "actions on runs", []
            return f"actions on run {row.where} {row.title}", [
                E("its output", "when, where, the arguments, then what it printed",
                  lambda: self.act(scr, ord("d")), key="d"),
                E("run again", "the same action and arguments, through its plan and confirm again",
                  lambda: self.rerun(scr, row), True, "r")] + ([
                E("undo", f"roll {row.where} back to the safety snapshot taken first ({row.snapshot}), then remove it",
                  lambda: self.undo(scr, row), True, "u")] if row.snapshot else [])
        if v.kind == "packs":
            out = [E("add pack", "clone a pack, review it, trust a commit", lambda: self.pack_edit(scr, "add", None),
                     True, "n")]
            if row is not None:
                out = [E("describe", "its repository, commits and playbooks", lambda: self.act(scr, ord("d")), key="d"),
                       E("edit pack", "change its ref or URL, update, disable or enable it",
                         lambda: self.pack_edit(scr, "edit", row), True, "e"),
                       E("remove pack", "delete it and its trust", lambda: self.pack_edit(scr, "remove", row),
                         True, "^D")] + out
            return f"actions on pack {row.name}" if row is not None else "actions on packs", out
        if v.res is not None:
            k = v.res
            here = Target(v.host, ctx=v.ctx).where
            subject = f"{here}/{k.cell(row.fields, k.id_col)}" if row is not None else here
            out = []
            if row is not None and k.entry_word(row.fields):
                out.append(E("enter", "its context: what runs inside it",
                             lambda: self.res3_key(scr, v, row, ENTER[0]), key="enter"))
                out.append(E("open inside", "enter it and open its first view",
                             lambda: self.res3_key(scr, v, row, ord("o")), key="o"))
            if row is not None:
                out.append(E("describe", "this row" + (f" ({k.describe})" if k.describe else ""),
                             lambda: self.res3_key(scr, v, row, ord("d")), key="d"))
            if row is not None and "PORTS" in k.columns:
                out.append(E("port-forward", "one of its ports to one here (ssh -L on this machine)",
                             lambda: self.forward_start(scr, v, row), key="^F"))
            for s in k.actions():
                if row is None and k.on_row(s):
                    continue
                out.append(E(M.menu_name(s.v3.label or s.v3.name), s.v3.description or s.description,
                             (lambda a: lambda: self.res3_run(scr, v, row, a, ask_all=True))(s), s.v3.changes,
                             uires.key_label(s.v3.key) if s.v3.key else "", s))
            return f"actions on {subject}", out
        if v.kind == "hosts":
            add = E("add host", "a new host, or one from ~/.ssh/config", lambda: self.host_edit(scr, "add", None),
                    True, "n")
            if row is None:
                return "actions", [add]
            return self.host_entries(scr, row, [add])
        if v.kind == "guests" and v.marks:               # marked: what every marked guest has
            return f"actions on {len(v.marks)} marked guests", self.bulk_entries(scr, v)
        if row is None:
            return "", []
        host, g = self.host_of(v, row), row
        target = Target(host, g)
        v3 = self.v3_guest(host, g)
        if v3 is not None:                              # its source's actions: the verbs, then the rest
            src, base = v3
            allowed = {a: src.action(a) for _, a, _ in M.GUEST_VERBS if src.action(a)}
        else:
            allowed = {}
        out = []
        if self.guest_entry(host, g):
            out.append(E("enter", "its context: what runs inside it",
                         lambda: self.enter_ctx(scr, host, route.Context(host), g.ref, guest=g), key="enter"))
            out.append(E("open inside", "enter it and open its first view",
                         lambda: self.enter_ctx(scr, host, route.Context(host), g.ref, tables=True, guest=g),
                         key="o"))
        if self.forward_target(v, g, quiet=True) is not None:
            out.append(E("port-forward", "a port on it to one here (ssh -L on this machine, through the host)",
                         lambda: self.forward_start(scr, v, g), key="^F"))
        if self.ssh_entry(host, g):
            out.append(E("link ssh entry", "reach it through a Host of your ~/.ssh/config (or unlink it)",
                         lambda: self.link_ssh(scr, host, g), True))
        for verb, action, key in M.GUEST_VERBS:
            script = allowed.get(action)
            if script is None:
                continue
            out.append(E(verb, script.description or script.name,
                         (lambda a: lambda: self.guest_verb(scr, host, g, a))(action), not script.read_only,
                         uires.key_label(key), script,
                         section="power" if verb in M.POWER else ""))
            if action == "shell" and script.v3 is not None and \
                    any(i.name in M.SHELL_INPUTS for i in script.v3.inputs):
                out.append(E("shell as", "pick the shell and user; s uses them for this guest until h9g quits",
                             lambda: self.shell_as(scr, host, g), False, "", script))
        if v3 is not None:
            shown = {a for _, a, _ in M.GUEST_VERBS}              # the verbs above: the rest of its actions
            for name, a in src.script.allowed_actions().items():
                if a.v3 is None or a.v3.on != src.kind or a.v3.hidden or name in shown:
                    continue
                out.append(E(M.menu_name(a.v3.label or name), a.v3.description or a.description,
                             (lambda n: lambda: self.play(scr, target, Book(src.book, src.script), n, base=base,
                                                          ask_all=True))(name),
                             a.v3.changes, "", a))
            out += self.ref_entries(scr, host, g, src.kind, src.book)
        books = route.guest_playbooks(root, host, g.kind)
        self.settle(scr, host, list(books.values()), g)
        if self.guest_entry(host, g) and self.guest_probes(host, g, start=True) is None and scr is not None:
            def answered() -> None:                       # its probes: a few seconds at most, Esc skips
                end = time.time() + 6
                while self.guest_probes(host, g) is None and time.time() < end:
                    time.sleep(0.1)
            self.wait(scr, "checking", f"what runs inside {host.name}/{g.ref}", answered)
        books = {n: s for n, s in books.items() if self.inside_fits(host, g, s)}
        out += M.book_entries({n: s for n, s in books.items() if self.applies(host, s, g)},
                              lambda n, a: self.run_book(scr, target, n, a), host=host)
        return f"actions on {target.where}", out

    def ref_entries(self, scr, host: H.Host, g: H.Guest, kind: str, skip: str) -> List["M.Entry"]:
        """A guest's menu rows for the host's actions that name a guest of its
        kind (a required `ref` input `of` it, like snapshots create --guest):
        run on the host with that input given, the rest asked."""
        out: List["M.Entry"] = []
        for name, s in route.listed_playbooks(self.env.root, host).items():
            if name == skip or not getattr(s, "is_group", False) or getattr(s, "v3", None) is None:
                continue
            for an, a in s.allowed_actions().items():
                v = a.v3
                if v is None or v.hidden or (v.on and v.on != "host"):
                    continue
                ref = next((i for i in v.inputs if i.type == "ref" and i.of == kind and i.required), None)
                if ref is None:
                    continue
                run = (lambda n, sc, an_, flag: lambda: self.play(scr, Target(host), Book(n, sc), an_,
                                                                   base=[flag, g.id], ask_all=True))(name, s, an, ref.flag)
                out.append(M.Entry(M.menu_name(v.label) if v.label else f"{name} {an}", v.description or a.description, run, v.changes,
                                   script=a, words=list(s.tags) + list(a.tags)))
        return out

    # ------------------------------------------- does a playbook apply here (`check`)
    CHECK_FOR = 300.0   # seconds a check's answer is kept

    def applies(self, host: H.Host, script, guest: Optional[H.Guest] = None) -> bool:
        """Whether a v3 playbook with a `check` action applies to the host (or
        guest): its last answer, else True while the check runs (started
        here, in the background, at most once at a time)."""
        m = getattr(script, "v3", None)
        if m is None or not getattr(script, "is_group", False) or not getattr(m, "check", ""):
            return True
        key = (host.name, guest.ref if guest else "", script.id)
        with self.check_lock:
            got = self.checks.get(key)
            if got is not None and time.time() - got[0] < self.CHECK_FOR:
                return got[1]
            if key in self.checking:
                return True if got is None else got[1]
            self.checking.add(key)
        args = ["--action", m.check]
        if guest is not None:
            args = route.guest_args(host, guest.id, script) + args

        def run() -> None:
            try:
                rc, _, _ = self.env.capture(script.id, args, host.settings(self.env.settings()))
            except Exception:                        # noqa: BLE001 - a check that can't run says no
                rc = 1
            with self.check_lock:
                self.checks[key] = (time.time(), rc == 0)
                self.checking.discard(key)
        threading.Thread(target=run, daemon=True).start()
        return True if got is None else got[1]

    def settle(self, scr, host: H.Host, scripts: list, guest: Optional[H.Guest] = None) -> None:
        """Before a menu: start the checks of these playbooks and wait (a few
        seconds at most, Esc skips) for those not answered yet."""
        for s in scripts:
            self.applies(host, s, guest)
        where = host.name if guest is None else f"{host.name}/{guest.ref}"
        ref = guest.ref if guest else ""

        def mine() -> list:
            with self.check_lock:
                return [k for k in self.checking if k[0] == host.name and k[1] == ref]
        if not mine() or scr is None:
            return

        def wait() -> None:
            end = time.time() + 6
            while mine() and time.time() < end:
                time.sleep(0.1)
        self.wait(scr, "checking", f"which playbooks apply on {where}", wait)

    def run_book(self, scr, target: Target, name: str, action: str = "") -> None:
        """A host's (or guest's) playbook, by its name there: in popups, or,
        for a shell or raw arguments, in the terminal."""
        env, host = self.env, target.host
        books = route.guest_playbooks(env.root, host, target.guest.kind) if target.guest \
            else route.listed_playbooks(env.root, host)
        book = Book(name, books[name])
        if book.script.meta.get("kind", "").strip() == "shell":
            self.shell(host, target.guest)
        elif playform.spec(book.script).runs_inside:
            self.play(scr, target, book, action or None)
        elif target.guest:
            call = route.guest_playbook_call(env, host, target.guest, name)
            self.outside(scr, lambda: env.run(*call))
        else:
            self.outside(scr, lambda: route.run_host_action(env, host, name, [action] if action else []))

    def guest_update(self, scr, host: H.Host, g: H.Guest) -> None:
        """U on a guest: its `update` action (a v3 source's, or the old
        guests group's, Unraid containers): a form asks whether to restart
        it on the new image, then the plan."""
        v3 = self.v3_guest(host, g)
        if v3 is not None:
            src, base = v3
            if src.action("update") is None:
                self.message(f"{H.KIND_LABEL.get(g.kind, g.kind)} guests here have no update action", bad=True)
                return
            self.play(scr, Target(host, g), Book(src.book, src.script), "update", base=base)
            return
        self.message(f"{H.KIND_LABEL.get(g.kind, g.kind)} guests here have no update action", bad=True)

    def guest_edit(self, scr, host: H.Host, g: H.Guest) -> None:
        """e on a guest: the edit guest verb (guests/edit, or a v3 source's
        edit) in popups, its form starting from the guest's values (STANDARD.md §7.8)."""
        v3 = self.v3_guest(host, g)
        if v3 is not None:
            src, base = v3
            if src.action("edit") is None:
                self.message(f"{H.KIND_LABEL.get(g.kind, g.kind)} guests here have no edit action", bad=True)
                return
            self.play(scr, Target(host, g), Book(src.book, src.script), "edit", base=base)
            return
        self.message(f"{host.name} has no playbook for its {H.KIND_LABEL.get(g.kind, g.kind)} guests", bad=True)

    def v3_guest(self, host: H.Host, g: H.Guest):
        """(source, row arguments) when the guest's kind comes from a v3 resource."""
        try:
            return route.v3_guest_base(self.env, host, g.ref)
        except route.RouteError:
            return None

    def guest_verb(self, scr, host: H.Host, g: H.Guest, action: str) -> None:
        """A guest verb picked in the action menu (or `:`), the same as its key."""
        if action == "info":
            self.push(self.describe(self.table, g))
        elif action == "logs":
            self.push(self.logs_marked(self.table) if self.table.marks else self.logs(self.table, g))
        elif action == "shell":
            self.shell(host, g)
        elif action == "attach":
            self.attach(host, g)
        elif action == "edit":
            self.guest_edit(scr, host, g)
        elif action == "update":
            self.guest_update(scr, host, g)
        else:
            self.power(scr, host, g.ref, g.name, action)

    def power(self, scr, host: H.Host, ref: str, name: str, verb: str) -> None:
        """A guest power verb in popups: y/n (a v3 action: its plan), then
        the run with --yes, its output in a pane."""
        env = self.env
        try:
            script_id, args, settings = route.guest_power_call(env, host, ref, verb)
        except route.RouteError as exc:
            self.message(str(exc), bad=True)
            return
        where = f"{host.name}/{name}"
        found = route.v3_guest(env, host, ref)
        if found is not None:
            src = found[0]
            if self.readonly:
                self.refuse_readonly(f"{verb} {where}")
                return
            if not self.plan_confirm(scr, f"{verb}", where, Book(src.book, src.script), args, settings):
                return
        elif self.modal(scr, F.Confirm(f"{verb} {where}", [f"{verb} {where}"], ok=verb.capitalize(),
                                       heading="It will:")) != "ok":
            self.message("cancelled: nothing changed")
            return
        if found is not None and found[0].script.id == script_id:     # kept in the runs history
            pane = self.play_output(verb, where, Book(found[0].book, found[0].script), args + ["--yes"], settings,
                                    stream=True, target=Target(host))
            pane.on_close = lambda: self.load_async(self.table)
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
        answer = self._modal(scr, widget)
        self.gave_up = answer == "cancel"
        return answer

    def _modal(self, scr, widget) -> str:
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
                    if getattr(widget, "gone", None) is not None and widget.gone():
                        return "cancel"           # the action menu: its row was removed
                    continue                      # timeout: redraw (the table may have reloaded)
                except KeyboardInterrupt:
                    return "cancel"
                if ch == "\x0c":
                    scr.clear()
                    continue
                if ch == curses.KEY_MOUSE:
                    answer = None
                    for kind, what, extra in self.mouse_events():
                        if kind == "wheel":
                            answer = widget.key(curses.KEY_DOWN if what > 0 else curses.KEY_UP)
                        else:
                            answer = widget.click(what, extra)
                        if answer:
                            break
                else:
                    answer = widget.key(ch)
                if answer:
                    return answer
        finally:
            self.popup = None
            curses.curs_set(0)

    def ask_plan(self, scr, form: "F.Form", make, links: Optional[Dict[str, Callable[[], None]]] = None) -> None:
        """Show form until make(values) gives a hostedit.Plan (its errors show
        in the form), then the changes in a Confirm, then write. `links`: a
        link field's own step instead (the edit form's Remove host)."""
        while True:
            answer = self.modal(scr, form)
            if answer and answer.startswith("link:") and links and answer[5:] in links:
                links[answer[5:]]()
                return
            if answer != "ok":
                self.message("cancelled: nothing written")
                return
            try:
                plan = make(form.values())
                break
            except ERRORS as exc:
                form.error = str(exc)
        self.confirm_plan(scr, plan)

    def refuse_readonly(self, what: str) -> bool:
        """True (and says so) in a --readonly session."""
        if self.readonly:
            self.message(f"{what}: this is a --readonly session", bad=True)
        return self.readonly

    def confirm_plan(self, scr, plan) -> None:
        if self.refuse_readonly(plan.title):
            return
        if plan.empty:
            self.message(f"{plan.title}: nothing to change")
            return
        where = paths.shown(paths.user_file(self.env.root, "local.env"), self.env.root)
        if self.modal(scr, F.Confirm(plan.title, plan.lines(), plan.notes, heading=f"Changes to {where}:")) != "ok":
            self.message("cancelled: nothing written")
            return
        hostedit.write(plan)
        self.message(f"{plan.title}: wrote {where}")
        self.load_async(self.stack[0])

    def settings(self, scr) -> None:
        """`,` / :settings: the live view's own settings (prefs.py) in a popup,
        then the change to config.json in a Confirm; Write saves it and the
        view uses it at once. Its Packs and Playbook order rows open those;
        a change made above them is offered for writing first."""
        p = self.prefs = prefs.load()
        order = p["playbook_order"]
        form = F.Form("Settings", [
            F.Field("refresh", "Refresh (seconds)", value=str(self.refresh), check=prefs.check_refresh,
                    hint=f"how often tables reload (a host can have its own: e on it), {prefs.REFRESH_MIN}-{prefs.REFRESH_MAX} "
                         f"(default {prefs.REFRESH_DEFAULT})"),
            F.Field("logs_full", "Logs in full view", "toggle", bool(p["logs_full"]),
                    hint="log panes open without the frame (f toggles it)"),
            F.Field("mouse", "Mouse", "toggle", bool(p["mouse"]), hint="clicks and the wheel; off: the terminal's own"),
            F.Field("packs", "Packs", "link", self.packs_summary(),
                    hint="playbook packs: add, change ref/URL, enable, remove"),
            F.Field("order", "Playbook order", "link", f"custom: {len(order)} moved" if order else "default",
                    hint="the order of the action menu and help"),
            F.Field("sort", "Sort by", "choice", p["sort"],
                    [("", "as listed")] + [(c, c.lower()) for c in prefs.SORT_COLUMNS],
                    hint="tables with this column start sorted by it; a header click still sorts one"),
            F.Field("sort_reverse", "Sort reversed", "toggle", bool(p["sort_reverse"]),
                    hint="the default sort, largest or last first"),
            F.Field("watches", "Watches", "toggle", bool(p["watches"]),
                    hint="run every host's health checks in the background (:checks); from the next start"),
            F.Field("readonly", "Read-only", "toggle", bool(p["readonly"]),
                    hint="every session read-only, like --readonly: nothing that changes things; from the next start"),
            F.Field("skin", "Skin", "choice", self.skin.name, [(n, n) for n in skins.names()],
                    hint=f"the colours; yours: {paths.shown(skins.folder())}/NAME.json", preview=self.preview_skin),
            F.Field("columns", "Columns", "link", f"{len(p['columns'])} table(s) custom" if p["columns"] else "default",
                    hint="a table's columns: their order, shown, wide-only (^W) or hidden"),
            F.Field("tags", "Tag order", "link", " ".join(f"{i + 1}:{t}" for i, t in enumerate(self.tags()[:9])) or "no tags",
                    hint="1-9 go to the hosts with the first nine tags; a host's tags: e on it"),
            F.Field("events", "Live events", "toggle", bool(p["events"]),
                    hint="follow docker's and Proxmox's events while their views are open: what changed reloads at once"),
        ] + ([F.Field("files", "Your files", "link", f"{len(paths.legacy_files(self.env.root))} in the checkout",
                      hint="move them to the config and data folders")]
             if paths.legacy_files(self.env.root) and not os.environ.get("H9G_NO_MIGRATE") else []), intro=f"saved in {prefs.shown_path()}")
        while True:
            answer = self.modal(scr, form)
            if answer == "cancel":
                self.preview_skin(self.skin.name)
                self.message("cancelled: nothing written")
                return
            got = form.values()
            changes = {k: got[k] for k in ("logs_full", "mouse", "sort", "sort_reverse", "watches", "readonly",
                                            "skin", "events")}
            if str(got["refresh"]).strip() != str(self.refresh):
                changes["refresh"] = str(got["refresh"]).strip()
            try:
                plan = prefs.plan("Settings", **changes)
            except ERRORS as exc:
                form.error = str(exc)
                continue
            break
        if not plan.empty:
            if self.modal(scr, F.Confirm(plan.title, plan.lines(), plan.notes,
                                         heading=f"Changes to {prefs.shown_path()}:")) != "ok":
                self.preview_skin(self.skin.name)
                self.message("cancelled: nothing written")
                return
            prefs.write(plan)
            self.prefs = prefs.load()
            if "refresh" in plan.sets:
                self.refresh = self.prefs["refresh"]
            self.use_sort()
            self.skin = skins.load(self.prefs["skin"])
            self.preview_skin(self.skin.name)
            self.message(f"settings: wrote {prefs.shown_path()}")
        elif answer == "ok":
            self.message("settings: nothing to change")
        if answer == "link:packs":
            self.goto_packs()
        elif answer == "link:order":
            self.reorder(scr)
        elif answer == "link:columns":
            self.column_views(scr)
        elif answer == "link:tags":
            self.tag_order(scr)
        elif answer == "link:files":
            self.offer_files(scr, asked=True)

    def use_sort(self) -> None:
        """The settings' default sort and column views for every table
        (DEFAULT_SORT, COLUMN_VIEWS)."""
        global DEFAULT_SORT, COLUMN_VIEWS
        DEFAULT_SORT = (str(self.prefs["sort"] or ""), bool(self.prefs["sort_reverse"]))
        COLUMN_VIEWS = dict(self.prefs["columns"])

    def preview_skin(self, name: str) -> None:
        """Paint with a skin now (Settings' Skin list, as it moves). Outside
        curses (the tests' App), nothing to paint."""
        try:
            D.T.init(self.skin if name == self.skin.name else skins.load(name))
        except curses.error:
            pass

    def column_kinds(self) -> Dict[str, "uires.Kind"]:
        """Every resource table there is (the core's and trusted packs'),
        by column_key, for Settings → Columns."""
        out: Dict[str, uires.Kind] = {}
        scripts, _ = discovery.discover_all(self.env.root)
        for s in scripts:
            m = getattr(s, "v3", None)
            if m is None or not getattr(s, "is_group", False) or s.denied:
                continue
            for kind, r in m.resources.items():
                k = uires.Kind(r.title, kind, s.name, s, list(r.columns), r.id, r.list, r.describe)
                out[column_key(k)] = k
        return out

    def column_views(self, scr, key: str = "") -> None:
        """Settings → Columns, or :columns (on a resource table: its own): pick
        a table, then its columns in a Reorder popup (J/K order, Space shown →
        wide → hidden; the id column always shows). Save shows the change to
        config.json in a Confirm; Write saves it and every such table uses it."""
        kinds = self.column_kinds()
        if not kinds:
            self.message("no resource tables: the core's and your packs' playbooks have none", bad=True)
            return
        if key not in kinds:
            options = [(k, f"{v.view} ({v.script.id})" + (" · custom" if k in self.prefs["columns"] else ""))
                       for k, v in kinds.items()]
            pick = F.Pick("Columns of which table?", options, options[0][0], filtering=len(options) > 8)
            if self.modal(scr, pick) != "ok":
                return
            key = pick.value
        k = kinds[key]
        now, default = column_layout(k), column_layout(k, [])
        label = {c: ("names the rows: always shown" if c == k.id_col else
                     "wide in the playbook" if c in k.resource.wide else "") for c in k.columns}
        widget = F.Reorder(f"Columns: {k.view} ({k.script.id})", [(k.columns[i], label[k.columns[i]]) for i, _ in now],
                           [k.columns[i] for i, _ in default], states={k.columns[i]: st for i, st in now},
                           cycle=("shown", "wide", "hidden"), default_states={k.columns[i]: st for i, st in default},
                           locked=[k.id_col])
        if self.modal(scr, widget) != "ok":
            self.message("cancelled: nothing written")
            return
        layout = [(k.columns.index(c), widget.states.get(c, "shown")) for c in widget.value]
        views = dict(self.prefs["columns"])
        entries = column_entries(k, layout)
        if entries:
            views[key] = entries
        else:
            views.pop(key, None)
        try:
            plan = prefs.plan(f"Columns: {k.view}", columns=views)
        except ERRORS as exc:
            self.message(str(exc), bad=True)
            return
        if plan.empty:
            self.message(f"columns of {k.view}: nothing to change")
            return
        shown = ", ".join(entries) or "(the playbook's own)"
        if self.modal(scr, F.Confirm(plan.title, [f"{key}: {shown}"],
                                     ["Columns it doesn't name keep the playbook's order and state, after them."],
                                     heading=f"Changes to {prefs.shown_path()}:")) != "ok":
            self.message("cancelled: nothing written")
            return
        prefs.write(plan)
        self.prefs = prefs.load()
        self.use_sort()
        self.message(f"columns of {k.view}: wrote {prefs.shown_path()}")

    def packs_summary(self) -> str:
        """"4 trusted · 1 disabled": the packs by state."""
        try:
            infos = packedit.list_packs(self.env.root)
        except ERRORS as exc:
            return str(exc)
        counts: Dict[str, int] = {}
        for i in infos:
            counts[i.state] = counts.get(i.state, 0) + 1
        return " · ".join(f"{n} {s}" for s, n in sorted(counts.items(), key=lambda x: (x[0] != "trusted", x[0]))) \
            or "none"

    # -------------------------------------------------------------- tags
    def tags(self) -> List[str]:
        """Every host's tags in the Tag order setting's order (1-9: the first
        nine), from the hosts table's rows (drawn on every redraw: no file read)."""
        rows = self.stack[0].rows if self.stack and self.stack[0].kind == "hosts" else []
        return H.all_tags([h for h in rows if isinstance(h, H.Host)], self.prefs["tag_order"])

    def tag_hints(self) -> list:
        """The hosts' header: `<1> prod <2> lab`, the tag in view marked."""
        now = self.stack[0].tag if self.stack else ""
        return [(str(i + 1), t + (f" {D.G['ok']}" if t == now else ""), False) for i, t in enumerate(self.tags()[:9])]

    def pick_tag(self, n: int) -> None:
        """1-9: the hosts with the nth tag (again: every host). On every
        host's guests (0) it stays there, those hosts' guests only."""
        tags = self.tags()
        if n >= len(tags):
            self.message(f"no tag {n + 1}: " + (f"there are {len(tags)} ({', '.join(tags)})" if tags else
                                                 "a host's tags are a field of its form (e on it)"), bad=True)
            return
        v = self.table
        if not (v.kind == "guests" and v.everywhere):
            while len(self.stack) > 1:
                self.pop()
            v = self.table
        self.use_tag("" if v.tag == tags[n] else tags[n], v)

    def use_tag(self, tag: str, v: Optional["View"] = None) -> None:
        v = v or self.stack[0]
        v.tag, v.tag_hosts = tag, {h.name for h in self.stack[0].rows if isinstance(h, H.Host) and tag in h.tags}
        v.selected, v.selected_key = 0, None
        if tag:
            self.message(f"tag {tag}: {len(v.tag_hosts)} host(s) (again, or :hosts: every host)")
        elif v.kind == "hosts" or v.everywhere:
            self.message("every host")

    def tag_order(self, scr) -> None:
        """Settings → Tag order: the tags in a Reorder popup; 1-9 follow it."""
        have = sorted(self.tags())
        if not have:
            self.message("no tags yet: a host's tags are a field of its form (e on it)", bad=True)
            return
        hosts = [h for h in self.stack[0].rows if isinstance(h, H.Host)]
        widget = F.Reorder("Tag order", [(t, f"{len([h for h in hosts if t in h.tags])} host(s)") for t in self.tags()],
                           have)
        if self.modal(scr, widget) != "ok":
            self.message("cancelled: nothing written")
            return
        try:
            plan = prefs.plan("Tag order", tag_order=prefs.needed_order(widget.value, have))
        except ERRORS as exc:
            self.message(str(exc), bad=True)
            return
        if plan.empty:
            self.message("tag order: nothing to change")
            return
        if self.modal(scr, F.Confirm(plan.title, plan.lines(), ["1-9 go to the first nine; other tags follow, "
                                                                "alphabetically."],
                                     heading=f"Changes to {prefs.shown_path()}:")) != "ok":
            self.message("cancelled: nothing written")
            return
        prefs.write(plan)
        self.prefs = prefs.load()
        self.message(f"tag order: wrote {prefs.shown_path()}")

    def switch_host(self, scr) -> None:
        """Ctrl-G: the hosts in a list (/ filters by name, platform or tag);
        the one picked opens in the same kind of view where it has one (pve ›
        containers -> nas › containers), else its guests or describe."""
        hosts = H.all_hosts(self.env.settings())
        if not hosts:
            self.message("no hosts yet: n on the hosts table adds one", bad=True)
            return
        v = self.table
        here = self.here()
        word = "guests" if v.kind == "guests" and not v.everywhere else \
            v.res.view if v.res is not None and v.ctx is None else v.domain if v.kind == "actions" else ""
        w = max(len(h.name) for h in hosts) + 2
        options = [(h.name, f"{h.name.ljust(w)}{h.platform:<9} {','.join(h.tags)}") for h in hosts]
        pick = F.Pick(f"Switch host{' (' + word + ')' if word else ''}", options, here.name if here else "",
                      intro="/ filters: a name, platform or tag", filtering=True)
        if self.modal(scr, pick) != "ok" or not pick.value:
            return
        host = H.find(hosts, pick.value)
        if host is None:
            return
        if word and (word == "guests" and host.has_guests or word in v3_kinds(host) or word in domain_words(host)):
            self.goto_host(host, word, scr)
        else:
            if word:
                self.message(f"{host.name} has no {word}")
            self.goto_host(host, "guests" if host.has_guests else "describe", scr)

    def alias_rows(self, host: Optional[H.Host]) -> List[Alias]:
        """Ctrl-A: every `:` word that goes somewhere here, with its other
        names (a playbook's `aliases`, a resource's kind) and its key."""
        out = [Alias("hosts", "", "", "every host", "hosts"),
               Alias("all guests", "", "0", "every host's guests (on the hosts table)", "hosts"),
               Alias("packs", "", "", "the packs: trust, update, remove", "packs"),
               Alias("runs", "", "", "the actions you ran; r runs one again", "runs"),
               Alias("xray", "", "", "everything in one tree: hosts, guests, what's inside them", "xray"),
               Alias("pulse", "", "", "every host at a glance: CPU, memory, disk, guests, checks", "pulse"),
               Alias("pf", "", "^F", "your port-forwards (^F on a host, guest or row with ports opens one)", "pf"),
               Alias("checks", "", "", "the watches' findings", "checks"),
               Alias("events", "", "", "every host's events as they come (docker, Proxmox tasks, the journal)", "events"),
               Alias("doctor", "", "", "what might keep h9g from working here", "doctor"),
               Alias("settings", "", ",", "the live view's own settings", "settings"),
               Alias("columns", "", "", "a table's columns: order, shown, wide-only, hidden (here: this table's)",
                     "columns"),
               Alias("switch host", "switch", "^G", "another host, in the same kind of view", "switch host"),
               Alias("aliases", "", "^A", "this list", "aliases"),
               Alias("help", "", "?", "every key", "help"),
               Alias("add host", "", "n", "a new host (on the hosts table)", "add host"),
               Alias("quit", "q, exit", "q", "leave h9g (asks)", "quit")]
        if host is None:
            return out
        here, kinds = host.name, v3_kinds(host)
        if host.has_guests:
            out.append(Alias("guests", "", "enter", f"{here}'s guests", f"{here} guests"))
        for title, k in kinds.items():
            other = [a for a in [k.kind] + list(getattr(k.script.v3, "aliases", []) or []) if a != title]
            out.append(Alias(title, ", ".join(dict.fromkeys(other)), "tab", f"{here}'s {title} table",
                             f"{here} {title}"))
        for d in domain_words(host):
            if d not in kinds:
                out.append(Alias(d, "", "a", f"{here}'s {d} actions", f"{here} {d}"))
        keys = {"describe": "d", "logs": "l", "shell": "s", "actions": "a"}
        for w in HOST_WORDS:
            if w not in ("checks", "doctor", "events"):
                out.append(Alias(w, "", keys.get(w, ""), f"{w} {here}", f"{here} {w}"))
        out += [Alias(f"{here} checks", "", "", f"{here}'s findings", f"{here} checks"),
                Alias(f"{here} events", "", "", f"{here}'s events as they come", f"{here} events"),
                Alias(f"{here} doctor", "", "", f"{here} step by step: address, DNS, port, ssh", f"{here} doctor")]
        return out

    def goto_runs(self) -> None:
        while len(self.stack) > 1:
            self.pop()
        self.push(View("runs"), sync=True)

    def rerun(self, scr, run: "runs.Run") -> None:
        """r on :runs: the same action with the same arguments, on the same
        host (or VM entered over ssh), through its plan and confirm again:
        --yes never carries over. One with a secret input can't."""
        if run.masked:
            self.message(f"{run.title} had a secret input: run it from its menu again (a)", bad=True)
            return
        host = H.find(H.all_hosts(self.env.settings()), run.host)
        if host is None:
            self.message(f"no host '{run.host}' any more", bad=True)
            return
        try:
            book = Book(run.book, runner.find_script(self.env.root, run.script))
        except runner.PrepareError as exc:
            self.message(str(exc), bad=True)
            return
        target = Target(host, ctx=route.Context(host, target=dict(run.target))) if run.target else Target(host)
        settings, args = target.settings(self.env), list(run.args)
        picked = self.picked(book, args)
        if picked is not None and picked.v3 is not None and picked.v3.changes:
            if self.readonly:
                self.refuse_readonly(run.title)
                return
            if not self.plan_confirm(scr, run.title, run.where, book, args, settings):
                return
            args.append("--yes")
        pane = self.play_output(run.title, run.where, book, args, settings, stream=True, target=target)
        pane.on_close = lambda: self.load_async(self.table)

    def goto_packs(self) -> None:
        while len(self.stack) > 1:
            self.pop()
        self.push(View("packs"), sync=True)

    def reorder(self, scr) -> None:
        """Settings → Playbook order: every playbook you can see, in the order
        they show now; Save shows the change, Write saves it (prefs.py)."""
        scripts, _ = discovery.discover_all(self.env.root)
        books = [s for s in scripts if not s.group and not s.hidden and not s.denied and prefs.ID_RE.match(s.id)]
        default = [s.id for s in books]
        desc = {s.id: s.description or s.name for s in books}
        now = prefs.ordered(default, self.prefs["playbook_order"])
        widget = F.Reorder("Playbook order", [(i, desc[i]) for i in now], default)
        if self.modal(scr, widget) != "ok":
            self.message("cancelled: nothing written")
            return
        try:
            plan = prefs.plan("Playbook order", playbook_order=prefs.needed_order(widget.value, default))
        except ERRORS as exc:
            self.message(str(exc), bad=True)
            return
        if plan.empty:
            self.message("playbook order: nothing to change")
            return
        if self.modal(scr, F.Confirm(plan.title, plan.lines(), ["Your list comes first; every other playbook "
                                                                "keeps its place after it."],
                                     heading=f"Changes to {prefs.shown_path()}:")) != "ok":
            self.message("cancelled: nothing written")
            return
        prefs.write(plan)
        self.prefs = prefs.load()
        self.message(f"playbook order: wrote {prefs.shown_path()}")

    def offer_files(self, scr, asked: bool = False) -> None:
        """Your files still in the checkout (config/local.env, the trust file,
        packs/...): moved to the config and data folders after a Confirm.
        Offered once at start (`asked`: from Settings, every time); until
        then they are read where they are. Then: the platform packs, if none
        is here (:packs offers them)."""
        root = self.env.root
        files = paths.legacy_files(root)
        marker = os.path.join(prefs.state_folder(), "move-asked")
        if files and not self.readonly and (asked or not (os.environ.get("H9G_NO_MIGRATE") or os.path.exists(marker))):
            try:
                os.makedirs(prefs.state_folder(), mode=0o700, exist_ok=True)
                open(marker, "w").close()
            except OSError:
                pass
            lines = [f"{paths.shown(f.legacy, root)}  ->  {paths.shown(f.new, root)}   ({f.name})" for f in files]
            notes = ["h9g keeps your hosts, settings, trust and packs outside its code now, so an update or a "
                     "reinstall never touches them.", "Cancel leaves them where they are (still read there); "
                     "Settings has this until they are moved."]
            if self.modal(scr, F.Confirm("Move your files", lines, notes, ok="Move",
                                         heading="It will move:")) == "ok":
                try:
                    done = paths.move_legacy(files)
                except OSError as exc:
                    self.message(f"move stopped: {exc}", bad=True)
                    return
                self.message(f"moved {len(done)}: " + "; ".join(done))
                _KINDS.clear()
                _DOMAINS.clear()
                self.load_async(self.table)
            elif asked:
                self.message("cancelled: nothing moved")
            return
        if not asked and not os.environ.get("H9G_NO_MIGRATE"):
            infos = packedit.list_packs(root)
            if infos and all(i.state in packedit.OFFERED for i in infos):
                self.message("no platform packs yet: :packs offers them (n adds one, after its review)")

    def offer_move(self, scr) -> None:
        """Once: an H9G_REFRESH in config/local.env (where the refresh rate
        used to be) is offered for config.json. Until it is moved it is
        still read; config/local.env is never changed."""
        old = prefs.legacy_refresh(self.env.root)
        if old is None:
            return
        prefs.legacy_asked()
        try:
            plan = prefs.plan("Move the refresh rate", refresh=old)
        except ERRORS as exc:
            self.message(str(exc), bad=True)
            return
        local = paths.shown(paths.user_file(self.env.root, "local.env"), self.env.root)
        notes = [f"{local} sets H9G_REFRESH={old}. The live view keeps its own settings in "
                 f"{prefs.shown_path()} now.", f"{local} is left as it is: remove the line yourself.",
                 "Cancel keeps reading it there; you won't be asked again."]
        if plan.empty or self.modal(scr, F.Confirm(plan.title, plan.lines(), notes,
                                                   heading=f"Changes to {prefs.shown_path()}:")) != "ok":
            return
        prefs.write(plan)
        self.prefs = prefs.load()
        self.message(f"refresh rate: wrote {prefs.shown_path()}")

    def host_edit(self, scr, verb: str, host: Optional[H.Host]) -> None:
        """n on the hosts table, or a host's "edit host" (its action menu,
        `:<host> edit host`): a popup asks, a second one shows the changes to
        config/local.env, and nothing is written without Write. Edit's popup
        has Remove host."""
        root = self.env.root

        def chosen_packs(v: dict) -> List[str]:          # the Pack toggles that are on
            return [k[5:] for k, on in v.items() if k.startswith("pack:") and on]
        names = hostedit.pack_names(root) if verb != "remove" else []
        by_platform: Dict[str, List[str]] = {}

        def platform_packs(platform: str) -> List[str]:  # the packs a platform gets, read once a form
            if platform not in by_platform:
                by_platform[platform] = hostedit.default_packs(root, H.Host("new", "NEW_HOST", platform, ""))
            return by_platform[platform]
        if verb in ("edit", "remove") and host is None:
            self.message("no host selected", bad=True)
            return
        platforms = [(p, f"{p}  {hostedit.PLATFORM_HELP[p]}") for p in H.PLATFORMS]
        if verb == "add":
            # ssh config Hosts: picking one fills in the rest (what `hosts import` does).
            # The file is ~/.ssh/config unless you type another; each one read once.
            default_file = os.environ.get("HOMELAB_SSH_CONFIG") or "~/.ssh/config"
            read: Dict[str, object] = {}

            def hosts_in(path: str):
                full = os.path.expanduser(path.strip())
                if full not in read:
                    read[full] = hostedit.ssh_choices(full) if os.path.isfile(full) else None
                return full, read[full]

            def host_options(choices) -> list:
                if choices is None:
                    return [("", "(no such file: type the host below)")]
                return [("", "(none: type it below)" if choices else "(no Hosts in it: type the host below)")] \
                    + [(n, f"{n}  {S._describe(choices[n])}") for n in choices]

            def follow(form: "F.Form", f: "F.Field") -> None:
                plat = form.field("platform")
                if f.key == "name" and not plat.touched:   # pve2 -> proxmox, until you pick one
                    plat.set_choice(hostedit.name_platform(f.value))
                if f.key in ("name", "platform", "ssh"):    # the platform's packs, until you pick some
                    on = platform_packs(plat.get())
                    for pf in pack_fields:
                        if not pf.touched:
                            pf.value = pf.key[5:] in on
                if f.key == "sshfile":                     # another file: its Hosts
                    pick = form.field("ssh")
                    pick.options, pick.index = host_options(hosts_in(f.value)[1]), 0
                if f.key == "ssh" and f.get():
                    alias = f.get()
                    full, choices = hosts_in(form.field("sshfile").value)
                    name, address = form.field("name"), form.field("address")
                    if not name.touched or not name.value:
                        name.value = alias.lower()
                    if not plat.touched:
                        plat.set_choice(hostedit.import_platform(root, alias))
                    if full == os.path.expanduser(default_file):   # ~/.ssh/config (HOMELAB_SSH_CONFIG: its stand-in)
                        address.value = alias          # ssh takes its HostName, port and user from there
                        form.field("port").value = form.field("user").value = ""
                    else:                              # ssh won't read another file: what it resolves to
                        r = (choices or {}).get(alias, {})
                        address.value = r.get("hostname", alias)
                        form.field("port").value = r.get("port", "") if r.get("port") != "22" else ""
                        form.field("user").value = r.get("user", "") if "user" in r.get("specific", "") else ""
            first = hosts_in(default_file)[1]
            pack_fields = [F.Field(f"pack:{n}", f"Pack {n}", "toggle", n in platform_packs("linux"),
                                   hint="its playbooks on this host: these follow the Platform until you change one")
                           for n in names]
            form = F.Form("Add host", [
                F.Field("sshfile", "ssh config file", value=default_file,
                        hint="where the Hosts below come from; type another path to read it"),
                F.Field("ssh", "From ssh config", "choice", "", host_options(first)),
                F.Field("name", "Name", check=lambda v: hostedit.check_name(root, v),
                        hint="what you call it: the hosts table, :NAME, and its settings (NAME_HOST)"),
                F.Field("address", "Address", check=hostedit.check_value, hint="hostname, IP or ssh config Host"),
                F.Field("port", "ssh port", check=hostedit.check_port, hint="empty: the platform's or ssh's default"),
                F.Field("user", "ssh user", check=hostedit.check_user, hint="empty: the platform's or ssh's default"),
                F.Field("tags", "Tags", check=lambda v: hostedit.check_tags(root, v),
                        hint="prod, lab: 1-9 and :hosts TAG show only the hosts with a tag"),
                F.Field("platform", "Platform", "choice", "linux", platforms),
            ] + pack_fields + [
                F.Field("refresh", "Refresh (seconds)", check=hostedit.check_refresh,
                        hint=f"how often its views reload; empty: the live view's ({self.refresh}s)"),
                F.Field("guest_of", "Guest of", check=H.check_guest_of,
                        hint="HOST:KIND/ID if it is a guest of another host (pve:vm/100): that guest's shell comes here"),
            ], ok="Next", on_change=follow,
                intro="pick a Host from an ssh config file to fill it in, or type it")
            self.ask_plan(scr, form, lambda v: hostedit.plan_add(
                root, v["name"], v["platform"], v["address"], v["port"], v["user"], v["refresh"],
                chosen_packs(v), v["guest_of"], v["tags"]))
        elif verb == "edit":
            now = hostedit.current(root, host.name)
            api_now, api_pre = now["api"], now["api_prefix"]
            api_hints = {   # STANDARD.md §16: where the token is, never the token
                "URL": "https://ADDRESS:8006 (Proxmox); empty: no API, ssh only",
                "TOKEN_FILE": "a file only you can read (chmod 600) with the token in it (Proxmox: USER@REALM!ID, = and its secret)",
                "TOKEN_ENV": "or: the name of an environment variable holding it",
                "PIN": "sha256//...: the server's key (https); :<host> doctor shows it to copy after you check it",
                "CA": "or: a CA file that signs its certificate, or system",
                "PLAIN": "allow plain http:// (its token crosses the network unencrypted)"}
            api_packs = hostedit.api_packs(root)
            api_fields = [] if not api_packs and not api_now["URL"] else [
                F.Field(f"api:{s}", label, "toggle", api_now[s] == "yes", hint=f"{api_pre}{s}: {api_hints[s]}")
                if s == "PLAIN" else
                F.Field(f"api:{s}", label, value=api_now[s], check=lambda v, s=s: hostedit.check_api(s, v),
                        hint=f"{api_pre}{s}: {api_hints[s]}"
                             + (f" (used by {', '.join(api_packs)})" if s == "URL" and api_packs else ""))
                for s, label in hostedit.API_FIELDS]
            form = F.Form(f"Edit host {host.name}", [
                F.Field("name", "Name", value=host.name,
                        check=lambda v: "" if v == host.name else hostedit.check_name(root, v),
                        hint="renaming moves its settings to the new name"),
                F.Field("address", "Address", value=now["address"], check=hostedit.check_value,
                        hint="hostname, IP or ssh config Host"),
                F.Field("port", "ssh port", value=now["port"], check=hostedit.check_port,
                        hint=f"{now['port_key']}; empty removes it"),
                F.Field("user", "ssh user", value=now["user"], check=hostedit.check_user,
                        hint=f"{now['user_key']}; empty removes it"),
                F.Field("tags", "Tags", value=now["tags"], check=lambda v: hostedit.check_tags(root, v),
                        hint=f"{now['tags_key']}: prod, lab: 1-9 and :hosts TAG show only the hosts with a tag"),
                F.Field("platform", "Platform", "choice", now["platform"], platforms),
            ] + [F.Field(f"pack:{n}", f"Pack {n}", "toggle", n in now["packs"],
                         hint=f"{now['packs_key']}: its playbooks on this host; the platform's packs: "
                              f"{', '.join(platform_packs(host.platform)) or 'none'}")
                 for n in names] + [
                F.Field("refresh", "Refresh (seconds)", value=now["refresh"], check=hostedit.check_refresh,
                        hint=f"{now['refresh_key']}: how often its views reload; empty: the live view's "
                             f"({self.refresh}s)"),
                F.Field("guest_of", "Guest of", value=now["guest_of"], check=H.check_guest_of,
                        hint=f"{now['guest_of_key']}: HOST:KIND/ID if it is a guest of another host (pve:vm/100): "
                             "that guest's shell comes here; empty removes it"),
            ] + api_fields + [F.Field("remove", "Remove host", "link", "its settings in your local.env",
                                            hint="asks again, and shows what it writes, before anything changes")],
                ok="Save", intro=f"{host.key}={host.value}")
            self.ask_plan(scr, form, lambda v: hostedit.plan_edit(
                root, host.name, v["platform"], v["address"], v["port"], v["user"], v["name"], v["refresh"],
                chosen_packs(v), v["guest_of"], v["tags"],
                api={k[4:]: ("yes" if v[k] is True else "" if v[k] is False else v[k]) for k in v if k.startswith("api:")}),
                links={"remove": lambda: self.host_remove(scr, [host])})
        elif verb == "remove":                            # `:<host> remove host`
            self.host_remove(scr, [host])

    def host_remove(self, scr, hosts: List[H.Host]) -> None:
        """Remove hosts (one, or the marked ones): their other settings asked
        about first, then every change in one Confirm."""
        root = self.env.root
        names = [h.name for h in hosts]
        rest: List[str] = []
        for n in names:
            rest += [k for k in hostedit.removal(root, n, going=names)["rest"] if k not in rest]
        purge = False
        title = f"Remove host {names[0]}" if len(names) == 1 else f"Remove {len(names)} hosts"
        if rest:
            form = F.Form(title, [F.Field("purge", "Also remove", "toggle", False, hint=", ".join(rest))],
                          ok="Next", intro=f"{'its' if len(names) == 1 else 'their'} other settings: {', '.join(rest)}")
            if self.modal(scr, form) != "ok":
                self.message("cancelled: nothing written")
                return
            purge = bool(form.values()["purge"])
        try:
            plan = hostedit.plan_remove_many(root, names, purge)
        except ERRORS as exc:
            self.message(str(exc), bad=True)
            return
        self.confirm_plan(scr, plan)                     # the reload unmarks the hosts it removed

    def pack_edit(self, scr, verb: str, info: Optional["packedit.Info"]) -> None:
        """n/e/X on the packs table: a form, then (after fetching) everything
        the change would trust in a Confirm; only Trust changes the pack.
        Cancel drops what was fetched."""
        root = self.env.root
        if verb in ("edit", "remove") and info is None:
            self.message("no pack selected", bad=True)
            return
        if verb in ("edit", "remove") and info.state in packedit.OFFERED:
            self.message(f"{info.name} isn't added yet: n adds it", bad=True)
            return
        if verb == "remove":
            self.confirm_pack(scr, packedit.plan_remove(root, info.name))
            return
        if verb == "add" and info is not None and info.state == "available":   # a platform pack, at its tested commit
            name, url, commit = info.name, info.url, info.commit
            self.confirm_pack_make(scr, f"Add pack {name}",
                                   lambda: packedit.plan_add(root, url, "", name, at=commit))
            return
        if verb == "add" and info is not None and info.state == "indexed":     # from a pack index: the normal add
            name, url, commit = info.name, info.url, info.commit
            self.confirm_pack_make(scr, f"Add pack {name} (from {info.index})",
                                   lambda: packedit.plan_add(root, url, "", name, at=commit))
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

    def confirm_pack_make(self, scr, title: str, make) -> None:
        """Fetch and review (in a Wait), then confirm_pack; a failure flashes."""
        try:
            plan = self.wait(scr, title, f"fetching and reading it{D.G['dots']}", make)
        except ERRORS as exc:
            self.message(f"{title}: {exc}", bad=True)
            return
        if plan is None:
            self.message("cancelled: nothing changed")
            return
        self.confirm_pack(scr, plan)

    def confirm_pack(self, scr, plan: "packedit.Plan") -> None:
        if self.refuse_readonly(plan.title):
            packedit.discard(plan)
            return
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

    def res3_key(self, scr, v: View, row: Optional["Res"], key: int) -> None:
        """Keys on a v3 resource view: Enter/d describe the row (its describe
        action, or the row itself); an action's `key` runs it (on the row
        when it is `on` the kind)."""
        k = v.res
        if key in ENTER + (ord("o"),) and row is not None and k.entry_word(row.fields):
            self.enter_ctx(scr, v.host, v.ctx or route.Context(v.host), k.entry_word(row.fields),
                           tables=key == ord("o"))
            return
        if key in ENTER + (ord("d"),):
            if row is None:
                return
            name = k.cell(row.fields, k.id_col)
            acts = k.script.allowed_actions()
            where = Target(v.host, ctx=v.ctx).where
            def before() -> str:                      # a guest's samples first, as of each (re)load
                got = HISTORY.lines((where, k.kind, name), ascii_only=ascii_only()) if k.resource.guests else []
                return "\n".join(got) + "\n\n" if got else ""
            if k.describe and k.describe in acts:
                call = (k.script.id, ["--action", k.describe] + k.row_args(row.fields) +
                        (v.ctx.args() if v.ctx else []), Target(v.host, ctx=v.ctx).settings(self.env))
                self.push(TextPane("describe", f"{where}/{name}",
                                   capture=lambda: before() + uires.kv_text(self.capture_text(call))))
            else:
                fields = list(row.fields)
                self.push(TextPane("describe", f"{where}/{name}",
                                   capture=lambda: before() + uires.row_text(k, fields)))
            return
        if key == ord("y"):
            if row is not None:
                self.view_res(v, row)
            return
        if k.resource.guests and row is not None:      # a guests table inside a context: the guest verbs' keys
            verb = next((act for _, act, gk in M.GUEST_VERBS if gk and uires.key_code(gk) == key), None)
            got = k.script.allowed_actions().get(verb) if verb else None
            if got is not None and k.on_row(got):
                self.res3_run(scr, v, row, got)
                return
        for s in k.actions():
            if s.v3.key and uires.key_code(s.v3.key) == key:
                if row is None and k.on_row(s):
                    self.message(f"{s.v3.label or s.v3.name}: no row selected", bad=True)
                    return
                self.res3_run(scr, v, row, s)
                return
        hk = self.hotkey(k.kind, key)
        if hk is not None:
            action = hotkeys.action_of(hk, k.script, k.book)
            if action is None:
                self.message(f"hotkey {uires.key_label(hk.key)}: {hk.ref} isn't on this table (or the access rules deny it)",
                             bad=True)
            elif row is None:
                self.message(f"{hk.ref}: no row selected", bad=True)
            else:
                self.res3_run(scr, v, row, action)

    @staticmethod
    def mark_id(v: View, row) -> str:
        """What marks a row: a resource row's id, a guest's key."""
        return v.res.cell(row.fields, v.res.id_col) if v.res is not None else View.key_of(row)

    def mark(self, v: View, row: Optional["Res"], clear: bool = False) -> None:
        """Space: mark or unmark the selected row, then move down. Ctrl-Space:
        clear every mark. An action with "marked" gets the marked rows (res3_run)."""
        shown = [self.mark_id(v, r) for r in v.visible()]
        if clear:
            self.message(f"cleared {len(v.marks)} mark(s)" if v.marks else "nothing is marked")
            v.marks.clear()
            return
        if row is None:
            return
        v.marks.symmetric_difference_update({self.mark_id(v, row)})
        v.selected = min(v.selected + 1, max(len(shown) - 1, 0))
        v.selected_key = None

    def res3_run(self, scr, v: View, row: Optional["Res"], action, ask_all: bool = False) -> None:
        """A v3 action from its resource view: its form, then (with changes)
        its plan and Apply; one `on` the kind gets the row. With rows marked,
        an action with "marked" gets their ids as that list input and goes
        straight to its plan (Apply runs it on exactly those)."""
        k = v.res
        if action.v3.marked and v.marks:
            shown = [k.cell(r.fields, k.id_col) for r in v.rows]
            ids = [i for i in shown if i in v.marks]
            args = ["--action", action.v3.name] + [w for i in ids for w in (f"--{action.v3.marked}", i)] + \
                (v.ctx.args() if v.ctx else [])
            book, where = Book(k.book, k.script), Target(v.host, ctx=v.ctx).where
            title, settings = f"{k.book} {action.v3.name}", Target(v.host, ctx=v.ctx).settings(self.env)
            if action.v3.changes:
                if self.readonly:
                    self.refuse_readonly(title)
                    return
                if not self.plan_confirm(scr, title, where, book, args, settings):
                    return
                args = args + ["--yes"]
                v.marks.clear()
            pane = self.play_output(title, where, book, args, settings, stream=True, target=Target(v.host, ctx=v.ctx))
            pane.on_close = lambda: self.load_async(v)
            return
        if v.marks and k.on_row(action):                  # every marked row, one plan and confirm
            self.bulk_rows(scr, v, action)
            return
        base = k.row_args(row.fields) if row is not None and k.on_row(action) else []
        self.play(scr, Target(v.host, ctx=v.ctx), Book(k.book, k.script), action.v3.name,
                  base=base + (v.ctx.args() if v.ctx else []), ask_all=ask_all)

    # ----------------------------------------------------- marked rows (bulk.py)
    def bulk_rows(self, scr, v: View, action) -> None:
        """An action on a resource's kind, on every marked row: its inputs
        asked once (the first row's form), then bulk()."""
        k, target = v.res, Target(v.host, ctx=v.ctx)
        rows = [r for r in v.rows if k.cell(r.fields, k.id_col) in v.marks]
        if not rows:
            return
        book, extra = Book(k.book, k.script), (v.ctx.args() if v.ctx else [])
        first = k.row_args(rows[0].fields) + extra
        asked = self.play_ask(scr, target, book, action.v3.name, base=first)
        if asked is None:
            return
        if asked.terminal or asked.edit:
            self.message(f"{asked.title}: one row at a time (Ctrl-Space clears the marks)", bad=True)
            return
        rest, settings = asked.args[len(first):], target.settings(self.env)
        secrets = sorted(playform.spec(book.script).secrets)
        jobs = [bulk.Job(k.cell(r.fields, k.id_col), f"{target.where}/{k.cell(r.fields, k.id_col)}", book.script.id,
                         k.row_args(r.fields) + extra + rest, settings, host=v.host.name, book=book.name,
                         secrets=secrets) for r in rows]
        self.bulk(scr, v, asked.title, jobs, changes=not asked.read_only and bool(action.v3.changes))

    def bulk_guests(self, scr, v: View, verb: str) -> None:
        """A guest verb on every marked guest (bulk())."""
        jobs, cant = [], []
        for g in v.rows:
            if View.key_of(g) not in v.marks:
                continue
            host = self.host_of(v, g)
            try:
                script_id, args, settings = route.guest_power_call(self.env, host, g.ref, verb)
            except route.RouteError as exc:
                cant.append(f"{host.name}/{g.name}: {exc}")
                continue
            found = route.v3_guest(self.env, host, g.ref)
            jobs.append(bulk.Job(View.key_of(g), f"{host.name}/{g.name}", script_id, args, settings,
                                 host=host.name, book=found[0].book if found else "guests"))
        if cant:
            self.message(f"{verb}: not on every marked guest ({cant[0]})", bad=True)
            return
        self.bulk(scr, v, verb, jobs, changes=True)

    def bulk(self, scr, v: View, title: str, jobs: List["bulk.Job"], changes: bool) -> None:
        """Marked rows (STANDARD.md §5.2): with changes, every row's plan
        (nothing changes) in one confirm, then the rows that have something
        to do run with --yes, a few at a time, in one pane; the failed ones
        stay marked. Read-only: they just run."""
        env = self.env
        if changes:
            if self.readonly:
                self.refuse_readonly(f"{title} on {len(jobs)} marked rows")
                return
            if self.wait(scr, f"{title} on {len(jobs)} marked rows", "Planning every row (nothing changes yet)...",
                         lambda: bulk.plan_all(jobs, env.capture) or True) is None:
                self.message("cancelled: nothing changed")
                return
            todo = [j for j in jobs if j.state == "apply"]
            if not todo:
                why = next((f"{j.name}: {j.state} {j.why}".strip() for j in jobs if j.state != "nothing"), "")
                self.message(f"{title}: nothing to change on the marked rows" + (f" ({why})" if why else ""),
                             bad=bool(why))
                return
            if self.modal(scr, F.Confirm(f"{title} on {len(jobs)} marked rows", bulk.plan_lines(jobs),
                                         ok=f"Apply to {len(todo)}",
                                         heading="The plan, row by row (each plans again right before applying):")) != "ok":
                self.message("cancelled: nothing changed")
                return
        else:
            todo = jobs
        yes = ["--yes"] if changes else []

        def done(j: "bulk.Job", code, lines) -> None:      # each row goes in the runs history
            shown = playform.masked(j.args, set(j.secrets))
            runs.save(runs.Run(runs.new_id(j.started or time.time()), j.started or time.time(), j.host, j.name,
                               j.book, j.script, title, shown, {}, shown != j.args, code,
                               max(0.0, time.time() - (j.started or time.time()))), "\n".join(lines) + "\n")

        def finished(failed: List[str]) -> None:
            with self.lock:
                v.marks = set(failed)
            self.load_async(v)
        if env.stream is None:
            self.message("this live view can't run marked rows", bad=True)
            return
        kept = changes and env.keep is not None and runs.enabled()

        def start(j: "bulk.Job"):
            if not kept:
                return env.stream(j.script, j.args + yes, j.settings)
            shown = playform.masked(j.args, set(j.secrets))
            return env.keep(runs.Run(runs.new_id(j.started), j.started, j.host, j.name, j.book, j.script, title,
                                     shown, {}, shown != j.args), [(j.script, j.args + yes, j.settings)])
        run = bulk.BulkRun(title, todo, start, None if kept else done, finished, kept=kept)
        if kept:
            self.bulks = [b for b in self.bulks if b.running] + [run]
        pane = TextPane("logs", f"{title} on {len(todo)} rows", start_stream=lambda: run)
        pane.keep_running = kept
        self.push(pane)

    def bulk_entries(self, scr, v: View) -> List["M.Entry"]:
        """The action menu with guests marked: only the verbs every marked
        guest has, each on all of them; and clearing the marks."""
        E = M.Entry
        marked = [g for g in v.rows if View.key_of(g) in v.marks]
        common = None
        for g in marked:
            got = self.v3_guest(self.host_of(v, g), g)
            have = {a for a in route.POWER if got is not None and got[0].action(a) is not None}
            common = have if common is None else common & have
        out = [E(f"{verb} {len(marked)} marked", f"{verb} every marked guest: one plan, one confirm",
                 (lambda vb: lambda: self.bulk_guests(scr, v, vb))(verb), True,
                 next((uires.key_label(k) for _, a, k in M.GUEST_VERBS if a == verb and k), ""))
               for verb in route.POWER if verb in (common or set())]
        return out + [E("clear marks", f"unmark the {len(marked)} marked guests",
                        lambda: self.mark(v, None, clear=True), key="^Space")]

    # ----------------------------------------------------- playbooks in popups
    def wait(self, scr, title: str, text: str, fn):
        """Run fn in a thread behind a Wait popup; None if Esc was pressed."""
        w = F.Wait(title, text, fn)
        if self.modal(scr, w) != "ok":
            return None
        if w.error is not None:
            raise w.error
        return w.result

    def play(self, scr, target: Target, book: Book, action: Optional[str] = None, subject: str = "",
             base: Optional[List[str]] = None, ask_all: bool = False) -> None:
        """A playbook in popups (STANDARD.md §5.1): answer its questions, Run it
        with --yes (the default action, read-only, runs as is). The action menu
        always gives `action`; without it a group asks for one.
        `subject` answers the action's first
        name question (the row a docker view key was pressed on); `base`
        replaces the guest's arguments (the guests group takes --kind and --vmid or
        --guest, not a @guests playbook's). A terminal action asks only its
        required inputs, every one with `ask_all` (a row of `a`)."""
        env = self.env
        asked = self.play_ask(scr, target, book, action, subject, base, ask_all)
        if asked is None:
            return
        settings = target.settings(env)
        if asked.terminal:                          # an editor: in a pane, the live view stays
            if env.terminal is None:
                self.outside(scr, lambda: env.run(book.script.id, asked.args, settings))
                self.load_async(self.table)
                return
            pane = TermPane(f"{asked.where} {asked.title}",
                            lambda rows, cols: env.terminal(book.script.id, asked.args, settings, rows, cols),
                            kind="terminal", keep_open=True)
            pane.on_close = lambda: self.load_async(self.table)
            self.push(pane)
            return
        title, where, args = asked.title, asked.where, asked.args
        picked = self.picked(book, args)
        if picked is not None and picked.v3 is not None and picked.v3.output == "rows" and not target.guest \
                and target.ctx is None:
            view = next((t for t, k in v3_kinds(target.host).items()
                         if k.script.id == book.script.id and k.list_action == picked.v3.name), None)
            if view is not None and not picked.v3.inputs:   # its table, not lines of text
                self.goto_host(target.host, view)
                return
        if self.readonly and (picked is None or not picked.read_only) and not (asked.follow or asked.read_only):
            self.refuse_readonly(title)
            return
        if asked.follow or asked.read_only:         # no y/n
            self.play_output(title, where, book, args, settings, stream=asked.follow, target=target)
            return
        if picked is not None and picked.v3 is not None and picked.v3.changes:   # v3: its plan, then Apply
            if not self.plan_confirm(scr, title, where, book, args, settings, target=target):
                return
        elif not asked.edit:                        # an edit's Save was the yes
            shown = [f"{book.name} {' '.join(playform.masked(args, playform.spec(book.script).secrets))}"]
            if self.modal(scr, F.Confirm(f"{title} on {where}", shown, ok="Run", heading="It will run:")) != "ok":
                self.message("cancelled: nothing changed")
                return
        pane = self.play_output(title, where, book, args + ["--yes"], settings, stream=True, target=target)
        pane.on_close = lambda: self.load_async(self.table)

    @staticmethod
    def picked(book: Book, args: List[str]):
        """The action a run of `book` with `args` is (discovery.pick_action), or None."""
        try:
            return discovery.pick_action(book.script, list(args))[0]
        except LookupError:
            return None

    def plan_confirm(self, scr, title: str, where: str, book: Book, args: List[str], settings,
                     target: Optional[Target] = None) -> bool:
        """A v3 action with changes: its plan phase (nothing changes), then
        the exact commands in a Confirm. True to apply; nothing to change, a
        refusal or a failure says so and returns False. With `target`, an
        action with "snapshot" on a guest that has a snapshots playbook gets
        a "Snapshot first" toggle (STANDARD.md §7.7 rule 3): ticked, the
        snapshot is taken before True (self.safety_taken), and its failure
        stops the run."""
        from . import protocol
        env = self.env
        self.safety_taken = None
        safety = self.safety_for(target, book, args) if target is not None else None
        snap_args: List[str] = []
        if safety is not None:
            name = time.strftime("h9g-auto-%Y%m%d-%H%M%S")
            snap_args = ["--action", "create", "--guest", safety.guest, "--name", name,
                         "--description", f"before {title} (h9g)"]

        def plans():
            got = env.capture(book.script.id, args + ["--h9g-phase", "plan"], settings)
            snap = env.capture(safety.script.id, snap_args + ["--h9g-phase", "plan"], safety.settings) \
                if safety is not None else None
            return got, snap
        both = self.wait(scr, f"{title} on {where}", "Planning (nothing changes yet)...", plans)
        if both is None:
            self.message("cancelled: nothing changed")
            return False
        got, snap = both
        rc, out, err = got
        plan = protocol.parse(out)
        if rc == 3:
            self.gave_up = True
            self.message(f"{title}: nothing to change" + (f" ({plan.logs[-1].strip()})" if plan.logs else ""))
            return False
        if rc != 0:
            why = (err.strip() or "\n".join(plan.logs).strip()).splitlines()
            self.message(f"{title}: {'refused' if rc == 2 else f'plan failed (exit {rc})'}: "
                         f"{why[-1] if why else ''}", bad=True)
            return False
        lines = [f"$ {c}" for c in plan.plan] or [line for line in plan.logs if line.strip()] or ["(no commands)"]
        notes = [line for line in plan.logs if line.strip()] if plan.plan else []
        toggle, first = "", []
        if snap is not None:
            sp = protocol.parse(snap[1])
            if snap[0] == 0 and sp.plan:
                toggle = f"Snapshot {safety.label} first ({snap_args[5]})"
                first = ["first, the safety snapshot:"] + [f"$ {c}" for c in sp.plan] + ["then:"]
            else:
                why = (snap[2].strip() or "\n".join(sp.logs).strip()).splitlines()
                notes.append(f"(no safety snapshot of {safety.label}: {why[-1] if why else f'exit {snap[0]}'})")
        box = F.Confirm(f"{title} on {where}", notes + lines, ok="Apply",
                        heading="The plan (it plans again right before applying):",
                        toggle=toggle, toggled=bool(toggle) and safety.mode == "always", toggle_lines=first)
        if self.modal(scr, box) != "ok":
            self.message("cancelled: nothing changed")
            return False
        if toggle and box.toggled:
            took = self.wait(scr, f"{title} on {where}", f"Taking a safety snapshot of {safety.label}...",
                             lambda: env.capture(safety.script.id, snap_args + ["--yes"], safety.settings))
            if took is None or took[0] != 0:
                why = ((took[2].strip() if took else "") or "stopped waiting").splitlines()
                self.message(f"{title}: the safety snapshot failed, so nothing else ran: {why[-1] if why else ''}",
                             bad=True)
                return False
            made = protocol.parse(took[1]).results.get("snapshot", "") or f"{safety.guest}@{snap_args[5]}"
            self.safety_taken = (made, safety.book)
        return True

    def safety_for(self, target: Target, book: Book, args: List[str]) -> Optional["Safety"]:
        """Where a safety snapshot can be taken before this run (STANDARD.md
        §7.7 rule 3): its action says "snapshot", it runs on a guest (a row,
        or a context entered from one) and the host has a snapshots playbook
        (a `snapshot` resource with create, rollback and remove) the access
        rules allow. None otherwise."""
        picked = self.picked(book, args)
        if picked is None or picked.v3 is None or not picked.v3.snapshot:
            return None
        host = target.host
        if target.guest is not None:
            kind, gid = target.guest.kind, target.guest.id
        elif target.ctx is not None and target.ctx.path:
            kind, gid = target.ctx.path[0]
        else:
            return None
        if kind not in H.GUEST_KINDS.get(host.platform, ()):
            return None
        for name, s in route.listed_playbooks(self.env.root, host).items():
            m = getattr(s, "v3", None)
            if m is None or not getattr(s, "is_group", False) or "snapshot" not in m.resources:
                continue
            if all(a in s.allowed_actions() for a in ("create", "rollback", "remove")):
                return Safety(name, s, gid, f"{kind}/{gid}", picked.v3.snapshot, Target(host).settings(self.env))
        return None

    def undo(self, scr, run: "runs.Run") -> None:
        """u on :runs: a run that took a safety snapshot first is undone by
        rolling its guest back to it, then removing it: both plans in one
        confirm, then a pane (STANDARD.md §7.7 rule 3)."""
        from . import protocol
        if not run.snapshot:
            self.message(f"{run.title}: nothing to undo (it took no safety snapshot first)")
            return
        if self.readonly:
            self.refuse_readonly(f"undo {run.title}")
            return
        host = H.find(H.all_hosts(self.env.settings()), run.host)
        book = route.listed_playbooks(self.env.root, host).get(run.snapshot_book) if host is not None else None
        if book is None:
            self.message(f"can't undo {run.title}: no {run.snapshot_book} playbook on '{run.host}' now", bad=True)
            return
        env, settings = self.env, Target(host).settings(self.env)
        back = ["--action", "rollback", "--h9g-target", run.snapshot]
        drop = ["--action", "remove", "--h9g-target", run.snapshot]
        title = f"undo {run.title}"
        got = self.wait(scr, f"{title} on {run.where}", "Planning (nothing changes yet)...",
                        lambda: (env.capture(book.id, back + ["--h9g-phase", "plan"], settings),
                                 env.capture(book.id, drop + ["--h9g-phase", "plan"], settings)))
        if got is None:
            self.message("cancelled: nothing changed")
            return
        (rc, out, err), (rc2, out2, _) = got
        if rc != 0:
            why = (err.strip() or out.strip()).splitlines()
            self.message(f"{title}: {'refused' if rc == 2 else f'plan failed (exit {rc})'}: {why[-1] if why else ''}",
                         bad=True)
            return
        p1, p2 = protocol.parse(out), protocol.parse(out2)
        lines = [l for l in p1.logs if l.strip()] + [f"$ {c}" for c in p1.plan]
        if rc2 == 0:
            lines += ["then remove the snapshot:"] + [f"$ {c}" for c in p2.plan]
        if self.modal(scr, F.Confirm(f"{title} on {run.where}", lines, ok="Apply",
                                     heading="The undo (it plans again right before applying):")) != "ok":
            self.message("cancelled: nothing changed")
            return

        now = time.time()
        if env.keep is not None and runs.enabled():        # in its own process: quitting doesn't cut it in half
            entry = runs.Run(runs.new_id(now), now, host.name, run.where, run.snapshot_book, book.id, title, back)
            calls = [(book.id, back + ["--yes"], settings)] + ([(book.id, drop + ["--yes"], settings)] if rc2 == 0 else [])
            pane = self.kept_pane(f"{run.where} {title}", lambda: env.keep(entry, calls))
            pane.on_close = lambda: self.load_async(self.table)
            return

        def both() -> str:
            now = time.time()
            rec = runs.Recorder(runs.Run(runs.new_id(now), now, host.name, run.where, run.snapshot_book, book.id,
                                         title, back))
            r1, o1, e1 = env.capture(book.id, back + ["--yes"], settings)
            text = o1 + e1
            if r1 == 0 and rc2 == 0:
                r2, o2, e2 = env.capture(book.id, drop + ["--yes"], settings)
                text += o2 + e2 + (f"\n[remove: exit {r2}]" if r2 else "")
            elif r1:
                text += f"\n[exit {r1}: the snapshot {run.snapshot} is kept]"
            rec.finish(r1, text)
            return text
        pane = TextPane("describe", f"{run.where} {title}", capture=both)
        self.push(pane)
        pane.on_close = lambda: self.load_async(self.table)

    def play_ask(self, scr, target: Target, book: Book, action: Optional[str] = None, subject: str = "",
                 base: Optional[List[str]] = None, ask_all: bool = False) -> Optional["Asked"]:
        """play's questions: the action (a list popup), then its form. Nothing
        runs. None when cancelled."""
        env, host, guest = self.env, target.host, target.guest
        sp = playform.spec(book.script)
        settings = target.settings(env)
        if base is None:
            base = route.guest_playbook_call(env, host, guest, book.name)[1] if guest else \
                target.ctx.args() if target.ctx is not None else []
        where = target.where
        choices = sp.actions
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
        questions = sp.questions(action, on_guest=bool(guest))
        given = {w[2:] for w in base if w.startswith("--") and not w.startswith("--h9g-")}
        questions = [(f, n) for f, n in questions if f.name not in given]   # base already answers these
        if action in sp.terminal:                  # the row it was asked on; its required inputs (all: ask_all)
            first = next((f for f, new in questions if f.kind == "text" and not new), None)
            row = [f"--{first.name}", subject] if subject and first is not None else []
            picked = self.picked(book, ["--action", action])
            need = {i.name for i in picked.v3.inputs if i.required} \
                if picked is not None and picked.v3 is not None else set()
            ask = [(f, n) for f, n in questions if (ask_all or f.name in need) and not (row and f is first)]
            values: Dict[str, object] = {}
            if ask:
                fields = self.play_fields(scr, sp, book, host, settings, base, ask, title)
                if fields is None:
                    return None
                form = F.Form(f"{title} on {where}", fields, ok="Open")
                if self.modal(scr, form) != "ok":
                    self.message("cancelled")
                    return None
                values = form.values()
            return Asked(action, values, base + playform.argv(action, values, sp.flags) + row, title, where,
                         terminal=True)
        answered: Dict[str, object] = {}
        if subject:
            first = next((f for f, _ in questions if f.kind == "text"), None)
            if first is not None:
                answered[first.name] = subject
                questions = [(f, n) for f, n in questions if f.name != first.name]
        edit = action in sp.values
        fields = self.play_fields(scr, sp, book, host, settings, base, questions, title, edit)
        if fields is None:
            return None
        intro = ""
        if edit:
            got = self.play_values(scr, sp, book, base, settings, action, answered, questions, fields, title, where)
            if got is None:
                return None
            fields, intro, where = got
        ok = "Save" if edit else "Next"           # an edit's form saves; others go on to Run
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

    def play_values(self, scr, sp, book: Book, base, settings, action: str, answered, questions, fields,
                    title: str, where: str):
        """@values (STANDARD.md §5.1): fill the form from what is there now,
        `--action ID --values`. A name picked from a list (the guest, from
        the host's playbooks) is asked first, on its own: the values are its.
        (fields, intro, where), or None when cancelled or it failed."""
        env = self.env
        act = book.script.actions.get(action) if book.script.is_group else None   # type: ignore[attr-defined]
        v3 = act.v3 if act is not None and act.v3 is not None else None
        if v3 is None or not v3.values:
            self.message(f"{title}: no values action to start the form from", bad=True)
            return None
        args = base + ["--action", v3.values]       # its `values` action, on the same row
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
        got = playform.v3_values(out, v3.inputs)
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
                if f.check is not None:               # what is there now is never refused unchanged
                    f.check = (lambda t, c=f.check, was=f.value: "" if t == was else c(t))
        return fields, "\n".join(got.notes), where

    def play_output(self, title: str, where: str, book: Book, args, settings, stream: bool,
                    target: Target) -> TextPane:
        """An action you ran, its output in a pane; each start of it (^R
        starts it again) is kept in the runs history (runs.py, `:runs`)."""
        env, script = self.env, book.script.id
        secrets = set(playform.spec(book.script).secrets)
        over = dict(target.ctx.target) if target.ctx is not None else {}
        taken = [getattr(self, "safety_taken", None)]      # the first start only: ^R takes none
        self.safety_taken = None

        def recorder() -> "runs.Recorder":
            shown = playform.masked(list(args), secrets)
            now = time.time()
            run = runs.Run(runs.new_id(now), now, target.host.name, where, book.name, script, title,
                           [a for a in shown if a != "--yes"], over, shown != list(args),
                           via=route.via(book.script, args, None if target.ctx is not None else target.host))
            if taken[0]:
                run.snapshot, run.snapshot_book = taken[0]
                taken[0] = None
            return runs.Recorder(run)
        if stream and env.stream is not None:
            def start():
                rec = recorder()
                if changes and env.keep is not None and runs.enabled():
                    try:
                        return env.keep(rec.run, [(script, args, settings)])
                    except OSError as exc:
                        raise RuntimeError(f"could not start it: {exc}")
                try:
                    s = env.stream(script, args, settings)
                except Exception as exc:
                    rec.finish(126, f"{exc}\n")
                    raise
                threading.Thread(target=self.watch_run, args=(s, rec), daemon=True).start()
                if changes:
                    self.live.append((rec.run, s))
                return s
            changes = "--yes" in args              # it changes things: closing its pane leaves it running
            pane = TextPane("logs", f"{where} {title}", start_stream=start)
            pane.keep_running = changes
        else:
            def capture() -> str:
                rec = recorder()
                rc, out, err = env.capture(script, args, settings)
                text = out + (("\n" if out and not out.endswith("\n") else "") + err + f"\n[exit {rc}]" if rc else "")
                rec.finish(rc, text)
                return text
            pane = TextPane("describe", f"{where} {title}", capture=capture)
        self.push(pane)
        return pane

    def kept_pane(self, subject: str, start) -> TextPane:
        """A pane on a run that goes on when it closes, or when h9g quits.
        ^R shows the same run again: it never starts it twice."""
        got = []

        def once():
            if not got:
                got.append(start())
            return got[0]
        pane = TextPane("logs", subject, start_stream=once)
        pane.keep_running = True
        self.push(pane)
        return pane

    @staticmethod
    def watch_run(stream, rec: "runs.Recorder") -> None:
        """Keeps a streamed run once it has ended (stopped by closing its pane too)."""
        while stream.running:
            time.sleep(0.25)
        lines, _ = stream.snapshot()
        rec.finish(stream.exit_code, "\n".join(lines) + "\n")

    def play_fields(self, scr, sp, book: Book, host: H.Host, settings, base, questions, title, edit: bool = False):
        """Form fields for an action's questions: the manifest's label and
        help, what empty means (its default; an edit's empty clears it) and
        its checks (playform.field_*). The first name question picks from the
        playbook's --list, a guest question from the host's guests (--vmid by
        id), a :new name is typed (STANDARD.md §5.1)."""
        env = self.env
        fields = []
        first_text = True
        for flag, new in questions:
            label = playform.field_label(flag)
            hint = playform.field_hint(flag, settings, edit)
            if flag.kind == "toggle":
                fields.append(F.Field(flag.name, label, "toggle", False, hint=hint))
            elif flag.kind == "list":
                fields.append(F.Field(flag.name, label, "list", [], hint=hint))
            elif flag.kind == "choice":
                d = playform.default_of(flag, settings)
                fields.append(F.Field(flag.name, label, "choice", "",
                                      [("", f"(default: {d})" if d else "(default)")] + [(c, c) for c in flag.choices],
                                      hint=hint))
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
                if opts:
                    fields.append(F.Field(flag.name, label, "choice", opts[0][0], opts, listed=True, hint=hint))
                else:
                    fields.append(F.Field(flag.name, label, "text", "", hint=hint,
                                          check=playform.field_check(flag, edit)))
                    fields[-1].masked = flag.name in sp.secrets
        return fields

    def prompt(self, scr, label: str, initial: str = "", live=None, complete=None,
               history: Optional[List[str]] = None) -> Optional[str]:
        """A framed one-line input under the header. `live(text)` runs on every
        change (the filter applies as you type). `complete(text)` returns whole
        lines that could follow: the chosen one shows dimmed after the cursor,
        Tab (or → at the end) takes it, Shift-Tab picks another, and Enter on
        a unique prefix runs it. `history` (oldest first): ↑/↓ (or ^P/^N)
        step through it, and ↓ past the newest brings back what was being
        typed. ←/→, Home/End and readline's keys move and edit
        (uiform.edit_line). Esc cancels."""
        text, pick = initial, 0
        pos = len(text)
        past = history or []
        back, draft = 0, text        # back: how far into the history (0 = typing)
        curses.curs_set(1)
        scr.timeout(-1)
        try:
            while True:
                found = complete(text) if complete else []
                pick = pick % len(found) if found else 0
                best = found[pick] if found else ""
                ghost = best[len(text):] if best.lower().startswith(text.lower()) and pos == len(text) else ""
                count = f"{pick + 1}/{len(found)}" if len(found) > 1 else ""
                self.prompting = (label, text, ghost, count, pos)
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
                if ch == curses.KEY_MOUSE:
                    self.mouse_events()   # read and dropped: the prompt has the keyboard
                    continue
                if ch == "\x0c":          # ^L: repaint everything
                    scr.clear()
                    continue
                if complete and (ch == "\t" or (ch == curses.KEY_RIGHT and pos == len(text))):
                    if best:
                        text = best
                        # A host can take a second word: leave room for it.
                        if " " not in best and complete(best + " "):
                            text += " "
                        pick, pos = 0, len(text)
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
                    pick, pos = 0, len(text)
                    if live:
                        live(text)
                    continue
                got = F.edit_line(text, pos, ch, 300)
                if got is None:
                    continue
                if got[0] == text:                 # the cursor moved
                    pos = got[1]
                    continue
                text, pos = got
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
        """`:` does anything the live view can (suggestions() lists it).
        Returns False to quit. A line is a global word (hosts, packs,
        settings, add host, help, quit) or a host and what to do there: a
        view or domain, describe/logs/shell/actions/recipe, edit or remove
        host, a playbook action, a guest (kind/name: its description) and
        its verb, or a table's row and its action. Anything that changes
        something still asks first, as its key does. In a host's context
        (any view under a host) the host can be left out."""
        words = self.absolute(text).split()
        if not words:
            return True
        cmd = words[0]
        if cmd in ("q", "quit", "exit"):
            return scr is not None and not self.confirm_quit(scr)
        if cmd == "settings" and len(words) == 1:
            if scr is not None:
                self.settings(scr)
            return True
        if cmd == "columns" and len(words) == 1:
            if scr is not None:
                v = self.table
                self.column_views(scr, column_key(v.res) if v.res is not None else "")
            return True
        if cmd == "packs" and len(words) == 1:
            self.goto_packs()
            return True
        if cmd == "runs" and len(words) == 1:
            self.goto_runs()
            return True
        if cmd in ("xray", "pulse", "pf") and len(words) == 1:
            self.push(View(cmd), sync=True)
            return True
        if cmd == "aliases" and len(words) == 1:
            self.push(View("aliases", self.here()), sync=True)
            return True
        if cmd == "events" and len(words) == 1:
            self.goto_events(self.here())
            return True
        if cmd == "checks" and len(words) == 1:
            self.goto_checks(self.here())
            return True
        if cmd == "doctor" and len(words) == 1:
            self.goto_doctor(self.here())
            return True
        if words == ["checks", "test"]:
            if scr is not None:
                self.test_notification(scr)
            return True
        if cmd == "help" and len(words) == 1:
            if scr is not None:
                self.help(scr)
            return True
        if words in (["switch", "host"], ["switch"]):
            if scr is not None:
                self.switch_host(scr)
            return True
        if words == ["add", "host"]:
            self.goto_host(None, "")
            if scr is not None:
                self.host_edit(scr, "add", None)
            return True
        all_hosts = H.all_hosts(self.env.settings())
        if cmd == "hosts":
            if len(words) == 1:
                self.goto_host(None, "")
                self.use_tag("")
                return True
            if len(words) == 2 and H.find(all_hosts, words[1]) is None and words[1] in H.all_tags(all_hosts):
                self.goto_host(None, "")
                self.use_tag(words[1])                # :hosts TAG: only the hosts with that tag
                return True
            words = words[1:]
            cmd = words[0]
        host = H.find(all_hosts, cmd)
        rest = words[1:]
        what = rest[0] if rest else ""
        if host is None:
            self.message(f"no host or command '{cmd}' (Tab completes what ':' can do; a lists actions)", bad=True)
        elif not rest:
            self.goto_host(host, "guests" if host.has_guests else "describe")
        elif rest == ["checks"]:
            self.goto_checks(host)
        elif rest == ["events"]:
            self.goto_events(host)
        elif rest == ["doctor"]:
            self.goto_doctor(host)
        elif route.is_guest_ref(host, what) and len(rest) > 1 and "/" in rest[1]:
            refs = [w for w in rest if "/" in w or w == what]
            self.path_command(scr, host, refs, " ".join(rest[len(refs):]))
        elif route.is_guest_ref(host, what):
            if len(rest) == 1:
                self.goto_guest(host, what)
            else:
                self.guest_command(scr, host, what, " ".join(rest[1:]))
        elif len(rest) == 1 and (what in places(host) or what == M.NATIVE and M.native(host) in places(host)):
            self.goto_host(host, what, scr)                  # native: the platform's domain's old name
        elif what in v3_kinds(host) and len(rest) >= 3:
            self.row_command(scr, host, v3_kinds(host)[what], rest[1], " ".join(rest[2:]))
        else:
            self.host_command(scr, host, " ".join(rest))
        return True

    @staticmethod
    def pick_entry(entries: List["M.Entry"], said: str) -> Optional["M.Entry"]:
        """The action menu row a `:` line names: its name ("debug overview"),
        a v3 action's own name (up), or the one row whose name starts with
        that word (shell -> shell open, edit -> edit host)."""
        said = said.strip().lower()
        for e in entries:
            if e.id.lower() == said:
                return e
        for e in entries:
            v3 = getattr(e.script, "v3", None) if e.script is not None else None
            if v3 is not None and not getattr(e.script, "is_group", False) and v3.name == said:
                return e
        starts = [e for e in entries if e.id.lower().split(" ")[0] == said]
        return starts[0] if len(starts) == 1 else None

    def run_said(self, scr, title: str, entries: List["M.Entry"], said: str) -> None:
        if said == "actions":
            if scr is not None:
                self.menu(scr)
            return
        if self.readonly:
            entries = [e for e in entries if not e.changes]
        e = self.pick_entry(entries, said)
        if e is None:
            self.message(f"no action '{said}' {title.replace('actions ', '', 1)} (a lists them)", bad=True)
            return
        e.run()

    def host_command(self, scr, host: H.Host, said: str) -> None:
        """`:<host> describe|logs|shell|actions`: the hosts table with the
        host selected and that key; anything else (debug overview, edit host,
        recipe...) is that row of its action menu, run from where you are;
        `remove host` (no row: it is in edit host's popup) its removal."""
        if said == "remove host":
            self.host_edit(scr, "remove", host)
            return
        if said not in ("describe", "logs", "shell", "actions"):
            title, entries = self.host_entries(scr, host, [])
            self.run_said(scr, title, entries, said)
            return
        self.goto_host(None, "")
        hv = self.table
        if host in hv.visible():
            hv.selected = hv.visible().index(host)
        hv.selected_key = View.key_of(host)
        if said == "describe":
            self.push(self.describe(hv, host))
        elif said == "logs":
            self.push(self.logs(hv, host))
        elif said == "actions":
            if scr is not None:
                self.menu(scr)
        else:
            self.shell(host)

    def load_rows(self, scr, what: str, fn):
        """Rows a `:` line needs (a host's guests, a table) behind a Wait
        popup; None if Esc was pressed or it failed (said so)."""
        box: dict = {}

        def run() -> bool:
            try:
                box["rows"] = fn()
            except ERRORS as exc:
                box["error"] = str(exc)
            return True
        if scr is None:
            run()
        elif self.wait(scr, "loading", what, run) is None:
            return None
        if "error" in box:
            self.message(box["error"], bad=True)
            return None
        return box.get("rows")

    def guest_command(self, scr, host: H.Host, ref: str, said: str) -> None:
        """`:<host> kind/name VERB`: its guests view with the guest selected,
        then that row of the guest's menu (power verbs ask Run/Cancel)."""
        try:
            route.check_ref(host, ref)
        except route.RouteError as exc:
            self.message(str(exc), bad=True)
            return
        guests = self.guest_rows(host)
        if not any(g.ref == ref for g in guests):
            got = self.load_rows(scr, f"the guests on {host.name}", lambda: route.list_guests(self.env, host)[1])
            if got is None:
                return
            guests = got
        g = next((x for x in guests if x.ref == ref), None)
        if g is None:
            self.message(f"no guest {ref} on {host.name}", bad=True)
            return
        self.goto_host(host, "guests")
        v = self.table
        with self.lock:
            for x in guests:
                x.via = x.via or host
            v.rows = guests if not v.rows else v.rows
            v.loaded_at = v.loaded_at or time.time()
        rows = v.visible()
        pick = next((x for x in rows if x.ref == ref), g)
        if pick in rows:
            v.selected = rows.index(pick)
        v.selected_key = View.key_of(pick)
        title, entries = self.entries(scr, v, pick)
        self.run_said(scr, title, entries, said)

    def path_command(self, scr, host: H.Host, refs: List[str], said: str) -> None:
        """`:<host> ct/105 container/web [VERB|ACTION]` (STANDARD.md §7.10):
        enter every word (the last too, unless a guest verb follows: then
        its table in the context before it, the row selected, and that row's
        action); then its overview, and the action the rest names there."""
        env, root = self.env, self.env.root
        verbs = set(route.GUEST_VERB_NAMES) | {v for v, _, _ in M.GUEST_VERBS}   # describe: the live view's info
        verb = bool(said) and said.split()[0] in verbs
        steps = refs[:-1] if verb else refs

        def go() -> "route.Context":
            ctx = route.Context(host)
            for r in steps:
                ctx = route.enter(env, ctx, r)
                for w in list(ctx.probes):
                    route.probe(env, ctx, w)
            return ctx
        try:
            ctx = self.wait(scr, "enter", f"entering {' '.join(steps)}...", go) if scr is not None else go()
        except ERRORS as exc:
            self.message(str(exc), bad=True)
            return
        if ctx is None:
            self.message("cancelled")
            return
        self.goto_host(host, "guests" if host.has_guests else "describe")
        if not verb:
            v = self.ctx_view(scr, host, ctx, "overview")
            self.push(v)
            if said:
                self.run_said(scr, f"actions in {Target(host, ctx=ctx).where}", self.ctx_entries(scr, host, ctx), said)
            return
        kind, _, ident = refs[-1].partition("/")
        k = next((k for k in uires.context_kinds(root, ctx).values()
                  if kind == k.kind or kind in k.resource.guests or kind in k.resource.enter), None)
        if k is None:
            self.message(f"no '{kind}' rows in {Target(host, ctx=ctx).where}", bad=True)
            return
        v = self.ctx_view(scr, host, ctx, k.view)
        self.push(v, sync=True)
        rows = v.visible()
        row = next((r for r in rows if ident in (k.cell(r.fields, k.id_col), k.cell(r.fields, "NAME"))), None)
        if row is None:
            self.message(f"no {kind} '{ident}' in {Target(host, ctx=ctx).where}", bad=True)
            return
        v.selected, v.selected_key = rows.index(row), View.key_of(row)
        title, entries = self.entries(scr, v, row)
        self.run_said(scr, title, entries, said)

    def row_command(self, scr, host: H.Host, k: "uires.Kind", ident: str, said: str) -> None:
        """`:<host> TABLE ROW ACTION`: the table with the row selected, then
        that row's action (its plan and Apply, as its key)."""
        v = self.table
        if v.res is not None and v.host is not None and v.host.name == host.name and v.res.view == k.view and v.rows:
            rows = list(v.rows)
        else:
            got = self.load_rows(scr, f"{k.view} on {host.name}", lambda: [Res(c) for c in uires.load(self.env, host, k)])
            if got is None:
                return
            rows = got
            self.goto_host(host, k.view)
            v = self.table
            with self.lock:
                v.rows, v.loaded_at = rows, time.time()
        row = next((r for r in rows if k.cell(r.fields, k.id_col) == ident), None)
        if row is None:
            self.message(f"no {k.kind} '{ident}' in {k.view} on {host.name}", bad=True)
            return
        shown = v.visible()
        if row in shown:
            v.selected = shown.index(row)
        v.selected_key = View.key_of(row)
        title, entries = self.entries(scr, v, row)
        self.run_said(scr, title, entries, said)

    def goto_guest(self, host: H.Host, ref: str) -> None:
        """`:<host> kind/name`: its host's guests, the guest selected, and its description."""
        try:
            route.check_ref(host, ref)            # checks the kind before anything opens
        except route.RouteError as exc:
            self.message(str(exc), bad=True)
            return
        kind, _, ident = ref.rpartition("/")
        if not (self.table.kind == "guests" and not self.table.everywhere and self.table.host.name == host.name):
            self.goto_host(host, "guests")
        g = next((x for x in self.guest_rows(host) if x.ref == ref or (not kind and x.id == ident)), None)
        g = g or H.Guest(kind or ("vm" if host.platform == "proxmox" else "docker"), ident, "", ident, via=host)
        v = self.table
        v.selected_key = View.key_of(g)           # by its key: a reload (an event) may have replaced the rows since
        self.push(self.describe(v, g))

    def guest_rows(self, host: Optional[H.Host]) -> List[H.Guest]:
        """host's guests from a loaded guests view (no ssh)."""
        for item in self.stack:
            if isinstance(item, View) and item.kind == "guests" and host and item.everywhere:
                return [g for g in item.rows if g.via is not None and g.via.name == host.name]
            if isinstance(item, View) and item.kind == "guests" and host and item.host.name == host.name:
                return list(item.rows)
        return []

    # ------------------------------------------------- contexts (STANDARD.md §7.10)
    PROBE_FOR = 300.0   # seconds a guest's probe answers are kept

    def entry_cell(self, g: H.Guest) -> str:
        """The guests table's INSIDE cell: ✓ and what its probes found
        (docker; … while they run), no, or "" when nothing enters its kind.
        Asking starts its probes in the background."""
        host = g.via
        if host is None:
            return ""
        if not self.guest_entry(host, g):
            return "no" if g.kind in self.entrance_cache.get(host.name, (0, {}))[1] else ""
        known = self.guest_probes(host, g, start=True)
        if known is None:
            return f"{D.G['ok']} {D.G['dots']}"
        found = " ".join(w for w, ok in known.items() if ok)
        return f"{D.G['ok']} {found}".rstrip()

    def guest_probes(self, host: H.Host, g: H.Guest, start: bool = False) -> Optional[Dict[str, bool]]:
        """A guest's probe answers ({} when it has none), or None while they
        run or before they were asked; start: run them now if they aren't."""
        key = (host.name, g.ref)
        with self.check_lock:
            got = self.probe_known.get(key)
            if got is not None and time.time() - got[0] < self.PROBE_FOR:
                return got[1]
            if not start or key in self.probing:
                return None
            self.probing.add(key)
        ent = self.entrance_cache.get(host.name, (0, {}))[1].get(g.kind)
        row = {"KIND": g.kind, "ID": g.id, "NAME": g.name, "STATUS": g.status, "HOST": g.host or "",
               "ADDRESSES": g.addresses}
        env = self.env
        try:
            ctx = route.inside(env, route.Context(host), ent, row, g.kind) if ent is not None else None
        except route.RouteError:                     # an unsafe id, a VM with no way in: nothing to probe
            ctx = None

        def run() -> None:
            answers: Dict[str, bool] = {}
            with self.probe_slots:
                for w in list(ctx.probes) if ctx is not None else []:
                    try:
                        answers[w] = route.probe(env, ctx, w)
                    except Exception:                # noqa: BLE001 - a probe that can't run says no
                        answers[w] = False
            with self.check_lock:
                self.probe_known[key] = (time.time(), answers)
                self.probing.discard(key)
        threading.Thread(target=run, daemon=True).start()
        return None

    def inside_fits(self, host: H.Host, g: H.Guest, script) -> bool:
        """Whether a playbook that runs inside a guest fits what its probes
        found: one that needs a probe's word the probe said no to doesn't.
        Unanswered: it fits (entering runs the probe)."""
        known = self.guest_probes(host, g) or {}
        if script.v3 is None or g.kind in route.guest_kinds(script) or not known:
            return True
        ent = self.entrance_cache.get(host.name, (0, {}))[1].get(g.kind)
        e = (ent.res.enter.get(g.kind) or ent.res.enter.get("*")) if ent is not None else None
        have = set(e.is_ if e is not None else ()) | {w for w, ok in known.items() if ok}
        return bool(have & set(script.v3.platforms))

    def guest_entry(self, host: H.Host, g: H.Guest) -> bool:
        """Whether a guest can be entered now: a resource on the host enters
        its kind, and the entry's `when` holds (a running CT)."""
        got = self.entrance_cache.get(host.name)
        if got is None or time.time() - got[0] > 5:          # hints ask on every frame
            try:
                got = (time.time(), route.entrances(self.env.root, route.Context(host)))
            except (route.RouteError, discovery.AccessError, OSError):
                got = (time.time(), {})
            self.entrance_cache[host.name] = got
        ent = got[1].get(g.kind)
        if ent is None:
            return False
        e = ent.res.enter.get(g.kind) or ent.res.enter.get("*")
        row = {"KIND": g.kind, "ID": g.id, "NAME": g.name, "STATUS": g.status, "HOST": g.host or ""}
        return e is not None and all(row.get(c, "") == want for c, want in e.when.items())

    def ssh_entry(self, host: H.Host, g: H.Guest) -> bool:
        """Whether a guest's kind is entered over ssh (a VM)."""
        self.guest_entry(host, g)                        # fills the entrance cache
        ent = self.entrance_cache.get(host.name, (0, {}))[1].get(g.kind)
        e = (ent.res.enter.get(g.kind) or ent.res.enter.get("*")) if ent is not None else None
        return e is not None and bool(e.ssh)

    def link_ssh(self, scr, host: H.Host, g: H.Guest) -> None:
        """"link ssh entry": pick a Host of ~/.ssh/config (those whose HostName
        is the VM's address or name first), or unlink; the change to
        local.env is shown and confirmed (hostedit.plan_link)."""
        try:
            hosts = self.wait(scr, "link ssh entry", "reading your ssh config...", hostedit.ssh_choices)
        except ERRORS as exc:
            self.message(str(exc), bad=True)
            return
        if hosts is None:
            self.message("cancelled")
            return
        mine = {a for a in g.addresses.replace(",", " ").split() if a} | {g.name}
        names = sorted(hosts, key=lambda n: (hosts[n].get("hostname") not in mine, n))
        names = [n for n in names if route.ALIAS_RE.match(n)]
        key = route.link_key(host, g.kind, g.id)
        now = self.env.settings().get(key, "")
        options = [(n, f"{n}  ({hosts[n].get('hostname', '')})" + ("  [linked]" if n == now else "")) for n in names]
        if now:
            options.append(("", f"(unlink: {key}={now})"))
        if not options:
            self.message("no Hosts in your ~/.ssh/config to link", bad=True)
            return
        pick = F.Pick(f"link {host.name}/{g.ref} to", options, now or options[0][0], filtering=len(options) > 8,
                      intro="Entering it then uses that ssh config entry (its User, Port, keys, ProxyJump).")
        if self.modal(scr, pick) != "ok":
            self.message("cancelled: nothing written")
            return
        try:
            plan = hostedit.plan_link(self.env.root, host.name, g.kind, g.id, pick.value)
        except (hostedit.HostEditError, H.HostError) as exc:
            self.message(str(exc), bad=True)
            return
        self.confirm_plan(scr, plan)

    def enter_ctx(self, scr, host: H.Host, base: "route.Context", word: str, tables: bool = False,
                  guest: Optional[H.Guest] = None) -> None:
        """Enter a row (route.enter: its list, its `when`, its values) and run
        its probes, behind a Wait popup (a guest's answers already had are
        used, and new ones kept); then open its overview, or with tables its
        first table (o)."""
        env = self.env

        def go() -> "route.Context":
            ctx = route.enter(env, base, word)
            if guest is not None:
                route.knew(ctx, self.guest_probes(host, guest) or {})
            answers = {w: route.probe(env, ctx, w) for w in list(ctx.probes)}
            if guest is not None and answers:
                with self.check_lock:
                    old = self.probe_known.get((host.name, guest.ref), (0, {}))[1]
                    self.probe_known[(host.name, guest.ref)] = (time.time(), {**old, **answers})
            return ctx
        where = " ".join([base.label, word]).replace(" ", "/")
        try:
            ctx = self.wait(scr, f"enter {where}", f"entering {where}...", go)
        except ERRORS as exc:
            self.message(str(exc), bad=True)
            return
        if ctx is None:
            self.message("cancelled")
            return
        views = self.ctx_views(ctx)
        if tables and len(views) == 1:
            self.message(f"no tables in {where}: its actions instead")
        self.push(self.ctx_view(scr, host, ctx, views[1] if tables and len(views) > 1 else "overview"))

    def ctx_views(self, ctx: "route.Context") -> List[str]:
        """A context's views: its overview, then a table per resource inside:
        its entry's `open` kind first, then those its probes made possible
        (Docker's, in a CT), then the rest."""
        try:
            kinds = uires.context_kinds(self.env.root, ctx)
        except (route.RouteError, discovery.AccessError, OSError):
            return ["overview"]
        found = set(ctx.found)

        def rank(t: str) -> int:
            k = kinds[t]
            return 0 if k.kind == ctx.open else 1 if found & set(k.script.v3.platforms) else 2
        return ["overview"] + sorted(kinds, key=rank)

    def ctx_view(self, scr, host: H.Host, ctx: "route.Context", what: str) -> View:
        if what != "overview":
            kinds = uires.context_kinds(self.env.root, ctx)
            if what in kinds:
                v = View(what, host, res=kinds[what])
                v.ctx = ctx
                return v
        v = View("actions", host)
        v.domain, v.ctx = "overview", ctx
        v.entries = lambda: [e for e in self.ctx_entries(scr, host, ctx) if not (self.readonly and e.changes)]
        return v

    def goto_ctx(self, scr, host: H.Host, ctx: "route.Context", what: str) -> None:
        """Another view of the same context, in place of the one on top."""
        if isinstance(self.top, View) and self.top.ctx is ctx:
            self.pop()
        self.push(self.ctx_view(scr, host, ctx, what))

    def ctx_entries(self, scr, host: H.Host, ctx: "route.Context") -> List["M.Entry"]:
        """A context's overview: its tables, a shell, then its playbooks' actions."""
        E = M.Entry
        out = [E(t, f"{k.script.description or t} (a table)",
                 (lambda t: lambda: self.goto_ctx(scr, host, ctx, t))(t), script=k.script, section=k.book)
               for t, k in uires.context_kinds(self.env.root, ctx).items()]
        books = {n: s for n, s in ctx.books(self.env.root).items() if not s.hidden and not s.denied}
        if "shell" in books:
            out.append(E("shell", "a login shell inside it", lambda: self.ctx_shell(host, ctx), key="s"))
        out += M.book_entries({n: s for n, s in books.items() if n != "shell"},
                              lambda n, a: self.play(scr, Target(host, ctx=ctx), Book(n, books[n]), a or None),
                              inside=True)                 # only ssh inside a context (STANDARD.md §16)
        return out

    def ctx_shell(self, host: H.Host, ctx: "route.Context") -> None:
        """The core's shell, inside a context (ssh_shell goes through H9G_INNER_TTY)."""
        env = self.env
        if env.terminal is None:
            raise route.RouteError("this CLI can't run a shell in a pane", code=1)
        books = ctx.books(env.root)
        settings = ctx.settings(env)
        self.push(TermPane(Target(host, ctx=ctx).where,
                           lambda rows, cols: env.terminal(books["shell"].id, ctx.args(), settings, rows, cols)))

    def goto_host(self, host: Optional[H.Host], what: str, scr=None) -> None:
        """Back to the hosts table, then open `what` for host: its guests, a
        table, an action domain's view, or (a host without guests) its
        describe pane."""
        while len(self.stack) > 1:
            self.pop()
        if host is None:
            self.load_async(self.table)
        elif what == "guests":
            self.push(View("guests", host))
        elif what in v3_kinds(host):
            self.push(View(what, host, res=v3_kinds(host)[what]))
        elif what in domain_words(host) or what == M.NATIVE:
            self.open_domain(scr, host, M.native(host) if what == M.NATIVE else what)
        else:
            self.push(self.describe(self.table, host))

    def help(self, scr) -> None:
        """`?`: the context's keys (with a table's own action keys), then h9g's."""
        here = list(HERE_HELP[self.help_key()])
        groups = [(self.help_key(), here)]
        if isinstance(self.top, LogPane):
            groups.append(("logs", HERE_HELP["logs"]))
        mine = [(uires.key_label(hk.key), f"{hk.ref} (on {hk.kind})") for kind in sorted(self.view_hot_kinds(self.top))
                for hk in self.hot.get(kind, {}).values()]
        if mine:
            groups.append(("hotkeys", mine))
        tags = [(k, f"only hosts tagged {t} (again: every host)") for k, t, _ in self.tag_hints()] \
            if isinstance(self.top, View) and self.top.kind in ("hosts", "pulse") else []
        if tags:
            groups.append(("tags", tags))
        if self.hotkey_problems:
            groups.append(("hotkeys.json", [("!", p) for p in self.hotkey_problems[:5]]))
        v = self.top
        if isinstance(v, View) and v.res is not None:
            here += [(uires.key_label(s.v3.key), s.v3.label or s.v3.name) for s in v.res.actions()
                     if s.v3.key and uires.key_code(s.v3.key) is not None]
        parts = [(f"here: {self.context_name()}", groups), ("h9g: everywhere", H9G_HELP)]
        top = 0
        scr.timeout(-1)
        try:
            while True:                                   # it scrolls when it doesn't fit; any other key closes it
                total, room = D.help_page(scr, parts, top)
                scr.refresh()
                key = scr.getch()
                if total <= room:
                    break
                last = total - room
                if key in (ord("j"), curses.KEY_DOWN):
                    top = min(last, top + 1)
                elif key in (ord("k"), curses.KEY_UP):
                    top = max(0, top - 1)
                elif key in (curses.KEY_NPAGE, ord(" ")):
                    top = min(last, top + room)
                elif key == curses.KEY_PPAGE:
                    top = max(0, top - room)
                elif key == ord("g"):
                    top = 0
                elif key == ord("G"):
                    top = last
                elif key == curses.KEY_RESIZE:
                    continue
                else:
                    break
        except KeyboardInterrupt:
            pass
        scr.timeout(200)

    # -------------------------------------------------------------- keys
    def table_key(self, scr, key: int) -> bool:
        """Keys for a table view. Returns False to quit."""
        v = self.top
        if v.kind == "xray" and self.xray_tree_key(v, key):
            return True
        rows = v.visible()
        last = max(0, len(rows) - 1)
        moved = True
        if key == ord("q"):
            if len(self.stack) == 1:
                return not self.confirm_quit(scr)
            self.leave()
        elif key in BACK:
            if v.filter:
                v.filter = ""
            elif len(self.stack) > 1:
                self.leave()
        elif key in (curses.KEY_DOWN, ord("j")):
            v.selected = min(v.selected + 1, last)
        elif key in (curses.KEY_UP, ord("k")):
            v.selected = max(0, v.selected - 1)
        elif key == curses.KEY_NPAGE:
            v.selected = min(v.selected + 10, last)
        elif key == curses.KEY_PPAGE:
            v.selected = max(0, v.selected - 10)
        elif key == ord("g"):
            v.selected = 0
        elif key in (ord("G"), curses.KEY_END):
            v.selected = last
        else:
            moved = False
        sideways = {curses.KEY_RIGHT: 1, curses.KEY_LEFT: -1, curses.KEY_SRIGHT: v.page, curses.KEY_SLEFT: -v.page}
        if key in sideways:
            v.left = max(0, v.left + sideways[key])   # draw() stops it at the last column
            return True
        if key == curses.KEY_HOME:
            v.left = 0
            return True
        if moved:
            if isinstance(self.top, View):
                self.top.selected_key = None
            return True
        if key in (CTRL_R, curses.KEY_F5) and v.kind == "checks":
            if self.watcher is not None:
                self.watcher.now()
                self.message("running every watch now")
            self.load_async(v)
        elif key in (CTRL_R, curses.KEY_F5):
            with self.check_lock:                         # probe answers: asked again
                self.probe_known = {k: a for k, a in self.probe_known.items()
                                    if v.host is not None and k[0] != v.host.name}
            v.fresh = True                                # a cached list runs again too
            self.load_async(v)
            self.message("refreshing")
        elif key == CTRL_P:
            v.frozen = not v.frozen
            self.message("frozen: no reloads (Ctrl-R still reloads; Ctrl-P again: live)" if v.frozen else "live again")
        elif key == ord("c") and rows:
            marked = [r for r in rows if self.mark_id(v, r) in v.marks] if v.marks else []
            refs = [row_ref(v, r) for r in marked] or [row_ref(v, rows[min(v.selected, last)])]
            why = osc52(" ".join(refs))
            self.message(f"couldn't copy: {why}" if why else
                         f"copied {refs[0]}" if len(refs) == 1 else f"copied {len(refs)} marked: {' '.join(refs)}",
                         bad=bool(why))
        elif key == CTRL_Y and rows:
            heads, cells = columns(v, [rows[min(v.selected, last)]])
            why = osc52("\t".join(cells[0]))
            self.message(f"couldn't copy: {why}" if why else f"copied the row ({len(cells[0])} columns)", bad=bool(why))
        elif key == CTRL_S:
            self.save_table(scr, v, rows)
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
            rows = None
            if v.res is not None and v.rows:              # the table in view: its rows and their actions
                k = v.res
                acts = ["describe"] + [s.v3.name for s in k.actions() if k.on_row(s)]
                rows = {k.view: ([k.cell(r.fields, k.id_col) for r in v.rows if " " not in k.cell(r.fields, k.id_col)],
                                 acts)}
            text = self.prompt(scr, f"{here.name}:" if here else ":",
                               complete=lambda t: suggestions(t, self.stack[0].rows, here, refs, rows),
                               history=[self.relative(line) for line in self.history.items])
            if text is not None:
                self.history.add(self.absolute(text))
                if not self.command(text, scr):
                    return False
        elif key in (ord("["), ord("]"), ord("-")):
            self.history_key(key)
        elif ord("A") <= key <= ord("Z") and key != ord("G"):    # Shift+letter: sort by that column
            col = next((h for h, at in sort_letters(v.headers).items() if h[at].upper() == chr(key)), None)
            if col is None:
                self.message(f"no column sorts with {chr(key)} here (the underlined letters)", bad=True)
            else:
                self.sort_by(v, col)
        elif key == CTRL_A:                                     # the aliases view (again: closes it)
            if v.kind == "aliases":
                self.pop()
            else:
                self.push(View("aliases", self.here()), sync=True)
        elif key == CTRL_Z:
            v.bad_only, v.selected, v.selected_key = not v.bad_only, 0, None
            self.message("only rows that are stopped, unhealthy or failing (^Z: all)" if v.bad_only else "every row")
        elif key == CTRL_W:
            wide = [v.res.columns[i] for i, st in column_layout(v.res) if st == "wide"] if v.res is not None else \
                ["TREND"] if v.kind == "guests" else []
            if not wide:
                self.message("this table has no wide columns")
            else:
                WIDE.symmetric_difference_update({v.label})
                self.message(f"wide: {', '.join(c.lower() for c in wide)} "
                             f"{'shown' if v.label in WIDE else 'hidden'} (^W)")
        elif key == ord("0") and v.kind == "hosts":
            every = View("guests", everywhere=True)
            every.tag, every.tag_hosts = v.tag, set(v.tag_hosts)    # the hosts' tag goes along
            self.push(every)
        elif ord("1") <= key <= ord("9"):                         # a tag (k9s's favourite namespaces)
            self.pick_tag(key - ord("1"))
        elif key == CTRL_G:
            self.switch_host(scr)
        elif key == ord("0") and v.kind == "guests" and v.host is None:
            self.pop()                               # opened from the hosts: back to them
        elif key == ord("0") and v.kind == "guests":
            with self.lock:
                v.everywhere, v.rows, v.error = not v.everywhere, [], ""
            v.selected, v.selected_key, v.loaded_at = 0, None, 0.0
            self.load_async(v)
        elif key == ord(","):
            self.settings(scr)
        elif key == 9 and v.ctx is not None:                      # Tab: the context's next view
            views = self.ctx_views(v.ctx)
            if len(views) > 1:
                at = views.index(v.label) if v.label in views else -1
                self.goto_ctx(scr, v.host, v.ctx, views[(at + 1) % len(views)])
        elif key == 9 and v.host is not None and not v.everywhere:   # Tab: the host's next view
            views = host_words(v.host)
            if v.kind in views and len(views) > 1:
                nxt = views[(views.index(v.kind) + 1) % len(views)]
                self.goto_host(v.host, nxt)
        elif key in HOST_EDIT_KEYS and v.kind == "hosts":
            self.host_edit(scr, HOST_EDIT_KEYS[key], self.selected())
        elif key in PACK_EDIT_KEYS and v.kind == "packs":
            self.pack_edit(scr, PACK_EDIT_KEYS[key], self.selected())
        elif key != curses.KEY_RESIZE:
            self.act(scr, key)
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
        if key == CTRL_K and self.readonly and pane.running_on():   # another h9g's run
            self.refuse_readonly(f"stop {pane.subject}")
            return
        result = pane.key(key)
        said = getattr(pane, "said", None)
        if said:
            pane.said = None
            self.message(said[0], bad=said[1])
        if result == "edit" and getattr(pane, "on_edit", None) is not None:
            self.pop()
            pane.on_edit(scr)                    # the view pane's e: the row's edit form
        elif result == "close":
            self.leave()
        else:
            self.full[pane.kind] = pane.full     # full view sticks for the run

    def confirm_quit(self, scr) -> bool:
        """q on the hosts table (or :q) asks first: y or Quit leaves, n, Esc,
        q or Cancel stays. Ctrl-C twice still leaves without asking."""
        lines = [f"still running, quitting stops it: {r.where} {r.title}" for r, st in self.live if st.running]
        lines += [f"keeps running after you quit (:runs has it): {r.where} {r.title}" for r in self.kept_going()]
        lines += [f"not started yet, quitting skips them: {b.waiting} of {len(b.jobs)} rows ({b.title})"
                  for b in self.bulks if b.running and b.waiting]
        if self.modal(scr, F.Confirm("quit", lines, ok="Quit", heading="Quit h9g?")) == "ok":
            return True
        self.message("still here")
        return False

    def handle(self, scr, key: int) -> bool:
        """A key on whatever is on top (a click on a key hint comes here too).
        Returns False to quit."""
        try:
            if key == ord("?"):
                self.help(scr)
            elif isinstance(self.top, TextPane):
                self.pane_key(scr, key)
            else:
                return self.table_key(scr, key)
        except ERRORS as exc:
            self.message(str(exc), bad=True)
        return True

    # -------------------------------------------------------------- loop
    def run(self, scr) -> int:
        curses.curs_set(0)
        D.T.init(self.skin)
        scr.keypad(True)
        scr.timeout(200)
        own_keys()
        if self.watcher is not None:
            self.watcher.start()

        def bye(sig, _frame):            # a closed terminal or a kill: forwards go too, curses is put back
            self.forwards.stop_all()
            if self.hub is not None:
                self.hub.stop()
            raise Bye(128 + sig)
        for sig in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, bye)
        try:
            self.offer_move(scr)
            self.offer_files(scr)
            raw = False
            while True:
                v = self.table
                if not v.loading and not v.frozen and time.time() - v.loaded_at >= self.refresh_of(v):
                    self.load_async(v)
                self.sync_events()
                self.event_reloads()
                shell = self.top if isinstance(self.top, TermPane) else None
                if shell is not None and shell.ended and shell.exit_code == 0 and not shell.keep_open:
                    self.leave()                          # the shell ended: back where it was opened
                    self.message(f"{shell.kind} on {shell.subject} ended")
                    continue
                if (shell is not None) != raw:            # a shell gets Ctrl-C, Ctrl-Z, Ctrl-S as keys
                    raw = shell is not None
                    (curses.raw if raw else curses.noraw)()
                    scr.timeout(20 if raw else 200)
                    if not raw:
                        curses.cbreak()
                        own_keys()
                self.set_mouse()
                self.note_visit()
                if self.returning is not None:            # left what the action menu opened: the menu again
                    back, self.returning = self.returning, None
                    try:
                        back()
                    except ERRORS as exc:
                        self.message(str(exc), bad=True)
                    continue
                self.draw(scr)
                try:
                    key = scr.getch()
                except KeyboardInterrupt:
                    if isinstance(self.top, TextPane):
                        self.leave()                  # Ctrl-C closes a pane (and its stream)
                        continue
                    self.interrupts += 1
                    if self.interrupts >= 2:
                        return 0
                    self.message("Ctrl-C again (or q) to quit")
                    continue
                if key == -1:
                    continue
                if shell is not None:                    # every key is the shell's
                    if shell.key(key) == "close":
                        self.leave()
                    continue
                self.interrupts = 0
                if self.flash_bad and key not in (CTRL_L, curses.KEY_RESIZE, curses.KEY_MOUSE):
                    self.flash = ""                   # a key you press clears an error; a repaint doesn't
                if key == CTRL_E:
                    self.show_header = not self.show_header
                elif key == CTRL_L:
                    scr.clear()                       # repaint everything on the next refresh
                elif key == curses.KEY_MOUSE:
                    if not all(self.click(scr, event) for event in self.mouse_events()):
                        return 0
                elif not self.handle(scr, key):
                    return 0
        finally:
            self.close_all()
            self.forwards.stop_all()
            if self.watcher is not None:
                self.watcher.stop()
            if self.hub is not None:
                self.hub.stop()


def main(env: route.Env, command: Optional[str] = None, refresh: Optional[int] = None, headless: bool = False,
         logoless: bool = False, readonly: bool = False, crumbsless: bool = False, logs_full: bool = False) -> int:
    """The live view. `command` (-c) opens a view as typed at `:`; headless
    hides the header, logoless the logo, crumbsless the breadcrumbs;
    logs_full opens log panes in full view; readonly refuses every change.
    A -c that goes nowhere exits 2 before the screen opens."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("h9g: the live view needs a terminal")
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
    app = App(env, refresh, readonly=readonly)
    app.show_header, app.show_crumbs = not headless, not crumbsless
    if logs_full:
        app.full["logs"] = True
    D.LOGO_SHOWN = not logoless
    print(f"h9g: loading{D.G['dots']}", flush=True)
    # The first load runs before the screen opens, so an image build (container
    # mode) or an ssh host-key prompt can print normally.
    app.push(View("hosts"), sync=True)
    if command:
        startup = (app.flash, app.flash_bad, app.flash_at)   # a problem found at start (prefs, skin): kept
        app.flash, app.flash_bad = "", False
        app.command(command)
        if app.flash and app.flash_bad:           # a -c the prompt can't go to: say so before the screen opens
            print(f"h9g: -c {command}: {app.flash}", file=sys.stderr)
            return 2
        if not app.flash:
            app.flash, app.flash_bad, app.flash_at = startup
    try:
        code = curses.wrapper(app.run)
        for r in app.kept_going():
            print(f"h9g: still running: {r.where} {r.title} (:runs in h9g shows it)")
        return code
    except KeyboardInterrupt:
        return 0
