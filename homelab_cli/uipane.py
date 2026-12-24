"""Text panes for the live view: a playbook's output shown inside the UI,
either captured once (describe) or streamed and followed (logs).

All text goes through sanitize() first: remote output (a container's log,
say) must not be able to move the cursor, retitle the terminal or anything
else an escape sequence can do.

`full` shows only the text, from the first column across the whole terminal,
so the terminal's own selection copies clean lines.
"""

import base64
import curses
import os
import re
import sys
import threading
import time
from typing import Callable, List, Optional, Tuple

from . import paths, syntax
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


def shape(raw: List[str]):
    """A v3 playbook's output (protocol.py) as lines to read, and its last
    progress: rows as aligned columns, kv as aligned `key  value`, plan lines
    as `$ command`, checks marked; progress lines only feed the bar. Other
    output is unchanged (an old playbook never prints ::h9g lines)."""
    from . import protocol as P
    if not any(line.startswith(P.PREFIX) for line in raw):
        return [sanitize(line) for line in raw], None
    evs = [P.parse_line(line) for line in raw]
    rows = [e.values for e in evs if isinstance(e, P.Row)]
    widths: List[int] = []
    for r in rows:
        for i, cell in enumerate(r):
            cell = sanitize(cell)
            if i >= len(widths):
                widths.append(0)
            widths[i] = min(40, max(widths[i], len(cell)))
    keyw = min(24, max([len(e.key) for e in evs if isinstance(e, P.KV)] or [0]))
    out: List[str] = []
    progress = None
    for e in evs:
        if isinstance(e, P.Row):
            out.append("  ".join(sanitize(c).ljust(widths[i]) for i, c in enumerate(e.values)).rstrip())
        elif isinstance(e, P.KV):
            out.append(f"{sanitize(e.key).ljust(keyw)}  {sanitize(e.value)}")
        elif isinstance(e, P.Progress):
            progress = e
        else:
            text = P.display(e.text if isinstance(e, P.Log) else _back(e))
            if text is not None:
                out.append(sanitize(text))
    return out, progress


def _back(ev) -> str:
    """An event as its line again (display() takes lines)."""
    from . import protocol as P
    if isinstance(ev, P.Plan):
        return f"{P.PREFIX}plan\t{ev.text}"
    if isinstance(ev, P.Check):
        return f"{P.PREFIX}check\t{ev.state}\t{ev.text}" + (f"\t{ev.target}" if ev.target else "")
    if isinstance(ev, P.Result):
        return f"{P.PREFIX}result\t{ev.key}\t{ev.value}"
    return ""


def bar(progress, width: int = 16) -> str:
    """`[#####-----] 2/5 copying`."""
    done = int(width * min(progress.n, progress.of) / max(1, progress.of))
    return f"[{'#' * done}{'-' * (width - done)}] {progress.n}/{progress.of}" + \
        (f" {sanitize(progress.text)}" if progress.text else "")


def osc52(text: str) -> str:
    """Put text on the clipboard with OSC 52 (the terminal does it, over ssh
    too; one that refuses just doesn't): "" or why it couldn't."""
    data = base64.b64encode(text.encode("utf-8")).decode("ascii")
    try:
        os.write(sys.__stdout__.fileno(), f"\x1b]52;c;{data}\x07".encode("ascii"))
        return ""
    except (OSError, ValueError, AttributeError) as exc:
        return str(exc) or type(exc).__name__


