"""The runs history (`:runs`): every action the live view runs for you
(a form's Run or Apply, a guest verb, a marked-rows action) is kept with
when, where, the action, its arguments (secret inputs masked), its exit code,
how long it took and its output (the last MAX_OUTPUT bytes).

They live in $XDG_STATE_HOME/h9g/runs (paths.state_dir(): outside the repo),
one `<id>.json` and `<id>.log` per run, mode 0600; the newest KEEP are kept.
H9G_RUNS=0 keeps none. Reading and writing errors only cost the history.
Background work (tables refreshing, describe, watches, probes) isn't a run.

A run in a process of its own (keeper.py) is written as it goes: begin()
makes its files and <id>.lock, held (flock) while that process lives."""

import fcntl
import json
import os
import random
import time
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

from . import paths

KEEP = 200
MAX_OUTPUT = 1 << 20


@dataclass
class Run:
    id: str
    started: float
    host: str                    # the host it ran on (or from, for a context or a guest)
    where: str                   # host, host/guest or host ct/105 container/web
    book: str                    # the playbook's name on that host
    script: str                  # its id (discovery.Script.id), to find it again
    title: str                   # what the live view called it ("compose up", "reboot")
    args: List[str]              # without --yes; secret values masked
    target: Dict[str, str] = field(default_factory=dict)   # a VM entered over ssh: its TARGET_*
    masked: bool = False         # an argument was masked: it can't run again as it was
    exit_code: Optional[int] = None
    duration: float = 0.0
    snapshot: str = ""           # its safety snapshot (STANDARD.md §7.7): the snapshot row's id (105@h9g-auto-...)
    snapshot_book: str = ""      # and the host's playbook that has it (snapshots): u in :runs undoes
    via: str = ""                # the connection it used (STANDARD.md §16): ssh or api ("": not known)


def enabled() -> bool:
    return os.environ.get("H9G_RUNS", "1") != "0"


def folder() -> str:
    return os.path.join(paths.state_dir(), "runs")


def new_id(now: float) -> str:
    """Sorts by time: milliseconds, then a random tail for runs started together."""
    return f"{int(now * 1000):014d}-{random.randrange(16 ** 4):04x}"


