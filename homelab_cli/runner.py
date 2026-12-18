"""Run a discovered script with the h9g environment."""

import os
import sys
from typing import Dict, List, Optional

from . import packs, runtime, supervise
from .discovery import Script, pick_action

INTERRUPTED = supervise.INTERRUPTED


class PrepareError(Exception):
    """A playbook that can't run: an unusable pack or a bad runtime config."""


def prepare(script: Script, args: List[str], settings: Dict[str, str], root: str, tty: bool):
    """How to run `script` (runtime.Invocation). A group runs the action its
    arguments pick (discovery.pick_action). A playbook config/access.local.json
    denies never runs, however it was started. A pack's playbook is checked
    again right before it runs (the checkout may have changed since it was
    listed), gets only the manifest settings its @settings names and the
    mounts its @mounts names, and runs with its own checkout and lib/
    (runtime.py; never in system mode unless allowed)."""
    try:
        script, args = pick_action(script, args)
    except LookupError as exc:
        raise PrepareError(f"cannot run {script.id}: {exc}")
    if script.denied:
        raise PrepareError(f"refusing to run {script.id}: {script.denied}")
    settings = dict(settings)
    pack_path, playbooks_dir = None, "playbooks"
    if script.pack is not None:
        pack = packs.inspect(root, script.pack.name, script.pack.path)
        if not pack.usable or pack.head != script.pack.head:
            raise PrepareError(f"refusing to run {script.id}: pack '{pack.name}' is {pack.state}: "
                               f"{pack.problem or 'changed since it was listed'}")
        settings = packs.pack_settings(settings, pack, script.settings)
        pack_path, playbooks_dir = pack.path, pack.manifest.playbooks_dir
    settings["HOMELAB_SCRIPT_ID"] = script.id
    if script.meta.get("kind", "").strip() == "chain":
        settings["HOMELAB_DENIED"] = denied_steps(script, root)
    try:
        cfg = runtime.load_config(root)
        runtime.ensure_image(cfg, root)
        return runtime.prepare(cfg, root, script.path, args, settings, pack_path=pack_path, tty=tty,
                               playbooks_dir=playbooks_dir, mounts=script.mounts)
    except runtime.RuntimeConfigError as exc:
        raise PrepareError(f"cannot run {script.id}: {exc}")


def denied_steps(chain: Script, root: str) -> str:
    """The playbooks a chain playbook may not run as steps (lib/chain.sh
    refuses them): those config/access.local.json denies in its own
    playbooks folder, as `page/name` or `page/group/action`, space-separated."""
    from .discovery import discover_all
    mine = chain.pack.name if chain.pack is not None else None
    out = []
    for s in discover_all(root)[0]:
        if s.denied and not s.is_group and (s.pack.name if s.pack is not None else None) == mine:
            out.append(s.id.split(":", 1)[1] if mine else s.id)
    return " ".join(out)


def run_script(script: Script, args: List[str], settings: Dict[str, str], root: str) -> int:
    """Run the script in the foreground, attached to this terminal, in the
    configured runtime (container by default).

    Ctrl-C stops the script (see supervise.py) and returns INTERRUPTED.
    """
    try:
        inv = prepare(script, args, settings, root, tty=sys.stdin.isatty() and sys.stdout.isatty())
    except PrepareError as exc:
        print(exc, file=sys.stderr)
        return 126
    try:
        # `@interrupt: passthrough` (e.g. an interactive remote shell): Ctrl-C is a
        # keystroke for the playbook, not a stop request. Never for pack
        # playbooks, which must stay stoppable.
        passthrough = script.pack is None and script.meta.get("interrupt", "").strip() == "passthrough"
        return supervise.run(inv.argv, inv.env, inv.cwd, cleanup=inv.cleanup, passthrough=passthrough)
    except OSError as exc:
        print(f"could not run {script.id}: {exc}")
        return 126


def capture_script(script: Script, args: List[str], settings: Dict[str, str], root: str):
    """Run a playbook without a terminal and return (exit code, stdout,
    stderr): for machine-readable modes like `guests --list`. Ctrl-C stops it
    and removes its container before re-raising."""
    import subprocess
    try:
        inv = prepare(script, args, settings, root, tty=False)
    except PrepareError as exc:
        return 126, "", f"{exc}\n"
    try:
        proc = subprocess.run(inv.argv, env=inv.env, cwd=inv.cwd, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True)
    except KeyboardInterrupt:
        inv.cleanup()
        raise
    except OSError as exc:
        return 126, "", f"could not run {script.id}: {exc}\n"
    return proc.returncode, proc.stdout, proc.stderr


