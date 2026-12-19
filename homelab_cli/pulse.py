""":pulse (docs/STANDARD.md §5.2 rule 9): every host at a glance.

One row per host: reachable or not, CPU (load per CPU), memory and disk in
use, with a sparkline of the last samples, and its guests running/all, its
failing checks and its open port-forwards. The numbers come from the host's
`debug` playbook's hidden read-only `pulse` action (kv lines: lib/debug.sh
dbg_pulse), run on every refresh, a few hosts at a time; a host whose debug
has no `pulse` shows only what the live view knows already.
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from . import hosts as H
from . import protocol, route

KEEP = 30                                   # samples a sparkline shows
SPARK = "▁▂▃▄▅▆▇█"
SPARK_ASCII = " .:-=+*#"


@dataclass
class Tile:
    host: H.Host
    up: Optional[bool] = None
    cpu: List[int] = field(default_factory=list)       # oldest first, % (load per CPU, may pass 100)
    mem: List[int] = field(default_factory=list)
    disk: Optional[int] = None
    load: str = ""
    cpus: str = ""
    uptime: int = 0
    guests: str = ""                                   # "3/5" running/all
    error: str = ""


class Sampler:
    """Keeps every host's tile across refreshes (the sparklines' history)."""

    def __init__(self) -> None:
        self.tiles: Dict[str, Tile] = {}
        self.lock = threading.Lock()

    def sample(self, env, hosts: List[H.Host], status: dict) -> List[Tile]:
        with ThreadPoolExecutor(max_workers=6) as pool:
            got = list(pool.map(lambda h: (h, self.one(env, h, status)), hosts))
        with self.lock:
            out = []
            for h, (kv, guests, err) in got:
                t = self.tiles.get(h.name) or Tile(h)
                t.host, t.up, t.error = h, status.get(h.name, (None, ""))[0], err
                if kv:
                    t.cpus, t.load, t.uptime = kv.get("cpus", ""), kv.get("load", ""), _int(kv.get("uptime")) or 0
                    t.disk = _int(kv.get("disk"))
                    for name in ("cpu", "mem"):
                        v = _int(kv.get(name))
                        if v is not None:
                            hist = getattr(t, name)
                            hist.append(v)
                            del hist[:-KEEP]
                if guests is not None:
                    t.guests = guests
                self.tiles[h.name] = t
                out.append(t)
            return out

    @staticmethod
    def one(env, h: H.Host, status: dict):
        """(kv, "running/all" or None, error) for one host."""
        if status.get(h.name, (None, ""))[0] is False:
            return {}, None, "unreachable"
        kv: Dict[str, str] = {}
        guests, err = None, ""
        try:
            s = route.listed_playbooks(env.root, h).get("debug")
            m = getattr(s, "v3", None)
            if m is not None and "pulse" in m.actions and "pulse" in s.allowed_actions():
                rc, out, e = env.capture(s.id, ["--action", "pulse"], h.settings(env.settings()))
                if rc == 0:
                    kv = protocol.parse(out).kv
                else:
                    lines = (e or "").strip().splitlines()
                    err = lines[-1] if lines else f"exit {rc}"
            if h.has_guests:
                _, gs = route.list_guests(env, h)
                up = sum(1 for g in gs if g.status in ("running", "up") or g.status.startswith("Up"))
                guests = f"{up}/{len(gs)}"
        except Exception as exc:          # one host's trouble shows on its row
            err = str(exc) or type(exc).__name__
        return kv, guests, err


def _int(v) -> Optional[int]:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def spark(values: List[int], width: int = 12, ascii_only: bool = False) -> str:
    """The last `width` values as a sparkline, 0-100 % (more is full)."""
    chars = SPARK_ASCII if ascii_only else SPARK
    out = ""
    for v in values[-width:]:
        out += chars[min(len(chars) - 1, max(0, v) * len(chars) // 101)]
    return out.rjust(width)


def pct(values: List[int]) -> str:
    return f"{values[-1]}%" if values else "-"
