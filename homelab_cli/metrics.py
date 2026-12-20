"""Numbers in tables, and the last samples of each guest's CPU and memory
(STANDARD.md §5.2 rule 15).

The lists already carry the numbers (docker stats, Proxmox's cluster
resources): every refresh of a view that lists a guest adds a sample, so
they are taken only while such a view is open. Kept in memory only, never
written; h9g forgets them when it quits.
"""

import re
import threading
from collections import OrderedDict, deque
from typing import Deque, List, Optional, Tuple

KEEP = 30                                   # samples kept per guest
ROWS = 2000                                 # guests remembered (the oldest seen go first)
SPARK = "▁▂▃▄▅▆▇█"
SPARK_ASCII = " .:-=+*#"

# 12, 1.5, 12.5%, 544MiB, 1.2GB, 64.0M, 2 GiB; a "used/limit" pair is its first part.
NUMBER_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*(%|[KMGTP]?i?B|[KMGTP]i?)?\s*(?:/.*)?$", re.I)
UNITS = {"": 1, "b": 1, "k": 1e3, "m": 1e6, "g": 1e9, "t": 1e12, "p": 1e15}


def number(text: str) -> Optional[float]:
    """A table cell as a number, or None: plain numbers, percentages, and
    sizes in decimal (KB MB GB, K M G) or binary (KiB MiB GiB) units."""
    m = NUMBER_RE.match(text or "")
    if m is None:
        return None
    value, unit = float(m.group(1)), (m.group(2) or "").lower()
    if unit == "%":
        return value
    binary = "i" in unit
    unit = unit.replace("i", "").rstrip("b") or ""
    if unit and binary:
        return value * 1024 ** "kmgtp".index(unit[0]) * 1024
    return value * UNITS.get(unit, 1)


def spark(values: List[Optional[float]], width: int = KEEP, ascii_only: bool = False) -> str:
    """The last `width` values (0-100 %, more is full) as a sparkline; a
    missing sample is a space. :pulse's tiles use it too."""
    chars = SPARK_ASCII if ascii_only else SPARK
    out = []
    for v in list(values)[-width:]:
        if v is None:
            out.append(" ")
        else:
            out.append(chars[min(len(chars) - 1, max(0, int(v)) * len(chars) // 101)])
    return "".join(out)


class History:
    """The last KEEP (cpu %, memory %) samples per guest, keyed by where it
    is (host, kind, id). Thread-safe: views load in threads."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.rows: "OrderedDict[Tuple[str, ...], Deque[Tuple[Optional[float], Optional[float]]]]" = OrderedDict()

    def add(self, key: Tuple[str, ...], cpu: Optional[float], mem: Optional[float]) -> None:
        if cpu is None and mem is None:
            return
        with self.lock:
            got = self.rows.pop(key, None)
            if got is None:
                got = deque(maxlen=KEEP)
            got.append((cpu, mem))
            self.rows[key] = got                # the most recently seen last
            while len(self.rows) > ROWS:
                self.rows.popitem(last=False)

    def get(self, key: Tuple[str, ...]) -> List[Tuple[Optional[float], Optional[float]]]:
        with self.lock:
            return list(self.rows.get(key, ()))

    def lines(self, key: Tuple[str, ...], mem_text: str = "", ascii_only: bool = False) -> List[str]:
        """The describe pane's lines: CPU and memory sparklines with the last
        value, or nothing before the first sample."""
        got = self.get(key)
        if not got:
            return []
        out = []
        for i, (name, extra) in enumerate((("CPU", ""), ("MEM", mem_text))):
            vals = [s[i] for s in got]
            last = next((v for v in reversed(vals) if v is not None), None)
            if last is None:
                continue
            out.append(f"{name}  {spark(vals, ascii_only=ascii_only):<{KEEP}}  {last:.1f}%"
                       + (f" {extra}" if extra else ""))
        if out:
            out.append(f"     the last {len(got)} refresh(es) while a view listed it")
        return out


def guest_sample(cpu: str, mem: int, maxmem: int) -> Tuple[Optional[float], Optional[float]]:
    """A guest row's (cpu %, memory %): only from a source that reports CPU
    (live use); its memory is then MEM of MAXMEM."""
    c = number(cpu)
    if c is None:
        return None, None
    return c, (100.0 * mem / maxmem) if maxmem and mem else None


def row_sample(cols: List[str], fields: List[str]) -> Tuple[Optional[float], Optional[float]]:
    """The same for a resource row with CPU, MEM and MAXMEM columns (a guests
    table inside a context)."""
    def cell(name: str) -> str:
        i = cols.index(name) if name in cols else -1
        return fields[i] if 0 <= i < len(fields) else ""
    mem, maxmem = number(cell("MEM")), number(cell("MAXMEM"))
    return guest_sample(cell("CPU"), int(mem or 0), int(maxmem or 0))
