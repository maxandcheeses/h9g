"""Runs a pack's fixtures (fixture.py) through the real engine in a scratch
H9G_HOME, and compares what came out."""

import difflib
import fnmatch
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .fixture import Fixture, FixtureError, load

PKG_PARENT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
HOST = "kit"                                     # the fake host's name (KIT_HOST)
ADDRESS = "kit-host.invalid"

# The kit's ssh: `ssh -G HOST` answers like ssh does; anything else runs the
# remote command here (a login shell when there is none), after the options.
FAKE_SSH = r"""#!/bin/sh
if [ "$1" = -G ]; then
  shift; [ "$1" = -F ] && shift 2; [ "$1" = -- ] && shift
  echo "hostname $1"; echo "port 22"; exit 0
fi
while [ $# -gt 0 ]; do
  case "$1" in -o|-p|-F|-l|-J|-i) shift 2 ;; --) shift; break ;; -*) shift ;; *) break ;; esac
done
shift   # destination
[ $# -gt 0 ] || exec sh -i
exec sh -c "$*"
"""


KIT_CREDENTIAL = "kit@pve!h9g=00000000-kit-0000"     # the fake host's API token (placeholder)


class _Api:
    """The fake host's API (a fixture's "api"): canned answers by method and
    path glob, every call logged ("METHOD PATH[ BODY]"). One server for the
    whole run; prepare() gives it each fixture's answers."""

    def __init__(self) -> None:
        import http.server
        import threading
        self.replies: List[dict] = []
        self.log: List[str] = []
        self.unmatched: List[str] = []
        kit = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _answer(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n).decode("utf-8", "replace") if n else ""
                call = f"{self.command} {self.path}" + (f" {body}" if body else "")
                kit.log.append(call)
                if KIT_CREDENTIAL not in (self.headers.get("Authorization") or ""):
                    code, out = 401, {"errors": "the kit's token wasn't sent"}
                else:
                    hit = next((r for r in kit.replies if r.get("method") == self.command
                                and fnmatch.fnmatchcase(self.path, r.get("path", ""))), None)
                    if hit is None:
                        kit.unmatched.append(call)
                        code, out = 501, {"errors": "no canned answer"}
                    else:
                        code, out = int(hit.get("status", 200)), hit.get("body", {"data": None})
                data = (out if isinstance(out, str) else json.dumps(out)).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = _answer

            def log_message(self, *a):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.handle_error = lambda *a: None
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@dataclass
class Result:
    fixture: Fixture
    ok: bool
    problems: List[str] = field(default_factory=list)
    exit: Optional[int] = None
    stdout: str = ""
    stderr: str = ""


def pack_name(pack_dir: str) -> str:
    """The pack's name, from its homelab-pack.json (else its folder's)."""
    try:
        with open(os.path.join(pack_dir, "homelab-pack.json"), encoding="utf-8") as fh:
            name = json.load(fh).get("name")
        if isinstance(name, str) and name:
            return name
    except (OSError, ValueError):
        pass
    return os.path.basename(os.path.abspath(pack_dir))


def fixtures(pack_dir: str) -> List[str]:
    folder = os.path.join(pack_dir, "tests", "fixtures")
    if not os.path.isdir(folder):
        return []
    return sorted(os.path.join(folder, f) for f in os.listdir(folder) if f.endswith(".json"))


