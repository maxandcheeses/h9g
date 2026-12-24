"""Bulk runs (STANDARD.md §5.2): one action on every marked row of a table.

The live view asks the action's inputs once, plans every row (plan_all:
each row's own plan phase, a few at a time; nothing changes), shows the
combined plan in one confirm, then runs the rows (BulkRun) a few at a time,
each with --yes, their output prefixed with the row's name and a line when
each starts and ends. The summary says ok or failed per row; the live view
keeps the failed rows marked. Every row's run goes through the runner as
always (access, pack checks, sandbox); none skips its own plan."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

CONCURRENCY = 4


@dataclass
class Job:
    """One marked row's run: where it runs and how."""
    key: str                     # the row's mark (View.marks)
    name: str                    # how the output names it: "pve/web", "networks/lab"
    script: str                  # the playbook id
    args: List[str]              # without --yes
    settings: Dict[str, str]
    host: str = ""               # for the runs history
    book: str = ""
    secrets: List[str] = field(default_factory=list)  # inputs masked in the runs history
    started: float = 0.0
    plan: List[str] = field(default_factory=list)   # what its plan phase said it will run
    state: str = ""              # after planning: "apply", "nothing", "refused", "failed"
    why: str = ""


def plan_all(jobs: List[Job], capture: Callable[[str, List[str], Dict[str, str]], Tuple[int, str, str]]) -> None:
    """Each job's plan phase (`--h9g-phase plan`), CONCURRENCY at a time:
    sets its state (apply, nothing to change, refused, failed) and plan."""
    from . import protocol

    def one(j: Job) -> None:
        try:
            rc, out, err = capture(j.script, j.args + ["--h9g-phase", "plan"], j.settings)
        except Exception as exc:                 # one row's trouble isn't the others'
            j.state, j.why = "failed", str(exc)
            return
        got = protocol.parse(out)
        said = [l.strip() for l in (err + "\n" + "\n".join(got.logs)).splitlines() if l.strip()]
        if rc == 0:
            j.state, j.plan = "apply", got.plan or [l for l in got.logs if l.strip()]
        elif rc == 3:
            j.state, j.why = "nothing", said[-1] if said else ""
        else:
            j.state, j.why = ("refused" if rc == 2 else "failed"), (said[-1] if said else f"exit {rc}")
    with ThreadPoolExecutor(max(1, min(CONCURRENCY, len(jobs)))) as pool:
        list(pool.map(one, jobs))


def plan_lines(jobs: List[Job]) -> List[str]:
    """The combined plan: each row's commands under its name."""
    out = []
    for j in jobs:
        out.append(f"── {j.name} ──")
        if j.state == "apply":
            out += [f"$ {c}" for c in j.plan] or ["(no commands)"]
        elif j.state == "nothing":
            out.append("nothing to change" + (f": {j.why}" if j.why else ""))
        else:
            out.append(f"{j.state}, skipped" + (f": {j.why}" if j.why else ""))
    return out


class BulkRun:
    """The jobs running, CONCURRENCY at a time, as one stream for a pane
    (runner.Stream's interface: running, exit_code, snapshot, stop, wait).
    `start(job)` returns the job's own Stream; `done(job, code, lines)` is
    told as each ends (the runs history); `finished(failed keys)` once all
    have. `kept`: each row runs in a process of its own (keeper.py), so
    detach() (h9g quits) leaves the started ones running."""

    MAX_LINES = 5000

    def __init__(self, title: str, jobs: List[Job], start: Callable[[Job], object],
                 done: Optional[Callable[[Job, Optional[int], List[str]], None]] = None,
                 finished: Optional[Callable[[List[str]], None]] = None, kept: bool = False):
        self.title, self.jobs = title, jobs
        self._start, self._done, self._finished = start, done, finished
        self.lines: List[str] = []
        self.count = 0
        self.exit_code: Optional[int] = None
        self.results: Dict[str, Optional[int]] = {}
        self._lock = threading.Lock()
        self._stopped = False
        self.kept, self._detached = kept, False
        self._streams: List[object] = []
        threading.Thread(target=self._run, daemon=True).start()

    def _say(self, text: str) -> None:
        with self._lock:
            self.lines.append(text)
            self.count += 1
            if len(self.lines) > self.MAX_LINES:
                del self.lines[:len(self.lines) - self.MAX_LINES]

    def _one(self, j: Job) -> None:
        if self._stopped:
            self.results[j.key] = None
            return
        self._say(f"[{j.name}] started")
        j.started = time.time()
        try:
            s = self._start(j)
        except Exception as exc:
            self._say(f"[{j.name}] could not start: {exc}")
            self.results[j.key] = 126
            if self._done:
                self._done(j, 126, [str(exc)])
            return
        with self._lock:
            self._streams.append(s)
        seen, mine = 0, []
        while True:
            ended = not s.running
            lines, count = s.snapshot()
            new = lines[-(count - seen):] if count > seen else []
            seen = count
            for line in new:
                mine.append(line)
                self._say(f"[{j.name}] {line}")
            if ended:
                break
            if self._detached:
                return
            time.sleep(0.1)
        code = s.exit_code
        self.results[j.key] = code
        self._say(f"[{j.name}] {'ok' if code == 0 else f'failed (exit {code})'}")
        if self._done:
            self._done(j, code, mine)

    @property
    def waiting(self) -> int:
        """Rows not started yet."""
        return sum(1 for j in self.jobs if not j.started and j.key not in self.results)

    def detach(self) -> None:
        """h9g quits: no further row starts, the kept ones started go on."""
        self._stopped = self._detached = True

    def _run(self) -> None:
        with ThreadPoolExecutor(max(1, min(CONCURRENCY, len(self.jobs)))) as pool:
            list(pool.map(self._one, self.jobs))
        if self._detached:
            return
        ok = [j.name for j in self.jobs if self.results.get(j.key) == 0]
        bad = [j for j in self.jobs if self.results.get(j.key) != 0]
        self._say("")
        self._say(f"{self.title}: {len(ok)} ok, {len(bad)} failed" + (" (stopped)" if self._stopped else ""))
        if ok:
            self._say("ok:     " + ", ".join(ok))
        if bad:
            self._say("failed: " + ", ".join(j.name for j in bad) + " (still marked)")
        if self._finished:
            self._finished([j.key for j in bad])
        self.exit_code = 0 if not bad else 1

    def snapshot(self):
        with self._lock:
            return list(self.lines), self.count

    @property
    def running(self) -> bool:
        return self.exit_code is None

    def stop(self) -> None:
        """Stops every row still running; none not yet started starts."""
        self._stopped = True
        with self._lock:
            streams = list(self._streams)
        for s in streams:
            try:
                s.stop()
            except Exception:
                pass

    def wait(self) -> int:
        while self.exit_code is None:
            time.sleep(0.1)
        return self.exit_code
