"""Watches (docs/STANDARD.md §7.11): a host's read-only `"watch"` actions,
run in the background on their intervals while the live view is open, and
their results. No curses here: the live view draws Watcher.results().

    w = Watcher(env, hosts_fn)      # hosts_fn() -> the hosts to watch, asked each round
    w.start()                       # a daemon thread; quitting never waits for it
    w.results()                     # {(host, id): Result}
    w.now()                         # every watch again, now (Ctrl-R in :checks)
"""

import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from . import hosts as H
from . import manifest, protocol, route

RANK = {"ok": 0, "warn": 1, "fail": 2}
AT_MOST = 2                 # watches running at once
FIRST_AFTER = 3.0           # seconds after start before the first round
MIN_EVERY = 60


@dataclass
class Watch:
    host: H.Host
    playbook: str           # the playbook's id: debug, proxmox:debug
    action: str
    every: int              # seconds

    @property
    def id(self) -> str:
        return f"{self.playbook}/{self.action}"

    @property
    def name(self) -> str:
        """How the live view shows it, as the action menu and `:` name it: "debug health", "backups watch"."""
        return f"{self.playbook.rpartition(':')[2]} {self.action}"


@dataclass
class Result:
    watch: Watch
    at: float               # when it finished
    rc: int
    checks: List[protocol.Check] = field(default_factory=list)
    output: str = ""        # stdout and stderr, for describe

    @property
    def state(self) -> str:
        return worst(c.state for c in self.checks)


def worst(states) -> str:
    """The worst of some states (ok for none)."""
    return max(states, key=lambda s: RANK.get(s, 0), default="ok")


def watches(root: str, host: H.Host) -> List[Watch]:
    """A host's watches: the allowed actions with `watch` of the playbooks
    it gets (route.host_playbooks: hidden ones too, denied ones not)."""
    out, seen = [], set()
    for script in route.host_playbooks(root, host).values():
        if not script.is_group or script.v3 is None or script.id in seen:
            continue
        seen.add(script.id)
        for name, action in script.allowed_actions().items():
            a = action.v3
            if a is not None and a.watch and a.on == "host" and not a.changes and route.reachable(action, host):
                out.append(Watch(host, script.id, name, max(MIN_EVERY, manifest.seconds(a.watch))))
    return out


def run_once(env: "route.Env", w: Watch, fresh: bool = False) -> Result:
    """One run of a watch, read-only, with the host's settings (route.Env.capture);
    fresh: not from h9g's cache (STANDARD.md §15 `cache`: Ctrl-R in :checks)."""
    try:
        rc, out, err = env.capture(w.playbook, ["--action", w.action, *(["--h9g-fresh", "1"] if fresh else [])],
                                   w.host.settings(env.settings()))
    except Exception as exc:                     # a refused or broken run is a failed check
        return Result(w, time.time(), 1, [protocol.Check("fail", f"didn't run: {exc}", "")], str(exc))
    got = protocol.parse(out)
    checks = list(got.checks)
    if rc != 0 and not any(c.state == "fail" for c in checks):
        lines = [l for l in (err.splitlines() + got.logs) if l.strip()]
        checks.append(protocol.Check("fail", f"exit {rc}: {lines[-1].strip()}" if lines else f"exit {rc}", ""))
    shown = "\n".join(l for l in (protocol.display(x) for x in out.splitlines()) if l is not None)
    return Result(w, time.time(), rc, checks, (shown + ("\n" + err if err.strip() else "")).strip())