def _git(*args: str, cwd: str) -> str:
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=h9g testkit",
                           "-c", "user.email=testkit@example.invalid", "-c", "commit.gpgsign=false", *args],
                          cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def _snapshot(src: str, dst: str) -> str:
    """The pack's working tree (uncommitted changes too) as one commit in a
    fresh repo at dst; returns the commit. Its .gitignore applies."""
    shutil.copytree(src, dst, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    _git("init", "-q", cwd=dst)
    _git("add", "-A", cwd=dst)
    _git("commit", "-q", "-m", "testkit snapshot", cwd=dst)
    return _git("rev-parse", "HEAD", cwd=dst)


def _platforms() -> set:
    from .. import hosts as H
    return set(H.PAGE)


class Home:
    """A scratch H9G_HOME with the packs installed and trusted, and a bin/ for
    the fake tools. Removed by close()."""

    def __init__(self, packs: Dict[str, str]):
        self.dir = tempfile.mkdtemp(prefix="h9g-testkit-")
        self.home = os.path.join(self.dir, "home")
        cfg, data = os.path.join(self.home, "config"), os.path.join(self.home, "data", "packs")
        os.makedirs(cfg)
        os.makedirs(data)
        trust = {}
        for name, src in packs.items():
            trust[name] = {"commit": _snapshot(src, os.path.join(data, name)), "trusted_at": "2026-01-01T00:00:00Z"}
        self._write(os.path.join(cfg, "trusted-packs.json"), json.dumps({"packs": trust}, indent=2) + "\n")
        self._write(os.path.join(cfg, "runtime.json"), '{"mode": "system", "allow_packs_on_system": true}\n')
        self._write(os.path.join(cfg, "access.json"), '{"rules": []}\n')
        self.bin = os.path.join(self.dir, "bin")
        os.makedirs(self.bin)
        self.api: Optional[_Api] = None

    @staticmethod
    def _write(path: str, text: str) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def close(self) -> None:
        if self.api is not None:
            self.api.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def prepare(self, fx: Fixture) -> Dict[str, str]:
        """The fixture's host, tools and log; returns the engine's environment."""
        lines = [f"KIT_HOST={ADDRESS}", f"KIT_PLATFORM={fx.platform}"] + [f"{k}={v}" for k, v in fx.settings.items()]
        if fx.api:                                # the fake host's API connection (STANDARD.md §16)
            if self.api is None:
                self.api = _Api()
            self.api.replies, self.api.log, self.api.unmatched = list(fx.api), [], []
            cred = os.path.join(self.dir, "kit.token")
            fd = os.open(cred, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(KIT_CREDENTIAL + "\n")
            lines += [f"KIT_API_URL=http://127.0.0.1:{self.api.port}", "KIT_API_PLAIN=yes", f"KIT_API_TOKEN_FILE={cred}"]
        elif self.api is not None:
            self.api.replies, self.api.log, self.api.unmatched = [], [], []
        self._write(os.path.join(self.home, "config", "local.env"), "\n".join(lines) + "\n")
        for f in os.listdir(self.bin):
            os.remove(os.path.join(self.bin, f))
        self.log = os.path.join(self.dir, "calls.log")
        for f in (self.log, self.log + ".unmatched"):
            if os.path.exists(f):
                os.remove(f)
        open(self.log, "w").close()
        replies = os.path.join(self.dir, "replies.json")
        self._write(replies, json.dumps(fx.tools))
        self._write(os.path.join(self.bin, "ssh"), FAKE_SSH)
        os.chmod(os.path.join(self.bin, "ssh"), 0o755)
        if "hostname" not in fx.tools:            # the fake host's name, not this machine's
            self._write(os.path.join(self.bin, "hostname"), f"#!/bin/sh\necho {HOST}\n")
            os.chmod(os.path.join(self.bin, "hostname"), 0o755)
        for name in fx.tools:
            body = (f"#!/bin/sh\nPYTHONPATH={shlex.quote(PKG_PARENT)} exec {shlex.quote(sys.executable)} "
                    f"-m homelab_cli.testkit.tool {shlex.quote(replies)} {shlex.quote(self.log)} {name} \"$@\"\n")
            path = os.path.join(self.bin, name)
            self._write(path, body)
            os.chmod(path, 0o755)
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("XDG_", "H9G_", "HOMELAB_")) and k != "PYTHONPATH"}
        env.update(H9G_HOME=self.home, H9G_NO_MIGRATE="1", H9G_HISTORY="", PATH=self.bin + os.pathsep + env.get("PATH", ""))
        return env

    def lint(self, name: str) -> List[str]:
        """The pack's lint errors (docs/STANDARD.md): a broken manifest would
        otherwise only show as a missing command."""
        env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "H9G_", "HOMELAB_"))}
        env.update(H9G_HOME=self.home, PYTHONPATH=PKG_PARENT)
        r = subprocess.run([sys.executable, "-m", "homelab_cli.lint", "--pack", name], env=env, cwd=self.dir,
                           capture_output=True, text=True)
        return [l.split(": ", 1)[-1] if ": error " in l else l for l in r.stdout.splitlines() if " error " in l]

    def calls(self) -> List[str]:
        with open(self.log, encoding="utf-8") as fh:
            return [l.rstrip("\n") for l in fh]

    def unmatched(self) -> List[str]:
        p = self.log + ".unmatched"
        return [l.rstrip("\n") for l in open(p, encoding="utf-8")] if os.path.exists(p) else []

    def api_calls(self) -> List[str]:
        return list(self.api.log) if self.api is not None else []

    def api_unmatched(self) -> List[str]:
        return list(self.api.unmatched) if self.api is not None else []


