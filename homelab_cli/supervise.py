"""Run a playbook attached to the terminal while keeping control of Ctrl-C.

Why not just let Ctrl-C through: in container mode `docker run -t` puts the
terminal in raw mode, so Ctrl-C reaches the container as a keystroke and the
CLI never sees it, and a playbook may ignore it. Here the CLI runs the
command on a pseudo-terminal it owns and relays keystrokes, so it sees every
Ctrl-C:

  1st Ctrl-C   passed to the playbook (as a keystroke on its terminal, which
               becomes SIGINT there), then after GRACE seconds the playbook is
               stopped: its container is removed and its process group gets
               SIGTERM, then SIGKILL.
  2nd Ctrl-C   stop it immediately.

A playbook that handles Ctrl-C itself (e.g. to stop following a log and go
back to its own questions) prints HANDLED (lib/common.sh: interrupt_handled); the
pending stop is then cancelled. Two Ctrl-C within FORCE_WINDOW seconds always
force a stop, so a playbook can't make itself unstoppable.

Without a terminal (piped input, cron) the command runs in its own process
group and Ctrl-C/SIGINT to the CLI is forwarded the same way.
Returns the exit code, or INTERRUPTED (130) if the user stopped it.
"""

import os
import select
import signal
import subprocess
import sys
import time
from typing import Callable, Dict, List, Optional

GRACE = 3.0        # after the first Ctrl-C, before forcing a stop
KILL_GRACE = 2.0   # after SIGTERM, before SIGKILL
FORCE_WINDOW = 1.0  # two Ctrl-C this close together always force a stop
INTERRUPTED = 130
NOTICE = b"\r\n\033[33m^C stopping the playbook (Ctrl-C again to force)\033[0m\r\n"
HANDLED = b"\033]777;homelab-interrupt-handled\007"  # an OSC sequence terminals ignore


def _exit_code(status: int) -> int:
    if os.WIFEXITED(status):
        return os.WEXITSTATUS(status)
    if os.WIFSIGNALED(status):
        return 128 + os.WTERMSIG(status)
    return 1