def save_private(folder: str, name: str, ext: str, text: str) -> str:
    """Write text to <state>/<folder>/<name>-<time>.<ext>, mode 0600: its path."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-") or folder
    path = os.path.join(paths.state_dir(), folder, f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.{ext}")
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


class TextPane:
    """A scrollable text view. `capture` (run in a thread) returns the whole
    text; `start_stream` returns a runner.Stream that keeps adding lines."""

    def __init__(self, kind: str, subject: str, capture: Optional[Callable[[], str]] = None,
                 start_stream: Optional[Callable[[], object]] = None):
        self.kind = kind                 # "describe" or "logs" (its breadcrumb)
        self.subject = subject           # e.g. "pve/web"
        self._capture, self._start_stream = capture, start_stream
        self.lines: List[str] = []
        self.progress = None             # a v3 playbook's last ::h9g progress
        self.loading = False
        self.error = ""
        self.stream = None
        self._seen = -1                  # stream line count already copied
        self.top = 0                     # first display row shown
        self.follow = start_stream is not None
        self.said: Optional[Tuple[str, bool]] = None   # what the live view shows in its message line next
        self.wrap = False
        self.full = False                # only the text, no frame or header
        self.left = 0                    # first character column shown (wrap off)
        self.search = ""
        self.match_rows: List[int] = []
        self.height = 1                  # rows available, from the last draw
        self.width = 80
        self.lang = ""                   # the view pane (y): syntax.LANGS colouring, "" none
        self.on_edit: Optional[Callable[[object], None]] = None   # the view pane: e opens the row's edit (scr)
        self.keep_running = False        # a run that changes things: closing leaves it running (:runs reopens it)
        self.reload()

    # -------------------------------------------------------------- data
    def reload(self) -> None:
        if self.running_on():
            self.said = ("still running: ^K stops it (closing leaves it running)", True)
            return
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
            lines, self.progress = shape(text.splitlines())
            self.lines = lines[-MAX_LINES:]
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
            self.lines, self.progress = shape(lines)

    def stop(self) -> None:
        if self.stream is not None:
            self.stream.stop()
            self.stream = None

    def running_on(self) -> bool:
        """A keep_running run that hasn't ended: closing must not stop it."""
        return self.keep_running and self.stream is not None and self.stream.running

    def close(self) -> bool:
        """Closing the pane: stops what it follows, except a keep_running run
        still going, which is let go (True: it keeps running)."""
        if self.running_on():
            self.stream = None
            return True
        self.stop()
        return False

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
        # A match past either edge scrolls into view.
        at = rows[self.top][1].lower().find(needle)
        if not self.wrap and not self.left <= at <= self.left + self.width - len(needle):
            self.left = max(0, at - self.width // 2)

    def _sideways(self, by: int) -> None:
        """Scroll left or right, as far as the longest line on screen."""
        if self.wrap:
            return
        if by > 0:                                # never past the end, never back
            self.left = max(self.left, min(self.left + by, self._end()))
        else:
            self.left = max(0, self.left + by)

    def _end(self) -> int:
        """The column that shows the end of the longest line on screen."""
        return max([len(t) for _, t in self.rows()[self.top:self.top + self.height]] + [0]) - self.width \
            if not self.wrap else 0

    # -------------------------------------------------------------- keys
    def key(self, key: int) -> Optional[str]:
        """Handle a key; returns "close" when the pane should go away."""
        if key == 19:                                  # ^S: every pane saves its text, as tables do
            self.save()
            return None
        if key == ord("c"):                            # c: copies, as on tables
            self.copy()
            return None
        if key == ord("e") and self.on_edit is not None:   # the view pane: edit what it shows
            return "edit"
        page = max(1, self.height - 1)
        total = len(self.rows())
        if key in (27, ord("q"), ord("b"), curses.KEY_BACKSPACE, 127):
            if not self.full:
                return "close"
            self.full = False                 # first back to the frame
            return None
        if key == ord("f"):
            self.full = not self.full
            return None
        if key == 11 and self.running_on():   # ^K: stop a run closing leaves going
            self.stream.stop()
            self.said = ("stopped", True)
            return None
        if key == ord("s"):                   # autoscroll, as in k9s
            self.follow = not self.follow and self.stream is not None
            return None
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
            self.wrap, self.left = not self.wrap, 0
        elif key == curses.KEY_RIGHT:
            self._sideways(8)
        elif key == curses.KEY_LEFT:
            self._sideways(-8)
        elif key == curses.KEY_SRIGHT:
            self._sideways(max(8, self.width // 2))
        elif key == curses.KEY_SLEFT:
            self._sideways(-max(8, self.width // 2))
        elif key == ord("0"):
            self.left = 0
        elif key == ord("$"):
            self.left = max(0, self._end())
        elif key == ord("n"):
            self._find(True)
        elif key == ord("N"):
            self._find(False)
        elif key in (18, curses.KEY_F5):      # ^R
            self.reload()
        # Scrolling back to the bottom of a live stream resumes following.
        if key in (curses.KEY_DOWN, ord("j"), curses.KEY_NPAGE, ord(" ")) \
                and self.stream is not None and self.top >= total - self.height:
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
        if self.full:
            self._draw_full(scr, y, height, w)
            return
        self.height = max(1, height - 2)
        self.width = max(10, w - 4)
        rows = self.rows()
        self._clamp(len(rows))
        title = [(f"{self.kind}", D.T("title")), (f"({self.subject})", D.T("count"))]
        if self.state:
            title.append((f" <{self.state}>", D.T("filter")))
        if self.progress is not None:
            title.append((f" {bar(self.progress)}", D.T("count")))
        if self.left:
            title.append((f" col {self.left}", D.T("filter")))
        if self.search:
            title.append((f" </{self.search}>", D.T("filter")))
        D.box(scr, y, 0, height, w - 1, title)
        needle = self.search.lower()
        for i, (_, text) in enumerate(rows[self.top:self.top + self.height]):
            attr = D.T("text")
            if needle and needle in text.lower():
                attr = D.T("match")
            D.put(scr, y + 1 + i, 2, text[self.left:self.left + self.width], attr)
            pre = self.prefix(text) if not self.left and attr == D.T("text") else None
            if pre is not None:                       # merged logs: each row's name in its colour
                D.put(scr, y + 1 + i, 2, text[:pre[0]], pre[1])
            if attr == D.T("text") and self.lang and not self.wrap:
                self._colour(scr, y + 1 + i, 2, text, self.width)
        if self.error:
            D.put(scr, y + 1, 2, f"{D.G['bad']} {self.error}", D.T("bad"))
        elif not rows:
            D.put(scr, y + 1, 2, f"loading{D.G['dots']}" if self.loading or self.stream is not None
                  else "(no output)", D.T("dim"))

    def prefix(self, text: str) -> Optional[Tuple[int, int]]:
        """(length, attr) of a line's prefix drawn in a colour of its own; none here."""
        return None

    def _draw_full(self, scr, y: int, height: int, w: int) -> None:
        """Only the text, from column 0 to the last one. A dim line at the
        bottom says so while a live stream is paused."""
        self.height, self.width = max(1, height), max(10, w)
        rows = self.rows()
        self._clamp(len(rows))
        if self.error:
            rows = [(0, f"{D.G['bad']} {self.error}")]
        elif not rows:
            rows = [(0, f"loading{D.G['dots']}" if self.loading or self.stream is not None else "(no output)")]
        needle = self.search.lower()
        for i, (_, text) in enumerate(rows[self.top:self.top + self.height]):
            attr = D.T("match") if needle and needle in text.lower() else D.T("text")
            self._line(scr, y + i, text[self.left:self.left + w], attr)
            if attr == D.T("text") and self.lang and not self.wrap and not self.error and self.lines:
                self._colour(scr, y + i, 0, text, w - 1)
        if self.stream is not None and self.stream.running and not self.follow:
            self._line(scr, y + self.height - 1, "paused · f exit".ljust(w), D.T("dim"))

    def _colour(self, scr, y: int, x: int, text: str, width: int) -> None:
        """Keys, strings, numbers, comments (syntax.py) over a line already
        drawn plain, clipped to the columns in view."""
        for start, end, part in syntax.spans(self.lang, text):
            a, b = max(start, self.left), min(end, self.left + width)
            if a < b:
                D.put(scr, y, x + a - self.left, text[a:b], D.T(syntax.PART_SLOT[part]))

    @staticmethod
    def _line(scr, y: int, text: str, attr: int) -> None:
        """A whole row, its last cell included: inserting, unlike adding, never
        moves the cursor past the corner."""
        try:
            scr.insstr(y, 0, text, attr)
        except curses.error:
            pass

    def save(self) -> None:
        try:
            path = save_private(self.kind, self.subject, "log" if self.kind == "logs" else "txt", "".join(line + "\n" for line in self.lines))
            self.said = (f"saved {len(self.lines)} line(s) to {paths.shown(path)}", False)
        except OSError as exc:
            self.said = (f"couldn't save: {exc}", True)

    def copy(self) -> None:
        """OSC 52: the terminal puts it on the clipboard (over ssh too);
        one that refuses just doesn't."""
        rows = self.rows()
        if self.search and self.top in self.match_rows:
            text = [rows[self.top][1]]
        else:
            text = [t for _, t in rows[self.top:self.top + self.height]]
        why = osc52("\n".join(text))
        self.said = (f"couldn't copy: {why}", True) if why else (f"copied {len(text)} line(s)", False)

    def hints(self) -> List[Tuple[str, str, bool]]:
        out = [("j/k", "scroll", False), ("g/G", "top/end", False), ("←/→", "sideways", False),
               ("w", "wrap", False), ("f", "full view", False)]
        if self._start_stream is not None:
            out.append(("s", "autoscroll", False))
        if self.running_on():
            out.append(("^k", "stop", True))
        return out + [("n/N", "next/prev", False), ("^R", "reload", False), ("c", "copy", False),
                      ("^s", "save", False)] + ([("e", "edit", False)] if self.on_edit is not None else [])



class MergedStream:
    """Several streams as one (a Stream's snapshot, stop, running,
    exit_code): each line as it comes, "[name] " in front. Marked rows' logs
    in one pane. Ends when they all have; its exit code is the worst."""

    MAX_LINES = 5000

    def __init__(self, parts: List[Tuple[str, object]]):
        import collections
        self.parts = parts
        self.lines = collections.deque(maxlen=self.MAX_LINES)
        self.count = 0
        self.exit_code: Optional[int] = None
        self._seen = [0] * len(parts)
        self._lock = threading.Lock()
        self._stopped = False
        threading.Thread(target=self._gather, daemon=True).start()

    def _gather(self) -> None:
        while not self._stopped:
            alive = False
            for n, (name, stream) in enumerate(self.parts):
                lines, count = stream.snapshot()      # type: ignore[attr-defined]
                new = lines[max(0, len(lines) - (count - self._seen[n])):] if count > self._seen[n] else []
                self._seen[n] = count
                if new:
                    with self._lock:
                        for line in new:
                            self.lines.append(f"[{name}] {line}")
                            self.count += 1
                alive = alive or stream.running        # type: ignore[attr-defined]
            if not alive:
                codes = [s.exit_code for _, s in self.parts if s.exit_code is not None]   # type: ignore[attr-defined]
                self.exit_code = max(codes, default=0)
                return
            time.sleep(0.1)

    def snapshot(self):
        with self._lock:
            return list(self.lines), self.count

    @property
    def running(self) -> bool:
        return self.exit_code is None

    def stop(self) -> None:
        self._stopped = True
        for _, stream in self.parts:
            stream.stop()                              # type: ignore[attr-defined]
        if self.exit_code is None:
            self.exit_code = -1


# 0-9 in a logs pane: the time range (STANDARD.md §5.2); "" is the last lines.
RANGES = ["", "1m", "5m", "15m", "30m", "1h", "3h", "6h", "24h", "all"]
PREFIX_COLOURS = ("key", "ok", "warn", "label", "count", "value", "filter")


class LogPane(TextPane):
    """A logs pane: `make(since, timestamps, previous)` starts its stream,
    and these keys start it again another way: 0-9 a time range (tail, 1m
    ... 24h, all), t timestamps, p the previous run (boot), each only where
    the platform can (else it says so and keeps the stream it had). m puts a
    dim timestamped marker line in, Ctrl-S saves the text to
    ~/.local/state/h9g/logs (0600), c copies the lines in view (or the match)
    with OSC 52. `merged`: lines start with "[name] ", drawn in its colour.
    `said` is what the live view shows in its message line next."""

    def __init__(self, subject: str, make: Callable[[str, bool, bool], object], merged: bool = False):
        self.make = make
        self.since, self.timestamps, self.previous = "", False, False
        self.markers: List[Tuple[int, str]] = []     # (stream lines before it, its text)
        self.merged = merged
        self.said: Optional[Tuple[str, bool]] = None
        super().__init__("logs", subject, start_stream=lambda: self.make(self.since, self.timestamps, self.previous))

    def restart(self, since: str, timestamps: bool, previous: bool) -> None:
        """The stream again with other options; one the platform refuses
        leaves the old ones (and says why)."""
        old = (self.since, self.timestamps, self.previous)
        self.since, self.timestamps, self.previous = since, timestamps, previous
        self.markers, self.left = [], 0
        self.reload()
        if self.error:
            why = self.error
            self.since, self.timestamps, self.previous = old
            self.reload()
            self.said = (why, True)

    def poll(self) -> None:
        if self.stream is None:
            return
        lines, count = self.stream.snapshot()
        if (count, len(self.markers)) == self._seen:
            return
        self._seen = (count, len(self.markers))         # type: ignore[assignment]
        base, out, marks = count - len(lines), [], sorted(self.markers)
        for at, line in enumerate(lines, start=base):
            while marks and marks[0][0] <= at:
                out.append(marks.pop(0)[1])
            out.append(line)
        out += [m for _, m in marks]
        self.lines, self.progress = shape(out)

    @property
    def state(self) -> str:
        parts = [super().state] if super().state else []
        parts.append(f"since {self.since}" if self.since and self.since != "all" else
                     "all" if self.since == "all" else "tail")
        if self.timestamps:
            parts.append("timestamps")
        if self.previous:
            parts.append("previous")
        return " · ".join(parts)

    def key(self, key: int) -> Optional[str]:
        if ord("0") <= key <= ord("9"):
            self.restart(RANGES[key - ord("0")], self.timestamps, self.previous)
        elif key == ord("t"):
            self.restart(self.since, not self.timestamps, self.previous)
        elif key == ord("p"):
            self.restart(self.since, self.timestamps, not self.previous)
        elif key == ord("m"):
            count = self.stream.snapshot()[1] if self.stream is not None else 0
            self.markers.append((count, f"──── {time.strftime('%H:%M:%S')} ────"))
        else:
            return super().key(key)
        return None

    def prefix(self, text: str) -> Optional[Tuple[int, int]]:
        if not self.merged or not text.startswith("["):
            return None
        end = text.find("] ")
        if end < 2:
            return None
        name = text[1:end]
        return end + 1, D.T(PREFIX_COLOURS[sum(map(ord, name)) % len(PREFIX_COLOURS)])

    def hints(self) -> List[Tuple[str, str, bool]]:
        return super().hints() + [("0-9", "range", False), ("t", "timestamps", False), ("p", "previous", False),
                                  ("m", "mark", False)]


