"""What a v3 playbook prints (docs/STANDARD.md, the protocol).

Plain lines are log output. A line that starts with `::h9g ` is structured:
a word saying what it is, then tab-separated fields. lib/h9g.sh writes them:

    ::h9g row<TAB>v1<TAB>v2...         a row of `output: rows` (the resource's columns)
    ::h9g kv<TAB>KEY<TAB>VALUE         describe, and the values an edit starts from
    ::h9g progress<TAB>N<TAB>OF<TAB>TEXT   step N of OF of a long action
    ::h9g plan<TAB>TEXT                a command it will run (the plan phase)
    ::h9g result<TAB>KEY<TAB>VALUE     something it made, for later recipe steps
    ::h9g check<TAB>ok|warn|fail<TAB>TEXT[<TAB>TARGET]   a watch's finding

Anything else starting `::h9g ` (a word h9g doesn't know, a field missing) is
kept as a log line, so a newer playbook still shows something on an older
h9g. Fields can't hold tabs or newlines: lib/h9g.sh turns them into spaces.
This module only parses; it runs nothing, the same in container and system
mode (both stream the playbook's output through the runner).
"""

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple, Union

PREFIX = "::h9g "
CHECK_STATES = ("ok", "warn", "fail")


@dataclass
class Row:
    values: List[str]


@dataclass
class KV:
    key: str
    value: str


@dataclass
class Progress:
    n: int
    of: int
    text: str


@dataclass
class Plan:
    text: str


@dataclass
class Result:
    key: str
    value: str


@dataclass
class Check:
    state: str
    text: str
    target: str = ""


@dataclass
class Log:
    text: str


Event = Union[Row, KV, Progress, Plan, Result, Check, Log]


def parse_line(line: str) -> Event:
    """One line of output (without its newline) as an event."""
    line = line.rstrip("\r\n")
    if not line.startswith(PREFIX):
        return Log(line)
    kind, _, rest = line[len(PREFIX):].partition("\t")
    f = rest.split("\t") if rest else []
    kind = kind.strip()
    if kind == "row":
        return Row(f)
    if kind == "kv" and len(f) >= 1 and f[0]:
        return KV(f[0], "\t".join(f[1:]))
    if kind == "progress" and len(f) >= 2 and f[0].isdigit() and f[1].isdigit():
        return Progress(int(f[0]), max(1, int(f[1])), "\t".join(f[2:]))
    if kind == "plan" and f:
        return Plan("\t".join(f))
    if kind == "result" and len(f) >= 2 and f[0]:
        return Result(f[0], "\t".join(f[1:]))
    if kind == "check" and len(f) >= 2 and f[0] in CHECK_STATES:
        return Check(f[0], f[1], f[2] if len(f) > 2 else "")
    return Log(line)


@dataclass
class Output:
    """Everything a run printed, sorted by kind."""
    rows: List[List[str]] = field(default_factory=list)
    kv: "Dict[str, str]" = field(default_factory=dict)
    kv_order: List[str] = field(default_factory=list)
    plan: List[str] = field(default_factory=list)
    results: "Dict[str, str]" = field(default_factory=dict)
    checks: List[Check] = field(default_factory=list)
    logs: List[str] = field(default_factory=list)
    progress: Optional[Progress] = None

    def add(self, ev: Event) -> None:
        if isinstance(ev, Row):
            self.rows.append(ev.values)
        elif isinstance(ev, KV):
            if ev.key not in self.kv:
                self.kv_order.append(ev.key)
            self.kv[ev.key] = ev.value
        elif isinstance(ev, Plan):
            self.plan.append(ev.text)
        elif isinstance(ev, Result):
            self.results[ev.key] = ev.value
        elif isinstance(ev, Check):
            self.checks.append(ev)
        elif isinstance(ev, Progress):
            self.progress = ev
        else:
            self.logs.append(ev.text)

    def kv_pairs(self) -> List[Tuple[str, str]]:
        return [(k, self.kv[k]) for k in self.kv_order]


def parse(lines: Union[str, Iterable[str]]) -> Output:
    """A whole output (text or lines) as an Output."""
    out = Output()
    for line in (lines.splitlines() if isinstance(lines, str) else lines):
        out.add(parse_line(line))
    return out


def display(line: str) -> Optional[str]:
    """How a line shows in a run's pane: log lines as they are, a plan line as
    `$ command`, a check as `✓/!/✗ text`, progress and rows and kv not at all
    (they have their own places), None for those."""
    ev = parse_line(line)
    if isinstance(ev, Log):
        return ev.text
    if isinstance(ev, Plan):
        return f"$ {ev.text}"
    if isinstance(ev, Check):
        mark = {"ok": "✓", "warn": "!", "fail": "✗"}[ev.state]
        return f"{mark} {ev.text}" + (f" ({ev.target})" if ev.target else "")
    if isinstance(ev, Result):
        return f"→ {ev.key}: {ev.value}"
    return None
