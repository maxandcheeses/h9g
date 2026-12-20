"""Events (docs/STANDARD.md §7.12): the `"events": true` actions of a host's
(or a context's) playbooks, run in the background and followed, their rows
kept as Events. No curses here: the live view draws Hub.events() in
`:events` and reloads the views an event is about (Hub(on_event=...)).

    hub = Hub(env, on_event=fn)          # fn(Event): in the hub's thread
    hub.want("events", sources(root, ctx))   # an owner's sources: started, kept running
    hub.want("events", [])               # given up: stopped GRACE s later if nobody wants them
    hub.events()                         # newest first, the last KEEP
"""

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Deque, Dict, List, Optional, Set, Tuple

from . import protocol, route

KEEP = 1000                 # events kept (memory only)
GRACE = 30.0                # seconds a source nobody wants keeps running
RETRY = (30, 60, 120, 240, 300)   # seconds before starting a stopped source again
AT_ONCE = 5.0               # a source that ends with exit 0 sooner than this has nothing to follow here
LEVELS = ("info", "warn", "error")
COLUMNS = ("TIME", "HOST", "CONTEXT", "KIND", "OBJECT", "EVENT", "MESSAGE")


@dataclass(frozen=True)
class Source:
    """One events action, where it runs: a host, or a context on it."""
    ctx: route.Context = field(compare=False, hash=False)
    playbook: str           # its playbook's id (debug, docker:containers)
    action: str
    background: bool        # its playbook has resources: it also runs for event-driven refresh
    where: str              # the context's label (pve, pve ct/105): with playbook/action its key

    @property
    def host(self) -> str:
        return self.ctx.host.name

    @property
    def key(self) -> Tuple[str, str, str]:
        return (self.where, self.playbook, self.action)


@dataclass
class Event:
    time: float
    host: str
    context: str            # the entered rows (ct/105), "" on the host
    kind: str
    object: str
    event: str
    level: str
    message: str
    source: str             # playbook/action
    ctx: Optional[route.Context] = field(default=None, compare=False, repr=False)   # where it came from

    @property
    def bad(self) -> bool:
        return self.level in ("warn", "error")


def sources(root: str, ctx: route.Context, background_only: bool = False) -> List[Source]:
    """A context's events sources (the host's own when nothing is entered):
    the allowed `events` actions of its playbooks, hidden ones too."""
    out, seen = [], set()
    try:
        books = ctx.books(root)
    except Exception:                               # an unreadable pack lists nothing here
        return []
    for script in books.values():
        m = getattr(script, "v3", None)
        if m is None or not getattr(script, "is_group", False) or script.id in seen:
            continue
        seen.add(script.id)
        for name, action in script.allowed_actions().items():
            a = action.v3
            if a is None or not a.events or a.on != "host" or a.changes:
                continue
            if background_only and not m.resources:
                continue
            out.append(Source(ctx, script.id, name, bool(m.resources), ctx.label))
    return out


def parse(row: List[str], src: Source, now: Optional[float] = None) -> Optional[Event]:
    """An events row (TIME KIND OBJECT EVENT LEVEL MESSAGE) as an Event; None
    for a row that isn't one."""
    if len(row) < 5:
        return None
    try:
        at = float(row[0])
    except ValueError:
        at = now if now is not None else time.time()
    level = row[4].strip().lower()
    return Event(at, src.host, src.ctx.name, row[1].strip(), row[2].strip(), row[3].strip(),
                 level if level in LEVELS else "info", "\t".join(row[5:]).strip(), f"{src.playbook}/{src.action}",
                 src.ctx)


class _Running:
    def __init__(self, src: Source) -> None:
        self.src = src
        self.stream = None                  # runner.Stream while it runs
        self.seen = 0                       # its lines read so far
        self.started = 0.0
        self.owners: Set[str] = set()
        self.unwanted_at: Optional[float] = None
        self.fails = 0
        self.next_try = 0.0                 # when to start it again (0: now)
        self.done = False                   # ended at once with exit 0: nothing to follow here
        self.message = ""                   # why it stopped, for :events' header
        self.last_log = ""                  # its last plain output line: why it ended, in its words


