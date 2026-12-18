"""The live view's chains (docs/STANDARD.md §5.1, §7.9): playbook runs one
after another on a host, each step using what the earlier ones reported.

h9g runs every step itself, through the runner, so each step runs the way its
source allows: a core playbook as the core's, a pack's playbook in that pack's
sandbox with only that pack's settings. A chain can therefore mix the core
and several packs without any step running with more than its own access.

A step runs without a terminal, so `result KEY VALUE` (lib/common.sh) prints
`result<TAB>key<TAB>value` rows: they fill later steps' {key}s, and aren't
shown. Every step runs with HOMELAB_ASSUME_YES (the live view asked Run
first); one that fails stops the chain, which says what already ran.
"""

import re
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

KEY_RE = re.compile(r"\{([a-z][a-z0-9-]*)\}")
RESULT_KEY_RE = re.compile(r"^[a-z][a-z0-9-]*$")
# A step that names its own target gets none of the chain host's settings.
TARGET_FLAGS = ("--host", "--ssh-alias")
TARGET_KEYS = ("TARGET_HOST", "TARGET_PORT", "TARGET_USER", "TARGET_ALIAS", "TARGET_KEY", "TARGET_PLATFORM")


@dataclass
class ChainStep:
    script_id: str     # the playbook's id (proxmox:proxmox/create, linux/debug)
    label: str         # how it is shown: name and words, secrets masked
    args: List[str]    # its words, {key}s not yet filled


class ChainError(Exception):
    pass


def fill(word: str, results: Dict[str, str]) -> str:
    """WORD with each {key} replaced by its value; ChainError naming a key
    nobody reported."""
    def one(m):
        key = m.group(1)
        if key not in results:
            raise ChainError(key)
        return results[key]
    return KEY_RE.sub(one, word)


class ChainRun:
    """A chain running in the background, its output collected line by line:
    the same interface as runner.Stream, so a log pane can show it."""

    MAX_LINES = 5000

    def __init__(self, steps: List[ChainStep], seeds: Dict[str, str], settings: Dict[str, str],
                 start: Callable[[str, List[str], Dict[str, str]], Any], where: str = ""):
        self.steps, self.seeds, self.where = steps, dict(seeds), where
        self.settings = dict(settings)
        self.settings["HOMELAB_ASSUME_YES"] = "1"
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

    # -------------------------------------------------------------- running
    def _run(self) -> None:
        try:
            self.exit_code = self._chain()
        except Exception as exc:          # never leave the pane waiting
            self._say(f"    ✗ recipe failed: {exc}")
            self.exit_code = 1

    def _chain(self) -> int:
        self._say(f"==> Recipe{' on ' + self.where if self.where else ''}: the steps")
        for n, st in enumerate(self.steps, 1):
            self._say(f"    {n}. {st.label}")
        done: List[str] = []
        for n, st in enumerate(self.steps, 1):
            if self._stopped:
                return self._halt(n, st, "interrupted", 130, done)
            try:
                args = [fill(a, self.results) for a in st.args]
            except ChainError as exc:
                return self._halt(n, st, f"no earlier step reported {{{exc}}}", 2, done)
            settings = dict(self.settings)
            if any(a in TARGET_FLAGS for a in st.args):
                for k in TARGET_KEYS:
                    settings.pop(k, None)
            self._say("")
            self._say(f"==> Step {n}: {st.label}")
            rc = self._step(st, args, settings)
            if rc == 0:
                done.append(st.label)
            elif rc == 130 or self._stopped:
                return self._halt(n, st, "interrupted", 130, done)
            else:
                return self._halt(n, st, f"it ended with exit code {rc} (failed, or declined)", rc, done)
        self._say("")
        self._say(f"==> Recipe finished: {len(done)} step(s)")
        for label in done:
            self._say(f"    ✓ {label}")
        for k, v in self.results.items():
            self._say(f"    {k}: {v}")
        return 0

    def _step(self, st: ChainStep, args: List[str], settings: Dict[str, str]) -> int:
        try:
            stream = self._start(st.script_id, args, settings)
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
                if line.startswith("::h9g plan\t"):          # a v3 step's plan: the command
                    self._say("    $ " + line.split("\t", 1)[1])
                    continue
                if line.startswith("::h9g result\t"):        # a v3 step's result, as the old form
                    line = line[len("::h9g "):]
                if line.startswith("result\t"):
                    parts = line.split("\t")
                    if len(parts) >= 3 and RESULT_KEY_RE.match(parts[1]):
                        self.results.pop(parts[1], None)
                        self.results[parts[1]] = "\t".join(parts[2:])
                    continue
                self._say(line)
            if ended:
                break
            time.sleep(0.1)
        self._current = None
        return stream.exit_code if stream.exit_code is not None else 1

    def _halt(self, n: int, st: ChainStep, why: str, code: int, done: List[str]) -> int:
        self._say(f"    ✗ recipe stopped at step {n} ({st.label}): {why}")
        if done:
            self._say("    These steps ran, and stay done:")
            for label in done:
                self._say(f"      ✓ {label}")
        else:
            self._say("    No step had run, so nothing was changed by the recipe.")
        self._say(f"    Steps after {n} didn't run.")
        return code