class Stream:
    """A playbook running in the background without a terminal, its
    output (stdout and stderr together) collected line by line: what
    The live view shows in a pane while following a log. stop() ends it and
    removes its container."""

    MAX_LINES = 5000

    def __init__(self, inv, proc):
        import collections
        import threading
        self._inv, self._proc = inv, proc
        self.lines = collections.deque(maxlen=self.MAX_LINES)
        self.count = 0              # lines read so far (grows past MAX_LINES)
        self.exit_code = None       # set once the playbook has ended
        self._lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        try:
            for raw in iter(self._proc.stdout.readline, b""):
                with self._lock:
                    self.lines.append(raw.decode("utf-8", "replace").rstrip("\r\n"))
                    self.count += 1
        except (OSError, ValueError):
            pass
        self.exit_code = self._proc.wait()

    def snapshot(self):
        """(lines so far, total count) without racing the reader."""
        with self._lock:
            return list(self.lines), self.count

    @property
    def running(self) -> bool:
        return self.exit_code is None

    def stop(self) -> None:
        """SIGTERM to the playbook's process group, SIGKILL after 2 s, then
        remove its container (container mode)."""
        import signal
        import subprocess
        if self._proc.poll() is None:
            for sig, wait in ((signal.SIGTERM, 2), (signal.SIGKILL, 2)):
                try:
                    os.killpg(self._proc.pid, sig)
                except (ProcessLookupError, PermissionError):
                    break
                try:
                    self._proc.wait(timeout=wait)
                    break
                except subprocess.TimeoutExpired:
                    continue
        try:
            self._inv.cleanup()
        except Exception:   # cleanup is best effort; the container has --rm too
            pass


class StreamError(Exception):
    pass


def stream_script(script: Script, args: List[str], settings: Dict[str, str], root: str) -> Stream:
    """Start a playbook in the background (no terminal) and return its Stream."""
    import subprocess
    try:
        inv = prepare(script, args, settings, root, tty=False)
    except PrepareError as exc:
        raise StreamError(str(exc))
    try:
        proc = subprocess.Popen(inv.argv, env=inv.env, cwd=inv.cwd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    except OSError as exc:
        raise StreamError(f"could not run {script.id}: {exc}")
    return Stream(inv, proc)


class Terminal:
    """A playbook on a pty of its own, for the live view's shell pane: its
    output goes into a vterm.Screen (read in a thread), keys are written to
    it, and the live view never leaves the screen. close() hangs it up
    (SIGHUP to its process group, then TERM and KILL) and removes its
    container (container mode)."""

    def __init__(self, inv, rows: int, cols: int):
        import codecs
        import fcntl
        import subprocess
        import termios
        import threading
        from . import vterm
        self._inv = inv
        self.screen = vterm.Screen(rows, cols)
        self.exit_code: Optional[int] = None
        self.lock = threading.Lock()
        self.changed = threading.Event()
        master, slave = os.openpty()
        self._size(slave, rows, cols)
        env = dict(inv.env)
        env["TERM"] = "xterm-256color"

        def controlling_tty() -> None:           # the pty is the shell's terminal: Ctrl-C reaches it
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        try:
            self._proc = subprocess.Popen(inv.argv, env=env, cwd=inv.cwd, stdin=slave, stdout=slave, stderr=slave,
                                          start_new_session=True, preexec_fn=controlling_tty, close_fds=True)
        finally:
            os.close(slave)
        self._fd = master
        self._decode = codecs.getincrementaldecoder("utf-8")("replace")
        threading.Thread(target=self._read, daemon=True).start()

    @staticmethod
    def _size(fd: int, rows: int, cols: int) -> None:
        import fcntl
        import struct
        import termios
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def _read(self) -> None:
        while True:
            try:
                data = os.read(self._fd, 65536)
            except OSError:
                data = b""
            if not data:
                break
            with self.lock:
                self.screen.feed(self._decode.decode(data))
                replies, self.screen.replies = self.screen.replies, []
            for r in replies:
                self.write(r.encode())
            self.changed.set()
        self.exit_code = self._proc.wait()
        self.changed.set()

    @property
    def running(self) -> bool:
        return self.exit_code is None

    def write(self, data: bytes) -> None:
        if self.running:
            try:
                os.write(self._fd, data)
            except OSError:
                pass

    def resize(self, rows: int, cols: int) -> None:
        with self.lock:
            self.screen.resize(rows, cols)
        if self.running:
            try:
                self._size(self._fd, rows, cols)       # the kernel sends SIGWINCH
            except OSError:
                pass

    def close(self) -> None:
        import signal
        import subprocess
        if self._proc.poll() is None:
            for sig, wait in ((signal.SIGHUP, 1), (signal.SIGTERM, 2), (signal.SIGKILL, 2)):
                try:
                    os.killpg(self._proc.pid, sig)
                except (ProcessLookupError, PermissionError):
                    break
                try:
                    self._proc.wait(timeout=wait)
                    break
                except subprocess.TimeoutExpired:
                    continue
        try:
            os.close(self._fd)
        except OSError:
            pass
        try:
            self._inv.cleanup()
        except Exception:   # best effort, as Stream.stop
            pass


def terminal_script(script: Script, args: List[str], settings: Dict[str, str], root: str,
                    rows: int, cols: int) -> Terminal:
    """Start a playbook on its own pty (runner.prepare as always: access,
    pack checks, sandbox) and return its Terminal."""
    try:
        inv = prepare(script, args, settings, root, tty=True)
    except PrepareError as exc:
        raise StreamError(str(exc))
    try:
        return Terminal(inv, rows, cols)
    except OSError as exc:
        inv.cleanup()
        raise StreamError(f"could not run {script.id}: {exc}")
