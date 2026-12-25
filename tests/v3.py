#!/usr/bin/env python3
"""v3 playbooks (playbook.json): the manifest checks, inputs, the protocol,
and running them from the command line in a scratch copy (system mode, no
host: the fixtures only print what they were given).

- manifest.py refuses what the standard refuses (unit checks);
- inputs.py: types, flags, defaults from settings;
- protocol.py: ::h9g lines;
- the CLI: the default action, help from the manifest, --help touching
  nothing, required inputs, bad values (exit 2), the plan / confirm /
  apply phases (exit 3 = nothing to change, 2 = refused, no --yes and no
  terminal = nothing applied), a terminal's prompts and confirm;
- access rules (read-only = no "changes"), and a pack's v3 playbook: read
  at its commit, only its granted settings, never an uncommitted run file.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)

from homelab_cli import inputs as I  # noqa: E402
from homelab_cli import manifest as M  # noqa: E402
from homelab_cli import protocol as P  # noqa: E402
from repo_copy import SYSTEM_RUNTIME, copy_repo  # noqa: E402

DEMO = {
    "$schema": M.SCHEMA,
    "name": "demo",
    "description": "A test fixture",
    "for": ["linux"],
    "settings": ["DEMO_PORT"],
    "resources": {"item": {"title": "items", "list": "list", "id": "NAME", "columns": ["NAME", "SIZE", "STATUS",
                                                                                   {"name": "PATH", "wide": True}],
                           "describe": "show", "view": "source"}},
    "actions": {
        "list": {"run": "list.sh", "output": "rows", "description": "Its items"},
        "show": {"run": "show.sh", "on": "item", "output": "kv", "description": "One item"},
        "source": {"run": "source.sh", "on": "item", "lang": "json", "description": "Its definition"},
        "census": {"run": "census.sh", "output": "rows", "cache": "1h", "hidden": True,
                   "description": "How many times it really ran (h9g keeps its output an hour)"},
        "events": {"run": "events.sh", "output": "rows", "events": True, "hidden": True,
                   "description": "Its items' events as they come"},
        "drop": {"run": "drop.sh", "on": "item", "changes": True, "key": "x", "label": "Drop",
                 "description": "Drops an item"},
        "purge": {"run": "purge.sh", "on": None, "changes": True, "key": "p", "label": "Purge",
                  "description": "Purges the items given (the marked rows)", "marked": "item",
                  "inputs": [{"name": "item", "type": "list", "item": "text"}]},
        "make": {"run": "make.sh", "changes": True, "key": "n", "description": "Makes an item", "results": ["item"],
                 "inputs": [
            {"name": "name", "type": "name", "required": True},
            {"name": "size", "type": "int", "min": 1, "max": 64, "default": 8},
            {"name": "kind", "type": "choice", "choices": ["small", "big"], "default": "small"},
            {"name": "tag", "type": "list", "item": "name"},
            {"name": "force", "type": "bool"},
            {"name": "port", "type": "port", "default": {"setting": "DEMO_PORT"}}]},
    },
}

LIB = 'source "$HOMELAB_LIB/h9g.sh"\n'
SCRIPTS = {
    "list.sh": LIB + 'h9g_row alpha 8 running /srv/a\nh9g_row "be ta" 16 exited /srv/b\necho "phase=$(h9g_phase)"\n'
                     '[ -z "${DEMO_MARK:-}" ] || echo x >> "$DEMO_MARK-listed"\n',
    "census.sh": LIB + 'echo x >> "$DEMO_MARK-census"\nh9g_row runs "$(wc -l < "$DEMO_MARK-census" | tr -d " ")"\n',
    # an events source (§7.12): two events, then one each time $DEMO_MARK.poke appears
    "events.sh": LIB + 'h9g_row "$(date +%s)" item alpha made info "alpha was made"\n'
                       'h9g_row "$(date +%s)" item "be ta" broke warn "be ta broke"\n'
                       'while :; do\n  if [ -f "$DEMO_MARK.poke" ]; then rm -f "$DEMO_MARK.poke"\n'
                       '    h9g_row "$(date +%s)" item alpha poked info "poked"; fi\n  sleep 0.2\ndone\n',
    "show.sh": LIB + 'h9g_kv name "$H9G_TARGET"\nh9g_kv size "${H9G_ROW_SIZE:-?}"\n',
    "source.sh": LIB + 'printf \'{\\n  "name": "%s",\\n  "size": %s\\n}\\n\' "$H9G_TARGET" "${H9G_ROW_SIZE:-0}"\n',
    "drop.sh": LIB + 'touch "$DEMO_MARK.drop-$H9G_PHASE"\n'
                     'if h9g_planning; then h9g_plan "rmitem $H9G_TARGET (size ${H9G_ROW_SIZE:-?})"; exit 0; fi\n'
                     'echo "dropped $H9G_TARGET"\n',
    "purge.sh": LIB + 'items=$(printf "%s" "${H9G_IN_ITEM:-}" | tr "\\n" ",")\n'
                      'if h9g_planning; then h9g_plan "purge [$items]"; exit 0; fi\necho "purged [$items]"\n',
    "make.sh": LIB + '''touch "$DEMO_MARK.$H9G_PHASE"
if h9g_planning; then
  [ "$H9G_IN_NAME" != same ] || h9g_nothing "alpha is already there"
  [ "$H9G_IN_NAME" != nope ] || h9g_refuse "--name nope: not allowed"
  h9g_progress 1 2 planning
  h9g_plan "mkitem $H9G_IN_NAME --size $H9G_IN_SIZE --kind $H9G_IN_KIND"
  exit 0
fi
echo "made $H9G_IN_NAME size=$H9G_IN_SIZE kind=$H9G_IN_KIND port=${H9G_IN_PORT:-none} force=${H9G_IN_FORCE:-unset}"
printf 'tags=%s\\n' "$(printf '%s' "${H9G_IN_TAG:-}" | tr '\\n' ',')"
h9g_result item "$H9G_IN_NAME"
''',
}


# Recipes (recipe.py): demo's actions in a row, the second on what the first reported.
CHEF = {
    "$schema": M.SCHEMA, "name": "chef", "description": "Recipes over demo", "for": ["linux"],
    "actions": {
        "cook": {"label": "Cook", "changes": True, "description": "make an item, then drop it",
                 "inputs": [{"name": "name", "type": "name", "required": True}],
                 "recipe": [{"action": "demo/make", "with": {"name": "{name}", "tag": ["t1", "{name}"], "force": True}},
                            {"action": "demo/drop", "target": "{item}"}]},
        "hush": {"label": "Hush", "changes": True, "description": "a secret goes in, never shows",
                 "inputs": [{"name": "pw", "type": "secret", "required": True}],
                 "recipe": [{"action": "demo/make", "with": {"name": "n{pw}"}}]},
        "look": {"label": "Look", "description": "read-only: one item",
                 "inputs": [{"name": "name", "type": "name", "default": "alpha"}],
                 "recipe": [{"action": "demo/show", "target": "{name}"}]},
    },
}


def write_playbook(folder: str, manifest: dict, scripts: dict, mode: int = 0o755) -> None:
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "playbook.json"), "w") as fh:
        json.dump(manifest, fh, indent=2)
    for name, body in scripts.items():
        path = os.path.join(folder, name)
        with open(path, "w") as fh:
            fh.write("#!/usr/bin/env bash\nset -euo pipefail\n" + body)
        os.chmod(path, mode)


def problems(data: dict, runnable=lambda rel: True) -> list:
    return M.parse(data, "/x/" + data.get("name", "demo"), runnable)[1]


def ssh_mux() -> None:
    """lib/common.sh's ssh multiplexing: a folder per run from runtime (the
    core's and each pack's apart; in a container its own /tmp), options only
    for a short enough path, off with H9G_SSH_PERSIST=0."""
    from homelab_cli import runtime as R
    cfg = R.Config(mode="system", allow_packs_on_system=True)
    core = R.prepare(cfg, REPO, os.path.join(REPO, "playbooks", "x"), [], {"H9G_SSH_MUX": "/evil"}).env["H9G_SSH_MUX"]
    pack = R.prepare(cfg, REPO, "/p/netbox/playbooks/x", [], {}, pack_path="/p/netbox").env["H9G_SSH_MUX"]
    assert core.endswith(os.sep + "ssh") and pack.endswith(os.sep + "ssh-netbox") and core != "/evil", (core, pack)
    box = R.prepare(R.Config(), REPO, os.path.join(REPO, "playbooks", "x"), [], {})
    assert box.env.get("H9G_SSH_MUX") == "/tmp/h9g-ssh", box.env.get("H9G_SSH_MUX")
    tmp = tempfile.mkdtemp(prefix="m", dir="/tmp" if len(tempfile.gettempdir()) > 30 else None)
    try:
        def opts(mux, persist="60"):
            r = subprocess.run(["bash", "-c", f'source "{REPO}/lib/common.sh"; echo "${{SSH_MUX[*]-}}"'],
                               env=dict(os.environ, H9G_SSH_MUX=mux, H9G_SSH_PERSIST=persist),
                               capture_output=True, text=True)
            return r.stdout.strip()
        short = os.path.join(tmp, "s")
        assert f"ControlPath={short}/%C" in opts(short) and oct(os.stat(short).st_mode)[-3:] == "700", opts(short)
        assert opts(os.path.join(tmp, "x" * 50)) == "" and opts(short, "0") == ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def bulk_unit() -> None:
    """bulk.py: plans per row, the combined plan, runs a few at a time, and
    the failed rows (what the live view keeps marked)."""
    from homelab_cli import bulk
    jobs = [bulk.Job(k, k, "demo", ["--h9g-target", k], {}) for k in ("a", "b", "c", "d")]
    said = {"a": (0, "::h9g plan\tdo a\n", ""), "b": (3, "", "already"), "c": (2, "", "no c"), "d": (0, "::h9g plan\tdo d\n", "")}
    bulk.plan_all(jobs, lambda sid, args, st: said[args[1]])
    assert [j.state for j in jobs] == ["apply", "nothing", "refused", "apply"], [j.state for j in jobs]
    lines = bulk.plan_lines(jobs)
    assert "$ do a" in lines and "refused, skipped: no c" in lines and "nothing to change: already" in lines, lines

    class Fake:
        def __init__(self, code):
            self.exit_code, self.running = code, False
        def snapshot(self):
            return ["out"], 1
        def stop(self):
            pass
    got = {}
    run = bulk.BulkRun("t", [j for j in jobs if j.state == "apply"], lambda j: Fake(0 if j.key == "a" else 1),
                       finished=lambda failed: got.setdefault("failed", failed))
    assert run.wait() == 1 and got["failed"] == ["d"], got
    text = "\n".join(run.snapshot()[0])
    assert "[a] out" in text and "[d] failed (exit 1)" in text and "t: 1 ok, 1 failed" in text, text


def events_unit() -> None:
    """events.py (§7.12): rows become events (a bad level: info); the hub
    starts what owners want, reads rows, retries a source that stopped with
    a backoff, leaves one that ended at once with exit 0, and stops one
    nobody wants GRACE seconds later; the manifest's events rule."""
    from types import SimpleNamespace
    from homelab_cli import events as EV

    class Stream:
        def __init__(self, lines, running=True, code=None):
            self.lines, self.running, self.exit_code, self.stopped = lines, running, code, False

        def snapshot(self):
            return list(self.lines), len(self.lines)

        def stop(self):
            self.stopped, self.running = True, False

    ctx = SimpleNamespace(host=SimpleNamespace(name="box"), name="", label="box", args=lambda: ["box"], settings=lambda env: {})
    live = EV.Source(ctx, "demo", "events", True, "box")
    quiet = EV.Source(ctx, "debug", "events", False, "box")
    e = EV.parse(["12", "item", "a", "made", "loud", "x", "y"], live)
    assert (e.time, e.kind, e.object, e.level, e.message, e.source, e.bad) == \
        (12.0, "item", "a", "info", "x\ty", "demo/events", False), e
    assert EV.parse(["12", "item"], live) is None and EV.parse(["now", "", "", "", "error"], live).bad
    streams = {"demo": Stream(["::h9g row\t1\titem\ta\tmade\tinfo\thi"]),
               "debug": Stream(["no journal here"], running=False, code=0)}
    started = []
    env = SimpleNamespace(stream=lambda book, args, settings: started.append((book, args)) or streams[book])
    seen = []
    hub = EV.Hub(env, on_event=seen.append, tick=3600)       # its thread's one round, then rounds by hand
    time.sleep(0.2)
    hub.want("v", [live, quiet])
    hub._round()
    assert started == [("demo", ["--action", "events", "box"]), ("debug", ["--action", "events", "box"])], started
    hub._round()
    assert [x.object for x in seen] == ["a"] and hub.added == 1 and hub.events()[0].message == "hi", seen
    assert hub.problems("v") == ["box debug/events: no journal here"], hub.problems("v")
    hub._round()
    assert len(started) == 2, "a source that ended at once with exit 0 was started again"
    demo = streams["demo"]
    demo.running, demo.exit_code = False, 255
    hub._round()
    assert any("stopped (exit 255)" in p for p in hub.problems()), hub.problems()
    r = hub._running[live.key]
    assert r.stream is None and r.next_try - time.time() > EV.RETRY[0] - 2 and r.fails == 1, vars(r)
    r.next_try = 0
    streams["demo"] = Stream([])
    hub._round()
    assert len(started) == 3 and r.stream is streams["demo"], started
    hub.want("v", [])
    r.unwanted_at -= EV.GRACE + 1
    hub._round()
    assert streams["demo"].stopped and live.key not in hub._running
    bad = dict(DEMO, actions=dict(DEMO["actions"], events=dict(DEMO["actions"]["events"], changes=True)))
    assert any(".events: an events source" in p for p in problems(bad)), problems(bad)
    bad = dict(DEMO, actions=dict(DEMO["actions"], events=dict(DEMO["actions"]["events"], on="item")))
    assert any(".events: an events source" in p for p in problems(bad)), problems(bad)


