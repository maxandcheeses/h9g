"""Run a discovered script with the h9g environment."""

import os
import sys
import time
from typing import Dict, List, Optional

from . import actcache, connect, manifest, packs, runtime, supervise
from .discovery import Script, pick_action

INTERRUPTED = supervise.INTERRUPTED


class PrepareError(Exception):
    """A playbook that can't run: an unusable pack or a bad runtime config."""
    code = 126


class UsageError(PrepareError):
    """A v3 action's inputs are wrong or missing (inputs.InputError): exit 2."""
    code = 2


class HelpShown(PrepareError):
    """--help on a v3 action: its text, made from the manifest; nothing ran."""
    code = 0


DRIVER = "h9g-run.sh"


def v3_env(script: Script, args: List[str], settings: Dict[str, str], ask: bool = False) -> Dict[str, str]:
    """A v3 action's environment from its arguments (inputs.py): its inputs
    as H9G_IN_*, the row it acts on (H9G_TARGET, H9G_ROW_*), the guest it
    is about (H9G_GUEST, from --h9g-guest), the context it runs in
    (H9G_CONTEXT, H9G_INNER: STANDARD.md §7.10), and what
    h9g-run.sh needs (H9G_CHANGES, H9G_ONLY_PLAN, HOMELAB_ASSUME_YES).
    `settings` are the ones it may read (a setting default reads only
    those). `ask`: prompt in this terminal for missing required inputs."""
    from . import inputs as I
    a = script.v3
    try:
        given, own = I.parse_args(a.inputs, args)
    except I.InputError as exc:
        raise UsageError(f"{script.id}: {exc}")
    if own["help"]:
        from . import clihelp
        raise HelpShown(clihelp.action_help(script))
    values = I.with_defaults(a.inputs, given, settings)
    if ask and I.missing(a.inputs, values):
        try:
            values = I.prompt(a.inputs, values)
        except I.InputError as exc:
            raise UsageError(f"{script.id}: {exc}")
    lack = I.missing(a.inputs, values)
    if lack:
        raise UsageError(f"{script.id}: {', '.join(i.flag for i in lack)} "
                         f"{'is' if len(lack) == 1 else 'are'} required (try --help)")
    if a.on and a.on != "host" and not own["target"]:
        raise UsageError(f"{script.id}: acts on a {a.on}: name one ({a.on}/ID)")
    env = I.to_env(a.inputs, values)
    env["H9G_ACTION"] = script.id
    env["H9G_OUTPUT"] = a.output
    if own["target"]:
        env["H9G_TARGET"] = str(own["target"])
    if own["guest"]:                               # it runs inside this guest (for: guest:<kind>)
        if not script.meta.get("guests"):
            raise UsageError(f"{script.id}: doesn't run on guests")
        env["H9G_GUEST"] = str(own["guest"])
    if own["context"]:                             # it runs inside an entered row (STANDARD.md §7.10)
        env["H9G_CONTEXT"] = str(own["context"])
        env["H9G_INNER"] = str(own["inner"])       # lib/common.sh's SSH_INNER: every remote command goes there
        if own["inner_tty"]:
            env["H9G_INNER_TTY"] = str(own["inner_tty"])   # its SSH_INNER_TTY (docker exec -it)
    for col, cell in own["rows"].items():          # type: ignore[union-attr]
        env["H9G_ROW_" + col.upper().replace("-", "_")] = cell
    if own["fresh"]:
        env["H9G_FRESH"] = "1"
    if a.changes:
        env["H9G_CHANGES"] = "1"
        if own["phase"] == "plan":
            env["H9G_ONLY_PLAN"] = "1"
        if own["yes"]:
            env["HOMELAB_ASSUME_YES"] = "1"
    return env


def local_paths(script: Script, env: Dict[str, str]) -> List["runtime.LocalPath"]:
    """The paths on this machine a v3 action was given (inputs with `local`,
    STANDARD.md §7.13), checked: one to read must exist; one to write is an
    existing folder, or a new name in one. Only the core's playbooks get
    them (a pack's never: lint pack-grant); runtime.py mounts each, alone,
    for this run."""
    out: List[runtime.LocalPath] = []
    for inp in script.v3.inputs:
        value = env.get(inp.env, "")
        if not inp.local or not value:
            continue
        if script.pack is not None:
            raise PrepareError(f"refusing to run {script.id}: a pack's action never gets a path on this machine "
                               f"({inp.flag})")
        path = os.path.normpath(value)
        if inp.local == "read" and not os.path.lexists(path):
            raise UsageError(f"{script.id}: {inp.flag}: no such file or folder here: {path}")
        if inp.local == "write" and not os.path.isdir(path) and not os.path.isdir(os.path.dirname(path)):
            raise UsageError(f"{script.id}: {inp.flag}: no folder {os.path.dirname(path)} here")
        if "," in path:                             # the engine's --mount can't say it
            raise UsageError(f"{script.id}: {inp.flag}: a path with a comma can't be mounted: {path}")
        out.append(runtime.LocalPath(inp.env, path, inp.local))
    return out


