"""A small terminal emulator: what a shell inside the live view draws on.

Screen keeps a grid of cells (a character and its attributes) that output
from a pty is fed into: the xterm subset shells and full-screen programs
(less, top, vi) use. That covers cursor movement, erase, insert and delete,
scroll regions, the alternate screen, SGR bold, underline, reverse and
colours (the 8 basic ones and their bright versions; 256 and RGB colours
map to the nearest basic one), and the replies to cursor-position and
device-attribute queries. OSC titles and unknown sequences are dropped, so
nothing a remote program prints can reach your real terminal.
"""

from collections import deque
from typing import Deque, List, Optional, Tuple

BOLD, UNDERLINE, REVERSE, DIM = 1, 2, 4, 8
# Colours live above the flag bits: fg in bits 4-8, bg in bits 9-13 (0 = default).
FG_SHIFT, BG_SHIFT, COLOR_MASK = 4, 9, 0x1F

Cell = Tuple[str, int]
BLANK: Cell = (" ", 0)


def fg_of(attr: int) -> int:
    """0 for the default colour, else 1 + the basic colour (0-7, +8 bright)."""
    return (attr >> FG_SHIFT) & COLOR_MASK


def bg_of(attr: int) -> int:
    return (attr >> BG_SHIFT) & COLOR_MASK


def _with_fg(attr: int, color: int) -> int:
    return (attr & ~(COLOR_MASK << FG_SHIFT)) | (color << FG_SHIFT)


def _with_bg(attr: int, color: int) -> int:
    return (attr & ~(COLOR_MASK << BG_SHIFT)) | (color << BG_SHIFT)


def _nearest(n: int) -> int:
    """A 256-colour index as a basic colour 0-15."""
    if n < 16:
        return n
    if n >= 232:                                   # grey ramp
        return 0 if n < 238 else 8 if n < 250 else 7 if n < 253 else 15
    n -= 16
    r, g, b = n // 36, (n // 6) % 6, n % 6
    return (1 if r >= 3 else 0) | (2 if g >= 3 else 0) | (4 if b >= 3 else 0) | (8 if max(r, g, b) >= 5 else 0)