def logpane_unit() -> None:
    """A logs pane: 0-9, t and p start the stream again; one the platform
    refuses keeps the old stream and says why; c copies with OSC 52."""
    from homelab_cli import uipane, uidraw
    uidraw.T = lambda name: 0                     # no curses here
    calls = []

    class Fake:
        running, exit_code = True, None

        def __init__(self, a):
            self.a = a

        def snapshot(self):
            return [f"line {self.a}"], 1

        def stop(self):
            pass

    def make(since, timestamps, previous):
        if previous:
            raise RuntimeError("web's logs can't do --previous")
        calls.append((since, timestamps))
        return Fake((since, timestamps))
    pane = uipane.LogPane("box/web", make)
    pane.key(ord("4"))                            # 4: 30m (0 the last lines, 1 1m ... 9 all)
    pane.key(ord("t"))
    assert calls == [("", False), ("30m", False), ("30m", True)], calls
    assert pane.state.endswith("since 30m · timestamps"), pane.state
    pane.key(ord("p"))                            # refused: the old stream again, and why
    assert not pane.previous and pane.stream.a == ("30m", True) and not pane.error, (pane.previous, pane.error)
    assert pane.said == ("web's logs can't do --previous", True), pane.said
    pane.key(ord("9"))
    assert pane.since == "all" and "all" in pane.state, pane.state
    pane.markers.append((1, "──── mark ────")); pane.poll()
    assert pane.lines[-1] == "──── mark ────", pane.lines
    merged = uipane.LogPane("marked", make, merged=True)
    assert merged.prefix("[web] hello") == (5, 0) and merged.prefix("no prefix") is None
    r, w = os.pipe()
    out, uipane.sys.__stdout__ = uipane.sys.__stdout__, os.fdopen(w, "w")
    try:
        pane.height = 10
        pane.copy()
    finally:
        uipane.sys.__stdout__.close()
        uipane.sys.__stdout__ = out
    sent = os.read(r, 1000).decode()
    assert sent.startswith("\x1b]52;c;") and sent.endswith("\x07"), sent
    assert pane.said == ("copied 2 line(s)", False), pane.said

    class Part:                                   # a stream that has ended
        def __init__(self, lines, code):
            self.lines, self.exit_code, self.running, self.stopped = lines, code, False, False

        def snapshot(self):
            return list(self.lines), len(self.lines)

        def stop(self):
            self.stopped = True
    parts = [("web", Part(["a", "b"], 0)), ("db", Part(["c"], 2))]
    m = uipane.MergedStream(parts)
    for _ in range(50):
        if not m.running:
            break
        time.sleep(0.05)
    assert sorted(m.snapshot()[0]) == ["[db] c", "[web] a", "[web] b"] and m.exit_code == 2, (m.snapshot(), m.exit_code)
    m.stop()
    assert all(p.stopped for _, p in parts)


def form_unit() -> None:
    """The live view's forms from the manifest's inputs: its label, help,
    what empty means, and its checks before the form closes."""
    from homelab_cli import discovery, playform
    raw = {"name": "f", "description": "Forms", "for": ["linux"],
           "actions": {"go": {"run": "go.sh", "description": "Go", "changes": True, "settings": ["F_PORT"],
           "inputs": [{"name": "unit", "label": "service", "help": "a service name", "pattern": "[a-z]+"},
                      {"name": "lines", "type": "int", "min": 1, "max": 500, "default": 50, "help": "how many"},
                      {"name": "mode", "type": "choice", "choices": ["a", "b"], "default": "b"},
                      {"name": "port", "type": "int", "default": {"setting": "F_PORT"}},
                      {"name": "who", "required": True}]}}}
    m, errs = M.parse(raw, "/x/f", lambda rel: True)
    assert m is not None, errs
    script = [s for s in discovery.v3_scripts(m) if not s.is_group][0]
    flags = playform.spec(script).flags
    unit, lines, mode, port, who = (flags[n] for n in ("unit", "lines", "mode", "port", "who"))
    assert playform.field_label(unit) == "Service" and playform.field_label(lines) == "Lines"
    assert playform.field_hint(unit) == "a service name", playform.field_hint(unit)
    assert playform.field_hint(lines) == "how many (default: 50)", playform.field_hint(lines)
    assert playform.field_hint(lines, edit=True) == "how many (1-500)"     # an edit's empty clears: no default
    assert playform.default_of(mode) == "b" and playform.default_of(port, {"F_PORT": "8080"}) == "8080"
    assert playform.default_of(port, {}) == ""
    assert playform.field_hint(who) == "required" and playform.field_hint(who, edit=True) == "TEXT"
    check = playform.field_check(lines)
    assert check("") == "" and check("20") == "" and "at most 500" in check("900") and "whole number" in check("x")
    assert "doesn't match" in playform.field_check(unit)("Bad!")
    assert playform.field_check(who)("") == "required" and playform.field_check(who, edit=True)("") == ""