def _diff(what: str, want, got) -> str:
    a = json.dumps(want, indent=1).splitlines()
    b = json.dumps(got, indent=1).splitlines()
    return f"{what}:\n" + "\n".join("    " + l for l in difflib.unified_diff(a, b, "expected", "got", lineterm=""))


def compare(fx: Fixture, rc: int, out: str, err: str, calls: List[str], unmatched: List[str],
            api_calls: Optional[List[str]] = None, api_unmatched: Optional[List[str]] = None) -> List[str]:
    """What differs from the fixture's expect (empty: it passed)."""
    from .. import protocol
    got = protocol.parse(out)
    e, p = fx.expect, []
    api_calls = api_calls or []
    if unmatched:
        p.append("calls with no canned reply:\n" + "\n".join("    " + c for c in unmatched))
    if api_unmatched:
        p.append("API calls with no canned answer:\n" + "\n".join("    " + c for c in api_unmatched))
    if "api_calls" in e and api_calls != e["api_calls"]:
        p.append(_diff("api_calls", e["api_calls"], api_calls))
    for want in e.get("api_calls_contain", []):
        if not any(fnmatch.fnmatchcase(c, want) for c in api_calls):
            p.append(_diff(f"api_calls_contain: no API call matches {want!r}", [], api_calls))
    for bad in e.get("no_api_calls", []):
        hit = [c for c in api_calls if fnmatch.fnmatchcase(c, bad)]
        if hit:
            p.append(f"no_api_calls: {bad!r} was called: {hit}")
    if "exit" in e and rc != e["exit"]:
        tail = [l for l in (err + "\n" + "\n".join(got.logs)).splitlines() if l.strip()][-8:]
        p.append(f"exit: expected {e['exit']}, got {rc}" + "".join("\n    " + l for l in tail))
    if "rows" in e and got.rows != e["rows"]:
        p.append(_diff("rows", e["rows"], got.rows))
    for want in e.get("rows_contain", []):
        if not any(r[:len(want)] == want for r in got.rows):
            p.append(_diff("rows_contain: no row starts with", want, got.rows))
    for key, have in (("kv", got.kv), ("results", got.results)):
        for k, v in e.get(key, {}).items():
            if have.get(k) != v:
                p.append(f"{key}.{k}: expected {v!r}, got {have.get(k)!r}")
    if "plan" in e and got.plan != e["plan"]:
        p.append(_diff("plan", e["plan"], got.plan))
    for want in e.get("plan_contain", []):
        if not any(want in c for c in got.plan):
            p.append(_diff(f"plan_contain: no plan line has {want!r}", [], got.plan))
    for key, text in (("stdout", out), ("stderr", err)):
        for want in e.get(key, []):
            if want not in text:
                p.append(f"{key}: no {want!r} in:\n" + "\n".join("    " + l for l in text.splitlines()[-15:]))
    if "calls" in e and calls != e["calls"]:
        p.append(_diff("calls", e["calls"], calls))
    for want in e.get("calls_contain", []):
        if not any(fnmatch.fnmatchcase(c, want) for c in calls):
            p.append(_diff(f"calls_contain: no call matches {want!r}", [], calls))
    for bad in e.get("no_calls", []):
        hit = [c for c in calls if fnmatch.fnmatchcase(c, bad)]
        if hit:
            p.append(f"no_calls: {bad!r} was called: {hit}")
    return p