def _write(path: str, data: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(data)


def save(run: Run, output: str) -> None:
    """Writes the run and its output, then drops the oldest past KEEP."""
    if not enabled():
        return
    d = folder()
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        raw = output.encode("utf-8", "replace")
        if len(raw) > MAX_OUTPUT:
            output = "[earlier output cut]\n" + raw[-MAX_OUTPUT:].decode("utf-8", "ignore")
        _write(os.path.join(d, run.id + ".log"), output)
        _write(os.path.join(d, run.id + ".json"), json.dumps(asdict(run), indent=1) + "\n")
        prune()
    except OSError:
        pass


def prune() -> None:
    """Drops the oldest runs past KEEP, never one still running."""
    d = folder()
    ids = sorted(n[:-5] for n in os.listdir(d) if n.endswith(".json"))
    for old in ids[:-KEEP]:
        if not alive(old):
            _drop(old)


def _drop(run_id: str) -> None:
    for ext in (".json", ".log", ".lock"):
        try:
            os.unlink(os.path.join(folder(), run_id + ext))
        except OSError:
            pass


# ------------------------------------------------------------------ a kept run (keeper.py)

def log_path(run_id: str) -> str:
    return os.path.join(folder(), run_id + ".log")


def _lock_path(run_id: str) -> str:
    return os.path.join(folder(), run_id + ".lock")


def begin(run: Run) -> int:
    """A kept run's files, before it starts: its lock's descriptor, held
    (whoever inherits it holds it too)."""
    os.makedirs(folder(), mode=0o700, exist_ok=True)
    fd = os.open(_lock_path(run.id), os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _write(log_path(run.id), "")
        _replace(os.path.join(folder(), run.id + ".json"), json.dumps(asdict(run), indent=1) + "\n")
    except BaseException:
        os.close(fd)
        _drop(run.id)
        raise
    return fd


def abandon(run: Run) -> None:
    """A run that never started: no trace of it."""
    _drop(run.id)


def finish(run: Run, code: Optional[int]) -> None:
    """A kept run ended (its process says so): its exit code, its output
    capped, then its lock goes."""
    run.exit_code = code
    run.duration = max(0.0, time.time() - run.started)
    try:
        path = log_path(run.id)
        size = os.path.getsize(path)
        if size > MAX_OUTPUT:
            with open(path, "rb") as fh:
                fh.seek(size - MAX_OUTPUT)
                _replace(path, "[earlier output cut]\n" + fh.read().decode("utf-8", "ignore"))
        _replace(os.path.join(folder(), run.id + ".json"), json.dumps(asdict(run), indent=1) + "\n")
        prune()
        os.unlink(_lock_path(run.id))
    except OSError:
        pass


def _replace(path: str, data: str) -> None:
    """The whole file at once: a reader never sees half of it."""
    _write(path + ".new", data)
    os.replace(path + ".new", path)


def alive(run_id: str) -> bool:
    """Its process still runs (it holds the lock)."""
    return _holder(run_id) is not None


def _holder(run_id: str) -> Optional[int]:
    """The process holding a run's lock (0: not written yet), None when nobody does."""
    try:
        fd = os.open(_lock_path(run_id), os.O_RDONLY)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return None
    except OSError:
        text = os.read(fd, 32)
        return int(text) if text.isdigit() else 0
    finally:
        os.close(fd)


def signal_run(run_id: str, sig: int) -> None:
    """Signals a kept run's process, only while it holds its lock."""
    pid = _holder(run_id)
    if pid:
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def load() -> List[Run]:
    """Every kept run, newest first (a file that doesn't read is skipped);
    none while the history is off."""
    if not enabled():
        return []
    d = folder()
    try:
        names = sorted((n for n in os.listdir(d) if n.endswith(".json")), reverse=True)
    except OSError:
        return []
    return [run for run in (read(n[:-5]) for n in names) if run is not None]


def read(run_id: str) -> Optional[Run]:
    """One run, or None when its file is gone or doesn't read."""
    try:
        with open(os.path.join(folder(), run_id + ".json"), encoding="utf-8") as fh:
            raw = json.load(fh)
        run = Run(**{k: raw[k] for k in Run.__dataclass_fields__ if k in raw})
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return run if run.id == run_id and isinstance(run.args, list) else None


def output(run: Run) -> str:
    try:
        with open(os.path.join(folder(), run.id + ".log"), encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return "(its output is gone)"


def describe(run: Run) -> str:
    """The run's header lines and its output, for its pane."""
    when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(run.started))
    state = f"exit {run.exit_code}" if run.exit_code is not None else "still running" if alive(run.id) \
        else "cut off (its process was killed): whether it finished isn't known"
    lines = [f"ran:     {when}, {took(run)}, {state}", f"where:   {run.where}",
             f"action:  {run.book} ({run.script})", "args:    " + (" ".join(shown(run.args)) or "(none)")]
    if run.via:
        lines.append(f"via:     {'its API' if run.via == 'api' else 'ssh'}")
    if run.masked:
        lines.append("         a secret input was given: r can't run it again as it was")
    if run.snapshot:
        lines.append(f"snapshot: {run.snapshot}, taken first ({run.snapshot_book}): u undoes the run")
    return "\n".join(lines) + "\n\n" + output(run)


def shown(args: List[str]) -> List[str]:
    """The arguments you gave: without the row and context ones h9g adds
    (--h9g-*) or the --action the title already names."""
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a == "--action" or a.startswith("--h9g-"):
            skip = "=" not in a
        else:
            out.append(a)
    return out


def took(run: Run) -> str:
    s = run.duration
    return f"{s:.1f}s" if s < 60 else f"{int(s // 60)}m{int(s % 60):02d}s"


class Recorder:
    """Keeps one run: started now; finish() writes it once with its output."""

    def __init__(self, run: Run):
        self.run = run
        self.done = False

    def finish(self, code: Optional[int], text: str) -> None:
        if self.done:
            return
        self.done = True
        self.run.exit_code = code
        self.run.duration = max(0.0, time.time() - self.run.started)
        save(self.run, text)
