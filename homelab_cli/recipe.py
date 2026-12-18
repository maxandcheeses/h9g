"""Recipes (docs/STANDARD.md §7.9): an action whose `recipe` is a list of
other actions, run one after another, each step using what earlier ones
reported (`::h9g result KEY VALUE`, lib/h9g.sh's h9g_result).

h9g runs every step itself, through the runner (runner.stream_script), so
each step runs the way its source allows: its own settings, mounts, access
rule and sandbox. A step never runs inside another playbook. A pack's
recipe only names its own pack's actions, and the core's the core's: a
pack can't reach the core's `command` (or another pack) through one.

    "deploy": {"label": "Deploy", "changes": true,
               "inputs": [{"name": "hostname", "type": "name", "required": true}],
               "recipe": [{"action": "create/ct", "with": {"hostname": "{hostname}"}},
                          {"action": "ct-docker/install", "guest": "{vmid}"}]}

A step's `action` is `ACTION` (the same playbook) or `PLAYBOOK/ACTION`;
`target` is the row an action `on` a kind gets; `guest` the guest a
playbook `for: guest:<kind>` runs inside (default: the recipe's own); `with` its inputs (a
string, a bool, or a list for a list input). `{key}` in them is one of the
recipe's own inputs, `{target}`/`{guest}` (what the recipe itself was run
on), or a result an earlier step declares (`results`). The plan phase
lists the steps (the live view's confirm); the apply runs them with --yes,
and the first that fails stops the recipe, which says what already ran.
"""

import re
import shlex
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from . import protocol as P

KEY_RE = re.compile(r"\{([a-z][a-z0-9-]*)\}")
RESULT_KEY_RE = re.compile(r"^[a-z][a-z0-9-]*$")
STEP_RE = re.compile(r"^(?:[a-z][a-z0-9_-]*/)?[a-z][a-z0-9_-]*$")
CONTEXT_KEYS = ("target", "guest")       # what the recipe was run on

Value = Union[str, bool, List[str]]


@dataclass
class StepSpec:
    """One step as the manifest writes it."""
    action: str                                   # "ct" or "create/ct"
    target: str = ""                              # "{vmid}": the row of an action on a kind
    guest: str = ""                               # "{vmid}": the guest a guest:<kind> playbook runs in
    with_: Dict[str, Value] = field(default_factory=dict)


@dataclass
class Step:
    """One step ready to run: a playbook id and its words, {key}s not yet filled."""
    script_id: str                                # docker:compose (the playbook)
    label: str                                    # compose create --project {project}
    args: List[str]


class RecipeError(Exception):
    pass


def parse_steps(raw, where: str, problems: List[str]) -> List[StepSpec]:
    """A manifest's `recipe` list -> StepSpecs; what is wrong goes to problems."""
    if not isinstance(raw, list) or not raw:
        problems.append(f"{where}: a list of steps")
        return []
    out = []
    for n, r in enumerate(raw):
        at = f"{where}[{n}]"
        if not isinstance(r, dict):
            problems.append(f"{at}: an object with action, target, guest, with")
            continue
        for k in r:
            if k not in ("action", "target", "guest", "with"):
                problems.append(f"{at}.{k}: unknown key")
        action, target, guest, with_ = r.get("action"), r.get("target", ""), r.get("guest", ""), r.get("with", {})
        if not isinstance(action, str) or not STEP_RE.match(action):
            problems.append(f"{at}.action: ACTION or PLAYBOOK/ACTION")
            continue
        if not isinstance(target, str):
            problems.append(f"{at}.target: a string")
            target = ""
        if not isinstance(guest, str):
            problems.append(f"{at}.guest: a string")
            guest = ""
        if not isinstance(with_, dict):
            problems.append(f"{at}.with: an object of inputs")
            with_ = {}
        for k, v in with_.items():
            if not RESULT_KEY_RE.match(k):
                problems.append(f"{at}.with.{k}: not an input name")
            ok = isinstance(v, (str, bool)) or (isinstance(v, list) and all(isinstance(x, str) for x in v))
            if not ok:
                problems.append(f"{at}.with.{k}: a string, true/false, or a list of strings")
        out.append(StepSpec(action, target, guest, dict(with_)))
    return out