def unit() -> None:
    ssh_mux()
    bulk_unit()
    events_unit()
    logpane_unit()
    form_unit()
    assert problems(DEMO) == [], problems(DEMO)
    m, _ = M.parse(DEMO, "/x/demo", lambda rel: True)
    assert m.default == "list" and m.actions["make"].changes and m.resources["item"].describe == "show"
    bad = json.loads(json.dumps(DEMO))
    bad["actions"]["make"]["inputs"][0]["name"] = "yes"                 # h9g's own flag
    bad["actions"]["show"]["changes"] = True                            # describe must be read-only
    bad["actions"]["list"]["watch"] = "5m"                              # a watch outputs checks
    bad["actions"]["make"]["inputs"][5]["default"] = {"setting": "OTHER"}   # not granted
    bad["actions"]["make"]["key"] = "d"                                 # the live view's own key
    bad["actions"]["make"]["bogus"] = 1
    got = "\n".join(problems(bad))
    for want in ("'yes' is h9g's own", "describe: 'show' must be", "a watch has", "OTHER isn't one of its settings",
                 "one of the live view's own keys", "unknown key 'bogus'"):
        assert want in got, (want, got)
    w = json.loads(json.dumps(DEMO))                                    # watches (STANDARD.md §7.11)
    w["actions"]["show"].update(output="checks", watch="10m")          # on a resource kind: not the host
    w["actions"]["list"].update(output="checks", watch="30s")          # under a minute
    got = "\n".join(problems(w))
    assert "a watch is on the host" in got and "watch: at least 1m" in got, got
    w = json.loads(json.dumps(DEMO))
    w["actions"]["fine"] = {"run": "list.sh", "output": "checks", "watch": "1h"}
    assert not [p for p in problems(w) if "watch" in p], problems(w)
    assert "doesn't exist or isn't executable" in "\n".join(problems(DEMO, lambda rel: rel != "make.sh"))
    wrong = dict(DEMO, name="other")
    assert "must be its folder's name" in "\n".join(problems(wrong) if False else M.parse(wrong, "/x/demo", lambda r: True)[1])
    assert "not JSON" in M.load_text("{", "/x/demo", lambda r: True)[1][0]

    ins = [I.from_json(i) for i in DEMO["actions"]["make"]["inputs"]]
    vals, own = I.parse_args(ins, ["--name", "a1", "--tag", "x", "--tag=y", "--force", "--size=4", "--yes",
                                   "--h9g-target", "t", "--h9g-row", "SIZE=3"])
    assert vals == {"name": "a1", "tag": ["x", "y"], "force": "1", "size": "4"}, vals
    assert own["yes"] and own["target"] == "t" and own["rows"] == {"SIZE": "3"}
    for args, want in ((["--size", "99"], "at most 64"), (["--kind", "huge"], "one of small, big"),
                       (["--name", "a b"], "must be a name"), (["--port", "0"], "a port"), (["--nope"], "unknown"),
                       (["word"], "unexpected"), (["--name"], "needs a value"), (["--name", "a", "--name", "b"], "twice")):
        try:
            I.parse_args(ins, args)
            raise AssertionError(f"{args} was taken")
        except I.InputError as exc:
            assert want in str(exc), (args, exc)
    filled = I.with_defaults(ins, {"name": "a"}, {"DEMO_PORT": "8080"})
    assert filled["port"] == "8080" and filled["size"] == "8" and filled["kind"] == "small"
    assert I.with_defaults(ins, {}, {"DEMO_PORT": "x"}).get("port") is None    # a bad setting: no default
    assert [i.name for i in I.missing(ins, {})] == ["name"]
    env = I.to_env(ins, {"name": "a", "tag": ["x", "y"]})
    assert env == {"H9G_IN_NAME": "a", "H9G_IN_TAG": "x\ny"}, env
    answers = iter(["", "bad name", "ok1"])
    got = I.prompt(ins, {}, read=lambda q: next(answers), say=lambda s: None)
    assert got["name"] == "ok1", got
    for typ, good, badv in (("ip", "192.0.2.1", "300.1.1.1"), ("cidr", "198.51.100.0/24", "198.51.100.0"),
                            ("path", "/srv/app", "/srv/../etc"), ("bool", "yes", "maybe")):
        inp = I.Input(name="v", type=typ)
        I.check(inp, good)
        try:
            I.check(inp, badv)
            raise AssertionError(f"{typ} took {badv}")
        except I.InputError:
            pass

    out = P.parse("log one\n::h9g row\ta\tb\n::h9g kv\tk\tv\twith tab\n::h9g progress\t2\t5\tcopy\n"
                  "::h9g plan\trm -rf x\n::h9g result\tvmid\t101\n::h9g check\twarn\tdisk 91%\tnas\n"
                  "::h9g future\tthing\n::h9g progress\tx\t5\n")
    assert out.rows == [["a", "b"]] and out.kv == {"k": "v\twith tab"} and out.plan == ["rm -rf x"]
    assert out.results == {"vmid": "101"} and out.checks[0].state == "warn" and out.checks[0].target == "nas"
    assert out.progress.n == 2 and out.progress.of == 5
    assert out.logs == ["log one", "::h9g future\tthing", "::h9g progress\tx\t5"], out.logs
    assert P.display("::h9g plan\tx") == "$ x" and P.display("::h9g row\ta") is None

    m, probs = M.parse(CHEF, "/x/chef", lambda rel: True)
    assert not probs and m.actions["cook"].recipe[1].target == "{item}", probs
    bad = json.loads(json.dumps(CHEF))
    bad["actions"]["cook"]["run"] = "cook.sh"                          # a recipe has no script
    bad["actions"]["cook"]["recipe"][0]["with"]["name"] = "{who}"       # the first step: only the recipe's
    bad["actions"]["look"]["recipe"] = [{"action": "a/b/c"}]
    got = "\n".join(problems(bad))
    for want in ("a recipe has no run", "{who} isn't one of the recipe's inputs", "ACTION or PLAYBOOK/ACTION"):
        assert want in got, (want, got)

    # Contexts (STANDARD.md §7.10): enter and probe on a resource.
    good = json.loads(json.dumps(DEMO))
    good["resources"]["item"]["enter"] = {"*": {"exec": ["box", "exec", "{NAME}", "--"], "tty": ["box", "-t", "{NAME}"],
                                                "is": ["linux"], "when": {"SIZE": "big"}, "open": "item"}}
    good["resources"]["item"]["probe"] = {"docker": {"run": "command -v docker >/dev/null", "when": {"SIZE": "big"}}}
    m, probs = M.parse(good, "/x/demo", lambda rel: True)
    assert not probs and m.resources["item"].enter["*"].exec[2] == "{NAME}" and "docker" in m.resources["item"].probe, probs
    for entry, want in (({"exec": ["a;b"], "is": ["linux"]}, "a list of words"),
                        ({"exec": ["x", "{NOPE}"], "is": ["linux"]}, "names a column the resource hasn't"),
                        ({"exec": ["x"], "ssh": "{NAME}", "is": ["linux"]}, "exec or ssh, not both"),
                        ({"tty": ["x"], "ssh": "{NAME}", "is": ["linux"]}, "tty: only with exec"),
                        ({"exec": ["x"]}, "the capabilities inside"),
                        ({"ssh": "root@{NAME}", "is": ["linux"]}, "one column"),
                        ({"exec": ["x"], "is": ["linux"], "open": "Bad!"}, "open: a resource kind"),
                        ({"exec": ["x"], "is": ["linux"], "when": {"GONE": "y"}}, "names a column the resource hasn't")):
        bad = json.loads(json.dumps(DEMO))
        bad["resources"]["item"]["enter"] = {"*": entry}
        got = "\n".join(problems(bad))
        assert want in got, (entry, got)
    # Neither exec nor ssh: a part of the place it is in (a compose project, §7.2.5): the
    # same connection (a VM's target too), only its capabilities; an exec step in a VM keeps its target.
    part = json.loads(json.dumps(DEMO))
    part["resources"]["item"]["enter"] = {"*": {"is": ["demo-item"], "open": "item"}}
    m, probs = M.parse(part, "/x/demo", lambda rel: True)
    assert not probs, probs
    from homelab_cli import route as RT, hosts as HH
    from types import SimpleNamespace
    box = HH.all_hosts({"BOX_HOST": "192.0.2.4"})[0]
    vm = RT.Context(box, (("vm", "101"),), "", "", ("linux",), target={"TARGET_HOST": "198.51.100.7"}, via="its address")
    ent = SimpleNamespace(res=m.resources["item"])
    got = RT.inside(None, vm, ent, {"NAME": "alpha", "SIZE": "8"}, "item")
    assert (got.path, got.inner, got.inner_tty, got.caps, got.open, got.target, got.args()) == (
        (("vm", "101"), ("item", "alpha")), "", "", ("demo-item",), "item", {"TARGET_HOST": "198.51.100.7"},
        ["--h9g-context", "vm/101/item/alpha", "--h9g-inner", ""]), got
    ct = RT.Context(box, (("ct", "105"),), "pct exec 105 --", "", ("linux",))
    got = RT.inside(None, ct, ent, {"NAME": "alpha"}, "item")
    assert got.inner == "pct exec 105 --" and got.inner_tty == "pct exec 105 --" and not got.target, got
    m2, _ = M.parse(good, "/x/demo", lambda rel: True)
    got = RT.inside(None, vm, SimpleNamespace(res=m2.resources["item"]), {"NAME": "alpha", "SIZE": "big"}, "item")
    assert got.inner == "box exec alpha --" and got.target == {"TARGET_HOST": "198.51.100.7"}, got
    for act, want in ((dict(DEMO["actions"]["census"], cache="2"), "how long, 1m to 7d"),
                      (dict(DEMO["actions"]["census"], cache="30s"), "how long, 1m to 7d"),
                      (dict(DEMO["actions"]["drop"], cache="1h"), "only a read-only action"),
                      (dict(DEMO["actions"]["census"], snapshot="offer"), "on an action with changes"),
                      (dict(DEMO["actions"]["drop"], snapshot="yes"), "\"offer\" or \"always\"")):
        bad = json.loads(json.dumps(DEMO))
        bad["actions"]["census"] = act
        assert want in "\n".join(problems(bad)), (act, problems(bad))
    bad = json.loads(json.dumps(DEMO))
    bad["resources"]["item"]["probe"] = {"docker": {"run": "a\nb"}, "zfs": {"run": "command -v zfs"}}
    bad["resources"]["item"]["id_pattern"] = "("
    got = "\n".join(problems(bad))
    for want in ("one read-only command line", "only with enter", "not a regular expression"):
        assert want in got, (want, got)
    # age (§15): a column of its own, shown as AGE (how long ago) and sorted by the time.
    for age, want in (("NOPE", "'NOPE' isn't one of its columns"), (DEMO["resources"]["item"]["columns"][0], "names the rows")):
        bad = json.loads(json.dumps(DEMO))
        bad["resources"]["item"]["age"] = age
        assert want in "\n".join(problems(bad)), (age, problems(bad))
    # view (§5.2 rule 14): a read-only text action on the kind; lang only on text.
    for view, want in (("show", "must be a read-only action on item with \"output\": \"text\""),
                       ("drop", "must be a read-only action"), ("nope", "must be a read-only action")):
        bad = json.loads(json.dumps(DEMO))
        bad["resources"]["item"]["view"] = view
        assert want in "\n".join(problems(bad)), (view, problems(bad))
    bad = json.loads(json.dumps(DEMO))
    bad["actions"]["source"]["lang"] = "toml"
    bad["actions"]["show"]["lang"] = "json"
    got = "\n".join(problems(bad))
    assert "actions.source.lang: one of json" in got and "actions.show.lang: only with" in got, got
    # attach and shell (§7.1): guest verbs run in a terminal, read-only; shell's inputs only shell and user.
    bad = json.loads(json.dumps(DEMO))
    bad["resources"]["item"]["guests"] = ["box"]
    bad["resources"]["item"]["columns"] = list(bad["resources"]["item"]["columns"]) + ["STATUS"]
    bad["actions"]["attach"] = {"run": "source.sh", "on": "item"}
    bad["actions"]["shell"] = {"run": "source.sh", "on": "item", "terminal": True,
                               "inputs": [{"name": "user", "type": "text", "required": True},
                                          {"name": "other", "type": "text"}]}
    got = "\n".join(problems(bad))
    assert "actions.attach: a guest verb run in a terminal" in got and \
        "actions.shell: its inputs are optional shell and user only (not user, other)" in got, got
    bad["actions"]["attach"]["terminal"] = True
    bad["actions"]["shell"]["inputs"] = [{"name": "shell", "type": "text"}, {"name": "user", "type": "text"}]
    got = "\n".join(problems(bad))
    assert "actions.attach" not in got and "actions.shell" not in got, got
    assert not problems(DEMO), problems(DEMO)
    # Metrics (§5.2 rule 15): numbers with units, sparklines, the samples kept per guest.
    from homelab_cli import metrics as MX
    assert [MX.number(t) for t in ("12", "12.5%", "544MiB", "1.2GB", "544K/64.0M", "web1", "3.2.1", "-")] == \
        [12.0, 12.5, 544 * 1024 ** 2, 1.2e9, 544e3, None, None, None]
    assert MX.spark([0, 50, 100, None]) == "▁▄█ " and MX.spark([100], ascii_only=True) == "#"
    hist = MX.History()
    assert hist.lines(("h", "ct", "1")) == []
    for c in (10, 20, None, 90):
        hist.add(("h", "ct", "1"), *MX.guest_sample("" if c is None else f"{c}%", 512, 1024))
    lines = hist.lines(("h", "ct", "1"), "of 1K")
    assert lines[0].startswith("CPU  ▁▂█") and lines[0].endswith("90.0%"), lines
    assert lines[1].startswith("MEM  ▄▄▄") and lines[1].endswith("50.0% of 1K") and "last 3 refresh" in lines[2], lines
    assert MX.row_sample(["ID", "CPU", "MEM", "MAXMEM"], ["a", "5%", "1GB", "4GB"]) == (5.0, 25.0)
    for _ in range(MX.KEEP + 5):
        hist.add(("h", "ct", "1"), 1.0, None)
    assert len(hist.get(("h", "ct", "1"))) == MX.KEEP
    from homelab_cli import syntax as SX
    assert [("\"a\"", "key"), ("1", "number")] == [(l[a:b], k) for l in ['  "a": 1,'] for a, b, k in SX.spans("json", l)]
    assert [(l[a:b], k) for l in ["cores: 2  "] for a, b, k in SX.spans("ini", l)] == [("cores", "key"), ("2", "number")]
    assert [k for a, b, k in SX.spans("xml", '<vcpu placement="static">2</vcpu><!-- x -->')] == \
        ["tag", "key", "string", "tag", "tag", "tag", "comment"]
    assert SX.spans("text", "a: 1") == [] and SX.spans("yaml", "") == []
    from homelab_cli import ui as U
    now = time.time()
    for text, at in (("1797674400", 1797674400.0), ("1797674400000", 1797674400.0),
                     ("2026-12-19T10:00:00Z", 1797674400.0), ("2026-12-19 10:00:00 +0000 UTC", 1797674400.0),
                     ("2026-12-19T12:00:00+02:00", 1797674400.0), ("2026-12-19T10:00:00.123456789Z", 1797674400.0)):
        assert U.when_of(text) == at, (text, U.when_of(text))
    assert U.when_of("3 weeks ago") is None and U.when_of("") is None
    assert [U.age_text(s) for s in (5, 59, 61, 7200, 3 * 86400, 20 * 86400, 800 * 86400)] == \
        ["5s", "59s", "1m", "2h", "3d", "2w", "2y"], [U.age_text(s) for s in (5, 59, 61, 7200, 3 * 86400, 20 * 86400, 800 * 86400)]
    assert now > 0
    # Skins and column views (§5.2 rule 12).
    from homelab_cli import prefs as PF, skins as SK, uidraw as UD
    assert tuple(UD.Theme.SPEC) == SK.SLOTS
    assert [SK.color(v) for v in (-1, "default", 0, 255, "cyan", "bright-red", 256, "pink", True)] == \
        [-1, -1, 0, 255, 6, 9, None, None, None]
    assert [SK.to8(c) for c in (-1, 3, 12, 16, 231, 196, 33, 240, 250)] == [-1, 3, 4, 0, 7, 1, 4, 0, 7]
    assert SK.load("mono").plain and not SK.load("light").problems and len(SK.load("light").colors) == len(SK.SLOTS)
    assert SK.load("nope").name == "dark" and "doesn't exist" in SK.load("nope").problems[0]
    assert "a name is" in SK.load("../x").problems[0]
    assert not PF.check_columns({"demo/item": ["NAME", "SIZE:wide", "PATH:hidden"]})
    for bad in ({"demo": ["NAME"]}, {"demo/item": ["NAME:gone"]}, {"demo/item": "NAME"}, ["NAME"]):
        assert PF.check_columns(bad), bad
    assert "twice" in PF.check_columns({"demo/item": ["NAME", "NAME:wide"]})
    assert PF.check_skin("light") == "" and PF.check_skin("../x")

    class Res:                                     # what column_layout reads of a uires.Kind
        wide = ["PATH"]
    k = U.uires.Kind("items", "item", "demo", type("S", (), {"id": "demo", "v3": type("V", (), {
        "resources": {"item": Res}})})(), ["NAME", "SIZE", "STATUS", "PATH"], "NAME", "list")
    assert U.column_key(k) == "demo/item"
    default = [(0, "shown"), (1, "shown"), (2, "shown"), (3, "wide")]
    assert U.column_layout(k, []) == default and U.column_entries(k, default) == []
    lay = U.column_layout(k, ["STATUS", "NAME:hidden", "SIZE:hidden", "GONE", "STATUS:wide"])
    assert lay == [(2, "shown"), (0, "shown"), (1, "hidden"), (3, "wide")], lay   # the id always shows
    assert U.column_entries(k, lay) == ["STATUS", "NAME", "SIZE:hidden"], U.column_entries(k, lay)
    # Host tags (§5.2 rule 13).
    from homelab_cli import hosts as HH
    assert HH.tags_setting(" Prod, lab prod,x;y ") == ("prod", "lab"), HH.tags_setting(" Prod, lab prod,x;y ")
    assert HH.check_tags("prod, lab") == "" and "not x;y" in HH.check_tags("x;y")
    assert "is a host's name" in HH.check_tags("pve", ["pve"])
    hs = [HH.Host("a", "A_HOST", "linux", "a", tags=("prod", "lab")), HH.Host("b", "B_HOST", "linux", "b", tags=("dmz",))]
    assert HH.all_tags(hs) == ["dmz", "lab", "prod"] and HH.all_tags(hs, ["prod", "gone"]) == ["prod", "dmz", "lab"]
    assert PF.check_tag_order(["prod", "lab"]) == "" and PF.check_tag_order(["prod", "prod"]) and PF.check_tag_order("prod")
    tv = U.View("hosts"); tv.rows = hs; tv.tag = "dmz"
    assert [h.name for h in tv.visible()] == ["b"]
    tv.tag, tv.filter = "", "tag=lab"
    assert [h.name for h in tv.visible()] == ["a"]