class Watcher:
    """Runs every host's watches on their intervals: AT_MOST at a time, a
    watch never alongside itself. Hosts and their watches are looked up
    again every round (a host added in the live view is watched too)."""

    def __init__(self, env: "route.Env", hosts: Callable[[], List[H.Host]],
                 run: Callable[..., Result] = run_once, tick: float = 1.0):
        self.env, self.hosts, self._run, self.tick = env, hosts, run, tick
        self.lock = threading.Lock()
        self._results: Dict[Tuple[str, str], Result] = {}
        self._due: Dict[Tuple[str, str], float] = {}
        self._running: set = set()
        self._slots = threading.Semaphore(AT_MOST)
        self._wake = threading.Event()
        self._stopped = False
        self._fresh: set = set()                  # now(): their next run skips h9g's cache
        self.known: List[Watch] = []
        self.started = 0.0
        self.listing_error = ""
        self.notifier = None                       # notify.Notifier: told every result, ticked every round

    def start(self) -> None:
        self.started = time.time()
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self) -> None:
        self._stopped = True
        self._wake.set()

    def now(self) -> None:
        """Every watch is due now (those running finish first)."""
        with self.lock:
            self._due = {k: 0.0 for k in self._due}
            self._fresh = set(self._due)
        self._wake.set()

    def results(self) -> Dict[Tuple[str, str], Result]:
        with self.lock:
            return dict(self._results)

    def waiting(self) -> bool:
        """Watches exist but none has answered yet."""
        with self.lock:
            return bool(self.known) and not self._results

    def _list(self) -> List[Watch]:
        out = []
        try:
            for host in self.hosts():
                out += watches(self.env.root, host)
            self.listing_error = ""
        except Exception as exc:                 # keep watching what was known
            self.listing_error = str(exc)
            return self.known
        return out

    def _loop(self) -> None:
        if self._wake.wait(FIRST_AFTER) and self._stopped:
            return
        while not self._stopped:
            known = self._list()
            keys = {(w.host.name, w.id) for w in known}
            with self.lock:
                self.known = known
                for k in list(self._results):    # a host or watch that is gone: its results go
                    if k not in keys:
                        del self._results[k]
                self._due = {k: v for k, v in self._due.items() if k in keys}
                now = time.time()
                todo = []
                for w in known:
                    k = (w.host.name, w.id)
                    if k in self._running or self._due.get(k, 0.0) > now:
                        continue
                    self._running.add(k)
                    self._due[k] = now + w.every
                    todo.append(w)
            for w in todo:
                threading.Thread(target=self._one, args=(w,), daemon=True).start()
            if self.notifier is not None:
                self.notifier.tick()
            self._wake.wait(self.tick)
            self._wake.clear()

    def _one(self, w: Watch) -> None:
        k = (w.host.name, w.id)
        with self.lock:
            fresh = k in self._fresh
            self._fresh.discard(k)
        with self._slots:
            try:
                res = self._run(self.env, w, fresh=fresh) if not self._stopped else None
            finally:
                with self.lock:
                    self._running.discard(k)
        if res is not None:
            with self.lock:
                self._due[k] = res.at + w.every     # the interval counts from the end of a run
                if any(x.host.name == w.host.name for x in self.known):
                    self._results[k] = res
            if self.notifier is not None:
                self.notifier.observe(res)


def summary(results: Dict[Tuple[str, str], Result]) -> Dict[str, int]:
    """Findings by state over every result: {"fail": 1, "warn": 0, "ok": 14}."""
    out = {"fail": 0, "warn": 0, "ok": 0}
    for r in results.values():
        for c in r.checks or [protocol.Check("ok", "", "")]:
            out[c.state if c.state in out else "ok"] += 1
    return out


def host_state(results: Dict[Tuple[str, str], Result], host: str) -> Optional[Tuple[str, int]]:
    """A host's worst state and how many findings have it (None: nothing ran)."""
    mine = [c for (h, _), r in results.items() if h == host for c in (r.checks or [protocol.Check("ok", "", "")])]
    if not [r for (h, _), r in results.items() if h == host]:
        return None
    w = worst(c.state for c in mine)
    return w, sum(1 for c in mine if c.state == w)


def rows(results: Dict[Tuple[str, str], Result], host: str = "") -> List[Tuple[Result, protocol.Check]]:
    """One row per finding (a result with none: one ok row), failures first,
    then by host and check."""
    out = []
    for (h, _), r in results.items():
        if host and h != host:
            continue
        for c in r.checks or [protocol.Check("ok", "nothing to report", "")]:
            out.append((r, c))
    out.sort(key=lambda rc: (-RANK.get(rc[1].state, 0), rc[0].watch.host.name, rc[0].watch.id, rc[1].target))
    return out
