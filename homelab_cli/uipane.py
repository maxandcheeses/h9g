"""Text panes for the live view: a playbook's output shown inside the UI,
either captured once (describe) or streamed and followed (logs).

All text goes through sanitize() first: remote output (a container's log,
say) must not be able to move the cursor, retitle the terminal or anything
else an escape sequence can do.
"""

import re
import threading
from typing import Callable, List, Optional, Tuple

from . import uidraw as D

# CSI ... final, OSC ... BEL/ST, DCS/SOS/PM/APC ... ST, and any other ESC x.
_ESCAPES = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]"
                      r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"
                      r"|\x1b[PX^_][^\x1b]*(?:\x1b\\)?"
                      r"|\x1b.?")
_CONTROLS = re.compile(r"[\x00-\x08\x0a-\x1f\x7f\x80-\x9f]")
MAX_LINES = 5000


def sanitize(line: str) -> str:
    """One line of output, safe to draw: escapes and control characters
    removed, tabs expanded."""
    return _CONTROLS.sub("", _ESCAPES.sub("", line)).expandtabs(8)


class TextPane:
    """A scrollable text view. `capture` (run in a thread) returns the whole
    text; `start_stream` returns a runner.Stream that keeps adding lines."""

    def __init__(self, kind: str, subject: str, capture: Optional[Callable[[], str]] = None,
                 start_stream: Optional[Callable[[], object]] = None):
        self.kind = kind                 # "describe" or "logs" (its breadcrumb)
        self.subject = subject           # e.g. "pve/web"
        self._capture, self._start_stream = capture, start_stream
        self.lines: List[str] = []
        self.loading = False
        self.error = ""
        self.stream = None
        self._seen = -1                  # stream line count already copied
        self.top = 0                     # first display row shown
        self.follow = start_stream is not None
        self.wrap = False
        self.search = ""
        self.match_rows: List[int] = []
        self.height = 1                  # rows available, from the last draw
        self.width = 80
        self.reload()

    # -------------------------------------------------------------- data
    def reload(self) -> None:
        self.stop()
        self.lines, self.error, self._seen, self.top = [], "", -1, 0
        if self._capture is not None:
            self.loading = True
            threading.Thread(target=self._run_capture, daemon=True).start()
        elif self._start_stream is not None:
            self.follow = True
            try:
                self.stream = self._start_stream()
            except Exception as exc:     # shown in the pane, not a crash
                self.error = str(exc)

    def _run_capture(self) -> None:
        try:
            text = self._capture()
            self.lines = [sanitize(l) for l in text.splitlines()][-MAX_LINES:]
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}" if not str(exc) else str(exc)
        finally:
            self.loading = False

    def poll(self) -> None:
        """Copy new streamed lines in (cheap when nothing changed)."""
        if self.stream is None:
            return
        lines, count = self.stream.snapshot()
        if count != self._seen:
            self._seen = count
            self.lines = [sanitize(l) for l in lines]

    def stop(self) -> None:
        if self.stream is not None:
            self.stream.stop()
            self.stream = None

    @property
    def state(self) -> str:
        if self.loading:
            return f"loading{D.G['dots']}"
        if self.stream is not None:
            if not self.stream.running:
                return f"ended, exit {self.stream.exit_code}"
            return "following" if self.follow else "paused"
        return ""

    # -------------------------------------------------------------- layout
    def rows(self) -> List[Tuple[int, str]]:
        """(source line index, text) per display row, wrapped if wrap is on."""
        if not self.wrap:
            return list(enumerate(self.lines))
        out = []
        step = max(10, self.width)
        for i, line in enumerate(self.lines):
            if not line:
                out.append((i, ""))
            for j in range(0, len(line), step):
                out.append((i, line[j:j + step]))
        return out

    def _clamp(self, total: int) -> None:
        last = max(0, total - self.height)
        if self.follow:
            self.top = last
        self.top = max(0, min(self.top, last))

    def _find(self, forward: bool = True) -> None:
        if not self.search:
            return
        rows = self.rows()
        needle = self.search.lower()
        self.match_rows = [n for n, (_, t) in enumerate(rows) if needle in t.lower()]
        if not self.match_rows:
            return
        self.follow = False
        if forward:
            nxt = [n for n in self.match_rows if n > self.top]
            self.top = nxt[0] if nxt else self.match_rows[0]
        else:
            prev = [n for n in self.match_rows if n < self.top]
            self.top = prev[-1] if prev else self.match_rows[-1]

    # -------------------------------------------------------------- keys
    def key(self, key: int) -> Optional[str]:
        """Handle a key; returns "close" when the pane should go away."""
        import curses
        page = max(1, self.height - 1)
        total = len(self.rows())
        if key in (27, ord("q"), ord("b"), curses.KEY_LEFT):
            return "close"
        if key in (curses.KEY_DOWN, ord("j")):
            self.top += 1
        elif key in (curses.KEY_UP, ord("k")):
            self.top -= 1
            self.follow = False
        elif key in (curses.KEY_NPAGE, ord(" ")):
            self.top += page
        elif key == curses.KEY_PPAGE:
            self.top -= page
            self.follow = False
        elif key in (ord("g"), curses.KEY_HOME):
            self.top, self.follow = 0, False
        elif key in (ord("G"), curses.KEY_END):
            self.top = total
            self.follow = self.stream is not None
        elif key == ord("w"):
            self.wrap = not self.wrap
        elif key == ord("n"):
            self._find(True)
        elif key == ord("N"):
            self._find(False)
        elif key in (18, curses.KEY_F5):      # ^R
            self.reload()
        # Scrolling back to the bottom of a live stream resumes following.
        if self.stream is not None and self.top >= total - self.height:
            self.follow = True
        return None

    def set_search(self, text: str) -> None:
        self.search = text
        self.match_rows = []
        self._find(True)

    # -------------------------------------------------------------- drawing
    def draw(self, scr, y: int, height: int) -> None:
        h, w = scr.getmaxyx()
        self.poll()
        self.height = max(1, height - 2)
        self.width = max(10, w - 4)
        rows = self.rows()
        self._clamp(len(rows))
        title = [(f"{self.kind}", D.T("title")), (f"({self.subject})", D.T("count"))]
        if self.state:
            title.append((f" <{self.state}>", D.T("filter")))
        if self.search:
            title.append((f" </{self.search}>", D.T("filter")))
        D.box(scr, y, 0, height, w - 1, title)
        needle = self.search.lower()
        for i, (_, text) in enumerate(rows[self.top:self.top + self.height]):
            attr = D.T("text")
            if needle and needle in text.lower():
                attr = D.T("match")
            D.put(scr, y + 1 + i, 2, text[: w - 5], attr)
        if self.error:
            D.put(scr, y + 1, 2, f"{D.G['bad']} {self.error}", D.T("bad"))
        elif not rows:
            D.put(scr, y + 1, 2, f"loading{D.G['dots']}" if self.loading or self.stream is not None
                  else "(no output)", D.T("dim"))

    def hints(self) -> List[Tuple[str, str, bool]]:
        out = [("j/k", "scroll", False), ("g/G", "top/end", False), ("w", "wrap", False),
               ("/", "search", False), ("n/N", "next/prev", False), ("^R", "reload", False),
               ("esc", "close", False)]
        return out