def keys_in(spec: StepSpec) -> List[str]:
    words = [spec.target, spec.guest] + [w for v in spec.with_.values() for w in (v if isinstance(v, list) else [v])
                             if isinstance(w, str)]
    return [m.group(1) for w in words for m in KEY_RE.finditer(w)]


# ------------------------------------------------------------------ resolving

def step_script(recipe_action: Any, spec: StepSpec, scripts: List[Any]) -> Tuple[Any, Any]:
    """(the step's playbook, its action) from the recipe's own source: a
    pack's recipe finds only that pack's playbooks, the core's only the
    core's. RecipeError says why not."""
    prefix = recipe_action.id.split(":", 1)[0] + ":" if ":" in recipe_action.id else ""
    book, _, act = spec.action.rpartition("/")
    book = book or recipe_action.group
    gid = prefix + book
    group = next((s for s in scripts if s.id == gid and getattr(s, "is_group", False)), None)
    if group is None or group.v3 is None:
        raise RecipeError(f"no v3 playbook '{book}' {'in pack ' + prefix[:-1] if prefix else 'in the core'}")
    a = group.actions.get(act)
    if a is None:
        raise RecipeError(f"{book} has no action '{act}'")
    return group, a


def check(recipe_action: Any, scripts: List[Any]) -> List[str]:
    """What is wrong with a recipe, against the playbooks it names: steps
    that don't exist, aren't the recipe's own source's, need a terminal, are
    recipes themselves, take no such input or no row (or a row they don't
    take), {key}s nobody gives, and a read-only recipe with a step that
    changes something. Lint shows these; the runner refuses on any."""
    a = recipe_action.v3
    known = set(CONTEXT_KEYS) | {i.name for i in a.inputs}
    out = []
    any_changes = False
    for n, spec in enumerate(a.recipe, 1):
        at = f"step {n} ({spec.action})"
        try:
            group, sa = step_script(recipe_action, spec, scripts)
        except RecipeError as exc:
            out.append(f"{at}: {exc}")
            continue
        s3 = sa.v3
        if s3.recipe:
            out.append(f"{at}: is a recipe itself (steps are plain actions)")
        if s3.terminal:
            out.append(f"{at}: needs a terminal, so it can't be a step")
        names = {i.name for i in s3.inputs}
        for k in spec.with_:
            if k not in names:
                out.append(f"{at}: has no input '{k}'")
        on_kind = bool(s3.on and s3.on != "host")
        if on_kind and not spec.target:
            out.append(f"{at}: acts on a {s3.on}: give its target")
        if spec.target and not on_kind:
            out.append(f"{at}: acts on no row: no target")
        inside = getattr(group, "meta", {}).get("guests", "")
        if spec.guest and not inside:
            out.append(f"{at}: runs on the host, not inside a guest: no guest")
        if inside and not spec.guest and not getattr(recipe_action, "meta", {}).get("guests", ""):
            out.append(f"{at}: runs inside a guest ({inside}): give its guest")
        for k in keys_in(spec):
            if k not in known:
                out.append(f"{at}: {{{k}}}: not an input of the recipe, nor a result of an earlier step")
        known |= set(s3.results)
        any_changes = any_changes or s3.changes
    if any_changes and not a.changes:
        out.append("a step changes something: the recipe needs \"changes\": true")
    return out


def _fill(word: str, values: Dict[str, Any], keep: bool = False) -> str:
    def one(m):
        key = m.group(1)
        if key not in values:
            if keep:
                return m.group(0)
            raise RecipeError(key)
        v = values[key]
        return "\n".join(v) if isinstance(v, list) else str(v)
    return KEY_RE.sub(one, word)


def fill(word: str, results: Dict[str, str]) -> str:
    """WORD with each {key} replaced by its value; RecipeError naming a key
    nobody reported."""
    return _fill(word, results)