def prepare(script: Script, args: List[str], settings: Dict[str, str], root: str, tty: bool,
            ask: bool = False):
    """How to run `script` (runtime.Invocation). A group runs the action its
    arguments pick (discovery.pick_action). A playbook config/access.local.json
    denies never runs, however it was started. A pack's playbook is checked
    again right before it runs (the checkout may have changed since it was
    listed), gets only the manifest settings its @settings names and the
    mounts its @mounts names, and runs with its own checkout and lib/
    (runtime.py; never in system mode unless allowed). A v3 action gets its
    arguments as inputs (v3_env), checked here before anything runs, and
    runs through lib/h9g-run.sh (its phases). Its connection (STANDARD.md
    §16) is the first of its `uses` the host has (only ssh inside a
    context; for a pack, only those its manifest's `connections` name):
    H9G_VIA, and with api the token copy made for this run (connect.py)."""
    try:
        script, args = pick_action(script, args)
    except LookupError as exc:
        raise PrepareError(f"cannot run {script.id}: {exc}")
    if script.denied:
        raise PrepareError(f"refusing to run {script.id}: {script.denied}")
    settings = {k: v for k, v in settings.items() if not k.startswith("H9G_")}   # h9g's own, never config's
    host_api = connect.api_of(settings)             # before a pack's settings filter: h9g reads them, not it
    settings = {k: v for k, v in settings.items() if not connect.TOKEN_KEY_RE.search(k)}   # no run sees them
    pack_path = None
    allowed = connect.CONNECTIONS
    if script.pack is not None:
        pack = packs.inspect(root, script.pack.name, script.pack.path)
        if not pack.usable or pack.head != script.pack.head:
            raise PrepareError(f"refusing to run {script.id}: pack '{pack.name}' is {pack.state}: "
                               f"{pack.problem or 'changed since it was listed'}")
        settings = packs.pack_settings(settings, pack, script.settings)
        pack_path = pack.path
        allowed = tuple(pack.manifest.connections) if pack.manifest else ("ssh",)
    driver = None
    local: List[runtime.LocalPath] = []
    if script.v3 is not None:
        settings.update(v3_env(script, args, settings, ask=ask))
        args, driver = [], os.path.join(root, "lib", DRIVER)
        local = local_paths(script, settings)
    settings["HOMELAB_SCRIPT_ID"] = script.id
    a = script.v3
    via = "ssh"
    if a is not None:
        try:
            via = connect.pick(a.uses, None if settings.get("H9G_CONTEXT") else host_api, allowed)
        except connect.ConnectError as exc:
            raise PrepareError(f"cannot run {script.id}: {exc}")
        settings["H9G_VIA"] = via
        if via == "api":
            bad = connect.problems(host_api)
            if bad:
                raise PrepareError(f"cannot run {script.id} over the API: " + "; ".join(bad))
    if a is not None and a.changes and settings.get("H9G_ONLY_PLAN") != "1":
        actcache.forget(script.id)                  # what its playbook's cached actions said may be old now
    if a is not None and a.cache and not tty:       # STANDARD.md §15 cache: its output while fresh
        key = actcache.key(script.id, settings)
        if settings.get("H9G_FRESH") != "1":
            kept = actcache.fresh(script.id, key, manifest.seconds(a.cache))
            if kept is not None:
                return actcache.replay(kept)
    grant = None
    try:
        cfg = runtime.load_config(root)
        runtime.ensure_image(cfg, root)
        if via == "api":                            # the token is read, and copied for this run, only now
            try:
                value = connect.read_token(host_api)
            except (connect.ConnectError, OSError) as exc:
                raise PrepareError(f"cannot run {script.id} over the API: {exc}")
            ca = host_api.ca if host_api.ca in ("", "system") else os.path.abspath(os.path.expanduser(host_api.ca))
            grant = runtime.ApiGrant(host_api.url, connect.token_copy(value), host_api.pin, ca)
        inv = runtime.prepare(cfg, root, script.path, args, settings, pack_path=pack_path, tty=tty,
                              mounts=script.mounts, driver=driver, local=local, api=grant)
    except runtime.RuntimeConfigError as exc:
        if grant is not None:
            os.unlink(grant.token_path)
        raise PrepareError(f"cannot run {script.id}: {exc}")
    except BaseException:
        if grant is not None:
            try:
                os.unlink(grant.token_path)
            except OSError:
                pass
        raise
    if a is not None and a.cache and not tty:
        inv = actcache.keep(inv, script.id, key)
    return inv