class Hub:
    """Runs the sources its owners want, reads their rows into events, and
    starts a stopped one again later. A daemon thread; quitting never waits."""

    def __init__(self, env: "route.Env", on_event: Optional[Callable[[Event], None]] = None,
                 tick: float = 0.2) -> None:
        self.env, self.on_event, self.tick = env, on_event, tick
        self.lock = threading.Lock()
        self._events: Deque[Event] = deque(maxlen=KEEP)
        self._running: Dict[Tuple[str, str, str], _Running] = {}
        self._owned: Dict[str, Set[Tuple[str, str, str]]] = {}
        self._stopped = False
        self.added = 0                      # events seen so far
        self.version = 0                    # grows with every event or change of a source's state: :events reloads
        threading.Thread(target=self._loop, daemon=True).start()

    # ------------------------------------------------------------- owners
    def want(self, owner: str, srcs: List[Source]) -> None:
        """The sources `owner` needs now (all of them: it replaces what it
        wanted before). New ones start; ones nobody wants any more stop
        GRACE seconds later."""
        keys = {s.key for s in srcs}
        with self.lock:
            for s in srcs:
                r = self._running.get(s.key)
                if r is None:
                    r = self._running[s.key] = _Running(s)
                r.owners.add(owner)
                r.unwanted_at = None
            for key in self._owned.get(owner, set()) - keys:
                r = self._running.get(key)
                if r is not None:
                    r.owners.discard(owner)
                    if not r.owners:
                        r.unwanted_at = time.time()
            self._owned[owner] = keys

    def events(self) -> List[Event]:
        """The events kept, newest first."""
        with self.lock:
            return sorted(self._events, key=lambda e: e.time, reverse=True)

    def problems(self, owner: str = "") -> List[str]:
        """Why sources (an owner's, or every one) aren't running."""
        with self.lock:
            keys = self._owned.get(owner, set()) if owner else set(self._running)
            return [f"{r.src.where} {r.src.playbook}/{r.src.action}: {r.message}"
                    for k, r in self._running.items() if k in keys and r.message]

    def running(self) -> List[Source]:
        with self.lock:
            return [r.src for r in self._running.values() if r.stream is not None and r.stream.running]

    def stop(self) -> None:
        self._stopped = True
        with self.lock:
            todo = [r for r in self._running.values() if r.stream is not None]
        for r in todo:
            r.stream.stop()

    # ------------------------------------------------------------- the loop
    def _loop(self) -> None:
        while not self._stopped:
            try:
                self._round()
            except Exception:               # one broken source must not end the others
                pass
            time.sleep(self.tick)

    def _round(self) -> None:
        now = time.time()
        with self.lock:
            items = list(self._running.items())
        for key, r in items:
            if r.unwanted_at is not None and now - r.unwanted_at > GRACE:
                if r.stream is not None:
                    r.stream.stop()
                with self.lock:
                    self._running.pop(key, None)
                continue
            if r.stream is None:
                if not r.done and now >= r.next_try:
                    self._start(r, now)
                continue
            self._read(r)
            if not r.stream.running:
                self._read(r)
                self._ended(r, now)

    def _start(self, r: _Running, now: float) -> None:
        if self.env.stream is None:
            r.done, r.message = True, "this live view can't follow events"
            return
        src = r.src
        try:
            r.stream = self.env.stream(src.playbook, ["--action", src.action] + src.ctx.args(),
                                       src.ctx.settings(self.env))
        except Exception as exc:            # refused (access rules, a pack's state): try again later
            r.message = f"didn't start: {exc}"
            self.version += 1
            self._later(r, now)
            return
        r.seen, r.started = 0, now
        if self._stopped:                   # stop() came while it started: it mustn't outlive h9g
            r.stream.stop()

    def _read(self, r: _Running) -> None:
        lines, count = r.stream.snapshot()
        new = lines[max(0, len(lines) - (count - r.seen)):] if count > r.seen else []
        r.seen = count
        got: List[Event] = []
        for line in new:
            ev = protocol.parse_line(line)
            if isinstance(ev, protocol.Row):
                e = parse(ev.values, r.src)
                if e is not None:
                    got.append(e)
            elif isinstance(ev, protocol.Log) and line.strip():
                r.last_log = line.strip()
        if not got:
            return
        with self.lock:
            self._events.extend(got)
            self.added += len(got)
            self.version += 1
        if r.message:
            r.message = ""
            self.version += 1
        r.fails = 0
        if self.on_event is not None:
            for e in got:
                self.on_event(e)

    def _ended(self, r: _Running, now: float) -> None:
        rc = r.stream.exit_code
        last = r.last_log
        r.stream = None
        self.version += 1
        if rc == 0 and now - r.started < AT_ONCE:
            r.done, r.message = True, last or "nothing to follow here"
            return
        r.message = f"stopped (exit {rc})" + (f": {last}" if last else "")
        self._later(r, now)

    def _later(self, r: _Running, now: float) -> None:
        r.next_try = now + RETRY[min(r.fails, len(RETRY) - 1)]
        r.fails += 1