def steps(recipe_action: Any, values: Dict[str, Any], scripts: List[Any], guest: str = "") -> List[Step]:
    """The recipe's steps as Steps: the recipe's own inputs filled in now,
    later steps' {key}s (earlier steps' results) left for RecipeRun. A step
    that changes something gets --yes (the recipe's confirm was its yes)."""
    out = []
    secret = {i.name for i in recipe_action.v3.inputs if i.secret}
    for spec in recipe_action.v3.recipe:
        group, sa = step_script(recipe_action, spec, scripts)
        args = ["--action", sa.v3.name]
        shown: List[str] = []                    # args as the plan shows them: secrets masked
        if spec.target:
            args += ["--h9g-target", _fill(spec.target, values, keep=True)]
        if group.meta.get("guests") and (spec.guest or guest):
            args += ["--h9g-guest", _fill(spec.guest, values, keep=True) if spec.guest else guest]
        for k, v in spec.with_.items():
            hide = any(i.name == k and i.secret for i in sa.v3.inputs)
            if isinstance(v, bool):
                got = [f"--{k}" if v else f"--no-{k}"]
            elif isinstance(v, list):
                got = [w for item in v for w in _list_items(k, _fill(item, values, keep=True))]
                hide = hide or any(set(keys_in_text(item)) & secret for item in v)
            else:
                filled = _fill(v, values, keep=True)
                kind = next((i.type for i in sa.v3.inputs if i.name == k), "")
                got = _list_items(k, filled) if kind == "list" else [f"--{k}", filled]
                hide = hide or bool(set(keys_in_text(v)) & secret)
            args += got
            shown += [w if w.startswith("--") or not hide else MASK for w in got]
        if sa.v3.changes:
            args.append("--yes")
        words = " ".join(_quote(w) for w in shown)
        where = (' ' + spec.target if spec.target else '') + (f" in {spec.guest}" if spec.guest else '')
        label = f"{spec.action}{where}{' ' + words if words else ''}"
        out.append(Step(group.id, label, args))
    return out


MASK = "••••••"


def keys_in_text(text: str) -> List[str]:
    return KEY_RE.findall(text) if isinstance(text, str) else []


def _quote(word: str) -> str:
    return shlex.quote(word) if word == "" or re.search(r"[^\w@%+=:,./{}•-]", word) else word


def _list_items(name: str, value: str) -> List[str]:
    """A list input: the flag once per line (a list input given whole is one item a line)."""
    items = [x for x in value.split("\n") if x != ""]
    return [w for x in items for w in (f"--{name}", x)] or [f"--{name}", ""]


def plan_lines(steps_: List[Step]) -> List[str]:
    return [f"step {n}: {st.label}" for n, st in enumerate(steps_, 1)]


# ------------------------------------------------------------------ running