# ------------------------------------------------------------------ recipes

def recipe_of(script: Script, args: List[str]):
    """(the recipe action, its arguments) when a run of `script` picks a
    recipe action (recipe.py), else None."""
    try:
        picked, rest = pick_action(script, list(args))
    except LookupError:
        return None
    return (picked, rest) if picked.v3 is not None and picked.v3.recipe else None


def find_script(root: str, script_id: str) -> Script:
    from .discovery import discover_all
    found = next((s for s in discover_all(root)[0] if s.id == script_id), None)
    if found is None:
        raise PrepareError(f"no playbook {script_id}")
    return found


def recipe_prepare(picked: Script, args: List[str], settings: Dict[str, str], root: str, ask: bool = False):
    """A recipe's steps (recipe.steps), what it starts with (its inputs,
    {target}, {guest}) and h9g's own words (yes, phase), checked as prepare
    checks a playbook: access, its pack, its inputs, and its steps against
    the playbooks they name (recipe.check). Nothing runs here."""
    from . import inputs as I
    from . import recipe as R
    from .discovery import discover_all
    if picked.denied:
        raise PrepareError(f"refusing to run {picked.id}: {picked.denied}")
    allowed = {k: v for k, v in settings.items() if not k.startswith("H9G_")}
    if picked.pack is not None:
        pack = packs.inspect(root, picked.pack.name, picked.pack.path)
        if not pack.usable or pack.head != picked.pack.head:
            raise PrepareError(f"refusing to run {picked.id}: pack '{pack.name}' is {pack.state}: "
                               f"{pack.problem or 'changed since it was listed'}")
        allowed = packs.pack_settings(allowed, pack, picked.settings)
    a = picked.v3
    try:
        given, own = I.parse_args(a.inputs, args)
    except I.InputError as exc:
        raise UsageError(f"{picked.id}: {exc}")
    if own["help"]:
        from . import clihelp
        raise HelpShown(clihelp.action_help(picked))
    values = I.with_defaults(a.inputs, given, allowed)
    if ask and I.missing(a.inputs, values):
        try:
            values = I.prompt(a.inputs, values)
        except I.InputError as exc:
            raise UsageError(f"{picked.id}: {exc}")
    lack = I.missing(a.inputs, values)
    if lack:
        raise UsageError(f"{picked.id}: {', '.join(i.flag for i in lack)} "
                         f"{'is' if len(lack) == 1 else 'are'} required (try --help)")
    if a.on and a.on != "host" and not own["target"]:
        raise UsageError(f"{picked.id}: acts on a {a.on}: name one ({a.on}/ID)")
    scripts = discover_all(root)[0]
    problems = R.check(picked, scripts)
    if problems:
        raise PrepareError(f"recipe {picked.id} can't run: " + "; ".join(problems))
    seeds = {k: ("\n".join(v) if isinstance(v, list) else str(v)) for k, v in values.items()}
    for k in R.CONTEXT_KEYS:
        if own[k]:
            seeds[k] = str(own[k])
    steps = R.steps(picked, seeds, scripts, guest=str(own["guest"] or ""))
    return steps, seeds, own


def recipe_stream(picked: Script, args: List[str], settings: Dict[str, str], root: str, ask: bool = False,
                  prepared=None):
    """A recipe as a Stream: its plan alone (--h9g-phase plan, and a recipe
    that changes something without --yes, which then exits 1), or its steps
    running (recipe.RecipeRun), each started through stream_script."""
    from . import recipe as R
    steps, seeds, own = prepared or recipe_prepare(picked, args, settings, root, ask=ask)
    plan = [f"Recipe {picked.v3.label or picked.v3.name}: {len(steps)} step(s), each with its own access and settings"]
    plan += ["::h9g plan\t" + line for line in R.plan_lines(steps)]
    if own["phase"] == "plan":
        return R.Said("\n".join(plan), 0)
    if picked.v3.changes and not own["yes"]:
        return R.Said("\n".join(plan + ["Nothing changed: it runs with --yes."]), 1)

    def start(sid: str, words: List[str], env: Dict[str, str]):
        return stream_script(find_script(root, sid), words, env, root)
    return R.RecipeRun(steps, seeds, settings, start)


