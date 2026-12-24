"""When each host last answered (the hosts table's STATUS: "unreachable,
seen 3h ago"). The live view notes every host its status check found up;
kept in ~/.local/state/h9g/seen.json (0600) so it outlives the session.
Written at most once a minute, and only when something changed.
"""

import json
import os
import threading
import time
from typing import Dict, Optional

from . import paths

WRITE_EVERY = 60          # seconds between writes of a host that stays up


def path() -> str:
    return os.path.join(paths.state_dir(), "seen.json")


class Seen:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.at: Dict[str, float] = {}
        self.written = 0.0
        try:
            with open(path(), encoding="utf-8") as fh:
                got = json.load(fh)
            self.at = {str(k): float(v) for k, v in got.items() if isinstance(v, (int, float))}
        except (OSError, ValueError, AttributeError):
            pass

    def note(self, status: Dict[str, tuple], now: Optional[float] = None) -> None:
        """Hosts a status check found up (H.status) are seen now."""
        now = time.time() if now is None else now
        with self.lock:
            new = False
            for name, (up, _) in status.items():
                if up:
                    new = new or name not in self.at
                    self.at[name] = now
            if new or (any(up for up, _ in status.values()) and now - self.written >= WRITE_EVERY):
                self._write(now)

    def last(self, name: str) -> Optional[float]:
        with self.lock:
            return self.at.get(name)

    def _write(self, now: float) -> None:
        try:
            os.makedirs(paths.state_dir(), mode=0o700, exist_ok=True)
            tmp = path() + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.at, fh)
            os.replace(tmp, path())
            self.written = now
        except OSError:
            pass                          # a read-only state folder: shown, just not kept