def main() -> int:
    unit()
    print("  ok    unit")
    tmp = tempfile.mkdtemp(prefix="homelab-v3-")
    ok = True
    try:
        work = os.path.join(tmp, "r")
        copy_repo(work)
        for name in ("local.env", "runtime.local.json", "access.local.json"):
            path = os.path.join(work, "config", name)
            if os.path.exists(path):
                os.remove(path)
        with open(os.path.join(work, "config", "runtime.local.json"), "w") as fh:
            fh.write(SYSTEM_RUNTIME)
        mark = os.path.join(tmp, "mark")
        with open(os.path.join(work, "config", "local.env"), "w") as fh:
            fh.write(f"MYBOX_HOST=192.0.2.9\nDEMO_PORT=8443\nDEMO_MARK={mark}\nH9G_IN_NAME=from-config\n"
                     "PACK_GRANTED=yes-granted\nPACK_HIDDEN=never\n")
        write_playbook(os.path.join(work, "playbooks", "demo"), DEMO, SCRIPTS)
        write_playbook(os.path.join(work, "playbooks", "chef"), CHEF, {})
        h9g = os.path.join(work, "h9g-dev")

        def run(*args, stdin=subprocess.DEVNULL):
            return subprocess.run([h9g, "mybox", *args], cwd=work, capture_output=True, text=True,
                                  stdin=stdin, timeout=60)

        def marks():
            return sorted(f.split(".", 1)[1] for f in os.listdir(tmp) if f.startswith("mark."))

        def clear():
            for f in os.listdir(tmp):
                if f.startswith("mark."):
                    os.remove(os.path.join(tmp, f))

        def check(name, fn):
            nonlocal ok
            if os.environ.get("V3_ONLY") and name not in os.environ["V3_ONLY"].split(","):
                return
            try:
                fn()
                print(f"  ok    {name}")
            except AssertionError as exc:
                ok = False
                print(f"  FAIL  {name}: {exc}")

        def cli():
            r = run("demo")                                     # the default action: list
            assert r.returncode == 0 and "::h9g row\talpha\t8" in r.stdout and "phase=run" in r.stdout, r.stdout + r.stderr
            r = run("demo", "help")
            assert r.returncode == 0 and "make" in r.stdout and "[changes]" in r.stdout and "items:" in r.stdout, r.stdout
            r = run("demo", "make", "--help")
            assert r.returncode == 0 and "--name NAME" in r.stdout and "required" in r.stdout \
                and "setting DEMO_PORT" in r.stdout and not marks(), r.stdout + r.stderr
            r = run("help")
            assert "demo" in r.stdout, r.stdout
            r = run("demo", "make")                             # config's H9G_IN_NAME never counts
            assert r.returncode == 2 and "--name is required" in r.stderr and not marks(), r.stderr
            r = run("demo", "make", "--name", "x", "--size", "abc")
            assert r.returncode == 2 and "whole number" in r.stderr and not marks(), r.stderr
            r = run("demo", "make", "--name", "x", "--h9g-phase", "apply")
            assert r.returncode == 2 and "h9g's own" in r.stderr, r.stderr
            r = run("demo", "show")
            assert r.returncode == 2 and "acts on a item" in r.stderr, r.stderr
            r = run("demo", "show", "alpha")                    # the row as a word: H9G_TARGET
            assert r.returncode == 0 and "::h9g kv\tname\talpha" in r.stdout, r.stdout + r.stderr
            r = run("demo", "show", "item/be.ta")
            assert r.returncode == 0 and "::h9g kv\tname\tbe.ta" in r.stdout, r.stdout + r.stderr
            r = run("demo", "show", "alpha", "--h9g-guest", "103")
            assert r.returncode == 2 and "h9g's own" in r.stderr, r.stderr
            r = run("demo", "make", "--name", "x", "--size", "", "--yes")   # given empty: no default, cleared
            assert r.returncode == 0 and "size=" in r.stdout and "size=8" not in r.stdout, r.stdout + r.stderr

        def phases():
            clear()
            r = run("demo", "make", "--name", "x")              # no terminal, no --yes: the plan only
            assert r.returncode == 1 and "::h9g plan\tmkitem x --size 8 --kind small" in r.stdout \
                and "--yes" in r.stderr and marks() == ["plan"], (r.stdout, r.stderr, marks())
            clear()
            r = run("demo", "make", "--name", "x", "--tag", "a", "--tag", "b", "--force", "--yes")
            assert r.returncode == 0 and marks() == ["apply", "plan"], (r.stdout, r.stderr, marks())
            assert "made x size=8 kind=small port=8443 force=1" in r.stdout and "tags=a,b" in r.stdout, r.stdout
            assert "::h9g result\titem\tx" in r.stdout, r.stdout
            clear()
            r = run("demo", "make", "--name", "same", "--yes")
            assert r.returncode == 0 and "already there" in r.stdout and "Nothing to change" in r.stdout \
                and marks() == ["plan"], (r.stdout, marks())
            clear()
            r = run("demo", "make", "--name", "nope", "--yes")
            assert r.returncode == 2 and "not allowed" in r.stderr and marks() == ["plan"], (r.stderr, marks())
            clear()
            r = run("demo", "show", "--h9g-target", "alpha")    # internal flags: never from the command line
            assert r.returncode == 2, r.stderr

        def recipes():
            clear()
            r = run("chef", "cook", "--name", "r1")             # no terminal, no --yes: the steps only
            assert r.returncode == 1 and "step 1: demo/make --name r1 --tag t1 --tag r1 --force" in r.stdout \
                and "step 2: demo/drop {item}\n" in r.stdout and "--yes" in r.stderr and marks() == [], \
                (r.stdout, r.stderr, marks())
            r = run("chef", "cook", "--name", "r1", "--yes")    # each step planned and applied; {item} from step 1
            assert r.returncode == 0 and "made r1" in r.stdout and "tags=t1,r1" in r.stdout \
                and "dropped r1" in r.stdout and "Recipe finished: 2 step(s)" in r.stdout \
                and "item: r1" in r.stdout, r.stdout + r.stderr
            assert marks() == ["apply", "drop-apply", "drop-plan", "plan"], marks()
            clear()
            r = run("chef", "cook", "--name", "nope", "--yes")  # step 1 refuses: step 2 never runs
            assert r.returncode == 2 and "recipe stopped at step 1" in r.stdout and "Steps after 1 didn't run" \
                in r.stdout and marks() == ["plan"], (r.stdout, marks())
            r = run("chef", "hush", "--pw", "sekret")             # a secret input: masked in the plan
            assert r.returncode == 1 and "sekret" not in r.stdout + r.stderr \
                and "demo/make --name ••••••" in r.stdout, r.stdout + r.stderr
            r = run("chef", "look")                              # read-only: no confirm
            assert r.returncode == 0 and "::h9g kv" not in r.stdout and "alpha" in r.stdout, r.stdout + r.stderr
            r = run("chef", "cook")
            assert r.returncode == 2 and "--name is required" in r.stderr, r.stderr
            code = ("import sys; from homelab_cli import _route_env, route, hosts as H\n"   # the live view's plan
                    "env = _route_env(); host = H.find(H.all_hosts(env.settings()), 'mybox')\n"
                    "s = route.host_playbooks(env.root, host)['chef']\n"
                    "rc, out, err = env.capture(s.id, ['--action', 'cook', '--name', 'r2', '--h9g-phase', 'plan'],"
                    " host.settings(env.settings()))\nprint(rc); print(out)")
            r = subprocess.run([sys.executable, "-c", code], cwd=work, capture_output=True, text=True, timeout=60)
            assert r.stdout.startswith("0\n") and "::h9g plan\tstep 2: demo/drop {item}" in r.stdout, r.stdout + r.stderr
            # Lint: steps checked against the playbooks they name.
            write_playbook(os.path.join(work, "playbooks", "chef2"), {
                "name": "chef2", "description": "bad", "for": ["linux"],
                "actions": {"bad": {"description": "x", "inputs": [{"name": "name", "type": "name"}],
                                    "recipe": [{"action": "demo/make", "with": {"name": "{name}", "nope": "1"}},
                                               {"action": "demo/gone"},
                                               {"action": "demo/drop", "target": "{never}"},
                                               {"action": "demo/list", "target": "{item}"},
                                               {"action": "demo/list", "guest": "{name}"}]}}}, {})
            try:
                r = subprocess.run([sys.executable, "-m", "homelab_cli.lint"], cwd=work,
                                   capture_output=True, text=True, timeout=60)
                for want in ("has no input 'nope'", "demo has no action 'gone'", "{never}: not an input",
                             "acts on no row", "the recipe needs \"changes\": true",
                             "runs on the host, not inside a guest: no guest"):
                    assert want in r.stdout, (want, r.stdout)
            finally:
                shutil.rmtree(os.path.join(work, "playbooks", "chef2"))

        def terminal():
            from interrupts import Term
            clear()
            if True:
                t = Term([h9g, "mybox", "demo", "make"], work)
                t.expect(r"name \[NAME\]: "); t.send("bad name\r")
                t.expect(r"must be a name"); t.send("tty1\r")
                t.expect(r"Apply this plan\? \[y/N\]"); t.send("y\r")
                t.expect(r"made tty1")
                assert t.wait() == 0
                assert marks() == ["apply", "plan"], marks()
                clear()
                t = Term([h9g, "mybox", "demo", "make", "--name", "tty2"], work)
                t.expect(r"Apply this plan\? \[y/N\]"); t.send("\r")
                t.expect(r"Nothing changed")
                assert t.wait() == 1 and marks() == ["plan"], marks()

        def hotkeys_():
            """Hotkeys (STANDARD.md §5.2 rule 7): ~/.config/h9g/hotkeys.json binds a
            key on a kind to an action on it; it runs like any action (its plan and
            confirm), a denied one is refused, a broken binding is reported (lint
            bad-hotkey and the live view) and left out."""
            from hosts_cli import Screen
            L = "\x0c"
            conf = os.path.join(os.environ["XDG_CONFIG_HOME"], "h9g", "hotkeys.json")
            os.makedirs(os.path.dirname(conf), exist_ok=True)
            with open(conf, "w") as fh:
                json.dump({"item": {"i": "demo/drop", "z": "demo/show", "v": "demo/list", "x": "demo/show"},
                           "host": {"ctrl-u": "nope/x"}}, fh)
            access = os.path.join(work, "config", "access.local.json")
            try:
                r = subprocess.run([sys.executable, "-m", "homelab_cli.lint", "--hotkeys"], cwd=work,
                                   capture_output=True, text=True)
                out = r.stdout
                assert r.returncode == 1 and out.count("[bad-hotkey]") == 3, out
                assert "item.v -> demo/list: demo/list isn't on 'item'" in out and "no playbook nope" in out, out
                assert "'x' is demo/drop's key on that table" in out, out
                clear()
                t = Screen([h9g, "ui", "-c", "mybox items"], work)
                t.expect(r"items\(mybox\)"); t.expect(r"alpha\s+8")
                t.send(L); t.expect(r"<z> show"); t.expect(r"<i> drop")        # both in the header (z tops the next column)
                t.send("i"); t.expect(r"The plan"); t.expect(r"\$ rmitem alpha \(size 8\)")   # a plan, a confirm
                t.send("n"); time.sleep(0.3)
                assert marks() == ["drop-plan"], marks()
                t.send("z"); t.expect(r"name\s+alpha"); t.send("\x1b"); time.sleep(0.3)   # read-only: just runs
                t.send("?"); t.expect(r"HOTKEYS"); t.expect(r"demo/drop \(on item\)"); t.send("x"); time.sleep(0.3)
                t.send("\x1b"); time.sleep(0.3); t.quit_ui(); assert t.wait() == 0
                with open(access, "w") as fh:                                  # denied: refused, says so
                    json.dump({"rules": [{"match": "demo/*", "allow": "read-only"}]}, fh)
                clear()
                t = Screen([h9g, "ui", "-c", "mybox items"], work)
                t.expect(r"items\(mybox\)"); t.expect(r"alpha\s+8")
                t.send("i"); t.send(L); t.expect(r"demo/drop isn't on this table \(or the access rules deny it\)")
                t.send("\x1b"); time.sleep(0.3); t.quit_ui(); assert t.wait() == 0
                assert not marks(), marks()
            finally:
                os.remove(conf)
                if os.path.exists(access):
                    os.remove(access)

        def access():
            path = os.path.join(work, "config", "access.local.json")
            with open(path, "w") as fh:
                json.dump({"rules": [{"match": "demo/*", "allow": "read-only"}]}, fh)
            try:
                clear()
                r = run("demo", "make", "--name", "x", "--yes")
                assert r.returncode != 0 and not marks(), (r.stdout, r.stderr)
                r = run("demo", "list")
                assert r.returncode == 0 and "alpha" in r.stdout, r.stdout + r.stderr
                r = run("demo", "help")
                assert "make" not in r.stdout.split("items:")[0] and "hidden by" in r.stdout, r.stdout
            finally:
                os.remove(path)

        def pack():
            pack = os.path.join(work, "packs", "demopack")
            os.makedirs(pack)
            with open(os.path.join(pack, "homelab-pack.json"), "w") as fh:
                json.dump({"schema": 1, "name": "demopack", "description": "test", "playbooks_dir": "playbooks",
                           "env": ["PACK_GRANTED", "PACK_HIDDEN"]}, fh)
            write_playbook(os.path.join(pack, "playbooks", "hello"), {
                "name": "hello", "description": "Says what it got", "for": ["linux"],
                "actions": {"env": {"run": "env.sh", "settings": ["PACK_GRANTED"]},
                            "say": {"run": "say.sh", "inputs": [{"name": "who", "default": "world"}]},
                            "greet": {"description": "its own actions only", "recipe": [{"action": "say"}]},
                            "steal": {"description": "the core's? never", "changes": True,
                                      "recipe": [{"action": "demo/make", "with": {"name": "x"}}]}}},
                {"env": "", "env.sh": 'echo "granted=${PACK_GRANTED:-} hidden=${PACK_HIDDEN:-} demo=${DEMO_PORT:-}"\n',
                 "say.sh": 'echo "hello $H9G_IN_WHO"\n'})
            os.remove(os.path.join(pack, "playbooks", "hello", "env"))
            git = ["git", "-C", pack, "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
            subprocess.run(git[:3] + ["init", "-q"], check=True)
            subprocess.run(git + ["add", "-A"], check=True)
            subprocess.run(git + ["commit", "-qm", "v1"], check=True)
            head = subprocess.run(git[:3] + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
            trust = os.path.join(work, "config", "trusted-packs.json")
            with open(trust) as fh:
                data = json.load(fh)
            data["packs"]["demopack"] = {"commit": head, "trusted_at": "2026-01-01T00:00:00Z"}
            with open(trust, "w") as fh:
                json.dump(data, fh, indent=2)
            r = run("hello", "env")
            assert r.returncode == 0 and "granted=yes-granted hidden= demo=" in r.stdout, r.stdout + r.stderr
            r = run("hello", "say", "--who", "pack")
            assert "hello pack" in r.stdout, r.stdout + r.stderr
            r = run("demopack:hello", "say")
            assert "hello world" in r.stdout, r.stdout + r.stderr
            r = run("hello", "greet")                            # a pack's recipe: its own steps, in its sandbox
            assert r.returncode == 0 and "hello world" in r.stdout, r.stdout + r.stderr
            r = run("hello", "steal", "--yes")                   # a pack's recipe can't reach the core
            assert r.returncode == 126 and "no v3 playbook 'demo' in pack demopack" in r.stderr, r.stdout + r.stderr
            # A run file committed without its x bit: the playbook isn't offered.
            say = os.path.join(pack, "playbooks", "hello", "say.sh")
            os.chmod(say, 0o644)
            subprocess.run(git + ["commit", "-qam", "v2"], check=True)
            head = subprocess.run(git[:3] + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
            data["packs"]["demopack"]["commit"] = head
            with open(trust, "w") as fh:
                json.dump(data, fh, indent=2)
            r = run("hello", "say")
            assert r.returncode != 0 and "no command 'hello'" in r.stderr, r.stdout + r.stderr
            # Edited in the working tree, uncommitted: the pack is dirty and not used at all.
            os.chmod(say, 0o755)
            r = run("hello", "env")
            assert r.returncode != 0, r.stdout + r.stderr

        def live():
            """The live view: the action menu's form, the plan in a confirm,
            then Apply; the output pane shows rows and plan lines readably."""
            from hosts_cli import Screen
            clear()
            L = "\x0c"
            bindir = os.path.join(tmp, "live-bin")              # an ssh that answers like apt: updates applies
            os.makedirs(bindir, exist_ok=True)
            with open(os.path.join(bindir, "ssh"), "w") as fh:
                fh.write("#!/bin/sh\nfor a; do last=$a; done\ncase \"$last\" in\n"
                         "  *'sh -s') cat >/dev/null; echo 'apt root 0' ;;\n  *) exit 0 ;;\nesac\n")
            os.chmod(os.path.join(bindir, "ssh"), 0o755)
            path = os.environ["PATH"]
            os.environ["PATH"] = bindir + os.pathsep + path
            try:
                t = Screen([h9g, "ui"], work)
            finally:
                os.environ["PATH"] = path
            t.expect(r"hosts\[1\]"); t.send("a"); t.expect(r"actions on mybox")
            t.send("/demo make\r\r"); t.expect(r"demo make on mybox"); t.expect(r"Name")
            t.send("ui1")
            t.send("\x1bOA\x1bOA\r")                          # up from the first field: Cancel, then Next
            t.expect(r"The plan"); t.expect(r"\$ mkitem ui1 --size 8 --kind small")
            assert marks() == ["plan"], marks()
            t.send("y")
            t.expect(r"made ui1 size=8"); t.send(L); t.expect(r"\$ mkitem ui1")
            assert b"::h9g" not in t.buf, "a protocol line was drawn as it is"
            t.send("\x1b"); t.expect(r"actions on mybox"); t.send("q"); time.sleep(0.3)   # leaving it: the menu again
            t.send("a"); t.expect(r"actions on mybox"); t.send("/demo make\r\r"); t.expect(r"Name")
            t.send("same\x1bOA\x1bOA\r")
            t.expect(r"nothing to change"); t.send("q"); time.sleep(0.3)
            # A rows action its resource lists opens as that resource's table.
            t.send("a"); t.expect(r"actions on mybox"); t.send("/demo list\r\r")
            t.expect(r"Drop"); t.expect(r"items\(mybox\)"); t.expect(r"be ta\s+16")   # x in the hints
            t.send("\x1b"); t.expect(r"actions on mybox"); t.send("\x0c"); t.expect(r"/demo list")   # Esc: the menu as it was
            t.send("\r"); t.expect(r"items\(mybox\)"); t.expect(r"be ta\s+16")
            t.send("\r"); t.expect(r"name\s+alpha"); t.expect(r"size\s+8")     # Enter: its describe action
            t.send("\x1b"); time.sleep(0.3)
            t.send("j"); time.sleep(0.2); t.send("x")                          # x on "be ta": the row's plan
            t.expect(r"The plan"); t.expect(r"\$ rmitem be ta \(size 16\)")
            t.send("y"); t.expect(r"dropped be ta"); t.send("\x1b"); time.sleep(0.3)
            t.send("a"); t.expect(r"actions on mybox/be ta"); t.expect(r"drop"); t.send("\x1b"); time.sleep(0.3)
            t.send("\t"); t.expect(r"updates\(mybox\)")                      # Tab: the host's next view (apt: its check)
            t.send("\x1b"); time.sleep(0.3); t.quit_ui()
            assert t.wait() == 0
            assert marks() == ["apply", "drop-apply", "drop-plan", "plan"], marks()
            t = Screen([h9g, "ui", "-c", "mybox items"], work)                # : and -c know the resource views
            t.expect(r"items\(mybox\)"); t.expect(r"alpha\s+8")
            t.send(" "); t.send(L); t.expect(r"1 marked"); t.expect(r"✓ alpha")    # Space marks, moves down
            t.send("p"); t.expect(r"The plan"); t.expect(r"\$ purge \[alpha\]")   # only the marked row, no form
            t.send("n"); time.sleep(0.3)
            t.send(" "); t.send(L); t.expect(r"2 marked")                        # and the next row
            t.send("p"); t.expect(r"\$ purge \[alpha,be ta\]"); t.send("y")
            t.expect(r"purged \[alpha,be ta\]"); t.send("\x1b"); time.sleep(0.3)
            t.send(L); t.expect(r"items\(mybox\)\[2\]")
            assert b"marked" not in t.buf.split(b"items(mybox)[2]")[-1], "Apply keeps the marks"
            t.send("g "); t.send(L); t.expect(r"1 marked"); t.send("\x00"); t.send(L)   # ^Space: none
            t.expect(r"cleared 1 mark")
            def shows(count, filt=""):
                time.sleep(0.4); t.buf = b""; t.send(L); t.expect(r"items\(mybox\)\[%d\]%s" % (count, filt))
            for text, count in (("status=exit", 1), ("STATUS!=exit", 1), ("!alpha", 1), ("a.ph", 1),
                                ("(", 0), ("16 exited", 1), ("size=8 !running", 0), ("nosuch=x", 0)):
                t.send("/" + text + "\r"); shows(count, r" </%s>" % re.escape(text)); t.send("\x1b")
            t.send("/srv/b\r"); shows(1); t.send("\x1b")                  # filters see wide columns too
            t.send("\x1a"); shows(1, " <bad>"); t.expect(r"be ta\s*16\s*exited")   # ^Z: only bad rows
            t.send("\x1a"); shows(2)
            assert b"PATH" not in t.buf and b"/srv/a" not in t.buf, "a wide column shown"
            t.send("\x17"); shows(2); t.expect(r"NAME\s*SIZE\s*STATUS\s*PATH"); t.expect(r"/srv/a")   # ^W: wide
            t.send("\x17"); shows(2); assert b"PATH" not in t.buf
            t.send("S"); shows(2); t.expect(r"sorted by size"); t.send("S"); shows(2)   # Shift+S: size; again reversed
            t.expect(r"(?s)be ta.*alpha"); t.expect(r"sorted by size \(reversed\)")
            t.send("T"); time.sleep(0.4); t.buf = b""; t.send(L); t.expect(r"sorted by status")   # S taken: sTatus
            t.send("Q"); time.sleep(0.4); t.send(L); t.expect(r"no column sorts with Q")
            t.send("g  "); shows(2); t.expect(r"2 marked")                  # marked rows: x on both
            t.send("x"); t.expect(r"drop on 2 marked rows"); t.expect(r"── mybox/alpha ──"); t.expect(r"\$ rmitem alpha")
            t.expect(r"\$ rmitem be ta"); t.send("y")
            t.expect(r"\[mybox/(be ta|alpha)\] dropped"); t.expect(r"drop: 2 ok, 0 failed")
            t.send("\x1b"); shows(2); assert b"marked" not in t.buf.split(b"items(mybox)[2]")[-1], "marks kept"
            t.send("\x1b"); time.sleep(0.3); t.quit_ui()
            assert t.wait() == 0

        def applies():
            """A playbook's check action: the live view offers it (its menu rows,
            its table) only where the check exits 0; help still lists both."""
            from hosts_cli import Screen
            made = []
            for name, rc in (("yesbook", 0), ("nobook", 1)):
                folder = os.path.join(work, "playbooks", name)
                write_playbook(folder, {
                    "$schema": M.SCHEMA, "name": name, "description": f"checked {name}", "for": ["linux"],
                    "check": "check",
                    "resources": {"r": {"title": f"{name}rows", "list": "list", "id": "N", "columns": ["N"]}},
                    "actions": {"list": {"run": "list.sh", "output": "rows", "description": "rows"},
                                "check": {"run": "check.sh", "hidden": True, "description": "applies?"}}},
                    {"list.sh": LIB + "h9g_row one\n", "check.sh": f"exit {rc}\n"})
                made.append(folder)
            try:
                bad = problems({"$schema": M.SCHEMA, "name": "x", "for": ["linux"], "check": "go",
                                "actions": {"go": {"run": "go.sh", "changes": True}}})
                assert any("check: 'go'" in b for b in bad), bad
                r = subprocess.run([h9g, "mybox", "help"], cwd=work, capture_output=True, text=True)
                assert "yesbook" in r.stdout and "nobook" in r.stdout and "|check" not in r.stdout and "[check" not in r.stdout, \
                    r.stdout + r.stderr
                t = Screen([h9g, "ui"], work)
                t.expect(r"hosts\[1\]"); t.send("a")
                t.expect(r"actions on mybox"); t.send("/book"); t.expect(r"yesbookrows"); t.expect(r"yesbook")
                time.sleep(0.5); t.send("\x0c"); t.expect(r"yesbookrows")
                assert b"nobook" not in t.buf, "a playbook whose check says no is offered (or its table)"
                t.send("\x1b"); time.sleep(0.2); t.send("\x1b"); time.sleep(0.3)
                t.send(":"); t.send("mybox yesbookrows\r")
                t.expect(r"yesbookrows\(mybox\)")
                t.send(":"); t.send("mybox nobookrows\r"); time.sleep(1); t.send("\x0c")
                t.expect(r"yesbookrows\(mybox\)")                              # it stays: no such view there
                assert b"nobookrows(mybox)" not in t.buf, "its table is offered"
                t.send("\x1b"); time.sleep(0.3); t.quit_ui()
                assert t.wait() == 0
            finally:
                for folder in made:
                    shutil.rmtree(folder)

        def launcher():
            """h9g is a launcher, like k9s: flags only. --readonly offers and
            runs nothing that changes things; -c opens a view or says why not."""
            from hosts_cli import Screen
            real = os.path.join(work, "h9g")
            r = subprocess.run([real, "mybox", "demo"], cwd=work, capture_output=True, text=True, stdin=subprocess.DEVNULL)
            assert r.returncode == 2 and "invalid choice" in r.stderr, r.stderr
            r = subprocess.run([real, "info"], cwd=work, capture_output=True, text=True)
            assert r.returncode == 0 and "Config:" in r.stdout and work in r.stdout, r.stdout
            t = Screen([real, "-c", "nowhere"], work)
            t.expect(r"-c nowhere")
            assert t.wait() == 2                       # before the screen opens
            clear()
            t = Screen([real, "--readonly", "--logoless"], work)
            t.expect(r"Runtime:\s*\S+ · READ-ONLY")                 # the header says so
            t.expect(r"hosts\[1\]"); t.send("a"); t.expect(r"actions on mybox"); t.send("/demo ")
            t.expect(r"demo list")
            time.sleep(0.5)
            assert b"demo make" not in t.buf.split(b"actions on mybox")[-1], "--readonly offered a change"
            t.send("\x1b"); time.sleep(0.3); t.send("\x1b"); time.sleep(0.3); t.quit_ui()
            assert t.wait() == 0 and not marks(), marks()
            code = ("import sys; sys.path.insert(0, '.'); import homelab_cli as HC\n"
                    "env = HC._route_env(readonly=True)\n"
                    "try:\n    env.run('demo', ['make', '--name', 'x', '--yes'], {})\n"
                    "except HC.route.RouteError as exc:\n    print('refused:', exc)\n")
            r = subprocess.run([sys.executable, "-c", code], cwd=work, capture_output=True, text=True)
            assert "refused:" in r.stdout and "--readonly" in r.stdout and not marks(), r.stdout + r.stderr
            conf = os.path.join(os.environ["XDG_CONFIG_HOME"], "h9g", "config.json")   # the setting: the same
            os.makedirs(os.path.dirname(conf), exist_ok=True)
            open(conf, "w").write('{"readonly": true}\n')
            try:
                t = Screen([real, "--logoless"], work)
                t.expect(r"Runtime:\s*\S+ · READ-ONLY"); t.expect(r"hosts\[1\]")
                t.send("a"); t.expect(r"actions on mybox"); t.send("/demo "); t.expect(r"demo list"); time.sleep(0.5)
                assert b"demo make" not in t.buf.split(b"actions on mybox")[-1], "readonly setting offered a change"
                t.send("\x1b"); time.sleep(0.3); t.send("\x1b"); time.sleep(0.3); t.quit_ui()
                assert t.wait() == 0 and not marks(), marks()
            finally:
                os.remove(conf)

        def events_():
            """Events (§7.12): a view's background source reloads it when an
            event is about its kind (not the timer: -r 3600); :events (under
            mybox: its own) lists every source's events and a broken source's
            problem, ^Z the bad ones; Enter opens the object's row."""
            from hosts_cli import Screen
            L = "\x0c"
            real = os.path.join(work, "h9g")
            bindir = os.path.join(tmp, "ev-bin")             # an ssh that fails: the core's journal source can't start
            os.makedirs(bindir, exist_ok=True)
            with open(os.path.join(bindir, "ssh"), "w") as fh:
                fh.write("#!/bin/sh\necho 'ssh: connect to host 192.0.2.9: refused' >&2\nexit 255\n")
            os.chmod(os.path.join(bindir, "ssh"), 0o755)
            old = os.environ["PATH"]
            os.environ["PATH"] = bindir + os.pathsep + old
            try:
                t = Screen([real, "-r", "3600", "-c", "mybox items"], work)   # it keeps this PATH
            finally:
                os.environ["PATH"] = old
            listed = mark + "-listed"

            def count() -> int:
                return len(open(listed).read().split()) if os.path.exists(listed) else 0
            t.expect(r"alpha"); t.expect(r"be ta"); time.sleep(2)     # its events source has started
            before = count()
            open(mark + ".poke", "w").close()
            for _ in range(50):                                      # the event reloads items within a second or so
                time.sleep(0.1)
                if count() > before:
                    break
            assert count() > before, "an event about item didn't reload the items view"
            t.send(":"); t.send("events\r"); time.sleep(1); t.send(L)
            t.expect(r"events\(mybox\)\[3\]"); t.expect(r"be ta\s*broke\s*warn\s*be ta broke")
            t.send(L); t.expect(r"debug/events: (stopped|didn't start)")   # the journal source's problem
            t.send("\x1a"); t.send(L); t.expect(r"events\(mybox\)\[1\] <bad>")   # ^Z: the warning only
            t.send("\r")                                                         # Enter: its table...
            for _ in range(20):                                               # (^L until it has loaded)
                t.send(L)
                try:
                    t.expect(r"items\(mybox\)\[2\]", timeout=1.5)
                    break
                except AssertionError:
                    pass
            else:
                raise AssertionError("Enter on an event didn't open its table")
            t.send("d"); t.expect(r"describe\(mybox/be ta\)")                    # ...the row selected
            t.send("\x1b"); time.sleep(0.3); t.send("\x1b"); time.sleep(0.3)
            t.send(L); t.expect(r"events\(mybox\)")                              # Esc: back to the events
            t.quit_ui(); assert t.wait() == 0
            time.sleep(0.5)                                                   # quitting stopped its sources
            left = subprocess.run(["pgrep", "-f", os.path.join(work, "playbooks", "demo", "events.sh")],
                                  capture_output=True, text=True).stdout.split()
            assert not left, f"events sources outlived h9g: {left}"

        def views():
            """Skins and column views (§5.2 rule 12), --crumbsless: a broken
            skin is reported and falls back; a table shows its columns in your
            order (hidden ones not, wide ones with ^W); :columns changes them."""
            from hosts_cli import Screen
            L = "\x0c"
            real = os.path.join(work, "h9g")
            folder = os.path.join(os.environ["XDG_CONFIG_HOME"], "h9g")
            conf = os.path.join(folder, "config.json")
            os.makedirs(os.path.join(folder, "skins"), exist_ok=True)
            with open(os.path.join(folder, "skins", "mine.json"), "w") as fh:
                json.dump({"base": "light", "colors": {"nope": {"fg": 1}, "ok": {"fg": "green"}}}, fh)
            with open(conf, "w") as fh:
                json.dump({"skin": "mine", "columns": {"demo/item": ["STATUS", "NAME", "SIZE:hidden"]}}, fh)
            try:
                t = Screen([real, "--crumbsless", "-c", "mybox items"], work)
                t.expect(r"unknown slot 'nope'")
                t.expect(r"running\s*alpha"); t.expect(r"exited\s*be ta")
                time.sleep(0.5)
                assert b"16" not in t.buf.split(b"be ta")[-1][:20] and b"<items" not in t.buf, "hidden/crumbs drawn"
                t.send("\x17"); t.send(L); t.expect(r"wide: path shown"); t.expect(r"alpha\s*/srv/a")
                t.send("gy"); t.expect(r"view\(mybox/alpha\)"); t.expect(r'"name":\s*"alpha"')   # y: its view action
                t.send(L); t.expect(r"<\^s>\s*save"); assert b"<e> edit" not in t.buf.split(b"view(mybox/alpha)")[-1]
                t.send("\x1b"); time.sleep(0.3)
                t.send(":"); t.send("columns\r"); t.expect(r"Columns: items \(demo\)"); t.expect(r"\[hidden\]")
                t.send(" "); t.send("\r")                 # Space: STATUS shown -> wide
                t.expect(r"demo/item: STATUS:wide, NAME, SIZE:hidden"); t.send("y")
                t.expect(r"columns of items: wrote")
                assert json.load(open(conf)) == {"skin": "mine", "columns": {"demo/item": [
                    "STATUS:wide", "NAME", "SIZE:hidden"]}}, open(conf).read()
                t.send(":"); t.send("columns\r"); t.expect(r"Columns: items"); t.send("r\r")   # r: the playbook's own
                t.expect(r"demo/item: \(the playbook's own\)"); t.send("y")
                for _ in range(25):                     # the same message as before: curses doesn't redraw it
                    if json.load(open(conf)) == {"skin": "mine"}:
                        break
                    try:
                        t.expect(r"(?!x)x", timeout=0.2)   # keep reading: a full pty stalls the app
                    except AssertionError:
                        pass
                assert json.load(open(conf)) == {"skin": "mine"}, open(conf).read()
                t.send("\x1b"); time.sleep(0.3); t.quit_ui(); assert t.wait() == 0
                r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, '.'); "
                                    "from homelab_cli import doctor; print([f.text for f in doctor._config('.', {})])"],
                                   cwd=work, capture_output=True, text=True)
                assert "unknown slot 'nope'" in r.stdout, r.stdout + r.stderr
            finally:
                os.remove(conf)

        def updates():
            """The core's updates playbook against a stand-in ssh that answers
            like apt: rows, the plan, nothing applied without --yes."""
            log = os.path.join(tmp, "apt.log")
            bindir = os.path.join(tmp, "bin")
            os.makedirs(bindir, exist_ok=True)
            with open(os.path.join(bindir, "ssh"), "w") as fh:
                fh.write("#!/bin/sh\nfor a; do last=$a; done\ncase \"$last\" in\n"
                         "  *'apt list --upgradable'*grep*) echo 2 ;;\n"
                         "  *'apt list --upgradable'*awk*) echo '2 1' ;;\n"
                         f"  *enterprise.proxmox.com*) [ -f {tmp}/is-pve ] && echo"
                         "  '/etc/apt/sources.list.d/pve-enterprise.list uses the enterprise repository' ;;\n"
                         "  *'apt list --upgradable'*) printf 'Listing...\\nbsdutils/stable-security 1:2.38-4 amd64 "
                         "[upgradable from: 1:2.38-3]\\nlibc6/stable 2.36-9u15 amd64 [upgradable from: 2.36-9u14]\\n' ;;\n"
                         "  *reboot-required*) exit 1 ;;\n"
                         f"  *apt-get*) echo \"$last\" >> {log} ;;\n"
                         f"  *'sh -s') cat >/dev/null; if [ -f {tmp}/is-pve ]; then echo 'apt root 1'; else echo 'apt root 0'; fi ;;\n"
                         "  *) exit 0 ;;\nesac\n")
            os.chmod(os.path.join(bindir, "ssh"), 0o755)
            env = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"])
            dev = os.path.join(work, "h9g-dev")
            r = subprocess.run([dev, "mybox", "updates"], cwd=work, capture_output=True, text=True, env=env, timeout=60)
            assert r.returncode == 0 and "::h9g row\tbsdutils\t1:2.38-3\t1:2.38-4\tstable-security" in r.stdout, r.stdout + r.stderr
            r = subprocess.run([dev, "mybox", "updates", "upgrade"], cwd=work, capture_output=True, text=True, env=env,
                               stdin=subprocess.DEVNULL, timeout=60)
            assert r.returncode == 1 and "apt-get -y upgrade" in r.stdout and not os.path.exists(log), r.stdout + r.stderr
            r = subprocess.run([dev, "mybox", "updates", "upgrade", "--package", "libc6", "--yes"], cwd=work,
                               capture_output=True, text=True, env=env, timeout=60)
            assert r.returncode == 0, r.stdout + r.stderr
            assert "install --only-upgrade libc6" in open(log).read(), open(log).read()
            r = subprocess.run([dev, "mybox", "updates", "upgrade", "--package", "bad;name"], cwd=work,
                               capture_output=True, text=True, env=env, timeout=60)
            assert r.returncode == 2 and "must be a name" in r.stderr, r.stderr
            r = subprocess.run([dev, "mybox", "updates"], cwd=work, capture_output=True, text=True, env=env, timeout=60)
            assert "::h9g row\tlibc6\t2.36-9u14\t2.36-9u15\tstable\tyes" in r.stdout, r.stdout     # REBOOT: libc6
            assert "::h9g row\tbsdutils\t1:2.38-3\t1:2.38-4\tstable-security\t\n" in r.stdout, r.stdout
            r = subprocess.run([dev, "mybox", "updates", "watch"], cwd=work, capture_output=True, text=True, env=env,
                               timeout=60)
            assert "::h9g check\twarn\t1 security update(s) pending, of 2" in r.stdout, r.stdout + r.stderr
            r = subprocess.run([dev, "mybox", "updates", "reboot"], cwd=work, capture_output=True, text=True, env=env,
                               stdin=subprocess.DEVNULL, timeout=60)
            assert r.returncode == 1 and "systemctl reboot" in r.stdout, r.stdout + r.stderr   # its own confirm
            pve = os.path.join(tmp, "is-pve")
            open(pve, "w").close()
            # Proxmox VE (the marker file): a dist-upgrade, the enterprise repository named
            r = subprocess.run([dev, "mybox", "updates", "upgrade"], cwd=work, capture_output=True, text=True, env=env,
                               stdin=subprocess.DEVNULL, timeout=60)
            assert "apt-get -y dist-upgrade" in r.stdout and "as Proxmox requires" in r.stdout, r.stdout + r.stderr
            r = subprocess.run([dev, "mybox", "updates", "refresh"], cwd=work, capture_output=True, text=True, env=env,
                               stdin=subprocess.DEVNULL, timeout=60)
            assert "pve-enterprise.list uses the enterprise repository" in r.stdout, r.stdout + r.stderr

        def cache():
            """An action's "cache" (§15): run once, then its kept output until
            it is old, Ctrl-R's --h9g-fresh 1 runs it anyway, and the
            playbook's changes action forgets it (not the live view's plan step);
            kept in the cache folder, 0700 and 0600."""
            dev = os.path.join(work, "h9g-dev")

            def capture(*args):                              # the live view's way (env.capture): the engine refuses --h9g-*
                code = ("import sys, homelab_cli as h; from homelab_cli import hosts as H; e = h._route_env(); "
                        "b = H.find(H.all_hosts(e.settings()), 'mybox'); "
                        "rc, out, err = e.capture('demo', sys.argv[1:], b.settings(e.settings())); "
                        "sys.stdout.write(out); sys.stderr.write(err); sys.exit(rc)")
                return subprocess.run([sys.executable, "-c", code, *args], cwd=work, capture_output=True, text=True,
                                      timeout=60)

            def runs(*extra):
                if extra:
                    r = capture("--action", "census", *extra)
                else:
                    r = subprocess.run([dev, "mybox", "demo", "census"], cwd=work, capture_output=True, text=True,
                                       timeout=60)
                assert r.returncode == 0, r.stdout + r.stderr
                return [l.split("\t")[2] for l in r.stdout.splitlines() if l.startswith("::h9g row\truns")]
            counter = mark + "-census"
            if os.path.exists(counter):
                os.remove(counter)
            first = runs()
            assert runs() == first and len(open(counter).read().split()) == 1, (first, open(counter).read())
            assert runs("--h9g-fresh", "1") == [str(int(first[0]) + 1)], "--h9g-fresh 1 didn't run it"
            r = capture("--action", "drop", "--h9g-target", "alpha", "--h9g-phase", "plan")   # the live view's plan: kept
            assert r.returncode == 0 and "rmitem alpha" in r.stdout, r.stdout + r.stderr
            assert runs() == [str(int(first[0]) + 1)], "a plan forgot it"
            r = subprocess.run([dev, "mybox", "demo", "drop", "alpha", "--yes"], cwd=work, capture_output=True,
                               text=True, timeout=60)
            assert r.returncode == 0, r.stdout + r.stderr
            assert runs() == [str(int(first[0]) + 2)], "drop, applied, didn't forget it"
            folder = os.path.join(os.environ["XDG_CACHE_HOME"], "h9g", "actions", "demo")
            files = os.listdir(folder)
            assert files and oct(os.stat(folder).st_mode & 0o777) == "0o700" and \
                all(oct(os.stat(os.path.join(folder, f)).st_mode & 0o777) == "0o600" for f in files), files

        def journal():
            """The core's events source (§7.12): the journal's warnings and
            errors as events rows; no journalctl: says so, exit 0; ssh that
            can't connect: its exit 255, so h9g tries again later."""
            bindir = os.path.join(tmp, "journal-bin")
            os.makedirs(bindir, exist_ok=True)
            entries = [{"__REALTIME_TIMESTAMP": "1700000000500000", "PRIORITY": "3", "SYSLOG_IDENTIFIER": "kernel",
                        "MESSAGE": "EXT4-fs error\tsda1"},
                       {"__REALTIME_TIMESTAMP": "1700000001000000", "PRIORITY": "4", "_COMM": "sshd",
                        "MESSAGE": [104, 105]}]
            with open(os.path.join(tmp, "journal.json"), "w") as fh:
                fh.write("".join(json.dumps(e) + "\n" for e in entries) + "\nnot json\n")
            dev = os.path.join(work, "h9g-dev")

            def run(mode):
                with open(os.path.join(bindir, "ssh"), "w") as fh:
                    fh.write("#!/bin/sh\nfor a; do last=$a; done\ncase \"$last\" in\n"
                             f"  *'command -v journalctl'*) exit {dict(ok=0, none=1, down=255)[mode]} ;;\n"
                             f"  *journalctl*) cat {os.path.join(tmp, 'journal.json')} ;;\n"
                             "  *) exit 0 ;;\nesac\n")
                os.chmod(os.path.join(bindir, "ssh"), 0o755)
                env = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"])
                return subprocess.run([dev, "mybox", "debug", "events"], cwd=work, capture_output=True, text=True,
                                      env=env, timeout=60)
            r = run("ok")
            rows = [line.split("\t")[1:] for line in r.stdout.splitlines() if line.startswith("::h9g row")]
            assert r.returncode == 0 and rows == [
                ["1700000000.500", "host", "", "kernel", "error", "EXT4-fs error sda1"],
                ["1700000001.000", "host", "", "sshd", "warn", "hi"]], r.stdout + r.stderr
            r = run("none")
            assert r.returncode == 0 and "no journal on" in r.stdout and "::h9g row" not in r.stdout, r.stdout
            r = run("down")
            assert r.returncode == 255, (r.returncode, r.stdout + r.stderr)

        def haos():
            """The home-assistant pack's recovery against a stand-in HAOS host
            shell: a Supervisor stuck reading a share, unblocked only with --yes."""
            if not os.path.isdir(os.path.join(work, "packs", "home-assistant", "playbooks", "recovery")):
                return                                    # no packs (CI without the token)
            log = os.path.join(tmp, "haos.log")
            bindir = os.path.join(tmp, "habin")
            os.makedirs(bindir, exist_ok=True)
            with open(os.path.join(bindir, "ssh"), "w") as fh:
                fh.write("#!/bin/sh\nfor a; do last=$a; done\n"
                         f"echo \"$*\" >> {log}.args\n"
                         "case \"$last\" in\n"
                         "  -G) exit 1 ;;\n"
                         "  true|test\\ -d*) exit 0 ;;\n"
                         "  'sh -s') cat >/dev/null; printf '%s\\n' supervisor_pid=41 blocked_threads=2 "
                         "blocked_file=/data/mounts/backups/a.tar 'mount=/mnt/data/supervisor/mounts/backups|cifs|//nas/backups' "
                         "'last_log=Found 3 backup files' now=1000 ;;\n"
                         f"  umount*|'ha mounts reload'*) echo \"$last\" >> {log} ;;\n"
                         "  'ha mounts info') echo '- name: backups' ;;\n"
                         "  *) exit 0 ;;\nesac\n")
            with open(os.path.join(bindir, "curl"), "w") as fh:
                fh.write("#!/bin/sh\necho 200\n")
            for f in ("ssh", "curl"):
                os.chmod(os.path.join(bindir, f), 0o755)
            env = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"])
            envfile = os.path.join(work, "config", "local.env")
            with open(envfile) as fh:
                before = fh.read()
            with open(envfile, "a") as fh:
                fh.write("HA_HOST=192.0.2.20\nHA_PLATFORM=haos\n")
            try:
                ha_checks(ha_env=env, log=log)
            finally:
                with open(envfile, "w") as fh:
                    fh.write(before)

        def ha_checks(ha_env, log):
            env = ha_env

            def ha(*args):
                return subprocess.run([os.path.join(work, "h9g-dev"), "ha", "recovery", *args], cwd=work,
                                      capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=90)
            r = ha()
            assert r.returncode == 0 and "blocked reading from the share" in r.stdout + r.stderr, r.stdout + r.stderr
            assert "root@192.0.2.20" in open(log + ".args").read() and "-p 22222" in open(log + ".args").read()
            r = ha("unblock")
            assert r.returncode == 1 and "umount -f -l '/mnt/data/supervisor/mounts/backups'" in r.stdout, r.stdout + r.stderr
            assert not os.path.exists(log), "unblock changed something without --yes"
            r = ha("unblock", "--share", "media")
            assert r.returncode == 2 and "isn't a mounted share" in r.stdout + r.stderr, r.stdout + r.stderr
            r = ha("unblock", "--yes")
            assert r.returncode == 0 and "unblocked" in r.stdout, r.stdout + r.stderr
            assert open(log).read() == "umount -f -l '/mnt/data/supervisor/mounts/backups'\n", open(log).read()
            r = ha("reload-mount")
            assert r.returncode == 2 and "--mount" in r.stderr, r.stdout + r.stderr
            r = ha("reload-mount", "--mount", "backups", "--yes")
            assert r.returncode == 0 and "ha mounts reload 'backups'" in open(log).read(), r.stdout + r.stderr
            r = ha("log", "--lines", "0")
            assert r.returncode == 2, r.stdout + r.stderr

        def unraid_array():
            """The unraid pack's array playbook against a stand-in Unraid: an
            encrypted array starts only with its password, which reaches
            /root/keyfile over stdin (never a command line) and is removed."""
            if not os.path.isdir(os.path.join(work, "packs", "unraid", "playbooks", "array")):
                return                                    # no packs (CI without the token)
            fake = os.path.join(tmp, "unraid")
            os.makedirs(os.path.join(fake, "bin"), exist_ok=True)
            md, enc, key = (os.path.join(fake, n) for n in ("md", "enc", "keyfile"))
            with open(md, "w") as fh:
                fh.write("STOPPED")
            with open(enc, "w") as fh:
                fh.write("4")
            with open(os.path.join(fake, "bin", "ssh"), "w") as fh:
                fh.write(f"""#!/bin/sh
for a; do last=$a; done
echo "$*" >> {fake}/argv
case "$last" in
  -G) exit 1 ;;
  'sh -s') cat >/dev/null
    printf 'unraid=yes\nmd_state=%s\nfs_state=x\nresync=0\nresync_pos=0\ndisks=5\ndisabled=0\ninvalid=0\n' "$(cat {md})"
    printf 'encrypted=%s\nkeyfile=%s\nemcmd=/usr/local/sbin/emcmd\ncontainers=3\nvms=1\n' "$(cat {enc})" \
      "$([ -e {key} ] && echo yes || echo no)" ;;
  *'cat > /root/keyfile') cat > {key}; cp {key} {fake}/got ;;
  *cmdStart=Start) if [ "$(cat {enc})" = 0 ] || [ "$(cat {key} 2>/dev/null)" = 'open sesame' ]; then echo STARTED > {md}; fi ;;
  *cmdStop=Stop) echo STOPPED > {md} ;;
  'rm -f /root/keyfile') rm -f {key}; echo removed >> {fake}/log ;;
  *) exit 0 ;;
esac
""")
            os.chmod(os.path.join(fake, "bin", "ssh"), 0o755)
            env = dict(os.environ, PATH=os.path.join(fake, "bin") + os.pathsep + os.environ["PATH"])
            envfile = os.path.join(work, "config", "local.env")
            before = open(envfile).read()
            with open(envfile, "a") as fh:
                fh.write("UNRAID_HOST=192.0.2.30\n")

            def arr(*args):
                return subprocess.run([os.path.join(work, "h9g-dev"), "unraid", "array", *args], cwd=work,
                                      capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=120)
            try:
                r = arr()
                assert r.returncode == 0 and "::h9g kv\tstate\tSTOPPED" in r.stdout and "start it with the password" \
                    in r.stdout, r.stdout + r.stderr
                r = arr("start", "--yes")
                assert r.returncode == 2 and "Start array with password" in r.stdout + r.stderr, r.stdout + r.stderr
                r = arr("start-with-password", "--yes")
                assert r.returncode == 2 and "--password" in r.stderr, r.stdout + r.stderr
                r = arr("start-with-password", "--password", "open sesame")
                assert r.returncode == 1 and "cat > /root/keyfile" in r.stdout and not os.path.exists(key), r.stdout + r.stderr
                r = arr("start-with-password", "--password", "wrong", "--timeout", "30", "--yes")
                assert r.returncode == 1 and "wrong password" in r.stdout + r.stderr and not os.path.exists(key), \
                    r.stdout + r.stderr
                r = arr("start-with-password", "--password", "open sesame", "--yes")
                assert r.returncode == 0 and "the array is started" in r.stdout, r.stdout + r.stderr
                assert open(os.path.join(fake, "got")).read() == "open sesame" and not os.path.exists(key)
                assert "sesame" not in open(os.path.join(fake, "argv")).read(), "the password was on a command line"
                r = arr("start", "--yes")
                assert r.returncode == 0 and "already started" in r.stdout + r.stderr, r.stdout + r.stderr
                r = arr("stop")
                assert r.returncode == 1 and "3 running container(s), 1 running VM(s)" in r.stdout \
                    and open(md).read().strip() == "STARTED", r.stdout + r.stderr
                r = arr("stop", "--yes")
                assert r.returncode == 0 and open(md).read().strip() == "STOPPED", r.stdout + r.stderr
                with open(enc, "w") as fh:
                    fh.write("0")
                r = arr("start-with-password", "--password", "x", "--yes")
                assert r.returncode == 2 and "aren't encrypted" in r.stdout + r.stderr, r.stdout + r.stderr
                r = arr("start", "--yes")
                assert r.returncode == 0 and open(md).read().strip() == "STARTED", r.stdout + r.stderr
            finally:
                with open(envfile, "w") as fh:
                    fh.write(before)

        check("cli", cli)
        check("launcher", launcher)
        check("views", views)
        check("events", events_)
        check("unraid_array", unraid_array)
        check("haos", haos)
        check("updates", updates)
        check("journal", journal)
        check("cache", cache)
        check("live", live)
        check("applies", applies)
        check("phases", phases)
        check("recipes", recipes)
        check("terminal", terminal)
        check("access", access)
        check("hotkeys", hotkeys_)
        check("pack", pack)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(tmp + "-home", ignore_errors=True)
    print("V3-OK" if ok else "V3-FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