class Screen:
    def __init__(self, rows: int, cols: int, scrollback: int = 2000):
        self.rows, self.cols = max(1, rows), max(1, cols)
        self.scrollback: Deque[List[Cell]] = deque(maxlen=scrollback)
        self.replies: List[str] = []           # answers to queries, for the pty
        self.title = ""
        self._main: Optional[List[List[Cell]]] = None   # the main screen while the alternate one shows
        self.reset()

    # ------------------------------------------------------------------ state
    def reset(self) -> None:
        self.lines = [self._blank_line() for _ in range(self.rows)]
        self.y = self.x = 0
        self.attr = 0
        self.top, self.bottom = 0, self.rows - 1  # scroll region, inclusive
        self.saved = (0, 0, 0)
        self.wrap_next = False
        self.autowrap = True
        self.app_cursor = False                  # DECCKM: arrows send ESC O x
        self.cursor_visible = True
        self.origin = False
        self._state, self._buf = "text", ""

    def _blank_line(self) -> List[Cell]:
        """An empty line in the current background colour (what erasing leaves)."""
        return [(" ", getattr(self, "attr", 0) & (COLOR_MASK << BG_SHIFT))] * self.cols

    @property
    def alternate(self) -> bool:
        return self._main is not None

    def resize(self, rows: int, cols: int) -> None:
        rows, cols = max(1, rows), max(1, cols)
        if rows == self.rows and cols == self.cols:
            return
        for i, line in enumerate(self.lines):
            self.lines[i] = (line + [BLANK] * cols)[:cols]
        if rows < self.rows:                       # keep the cursor's line on screen
            cut = max(0, self.y - rows + 1)
            for line in self.lines[:cut]:
                if not self.alternate:
                    self.scrollback.append(line)
            self.lines = self.lines[cut:cut + rows]
            self.y -= cut
        self.lines += [[BLANK] * cols for _ in range(rows - len(self.lines))]
        if self._main is not None:
            self._main = [(line + [BLANK] * cols)[:cols] for line in self._main][:rows]
            self._main += [[BLANK] * cols for _ in range(rows - len(self._main))]
        self.rows, self.cols = rows, cols
        self.top, self.bottom = 0, rows - 1
        self.y, self.x = min(self.y, rows - 1), min(self.x, cols - 1)
        self.wrap_next = False

    # ------------------------------------------------------------------ feeding
    def feed(self, data: str) -> None:
        for ch in data:
            state = self._state
            if state == "text":
                self._text(ch)
            elif state == "esc":
                self._esc(ch)
            elif state == "csi":
                if "\x40" <= ch <= "\x7e":
                    self._state = "text"
                    self._csi(self._buf, ch)
                elif ch == "\x1b":                  # a broken sequence: start again
                    self._state = "esc"
                elif ch in "\x18\x1a":              # CAN/SUB cancel it
                    self._state = "text"
                elif len(self._buf) < 64:
                    self._buf += ch
            elif state == "osc":
                if ch == "\x07":
                    self._osc(self._buf)
                    self._state = "text"
                elif ch == "\x1b":
                    self._state = "osc_esc"
                elif len(self._buf) < 512:
                    self._buf += ch
            elif state == "osc_esc":                # ESC \ ends an OSC
                self._osc(self._buf)
                self._state = "text"
                if ch != "\\":
                    self._esc(ch)
            elif state == "charset":                # ESC ( B and friends: one more byte, dropped
                self._state = "text"

    def _text(self, ch: str) -> None:
        if ch >= " " and ch != "\x7f":
            self._put(ch)
        elif ch == "\x1b":
            self._state = "esc"
        elif ch == "\r":
            self.x, self.wrap_next = 0, False
        elif ch in "\n\x0b\x0c":
            self._index()
        elif ch == "\b":
            self.x, self.wrap_next = max(0, self.x - 1), False
        elif ch == "\t":
            self.x = min(self.cols - 1, (self.x // 8 + 1) * 8)
        # BEL and the other C0 controls: nothing

    def _put(self, ch: str) -> None:
        if self.wrap_next:
            if self.autowrap:
                self.x = 0
                self._index()
            self.wrap_next = False
        self.lines[self.y][self.x] = (ch, self.attr)
        if self.x == self.cols - 1:
            self.wrap_next = True
        else:
            self.x += 1

    def _esc(self, ch: str) -> None:
        self._state = "text"
        if ch == "[":
            self._state, self._buf = "csi", ""
        elif ch == "]":
            self._state, self._buf = "osc", ""
        elif ch in "()*+-./":
            self._state = "charset"
        elif ch == "7":
            self.saved = (self.y, self.x, self.attr)
        elif ch == "8":
            self.y, self.x, self.attr = self.saved
            self.y, self.x = min(self.y, self.rows - 1), min(self.x, self.cols - 1)
            self.wrap_next = False
        elif ch == "D":
            self._index()
        elif ch == "E":
            self.x = 0
            self._index()
        elif ch == "M":
            self._reverse_index()
        elif ch == "c":
            self._main = None
            self.reset()

    def _osc(self, text: str) -> None:
        code, _, value = text.partition(";")
        if code in ("0", "2"):
            self.title = "".join(c for c in value if c.isprintable())[:200]

    # ------------------------------------------------------------------ scrolling
    def _scroll_up(self, n: int = 1) -> None:
        for _ in range(n):
            line = self.lines.pop(self.top)
            if self.top == 0 and not self.alternate:
                self.scrollback.append(line)
            self.lines.insert(self.bottom, self._blank_line())

    def _scroll_down(self, n: int = 1) -> None:
        for _ in range(n):
            self.lines.pop(self.bottom)
            self.lines.insert(self.top, self._blank_line())

    def _index(self) -> None:
        self.wrap_next = False
        if self.y == self.bottom:
            self._scroll_up()
        elif self.y < self.rows - 1:
            self.y += 1

    def _reverse_index(self) -> None:
        self.wrap_next = False
        if self.y == self.top:
            self._scroll_down()
        elif self.y > 0:
            self.y -= 1

    # ------------------------------------------------------------------ CSI
    def _csi(self, buf: str, final: str) -> None:
        private = buf[:1] if buf[:1] in "?>=<" else ""
        body = buf[len(private):].rstrip(" !\"#$%&'()*+,-./")
        try:
            params = [int(p) if p else 0 for p in body.replace(":", ";").split(";")] if body else []
        except ValueError:
            return
        p1 = params[0] if params and params[0] else 1           # a count: 0 or missing means 1
        if private == "?" and final in "hl":
            for p in params:
                self._mode(p, final == "h")
            return
        if private:
            if final == "c" and private == ">":
                self.replies.append("\x1b[>0;95;0c")
            return
        cols, rows = self.cols, self.rows
        if final == "A":
            self.y = max(self.top if self.y >= self.top else 0, self.y - p1)
        elif final in "Be":
            self.y = min(self.bottom if self.y <= self.bottom else rows - 1, self.y + p1)
        elif final in "Ca":
            self.x = min(cols - 1, self.x + p1)
        elif final == "D":
            self.x = max(0, self.x - p1)
        elif final == "E":
            self.y, self.x = min(rows - 1, self.y + p1), 0
        elif final == "F":
            self.y, self.x = max(0, self.y - p1), 0
        elif final in "G`":
            self.x = min(cols - 1, p1 - 1)
        elif final in "Hf":
            row = (params[0] if params and params[0] else 1) - 1
            col = (params[1] if len(params) > 1 and params[1] else 1) - 1
            if self.origin:
                row += self.top
            self.y, self.x = max(0, min(rows - 1, row)), max(0, min(cols - 1, col))
        elif final == "d":
            self.y = max(0, min(rows - 1, p1 - 1))
        elif final == "J":
            self._erase_display(params[0] if params else 0)
        elif final == "K":
            self._erase_line(params[0] if params else 0)
        elif final == "L":
            if self.top <= self.y <= self.bottom:
                for _ in range(min(p1, self.bottom - self.y + 1)):
                    self.lines.pop(self.bottom)
                    self.lines.insert(self.y, self._blank_line())
                self.x = 0
        elif final == "M":
            if self.top <= self.y <= self.bottom:
                for _ in range(min(p1, self.bottom - self.y + 1)):
                    self.lines.pop(self.y)
                    self.lines.insert(self.bottom, self._blank_line())
                self.x = 0
        elif final == "P":
            line = self.lines[self.y]
            n = min(p1, cols - self.x)
            del line[self.x:self.x + n]
            line.extend([BLANK] * n)
        elif final == "@":
            line = self.lines[self.y]
            n = min(p1, cols - self.x)
            line[self.x:self.x] = [BLANK] * n
            del line[cols:]
        elif final == "X":
            line = self.lines[self.y]
            for i in range(self.x, min(cols, self.x + p1)):
                line[i] = BLANK
        elif final == "S":
            self._scroll_up(p1)
        elif final == "T":
            self._scroll_down(p1)
        elif final == "r":
            top = (params[0] if params and params[0] else 1) - 1
            bottom = (params[1] if len(params) > 1 and params[1] else rows) - 1
            if 0 <= top < bottom < rows:
                self.top, self.bottom = top, bottom
                self.y, self.x = (top if self.origin else 0), 0
        elif final == "m":
            self._sgr(params)
        elif final == "s":
            self.saved = (self.y, self.x, self.attr)
        elif final == "u":
            self.y, self.x, self.attr = self.saved
        elif final == "n" and params[:1] == [6]:
            self.replies.append(f"\x1b[{self.y + 1};{self.x + 1}R")
        elif final == "n" and params[:1] == [5]:
            self.replies.append("\x1b[0n")
        elif final == "c":
            self.replies.append("\x1b[?1;2c")
        if final not in "m":
            self.wrap_next = False

    def _mode(self, p: int, on: bool) -> None:
        if p == 1:
            self.app_cursor = on
        elif p == 6:
            self.origin = on
            self.y, self.x = (self.top if on else 0), 0
        elif p == 7:
            self.autowrap = on
        elif p == 25:
            self.cursor_visible = on
        elif p in (47, 1047, 1049):
            if on and self._main is None:
                if p == 1049:
                    self.saved = (self.y, self.x, self.attr)
                self._main = self.lines
                self.lines = [[BLANK] * self.cols for _ in range(self.rows)]
            elif not on and self._main is not None:
                self.lines, self._main = self._main, None
                if p == 1049:
                    self.y, self.x, self.attr = self.saved
                    self.y, self.x = min(self.y, self.rows - 1), min(self.x, self.cols - 1)

    def _erase_display(self, how: int) -> None:
        if how == 0:
            self._erase_line(0)
            for i in range(self.y + 1, self.rows):
                self.lines[i] = self._blank_line()
        elif how == 1:
            self._erase_line(1)
            for i in range(self.y):
                self.lines[i] = self._blank_line()
        elif how == 2:
            self.lines = [self._blank_line() for _ in range(self.rows)]
        elif how == 3:
            self.scrollback.clear()

    def _erase_line(self, how: int) -> None:
        line, blank = self.lines[self.y], self._blank_line()[0]
        start, end = {0: (self.x, self.cols), 1: (0, self.x + 1), 2: (0, self.cols)}.get(how, (0, 0))
        for i in range(start, min(end, self.cols)):
            line[i] = blank

    def _sgr(self, params: List[int]) -> None:
        if not params:
            params = [0]
        i = 0
        while i < len(params):
            p = params[i]
            if p == 0:
                self.attr = 0
            elif p == 1:
                self.attr |= BOLD
            elif p == 2:
                self.attr |= DIM
            elif p == 4:
                self.attr |= UNDERLINE
            elif p == 7:
                self.attr |= REVERSE
            elif p == 22:
                self.attr &= ~(BOLD | DIM)
            elif p == 24:
                self.attr &= ~UNDERLINE
            elif p == 27:
                self.attr &= ~REVERSE
            elif 30 <= p <= 37:
                self.attr = _with_fg(self.attr, p - 30 + 1)
            elif 90 <= p <= 97:
                self.attr = _with_fg(self.attr, p - 90 + 9)
            elif p == 39:
                self.attr = _with_fg(self.attr, 0)
            elif 40 <= p <= 47:
                self.attr = _with_bg(self.attr, p - 40 + 1)
            elif 100 <= p <= 107:
                self.attr = _with_bg(self.attr, p - 100 + 9)
            elif p == 49:
                self.attr = _with_bg(self.attr, 0)
            elif p in (38, 48) and i + 1 < len(params):
                color = None
                if params[i + 1] == 5 and i + 2 < len(params):
                    color, i = _nearest(params[i + 2] % 256), i + 2
                elif params[i + 1] == 2 and i + 4 < len(params):
                    r, g, b = params[i + 2:i + 5]
                    color = (1 if r > 127 else 0) | (2 if g > 127 else 0) | (4 if b > 127 else 0)
                    i += 4
                if color is not None:
                    self.attr = (_with_fg if p == 38 else _with_bg)(self.attr, color + 1)
            i += 1

    # ------------------------------------------------------------------ reading
    def text(self) -> List[str]:
        """The screen as plain lines (for tests and copying)."""
        return ["".join(c for c, _ in line).rstrip() for line in self.lines]

    def view(self, back: int = 0) -> List[List[Cell]]:
        """The rows to draw, `back` lines up into the scrollback."""
        if back <= 0:
            return self.lines
        history = list(self.scrollback)
        back = min(back, len(history))
        return (history[len(history) - back:] + self.lines)[:self.rows]


KEYS = {}            # curses key code -> what xterm sends; filled by keymap() (needs curses)


def keymap(curses) -> None:
    """The curses key codes the live view gets, as the bytes a terminal sends."""
    if KEYS:
        return
    fkeys = {1: "\x1bOP", 2: "\x1bOQ", 3: "\x1bOR", 4: "\x1bOS", 5: "\x1b[15~", 6: "\x1b[17~", 7: "\x1b[18~",
             8: "\x1b[19~", 9: "\x1b[20~", 10: "\x1b[21~", 11: "\x1b[23~", 12: "\x1b[24~"}
    for n, seq in fkeys.items():
        KEYS[curses.KEY_F0 + n] = seq
    for name, seq in (("KEY_PPAGE", "\x1b[5~"), ("KEY_NPAGE", "\x1b[6~"), ("KEY_DC", "\x1b[3~"),
                      ("KEY_IC", "\x1b[2~"), ("KEY_BACKSPACE", "\x7f"), ("KEY_ENTER", "\r"),
                      ("KEY_BTAB", "\x1b[Z"), ("KEY_SLEFT", "\x1b[1;2D"), ("KEY_SRIGHT", "\x1b[1;2C"),
                      ("KEY_SR", "\x1b[1;2A"), ("KEY_SF", "\x1b[1;2B"), ("KEY_SHOME", "\x1b[1;2H"),
                      ("KEY_SEND", "\x1b[1;2F")):
        code = getattr(curses, name, None)
        if code is not None:
            KEYS[code] = seq


def key_bytes(key: int, app_cursor: bool, curses) -> Optional[bytes]:
    """What to write to the pty for a key from curses' getch(), or None."""
    keymap(curses)
    arrows = {curses.KEY_UP: "A", curses.KEY_DOWN: "B", curses.KEY_RIGHT: "C", curses.KEY_LEFT: "D",
              curses.KEY_HOME: "H", curses.KEY_END: "F"}
    if key in arrows:
        return (("\x1bO" if app_cursor else "\x1b[") + arrows[key]).encode()
    if key in KEYS:
        return KEYS[key].encode()
    if key == 10:                                  # curses turns Enter's CR into LF
        return b"\r"
    if 0 <= key < 256:
        return bytes([key])
    return None