def _killpg(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


class _Stopper:
    """Escalates from interrupt to SIGTERM to SIGKILL for a process group."""

    def __init__(self, pid: int, cleanup: Callable[[], None], soft_interrupt: Callable[[], None]):
        self.pid = pid
        self.cleanup = cleanup
        self.soft_interrupt = soft_interrupt
        self.count = 0
        self.last_press: Optional[float] = None  # monotonic() may start near 0: don't use 0 as "never"
        self.first_at: Optional[float] = None
        self.term_at: Optional[float] = None
        self.killed = False

    @property
    def interrupted(self) -> bool:
        return self.count > 0

    def interrupt(self) -> None:
        now = time.monotonic()
        quick = self.last_press is not None and now - self.last_press < FORCE_WINDOW
        self.last_press = now
        self.count += 1
        if quick:
            self.force()
        elif self.count == 1:
            self.first_at = time.monotonic()
            self.soft_interrupt()
        else:
            self.force()

    def _cleanup(self) -> None:
        try:
            self.cleanup()
        except Exception:
            pass

    def terminate(self) -> None:
        if self.term_at is None:
            self.term_at = time.monotonic()
            self._cleanup()  # e.g. remove the container: killing the client alone leaves it running
            _killpg(self.pid, signal.SIGTERM)

    def handled(self) -> None:
        """The playbook dealt with the interrupt itself: cancel the pending stop."""
        if self.term_at is None and not self.killed:
            self.count = 0
            self.first_at = None

    def finish(self) -> None:
        """After an interrupted run: make sure nothing is left behind (the
        container may still be shutting down after its client exited)."""
        if self.interrupted:
            self._cleanup()

    def force(self) -> None:
        if not self.killed:
            self.killed = True
            self._cleanup()
            _killpg(self.pid, signal.SIGKILL)

    def tick(self) -> None:
        now = time.monotonic()
        if self.first_at is not None and self.term_at is None and now - self.first_at > GRACE:
            self.terminate()
        if self.term_at is not None and not self.killed and now - self.term_at > KILL_GRACE:
            self.force()


def run(argv: List[str], env: Dict[str, str], cwd: Optional[str] = None,
        cleanup: Callable[[], None] = lambda: None, passthrough: bool = False) -> int:
    """passthrough: Ctrl-C goes to the playbook as a keystroke (an interactive
    shell); the user leaves with the playbook's own exit (e.g. `exit`)."""
    if os.name == "posix" and sys.stdin.isatty() and sys.stdout.isatty():
        return _run_pty(argv, env, cwd, cleanup, passthrough)
    return _run_plain(argv, env, cwd, cleanup)


# ------------------------------------------------------------------ plain

def _run_plain(argv, env, cwd, cleanup) -> int:
    proc = subprocess.Popen(argv, env=env, cwd=cwd, start_new_session=True)
    stopper = _Stopper(proc.pid, cleanup, lambda: _killpg(proc.pid, signal.SIGINT))
    pending = []
    previous = signal.signal(signal.SIGINT, lambda *_: pending.append(1))
    try:
        while True:
            try:
                code = proc.wait(timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                pass
            while pending:
                pending.pop()
                stopper.interrupt()
            stopper.tick()
    finally:
        signal.signal(signal.SIGINT, previous)
    stopper.finish()
    return INTERRUPTED if stopper.interrupted else code


# ------------------------------------------------------------------ pty

def _run_pty(argv, env, cwd, cleanup, passthrough=False) -> int:
    import fcntl
    import pty
    import termios
    import tty

    stdin_fd, stdout_fd = sys.stdin.fileno(), sys.stdout.fileno()
    sys.stdout.flush()
    pid, master = pty.fork()
    if pid == 0:  # child: the pty is its controlling terminal
        try:
            if cwd:
                os.chdir(cwd)
            os.execvpe(argv[0], argv, env)
        except Exception as exc:
            os.write(2, f"could not run {argv[0]}: {exc}\n".encode())
        os._exit(127)

    def sync_winsize(*_):
        try:
            size = fcntl.ioctl(stdin_fd, termios.TIOCGWINSZ, b"\0" * 8)
            fcntl.ioctl(master, termios.TIOCSWINSZ, size)
        except OSError:
            pass

    def write_all(fd: int, data: bytes) -> None:
        while data:
            try:
                n = os.write(fd, data)
            except BlockingIOError:
                select.select([], [fd], [], 0.1)
                continue
            data = data[n:]

    def soft_interrupt():
        write_all(stdout_fd, NOTICE)
        try:
            write_all(master, b"\x03")  # the playbook's terminal turns this into SIGINT
        except OSError:
            pass

    stopper = _Stopper(pid, cleanup, soft_interrupt)
    pending = []
    old_attrs = termios.tcgetattr(stdin_fd)
    old_winch = signal.signal(signal.SIGWINCH, sync_winsize)
    old_int = signal.signal(signal.SIGINT, lambda *_: pending.append(1))  # e.g. kill -INT from elsewhere
    sync_winsize()
    code: Optional[int] = None
    master_open = True
    try:
        tty.setraw(stdin_fd)
        while code is None:
            fds = [stdin_fd] + ([master] if master_open else [])
            try:
                readable, _, _ = select.select(fds, [], [], 0.1)
            except InterruptedError:
                readable = []
            if master in readable:
                try:
                    data = os.read(master, 65536)
                except OSError:  # EIO on Linux once the playbook's side closes
                    data = b""
                if data:
                    if HANDLED in data:
                        data = data.replace(HANDLED, b"")
                        stopper.handled()
                    write_all(stdout_fd, data)
                else:
                    master_open = False
            if stdin_fd in readable:
                data = os.read(stdin_fd, 1024)
                if b"\x03" in data and not passthrough:
                    data = data.replace(b"\x03", b"")
                    stopper.interrupt()
                if data and not stopper.interrupted:
                    try:
                        write_all(master, data)
                    except OSError:
                        pass
            while pending:
                pending.pop()
                stopper.interrupt()
            stopper.tick()
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                code = _exit_code(status)
        # Drain whatever the playbook printed last.
        if master_open:
            os.set_blocking(master, False)
            while True:
                try:
                    data = os.read(master, 65536)
                except OSError:
                    break
                if not data:
                    break
                write_all(stdout_fd, data)
    finally:
        termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_attrs)
        signal.signal(signal.SIGWINCH, old_winch)
        signal.signal(signal.SIGINT, old_int)
        os.close(master)
        if code is None:  # we're leaving abnormally (exception): don't leave it running
            stopper.force()
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass
    stopper.finish()
    return INTERRUPTED if stopper.interrupted else code
