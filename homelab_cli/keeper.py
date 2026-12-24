"""Runs that outlive the live view: an action that changes things (Run or
Apply, a guest verb, a marked row, an undo) runs in a small process of its
own, so quitting h9g, closing its terminal or a crash doesn't cut an upgrade
in half. `:runs` lists it (in any h9g) and reopens its output.

  start(root, run, calls)   the live view's side: writes the run's files, starts
                            the process (its own session, no terminal) and
                            returns a Kept
  Kept                      follows a kept run through its files: runner.Stream's
                            interface (running, exit_code, snapshot, stop, wait)
  main()                    the process: each call through runner.stream_script
                            (access rules, pack checks and sandbox as always),
                            its output into <id>.log as it comes

The calls (their settings and inputs may hold secrets) go over the process's
stdin: never on its command line, never in a file. <id>.lock is held
(flock) while the process lives and names it, so a run whose process died is
never taken for a running one, and stop() never signals another process.
Nobody can answer a question here: a playbook's stdin is empty, so one that
asks fails and says so in its output. With the history off (H9G_RUNS=0)
there are no files to follow: the live view runs it itself, and quitting
stops it."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import asdict
from typing import Dict, List, Optional, Tuple

from . import runs

Call = Tuple[str, List[str], Dict[str, str]]     # playbook id, arguments, settings
KILLED = 137               # the exit code shown for a run whose process was killed
BOOT = "import sys; sys.path.insert(0, sys.argv[1]); from homelab_cli import keeper; sys.exit(keeper.main())"


def start(root: str, run: "runs.Run", calls: List[Call]) -> "Kept":
    """Start `calls`, one after another (the first that fails is the last),
    as the run `run`. OSError when its files or its process can't be made."""
    lock = runs.begin(run)
    try:
        code = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        proc = subprocess.Popen([sys.executable, "-I", "-c", BOOT, code], stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True, pass_fds=(lock,))
        os.ftruncate(lock, 0)
        os.pwrite(lock, str(proc.pid).encode(), 0)
        kept = Kept(run)
        try:
            with proc.stdin:
                proc.stdin.write(json.dumps({"root": root, "run": asdict(run), "lock": lock,
                                             "calls": [list(c) for c in calls]}).encode())
        except BrokenPipeError:
            pass                                 # it died at once: Kept says so
        threading.Thread(target=proc.wait, daemon=True).start()     # no zombie while h9g is open
        return kept
    except BaseException:
        runs.abandon(run)
        raise
    finally:
        os.close(lock)                           # the process holds it now


class Kept:
    """A kept run, followed through its files."""

    MAX_LINES = 5000

    def __init__(self, run: "runs.Run"):
        self.run = run
        self.lines: deque = deque(maxlen=self.MAX_LINES)
        self.count = 0
        self.exit_code: Optional[int] = None
        self._lock = threading.Lock()
        self._rest = b""
        self._fh = open(runs.log_path(run.id), "rb")     # kept open: finishing replaces the file

    @property
    def running(self) -> bool:
        if self.exit_code is None and not runs.alive(self.run.id):
            ended = runs.read(self.run.id)
            code = ended.exit_code if ended is not None else None
            self.exit_code = KILLED if code is None else code
        return self.exit_code is None

    def snapshot(self):
        with self._lock:
            data = self._rest + self._fh.read()
            *whole, self._rest = data.split(b"\n")
            for raw in whole:
                self.lines.append(raw.decode("utf-8", "replace"))
                self.count += 1
            return list(self.lines), self.count

    def stop(self) -> None:
        """Ends the run and waits for it (its container goes too)."""
        runs.signal_run(self.run.id, signal.SIGTERM)
        until = time.monotonic() + 8             # Stream.stop's own steps take up to 4
        while self.running and time.monotonic() < until:
            time.sleep(0.05)

    def wait(self) -> int:
        while self.running:
            time.sleep(0.1)
        return self.exit_code if self.exit_code is not None else KILLED


# ------------------------------------------------------------------ the process

def _follow(stream, say, stopped: List[int]) -> int:
    """A stream's lines to say() as they come, until it ends."""
    seen, told = 0, False
    while True:
        if stopped and not told:
            told = True
            stream.stop()
        ended = not stream.running
        lines, count = stream.snapshot()
        if count > seen:
            say(lines[-(count - seen):])
            seen = count
        if ended:
            return stream.exit_code
        time.sleep(0.1)


def main() -> int:
    stopped: List[int] = []                      # not an Event: its lock could deadlock in a handler
    signal.signal(signal.SIGTERM, lambda *_: stopped.append(1))
    for sig in (signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, signal.SIG_IGN)
    job = json.loads(sys.stdin.buffer.read())
    os.set_inheritable(job["lock"], False)       # no playbook holds it
    run = runs.Run(**job["run"])
    from . import runner
    code: Optional[int] = None
    with open(runs.log_path(run.id), "ab") as log:
        def say(lines: List[str]) -> None:
            log.write("".join(line + "\n" for line in lines).encode("utf-8", "replace"))
            log.flush()
        try:
            for script, args, settings in job["calls"]:
                if stopped:
                    code = runner.INTERRUPTED if code is None else code
                    say(["[stopped]"])
                    break
                stream = runner.stream_script(runner.find_script(job["root"], script), args, settings, job["root"])
                rc = _follow(stream, say, stopped)
                if code is None:                 # the run's exit code is its first call's (the change itself)
                    code = rc
                elif rc:
                    say([f"[{args[args.index('--action') + 1] if '--action' in args else script}: exit {rc}]"])
                if rc:
                    break
        except (runner.PrepareError, runner.StreamError) as exc:
            say(str(exc).splitlines())
            code = 126 if code is None else code
        except Exception as exc:                 # never end without saying why
            say([f"h9g couldn't finish this run: {type(exc).__name__}: {exc}"])
            code = 1 if code is None else code
    runs.finish(run, code)
    return 0