class RecipeRun:
    """A recipe running in the background, its output collected line by line:
    the same interface as runner.Stream, so a log pane can show it. `start`
    starts one step (runner.stream_script, through the access rules and
    sandbox of that step)."""

    MAX_LINES = 5000

    def __init__(self, steps_: List[Step], seeds: Dict[str, str], settings: Dict[str, str],
                 start: Callable[[str, List[str], Dict[str, str]], Any], where: str = ""):
        self.steps, self.seeds, self.where = steps_, dict(seeds), where
        self.settings = dict(settings)
        self._start = start
        self.lines: deque = deque(maxlen=self.MAX_LINES)
        self.count = 0
        self.exit_code: Optional[int] = None
        self.results: "OrderedDict[str, str]" = OrderedDict(self.seeds)
        self._lock = threading.Lock()
        self._stopped = False
        self._current = None
        threading.Thread(target=self._run, daemon=True).start()

    # -------------------------------------------------------------- output
    def _say(self, text: str) -> None:
        with self._lock:
            for line in text.split("\n"):
                self.lines.append(line)
                self.count += 1

    def snapshot(self):
        with self._lock:
            return list(self.lines), self.count

    @property
    def running(self) -> bool:
        return self.exit_code is None

    def stop(self) -> None:
        """Stop the step that is running; no later step starts."""
        self._stopped = True
        cur = self._current
        if cur is not None:
            cur.stop()

    def wait(self) -> int:
        while self.exit_code is None:
            time.sleep(0.05)
        return self.exit_code

    # -------------------------------------------------------------- running
    def _run(self) -> None:
        try:
            self.exit_code = self._recipe()
        except Exception as exc:          # never leave the pane waiting
            self._say(f"    ✗ recipe failed: {exc}")
            self.exit_code = 1

    def _recipe(self) -> int:
        self._say(f"==> Recipe{' on ' + self.where if self.where else ''}: the steps")
        for n, st in enumerate(self.steps, 1):
            self._say(f"    {n}. {st.label}")
        done: List[str] = []
        for n, st in enumerate(self.steps, 1):
            if self._stopped:
                return self._halt(n, st, "interrupted", 130, done)
            try:
                args = [fill(a, self.results) for a in st.args]
            except RecipeError as exc:
                return self._halt(n, st, f"no earlier step reported {{{exc}}}", 2, done)
            self._say("")
            self._say(f"==> Step {n}: {st.label}")
            rc = self._step(st, args)
            if rc == 0:
                done.append(st.label)
            elif rc == 130 or self._stopped:
                return self._halt(n, st, "interrupted", 130, done)
            else:
                return self._halt(n, st, f"it ended with exit code {rc} (failed, or refused)", rc, done)
        self._say("")
        self._say(f"==> Recipe finished: {len(done)} step(s)")
        for label in done:
            self._say(f"    ✓ {label}")
        for k, v in self.results.items():
            if k not in self.seeds:
                self._say(f"    {k}: {v}")
        return 0

    def _step(self, st: Step, args: List[str]) -> int:
        try:
            stream = self._start(st.script_id, args, dict(self.settings))
        except Exception as exc:          # runner.StreamError, a missing playbook
            self._say(f"    ✗ {exc}")
            return 126
        self._current = stream
        seen = 0
        while True:
            ended = not stream.running
            lines, count = stream.snapshot()
            new = lines[-(count - seen):] if count > seen else []
            seen = count
            for line in new:
                ev = P.parse_line(line)
                if isinstance(ev, P.Result):                # for later steps
                    if RESULT_KEY_RE.match(ev.key):
                        self.results.pop(ev.key, None)
                        self.results[ev.key] = ev.value
                elif isinstance(ev, P.Plan):                # a step's plan: the command
                    self._say("    $ " + ev.text)
                elif isinstance(ev, P.KV):                  # a step's facts and rows: as text
                    self._say(f"{ev.key}: {ev.value}")
                elif isinstance(ev, P.Row):
                    self._say("  ".join(ev.values))
                else:
                    shown = P.display(line)                 # progress: not at all
                    if shown is not None:
                        self._say(shown)
            if ended:
                break
            time.sleep(0.1)
        self._current = None
        return stream.exit_code if stream.exit_code is not None else 1

    def _halt(self, n: int, st: Step, why: str, code: int, done: List[str]) -> int:
        self._say(f"    ✗ recipe stopped at step {n} ({st.label}): {why}")
        if done:
            self._say("    These steps ran, and stay done:")
            for label in done:
                self._say(f"      ✓ {label}")
        else:
            self._say("    No step had run, so nothing was changed by the recipe.")
        self._say(f"    Steps after {n} didn't run.")
        return code


class Said:
    """A finished pseudo-stream (Stream's interface) that only says something:
    a recipe that can't start, or ends before its first step."""

    def __init__(self, text: str, code: int):
        self.lines = text.splitlines()
        self.count = len(self.lines)
        self.exit_code = code
        self.running = False

    def snapshot(self):
        return list(self.lines), self.count

    def stop(self) -> None:
        pass

    def wait(self) -> int:
        return self.exit_code