def run_recipe(picked: Script, args: List[str], settings: Dict[str, str], root: str) -> int:
    """A recipe attached to this terminal: one that changes something runs
    only with --yes (the live view's Run); without it, its plan and nothing
    else. Then its steps' output as they run. Ctrl-C stops the step running;
    no later one starts."""
    from . import recipe as R
    tty = sys.stdin.isatty() and sys.stdout.isatty()
    try:
        prepared = recipe_prepare(picked, args, settings, root, ask=tty)
        steps, _, own = prepared
    except HelpShown as exc:
        print(exc)
        return 0
    except PrepareError as exc:
        print(exc, file=sys.stderr)
        return exc.code
    if picked.v3.changes and not own["yes"] and own["phase"] != "plan":
        print(f"Recipe {picked.v3.label or picked.v3.name}:")
        for line in R.plan_lines(steps):
            print(f"  {line}")
        print("Nothing changed: it runs with --yes.", file=sys.stderr)
        return 1
    run = recipe_stream(picked, args, settings, root, prepared=prepared)
    seen = 0
    try:
        while True:
            ended = not run.running
            lines, count = run.snapshot()
            for line in (lines[-(count - seen):] if count > seen else []):
                print(line[len("::h9g plan\t"):] if line.startswith("::h9g plan\t") else line, flush=True)
            seen = count
            if ended:
                return run.exit_code if run.exit_code is not None else 1
            time.sleep(0.1)
    except KeyboardInterrupt:
        run.stop()
        run.wait()
        print()
        return INTERRUPTED


def run_script(script: Script, args: List[str], settings: Dict[str, str], root: str) -> int:
    """Run the script in the foreground, attached to this terminal, in the
    configured runtime (container by default).

    Ctrl-C stops the script (see supervise.py) and returns INTERRUPTED.
    """
    rec = recipe_of(script, args)
    if rec is not None:
        return run_recipe(rec[0], rec[1], settings, root)
    try:
        tty = sys.stdin.isatty() and sys.stdout.isatty()
        inv = prepare(script, args, settings, root, tty=tty, ask=tty)
    except HelpShown as exc:
        print(exc)
        return 0
    except PrepareError as exc:
        print(exc, file=sys.stderr)
        return exc.code
    try:
        # `@interrupt: passthrough` (e.g. an interactive remote shell): Ctrl-C is a
        # keystroke for the playbook, not a stop request. Never for pack
        # playbooks, which must stay stoppable.
        try:
            picked = pick_action(script, args)[0]
        except LookupError:
            picked = script
        passthrough = script.pack is None and "passthrough" in (
            script.meta.get("interrupt", "").strip(), picked.meta.get("interrupt", "").strip())
        return supervise.run(inv.argv, inv.env, inv.cwd, cleanup=inv.cleanup, passthrough=passthrough)
    except OSError as exc:
        print(f"could not run {script.id}: {exc}")
        return 126
    finally:
        inv.done()


def capture_script(script: Script, args: List[str], settings: Dict[str, str], root: str):
    """Run a playbook without a terminal and return (exit code, stdout,
    stderr): for machine-readable modes like `guests --list`. Ctrl-C stops it
    and removes its container before re-raising."""
    import subprocess
    rec = recipe_of(script, args)
    if rec is not None:
        try:
            run = recipe_stream(rec[0], rec[1], settings, root)
        except HelpShown as exc:
            return 0, f"{exc}\n", ""
        except PrepareError as exc:
            return exc.code, "", f"{exc}\n"
        rc = run.wait()
        return rc, "\n".join(run.snapshot()[0]) + "\n", ""
    try:
        inv = prepare(script, args, settings, root, tty=False)
    except HelpShown as exc:
        return 0, f"{exc}\n", ""
    except PrepareError as exc:
        return exc.code, "", f"{exc}\n"
    try:
        proc = subprocess.run(inv.argv, env=inv.env, cwd=inv.cwd, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True)
    except KeyboardInterrupt:
        inv.cleanup()
        raise
    except OSError as exc:
        return 126, "", f"could not run {script.id}: {exc}\n"
    finally:
        inv.done()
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
        self._inv.done()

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
    rec = recipe_of(script, args)
    if rec is not None:
        try:
            return recipe_stream(rec[0], rec[1], settings, root)
        except PrepareError as exc:
            raise StreamError(str(exc))
    try:
        inv = prepare(script, args, settings, root, tty=False)
    except PrepareError as exc:
        raise StreamError(str(exc))
    try:
        proc = subprocess.Popen(inv.argv, env=inv.env, cwd=inv.cwd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    except OSError as exc:
        inv.done()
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
        self._inv.done()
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