def run_fixture(home: Home, fx: Fixture, timeout: int = 120) -> Result:
    env = home.prepare(fx)
    if fx.playbook:                             # by id, as the live view runs a hidden one
        code = ("import sys; sys.path.insert(0, sys.argv[1])\n"
                "from homelab_cli import _route_env, hosts as H\n"
                "env = _route_env(); host = H.find(H.all_hosts(env.settings()), sys.argv[2])\n"
                "sys.exit(env.run(sys.argv[3], sys.argv[4:], host.settings(env.settings())))")
        argv = [sys.executable, "-c", code, PKG_PARENT, HOST, fx.playbook, *fx.run]
    else:
        code = "import sys; sys.path.insert(0, sys.argv[1]); from homelab_cli.engine import main; sys.exit(main(sys.argv[2:]))"
        argv = [sys.executable, "-c", code, PKG_PARENT, HOST, *fx.run]
    try:
        r = subprocess.run(argv, env=env, cwd=home.dir,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return Result(fx, False, [f"timed out after {timeout}s"])
    problems = compare(fx, r.returncode, r.stdout, r.stderr, home.calls(), home.unmatched(),
                       home.api_calls(), home.api_unmatched())
    return Result(fx, not problems, problems, r.returncode, r.stdout, r.stderr)


def run_pack(pack_dir: str, only: str = "", out=None) -> List[Result]:
    """Every fixture of a pack (whose file name contains `only`), each in the
    same scratch home; prints `ok`/`FAIL` lines (and the differences) to out."""
    out = out or sys.stdout
    pack_dir = os.path.abspath(pack_dir)
    name = pack_name(pack_dir)
    platforms = _platforms()
    results: List[Result] = []
    loaded = []
    for path in fixtures(pack_dir):
        if only and only not in os.path.basename(path):
            continue
        try:
            loaded.append(load(path, platforms))
        except FixtureError as exc:
            results.append(Result(Fixture(os.path.splitext(os.path.basename(path))[0], path, "", []), False,
                                  [str(exc)]))
    needs = {n for fx in loaded for n in fx.needs}
    packs = {name: pack_dir}
    for n in sorted(needs - {name}):
        src = os.path.join(os.path.dirname(pack_dir), n)
        if not os.path.isdir(src):
            results.append(Result(Fixture(n, "", "", []), False, [f"needs pack {n}: no {src}"]))
            continue
        packs[n] = src
    print(f"[{name}] {len(loaded)} fixture(s)", file=out)
    if loaded and len(packs) == len(needs | {name}):
        home = Home(packs)
        try:
            errors = home.lint(name)
            if errors:
                results.append(Result(Fixture("lint", "", "", [], description="the pack's lint errors"), False, errors))
            for fx in loaded:
                results.append(run_fixture(home, fx))
        finally:
            home.close()
    for res in results:
        print(f"  {'ok  ' if res.ok else 'FAIL'}  {res.fixture.name}"
              + (f": {res.fixture.description}" if res.ok and res.fixture.description else ""), file=out)
        for prob in res.problems:
            print("        " + prob.replace("\n", "\n        "), file=out)
    return results
