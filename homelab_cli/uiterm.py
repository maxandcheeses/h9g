"""The live view's terminal panes: a shell, or a playbook that needs a
terminal (an editor), on its own pty, drawn in a frame.

The live view stays on screen. Every key goes to the shell (Ctrl-C, Esc and
Ctrl-Z included), except Ctrl-] which closes the pane and hangs the shell up,
and Shift-PgUp/PgDn which scroll back through what has scrolled off. When
a shell ends cleanly its pane closes by itself; an editor's playbook (and
anything that fails) leaves its last screen up, saved or why not, until a
key closes it.
"""

import curses
from typing import Callable, List, Optional, Tuple

from . import uidraw as D
from . import vterm

CLOSE = 0x1D                      # Ctrl-]


class TermPane:
    def __init__(self, subject: str, start: Callable[[int, int], object], kind: str = "shell",
                 keep_open: bool = False):
        self.kind, self.keep_open = kind, keep_open
        self.subject = subject
        self._start = start
        self.term = None              # runner.Terminal, started on the first draw (it needs a size)
        self.error = ""
        self.full = False             # kept for the live view's panes; a shell is always framed
        self.back = None
        self.on_close = None
        self.scroll = 0               # lines back into the scrollback
        self.cursor: Optional[Tuple[int, int]] = None
        self.rows = 0

    # -------------------------------------------------------------- state
    @property
    def ended(self) -> bool:
        return self.error != "" or (self.term is not None and not self.term.running)

    @property
    def exit_code(self) -> Optional[int]:
        return None if self.term is None else self.term.exit_code

    def stop(self) -> None:
        if self.term is not None:
            self.term.close()

    # -------------------------------------------------------------- keys
    def key(self, key: int) -> Optional[str]:
        """Returns "close" when the pane should go."""
        if key == CLOSE:
            return "close"
        if self.ended:
            return "close" if key != curses.KEY_RESIZE else None
        page = max(1, self.rows // 2)
        if key == getattr(curses, "KEY_SPREVIOUS", -1):
            with self.term.lock:
                self.scroll = min(len(self.term.screen.scrollback), self.scroll + page)
            return None
        if key == getattr(curses, "KEY_SNEXT", -1):
            self.scroll = max(0, self.scroll - page)
            return None
        if key == curses.KEY_RESIZE or self.term is None:
            return None
        data = vterm.key_bytes(key, self.term.screen.app_cursor, curses)
        if data is not None:
            self.scroll = 0
            self.term.write(data)
        return None

    def hints(self) -> List[Tuple[str, str, bool]]:
        return [("^]", "close", False), ("Shift-PgUp/PgDn", "scroll back", False)]

    # -------------------------------------------------------------- drawing
    def draw(self, scr, y: int, height: int) -> None:
        _, w = scr.getmaxyx()
        rows, cols = max(1, height - 2), max(10, w - 4)
        self.rows, self.cursor = rows, None
        if self.term is None and not self.error:
            try:
                self.term = self._start(rows, cols)
            except Exception as exc:          # a refused or broken run: said in the pane
                self.error = str(exc)
        elif self.term is not None:
            screen = self.term.screen
            if (screen.rows, screen.cols) != (rows, cols):
                self.term.resize(rows, cols)
        state = ("ended" if self.exit_code in (None, 0) else f"exit {self.exit_code}") if self.ended else "running"
        title = [(self.kind, D.T("title")), (f"({self.subject})", D.T("count")), (f" <{state}>", D.T("filter"))]
        if self.scroll:
            title.append((f" <{self.scroll} back>", D.T("filter")))
        D.box(scr, y, 0, height, w - 1, title)
        if self.error:
            D.put(scr, y + 1, 2, f"{D.G['bad']} {self.error}"[:cols], D.T("bad"))
            return
        if self.term is None:
            return
        with self.term.lock:
            screen = self.term.screen
            lines = screen.view(self.scroll)
            cy, cx, visible = screen.y, screen.x, screen.cursor_visible
        for i, line in enumerate(lines[:rows]):
            self._line(scr, y + 1 + i, 2, line[:cols])
        if self.ended:
            D.put(scr, y + height - 1, 2, " any key closes ", D.T("dim"))
        elif visible and not self.scroll and cy < rows and cx < cols:
            self.cursor = (y + 1 + cy, 2 + cx)

    @staticmethod
    def _attr(a: int) -> int:
        out = D.T.term(vterm.fg_of(a), vterm.bg_of(a))
        if a & vterm.BOLD:
            out |= curses.A_BOLD
        if a & vterm.UNDERLINE:
            out |= curses.A_UNDERLINE
        if a & vterm.REVERSE:
            out |= curses.A_REVERSE
        if a & vterm.DIM:
            out |= curses.A_DIM
        return out

    def _line(self, scr, y: int, x: int, cells) -> None:
        """One row, in runs of the same attributes."""
        start = 0
        while start < len(cells):
            attr = cells[start][1]
            end = start
            while end < len(cells) and cells[end][1] == attr:
                end += 1
            text = "".join(c for c, _ in cells[start:end])
            if attr or text.strip():
                D.put(scr, y, x + start, text, self._attr(attr))
            start = end
