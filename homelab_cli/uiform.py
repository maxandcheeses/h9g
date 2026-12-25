"""The live view's popups, in the style of k9s dialogs: a form and a confirm dialog
drawn in a frame over the current view, which keeps refreshing behind them.

A widget has key(ch) -> None (keep going), "ok" or "cancel", and draw(scr) ->
the cursor position (y, x) or None. App.modal() runs one.

Form keys: Tab/↓ next field, Shift-Tab/↑ previous, typing edits a text field
(Backspace, ^U clears), Enter or Space on a choice opens its list (Pick:
↑/↓, a letter jumps, / filters, Enter picks), a letter on a choice jumps to
the next option starting with it, Space toggles a yes/no, Enter or Space on
a list opens its items (ListEdit), Enter moves on (on OK: check every field
and finish), Esc cancels. A form taller than the screen scrolls with the
focus. Confirm keys: ←/→/Tab pick a button, Enter presses it, y = the
action, n/Esc = cancel, ↑/↓ PgUp/PgDn scroll a long plan. A link field isn't
a value: Enter on it answers "link:<key>". ActionMenu and Reorder say
their own keys.

The mouse: a widget's click(what, double) gets what D.hit found where it was
clicked, and answers like key(). A click on a button presses it, on a field
focuses it (and opens its list), on a row selects it; a double-click picks it.
"""

import curses
import textwrap
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import uidraw as D

ENTER = ("\n", "\r", curses.KEY_ENTER)
BACK = ("\x7f", "\b", curses.KEY_BACKSPACE)


def edit_line(text: str, pos: int, ch, limit: int = 300) -> Optional[Tuple[str, int]]:
    """One line of input with a cursor, readline's keys: ←/→ move, Home/^A
    and End/^E the ends, Backspace deletes before the cursor, Delete/^D at
    it, ^U to the start, ^K to the end, ^W the word before; anything
    printable goes in at the cursor. (text, pos) after ch, or None when ch
    isn't an editing key."""
    pos = max(0, min(pos, len(text)))
    if ch == curses.KEY_LEFT:
        return text, max(0, pos - 1)
    if ch == curses.KEY_RIGHT:
        return text, min(len(text), pos + 1)
    if ch in (curses.KEY_HOME, "\x01"):
        return text, 0
    if ch in (curses.KEY_END, "\x05"):
        return text, len(text)
    if ch in BACK:
        return (text[:pos - 1] + text[pos:], pos - 1) if pos else (text, pos)
    if ch in (curses.KEY_DC, "\x04"):
        return text[:pos] + text[pos + 1:], pos
    if ch == "\x15":
        return text[pos:], 0
    if ch == "\x0b":
        return text[:pos], pos
    if ch == "\x17":
        start = len(text[:pos].rstrip(" "))
        start = text.rfind(" ", 0, start) + 1
        return text[:start] + text[pos:], start
    if isinstance(ch, str) and ch.isprintable():
        if len(text) >= limit:
            return text, pos
        return text[:pos] + ch + text[pos:], pos + 1
    return None


def window(length: int, pos: int, room: int, start: int = 0) -> int:
    """Where a line of `length` chars starts showing in `room` columns so
    the cursor at `pos` stays in view; `start` is where it showed last
    (it only moves when the cursor would leave the room)."""
    if length < room:
        return 0
    start = min(start, pos)
    if pos - start > room - 1:
        start = pos - room + 1
    return max(0, min(start, length - room + 1))


class Field:
    """kind "text" (value, check -> error or ""), "choice" (options: (value,
    label) pairs), "toggle" (value True/False), "list" (value: a list of
    strings, edited in a ListEdit) or "link" (value: what it shows; Enter
    leaves the form for what it names)."""

    def __init__(self, key: str, label: str, kind: str = "text", value=None,
                 options: Sequence[Tuple[str, str]] = (), check: Optional[Callable[[str], str]] = None,
                 hint: str = "", listed: bool = False, preview: Optional[Callable[[str], None]] = None):
        self.key, self.label, self.kind, self.hint, self.check = key, label, kind, hint, check
        self.preview = preview                    # a choice: called with each option its list moves to
        self.listed = kind == "choice"              # every choice opens a Pick list (Enter/Space)
        self.options = list(options)
        self.touched = False                      # changed by the user (not by a default)
        self.pos: Optional[int] = None            # a text field's cursor (None: at the end)
        self.scroll = 0                           # where its text starts showing
        self._seen = None                         # its value when the cursor last moved
        self.masked = False                       # @secrets: shown as dots
        if kind == "choice":
            keys = [v for v, _ in self.options]
            self.index = keys.index(value) if value in keys else 0
        if value is None:
            value = "" if kind == "text" else ([] if kind == "list" else False)
        self.value = list(value) if kind == "list" else value

    def get(self):
        if self.kind == "choice":
            return self.options[self.index][0] if self.options else ""
        return self.value

    def set_choice(self, value: str) -> None:
        keys = [v for v, _ in self.options]
        if value in keys:
            self.index = keys.index(value)

    def shown(self) -> str:
        if self.masked and self.kind == "text":
            return "•" * len(self.value)
        if self.kind == "choice":
            return self.options[self.index][1] if self.options else "(none)"
        if self.kind == "toggle":
            return "yes" if self.value else "no"
        if self.kind == "list":
            return ", ".join(self.value) if self.value else "(none)"
        return self.value

    def cursor(self) -> int:
        """A text field's cursor: where it was, or the end when the value
        was set from outside (a default, another field) since."""
        if self.pos is None or self._seen != self.value:
            return len(self.value)
        return min(self.pos, len(self.value))

    def key_in(self, ch) -> bool:
        """Edit with ch; True if it changed the value."""
        if self.kind == "text":
            got = edit_line(self.value, self.cursor(), ch, 200)
            if got is None:
                return False
            before = self.value
            self.value, self.pos = got
            self._seen = self.value
            if self.value == before:
                return False                      # the cursor moved
        elif self.kind == "choice" and self.options:
            if isinstance(ch, str) and ch.isalnum():  # jump to the next option starting with it
                n = len(self.options)
                hits = [(self.index + i) % n for i in range(1, n + 1)
                        if self.options[(self.index + i) % n][0].lower().startswith(ch.lower())]
                if not hits:
                    return False
                self.index = hits[0]
            else:
                return False
        elif self.kind == "toggle":
            if ch == " ":
                self.value = not self.value
            elif ch in ("y", "Y", "n", "N"):
                self.value = ch in ("y", "Y")
            else:
                return False
        else:
            return False
        self.touched = True
        return True


def _frame(scr, title: str, rows: int, width: int) -> Tuple[int, int, int]:
    """A cleared, framed area centred on screen: (top, left, inner width)."""
    h, w = scr.getmaxyx()
    width = max(20, min(width, w - 2))
    rows = max(3, min(rows, h - 2))
    top, left = max(0, (h - rows) // 2), max(0, (w - width) // 2)
    for i in range(rows):
        D.put(scr, top + i, left, " " * width, D.T("text"))
    D.box(scr, top, left, rows, width, [(title, D.T("title"))])
    return top, left, width - 4


def _buttons(scr, y: int, left: int, width: int, labels: Sequence[str], focus: Optional[int]) -> None:
    parts = [f"  {b}  " for b in labels]
    x = left + (width - sum(len(p) + 2 for p in parts)) // 2
    for i, p in enumerate(parts):
        end = D.put(scr, y, x, p, D.T("crumbnow") if i == focus else D.T("crumb"))
        D.hit_area(y, x, end, ("button", i))
        x = end + 2


class Form:
    def __init__(self, title: str, fields: List[Field], ok: str = "OK",
                 on_change: Optional[Callable[["Form", Field], None]] = None, intro: str = ""):
        self.title, self.fields, self.ok, self.on_change, self.intro = title, fields, ok, on_change, intro
        self.focus = 0                           # fields, then OK, then Cancel
        self.error = ""
        self.sub = None                          # an open Pick (a choice) or ListEdit (a list)
        self.top = 0                             # first field shown, when they don't all fit

    def values(self) -> Dict[str, object]:
        return {f.key: f.get() for f in self.fields if f.kind != "link"}

    def field(self, key: str) -> Field:
        return next(f for f in self.fields if f.key == key)

    def key(self, ch) -> Optional[str]:
        n = len(self.fields)
        if self.sub is not None:                 # the list answers first; Esc closes only it
            answer = self.sub.key(ch)
            if answer:
                f = self.fields[self.focus]
                if answer != "ok" and f.preview is not None:
                    f.preview(f.get())            # the list closed without a pick: back to the value
                if answer == "ok" and self.sub.value != f.get():
                    if f.kind == "list":
                        f.value = list(self.sub.value)
                    else:
                        f.set_choice(self.sub.value)
                    f.touched, self.error = True, ""
                    if self.on_change:
                        self.on_change(self, f)
                if answer == "ok":
                    self.focus += 1
                self.sub = None
            return None
        if ch == "\x1b":
            return "cancel"
        if ch in ("\t", curses.KEY_DOWN):
            self.focus = (self.focus + 1) % (n + 2)
            return None
        if ch in (getattr(curses, "KEY_BTAB", -1), curses.KEY_UP):
            self.focus = (self.focus - 1) % (n + 2)
            return None
        if self.focus >= n:                      # the buttons
            if ch in (curses.KEY_LEFT, curses.KEY_RIGHT):
                self.focus = n + 1 if self.focus == n else n
            elif ch in ENTER:
                return self.submit() if self.focus == n else "cancel"
            return None
        f = self.fields[self.focus]
        if f.kind == "link" and (ch in ENTER or ch == " "):
            return f"link:{f.key}"
        if f.kind == "list" and (ch in ENTER or ch == " "):
            self.sub = ListEdit(f.label, f.value, f.hint)
            return None
        if f.listed and (ch in ENTER or ch == " "):
            self.sub = Pick(f.label, f.options, f.get(), filtering=len(f.options) > 8, on_move=f.preview)
            return None
        if ch in ENTER:
            self.focus += 1                      # on to the next field (then OK)
            return None
        if f.key_in(ch):
            self.error = ""
            if self.on_change:
                self.on_change(self, f)
        return None

    def click(self, what: tuple, double: bool = False) -> Optional[str]:
        if self.sub is not None:
            answer = self.sub.click(what, double)
            return self.key("\n") if answer == "ok" else None
        if what[0] == "button":
            return self.submit() if what[1] == 0 else "cancel"
        if what[0] == "field":
            self.focus = what[1]
            f = self.fields[self.focus]
            if f.kind == "toggle":
                return self.key(" ")
            if f.kind != "text":
                return self.key("\n")
        return None

    def submit(self) -> Optional[str]:
        for i, f in enumerate(self.fields):
            err = f.check(f.value) if f.kind == "text" and f.check else ""
            if err:
                self.focus, self.error = i, f"{f.label}: {err}"
                return None
        return "ok"

    def draw(self, scr) -> Optional[Tuple[int, int]]:
        label_w = max(len(f.label) for f in self.fields) + 2
        h, w = scr.getmaxyx()
        width = max(20, min(76, w - 2))
        intro = [w for line in self.intro.splitlines() for w in textwrap.wrap(line, width - 4) or [""]]
        intro = intro[:max(0, (h - 2 - 6 - 3) // 2)]
        tall = 1 if any(len(f.hint) > width - 4 for f in self.fields) else 0   # help wraps onto a 2nd line
        room_rows = max(3, h - 2 - 6 - tall - len(intro))
        shown_n = min(len(self.fields), room_rows)
        if self.focus < len(self.fields):        # keep the focus in view
            if self.focus < self.top:
                self.top = self.focus
            elif self.focus >= self.top + shown_n:
                self.top = self.focus - shown_n + 1
        self.top = max(0, min(self.top, len(self.fields) - shown_n))
        rows = len(intro) + shown_n + 6 + tall
        top, left, inner = _frame(scr, self.title, rows, width)
        y = top + 1
        for line in intro:
            D.put(scr, y, left + 2, line[:inner], D.T("dim"))
            y += 1
        cursor = None
        if shown_n < len(self.fields):
            more = f" {self.top + 1}-{self.top + shown_n} of {len(self.fields)} "
            D.put(scr, top + rows - 1, left + width - len(more) - 2, more, D.T("dim"))
        for i in range(self.top, self.top + shown_n):
            f = self.fields[i]
            y += 1 if i == self.top else 0
            focused = i == self.focus
            D.hit_area(y, left + 2, left + 2 + inner, ("field", i))
            D.put(scr, y, left + 2, f.label, D.T("value") if focused else D.T("text"))
            x = left + 2 + label_w
            room = max(4, inner - label_w)
            text = f.shown()
            if f.kind == "list":
                text = f"{text}  [Enter: {len(f.value)} item{'s' if len(f.value) != 1 else ''}]" if focused else text
            elif f.listed:
                text = f"{text}  [Enter: list of {len(f.options)}]" if focused else text
            elif f.kind == "link":
                text = f"{text}  [Enter: open]" if focused else text
            elif f.kind == "toggle":
                text = f"[{'x' if f.value else ' '}] {text}"
            if f.kind == "text":
                pos = f.cursor() if focused else len(text)
                f.scroll = window(len(text), pos, room, f.scroll if focused else len(text))
                shown = text[f.scroll:f.scroll + room]
            else:
                shown = text[:room]
            attr = curses.A_REVERSE if focused and f.kind == "text" else (D.T("filter") if focused else D.T("text"))
            D.put(scr, y, x, shown.ljust(room) if f.kind == "text" else shown, attr)
            if focused and f.kind == "text":
                cursor = (y, x + pos - f.scroll)
            y += 1
        y += 1
        focus_f = self.fields[self.focus] if self.focus < len(self.fields) else None
        msg = self.error or (focus_f.hint if focus_f is not None else "")   # every field's help (wraps to a 2nd line)
        lines = textwrap.wrap(msg, inner) or [""]
        if len(lines) > 1 + tall:
            lines = lines[:1 + tall]
            lines[-1] = lines[-1][:inner - 1] + D.G["dots"]
        for i, line in enumerate(lines):
            D.put(scr, y + i, left + 2, line, D.T("bad") if self.error else D.T("dim"))
        y += tall
        _buttons(scr, y + 1, left, inner + 4, [self.ok, "Cancel"],
                 self.focus - len(self.fields) if self.focus >= len(self.fields) else None)
        if self.sub is not None:
            D.HITS.clear()                       # only the list on top takes clicks
            return self.sub.draw(scr)
        return cursor


class ListEdit:
    """A list field's items: ↑/↓ (j/k) move, Enter edits the item (on "+ add":
    adds one), n adds, X or Delete removes, Esc/q is done (keeping the
    changes). While typing: Enter keeps it (empty removes it), Esc drops the
    typing; ←/→, Home/End and readline's keys edit (uiform.edit_line). `.value` is the items."""

    def __init__(self, title: str, items: Sequence[str], hint: str = ""):
        self.title, self.items, self.hint = title, list(items), hint
        self.index = 0
        self.typing: Optional[str] = None
        self.tpos = self.tscroll = 0              # the cursor in what is typed, where it shows from
        self.adding = False
        self.top = 0

    @property
    def value(self) -> List[str]:
        return self.items

    def click(self, what: tuple, double: bool = False) -> Optional[str]:
        if what[0] == "option" and self.typing is None:
            self.index = what[1]
            return self.key("\n") if double else None
        return None

    def key(self, ch) -> Optional[str]:
        n = len(self.items)
        if self.typing is not None:
            if ch == "\x1b":
                self.typing = None
            elif ch in ENTER:
                text = self.typing.strip()
                if self.adding and text:
                    self.items.append(text)
                    self.index = len(self.items) - 1
                elif not self.adding:
                    if text:
                        self.items[self.index] = text
                    else:
                        del self.items[self.index]
                self.typing = None
            else:
                got = edit_line(self.typing, self.tpos, ch, 300)
                if got is not None:
                    self.typing, self.tpos = got
            return None
        if ch in ("\x1b", "q"):
            return "ok"
        if ch in (curses.KEY_DOWN, "j", "\t"):
            self.index = (self.index + 1) % (n + 1)
        elif ch in (curses.KEY_UP, "k", getattr(curses, "KEY_BTAB", -1)):
            self.index = (self.index - 1) % (n + 1)
        elif ch in ENTER and self.index < n:
            self.typing, self.adding = self.items[self.index], False
            self.tpos, self.tscroll = len(self.typing), 0
        elif ch in ENTER or ch in ("n", "a"):
            self.typing, self.adding = "", True
            self.tpos, self.tscroll = 0, 0
            self.index = n
        elif ch in ("X", "d", curses.KEY_DC) and self.index < n:
            del self.items[self.index]
            self.index = min(self.index, len(self.items))
        return None

    def draw(self, scr) -> Optional[Tuple[int, int]]:
        h, w = scr.getmaxyx()
        rows = self.items + ["+ add"]
        width = max(20, min(w - 2, max([len(r) for r in rows] + [len(self.title) + 6, 50]) + 8))
        page = max(1, min(len(rows), h - 9))
        if self.index < self.top:
            self.top = self.index
        elif self.index >= self.top + page:
            self.top = self.index - page + 1
        top, left, inner = _frame(scr, self.title, page + 5, width)
        cursor = None
        for i in range(self.top, min(len(rows), self.top + page)):
            y = top + 2 + i - self.top
            D.hit_area(y, left + 2, left + 2 + inner, ("option", i))
            text = rows[i]
            if self.typing is not None and i == self.index:
                self.tscroll = window(len(self.typing), self.tpos, inner, self.tscroll)
                shown = self.typing[self.tscroll:self.tscroll + inner]
                D.put(scr, y, left + 2, shown.ljust(inner), curses.A_REVERSE)
                cursor = (y, left + 2 + self.tpos - self.tscroll)
                continue
            attr = curses.A_REVERSE if i == self.index else (D.T("dim") if i == len(self.items) else D.T("text"))
            D.put(scr, y, left + 2, text[:inner].ljust(inner), attr)
        keys = ("Enter keep  Esc drop  ←/→ move  ^U/^K cut" if self.typing is not None
                else "Enter edit  n add  X remove  Esc done")
        D.put(scr, top + page + 3, left + 2, (keys + ("  " + self.hint if self.hint else ""))[:inner], D.T("dim"))
        return cursor


class Confirm:
    """The changes, notes, and [Write] [Cancel]; Cancel has the focus."""

    def __init__(self, title: str, lines: List[str], notes: Sequence[str] = (), ok: str = "Write",
                 heading: str = "Changes:", toggle: str = "", toggled: bool = False,
                 toggle_lines: Sequence[str] = ()):
        self.title, self.lines, self.notes, self.ok, self.heading = title, lines, list(notes), ok, heading
        # toggle: a yes/no above the lines (Space flips it; a safety snapshot, STANDARD.md §7.7 rule 3),
        # with toggle_lines shown first while it is on.
        self.toggle, self.toggled, self.toggle_lines = toggle, toggled, list(toggle_lines)
        self.focus = 1
        self.scroll = 0
        self.page = 10                            # body rows shown, from the last draw

    def click(self, what: tuple, double: bool = False) -> Optional[str]:
        if what[0] == "button":
            return "ok" if what[1] == 0 else "cancel"
        return None

    def key(self, ch) -> Optional[str]:
        if ch in ("\x1b", "n", "N", "q"):
            return "cancel"
        if ch in ("y", "Y"):
            return "ok"
        if ch == " " and self.toggle:
            self.toggled = not self.toggled
            return None
        if ch in (curses.KEY_DOWN, "j"):
            self.scroll += 1
            return None
        if ch in (curses.KEY_UP, "k"):
            self.scroll = max(0, self.scroll - 1)
            return None
        if ch == curses.KEY_NPAGE:
            self.scroll += self.page
            return None
        if ch == curses.KEY_PPAGE:
            self.scroll = max(0, self.scroll - self.page)
            return None
        if ch in (curses.KEY_LEFT, curses.KEY_RIGHT, "\t", getattr(curses, "KEY_BTAB", -1)):
            self.focus = 1 - self.focus
        elif ch in ENTER:
            return "ok" if self.focus == 0 else "cancel"
        return None

    def draw(self, scr) -> Optional[Tuple[int, int]]:
        h, w = scr.getmaxyx()
        tick = ([(f"[{'x' if self.toggled else ' '}] {self.toggle} (Space)", D.T("text")), ("", 0)]
                if self.toggle else [])
        first = [("  " + l, D.T("value")) for l in self.toggle_lines] if self.toggle and self.toggled else []
        raw = (tick + [(n, D.T("dim")) for n in self.notes] + ([("", 0)] if self.notes else [])
               + [(self.heading, D.T("text"))] + first + [("  " + l, D.T("value")) for l in self.lines])
        width = min(max([len(t) for t, _ in raw] + [len(self.title) + 6, 40]) + 6, max(20, w - 2))
        inner = width - 4
        body = []                                 # long lines wrap, indented like their start
        for text, attr in raw:
            lead = len(text) - len(text.lstrip(" "))
            parts = textwrap.wrap(text, inner, subsequent_indent=" " * (lead + 4), drop_whitespace=False) or [""]
            body += [(p, attr) for p in parts]
        self.page = max(1, h - 8)
        self.scroll = max(0, min(self.scroll, len(body) - self.page))
        view = body[self.scroll:self.scroll + self.page]
        top, left, inner = _frame(scr, self.title, len(view) + 5, width)
        for i, (text, attr) in enumerate(view):
            D.put(scr, top + 2 + i, left + 2, text[:inner], attr)
        if len(body) > len(view):
            more = f" {self.scroll + 1}-{self.scroll + len(view)} of {len(body)}, ↑/↓ "
            D.put(scr, top + len(view) + 4, left + width - len(more) - 2, more, D.T("dim"))
        _buttons(scr, top + len(view) + 3, left, inner + 4, [self.ok, "Cancel"], self.focus)
        return None


class Wait:
    """"title" and a spinner while fn runs in a thread; the popup answers "ok"
    when it's done (result in .result, an exception in .error). Esc stops
    waiting (the work carries on and its result is dropped)."""

    SPIN = "|/-\\"

    def __init__(self, title: str, text: str, fn: Callable[[], object]):
        import threading
        self.title, self.text = title, text
        self.result, self.error, self.answer, self.tick = None, None, None, 0

        def work() -> None:
            try:
                self.result = fn()
            except Exception as exc:              # shown by the caller
                self.error = exc
            self.answer = "ok"
        threading.Thread(target=work, daemon=True).start()

    def key(self, ch) -> Optional[str]:
        return "cancel" if ch in ("\x1b", "q") else None

    def click(self, what: tuple, double: bool = False) -> Optional[str]:
        return None

    def draw(self, scr) -> Optional[Tuple[int, int]]:
        self.tick += 1
        top, left, inner = _frame(scr, self.title, 4, max(44, len(self.text) + 12))
        D.put(scr, top + 2, left + 2, f"{self.SPIN[self.tick % 4]} {self.text}"[:inner], D.T("text"))
        D.put(scr, top + 3, left + 2, "Esc stops waiting"[:inner], D.T("dim"))
        return None


class Pick:
    """A vertical list to choose one row from (a playbook's actions): ↑/↓ or
    j/k move, g/G top/end, PgUp/PgDn page, a letter jumps to the next row
    starting with it, Enter picks, Esc/q cancels. `.value` is the picked id."""

    def __init__(self, title: str, options: Sequence[Tuple[str, str]], value: str = "", intro: str = "",
                 filtering: bool = False, on_move: Optional[Callable[[str], None]] = None):
        self.title, self.all, self.intro = title, list(options), intro
        self.on_move = on_move                    # called with the row the cursor moves to (a live preview)
        self.filter, self.typing = "", False     # / filters the rows (long lists)
        self.fpos = 0                             # the cursor in the filter
        self.filtering = filtering
        self.options = list(self.all)
        keys = [k for k, _ in self.options]
        self.index = keys.index(value) if value in keys else 0
        self.top = 0
        self.rows = 10                            # visible rows, from the last draw

    @property
    def value(self) -> str:
        return self.options[self.index][0] if self.options else ""

    def click(self, what: tuple, double: bool = False) -> Optional[str]:
        if what[0] == "option" and what[1] < len(self.options):
            self.index = what[1]
            if self.on_move is not None:
                self.on_move(self.value)
            return "ok" if double else None
        return None

    def key(self, ch) -> Optional[str]:
        before = self.value
        answer = self._key(ch)
        if self.on_move is not None and self.value != before and self.value:
            self.on_move(self.value)
        return answer

    def _refilter(self) -> None:
        keep = self.value
        f = self.filter.lower()
        self.options = [o for o in self.all if f in f"{o[0]} {o[1]}".lower()]
        keys = [k for k, _ in self.options]
        self.index, self.top = (keys.index(keep) if keep in keys else 0), 0

    def _key(self, ch) -> Optional[str]:
        if self.typing:                           # typing a filter
            if ch == "\x1b":
                self.filter, self.typing, self.fpos = "", False, 0
            elif ch in ENTER:
                self.typing = False
            else:
                got = edit_line(self.filter, self.fpos, ch, 100)
                if got is None:
                    return None
                self.filter, self.fpos = got
            self._refilter()
            return None
        if ch == "/":
            self.typing, self.fpos = True, len(self.filter)
            return None
        n = len(self.options)
        if ch == "\x1b" and self.filter:
            self.filter = ""
            self._refilter()
            return None
        if ch in ("\x1b", "q"):
            return "cancel"
        if ch in ENTER:
            return "ok" if n else "cancel"
        if not n:
            return None
        if ch in (curses.KEY_DOWN, "j", "\t"):
            self.index = (self.index + 1) % n
        elif ch in (curses.KEY_UP, "k", getattr(curses, "KEY_BTAB", -1)):
            self.index = (self.index - 1) % n
        elif ch in ("g", curses.KEY_HOME):
            self.index = 0
        elif ch in ("G", curses.KEY_END):
            self.index = n - 1
        elif ch == curses.KEY_NPAGE:
            self.index = min(n - 1, self.index + self.rows)
        elif ch == curses.KEY_PPAGE:
            self.index = max(0, self.index - self.rows)
        elif isinstance(ch, str) and ch.isalnum():
            hits = [(self.index + i) % n for i in range(1, n + 1)
                    if self.options[(self.index + i) % n][0].lower().startswith(ch.lower())]
            if hits:
                self.index = hits[0]
        return None

    def draw(self, scr) -> Optional[Tuple[int, int]]:
        h, _ = scr.getmaxyx()
        intro = [self.intro] if self.intro else []
        if self.filter or self.typing:
            intro = intro + [f"/{self.filter}"]
        self.rows = max(1, min(max(len(self.all), 1), h - 8 - len(intro)))
        if self.index < self.top:
            self.top = self.index
        elif self.index >= self.top + self.rows:
            self.top = self.index - self.rows + 1
        id_w = max([len(k) for k, _ in self.all] + [4]) + 2
        width = max([len(l) if l.startswith(k) else id_w + len(l) for k, l in self.all] + [len(self.title) + 6, 44]) + 6
        top, left, inner = _frame(scr, self.title, self.rows + len(intro) + 4, width)
        y = top + 1
        cursor = None
        for line in intro:
            D.put(scr, y, left + 2, line[:inner], D.T("dim"))
            y += 1
        if self.typing:                           # the filter is the last intro line
            cursor = (y - 1, left + 2 + min(1 + self.fpos, inner - 1))
        y += 1
        for i in range(self.top, min(len(self.options), self.top + self.rows)):
            k, label = self.options[i]
            D.hit_area(y, left + 2, left + 2 + inner, ("option", i))
            text = (label if label.startswith(k) else f"{k.ljust(id_w)}{label}")[:inner].ljust(inner)
            D.put(scr, y, left + 2, text, curses.A_REVERSE if i == self.index else D.T("text"))
            y += 1
        if not self.options:
            D.put(scr, y, left + 2, "nothing matches"[:inner], D.T("dim"))
        y = top + 1 + len(intro) + 1 + self.rows
        more = f"{self.index + 1}/{len(self.options)}" if len(self.options) > self.rows or self.filter else ""
        keys = "↑/↓ move  Enter pick  " + ("/ filter  " if self.filtering else "") + "Esc cancel  "
        D.put(scr, y + 1, left + 2, (keys + more)[:inner], D.T("dim"))
        return cursor


class ActionMenu:
    """The action menu (`a`): a tab per playbook (an entry's `section`; one
    section: no tabs), a list to move in, like k9s, and under it the selected
    row's description (two lines at most). ↑/↓ or j/k move, past a tab's last row to the
    next tab; ←/→ or Tab/Shift-Tab turn the tabs, PgUp/PgDn a page (a long tab
    has several), g/G the ends, Enter runs, d describes the selected action, h
    shows its --help, Esc or q closes. `/` opens the filter bar where the tabs
    are: typing filters every tab's rows (uimenu.matching: best match first),
    Enter keeps the filter and goes back to the list, Esc clears it.
    `:` closes it for the `:` prompt. Answers "ok", "cancel", "colon",
    "describe" or "help"; `.picked` is the selected
    uimenu.Entry. `entries` come tab by tab (uimenu.arrange)."""

    WIDEST = 110                                  # the frame: wider is only harder to read

    def __init__(self, title: str, entries: Sequence[object], match: Callable[[Sequence[object], str], List]):
        self.title, self.entries, self.match = title, list(entries), match
        self.query = ""
        self.qpos = 0                             # the cursor in the filter
        self.typing = False
        self.index = 0
        self.rows = 10                            # rows on a page, from the last draw
        self.found = self.match(self.entries, "")
        self.tabs = list(dict.fromkeys(e.section for e in self.entries))

    @property
    def picked(self):
        return self.found[self.index] if self.found else None

    @property
    def bar(self) -> bool:
        """The filter bar shows while typing or while a filter is on."""
        return self.typing or bool(self.query)

    def span(self, tab: int) -> Tuple[int, int]:
        """A tab's rows in `found`, as (first, one past the last). A filter
        has no tabs: everything it found."""
        if self.query:
            return 0, len(self.found)
        at = [i for i, e in enumerate(self.found) if e.section == self.tabs[tab]]
        return at[0], at[-1] + 1

    def tab(self) -> int:
        """The selected row's tab."""
        return self.tabs.index(self.picked.section) if self.picked is not None else 0

    def pages(self) -> List[Tuple[int, int]]:
        """Each page's rows in `found`, as (first, one past the last)."""
        spans = [self.span(0)] if self.query else [self.span(t) for t in range(len(self.tabs))]
        return [(a, min(a + self.rows, end)) for start, end in spans
                for a in range(start, end, self.rows)] or [(0, 0)]

    def page(self) -> int:
        """The selected row's page."""
        return next((i for i, (a, b) in enumerate(self.pages()) if a <= self.index < b), 0)

    def _type(self, text: str, pos: Optional[int] = None) -> None:
        self.query, self.index = text, 0
        self.qpos = len(text) if pos is None else pos
        self.found = self.match(self.entries, text)

    def click(self, what: tuple, double: bool = False) -> Optional[str]:
        if what[0] == "option" and what[1] < len(self.found):
            self.index = what[1]
            return "ok" if double else None
        if what[0] == "tab" and what[1] < len(self.tabs) and not self.query:
            self.index = self.span(what[1])[0]
        return None

    def key(self, ch) -> Optional[str]:
        n = len(self.found)
        if ch == "\x1b":
            if self.typing or self.query:          # the filter first, then the menu
                self.typing = False
                self._type("")
                return None
            return "cancel"
        if ch in ENTER:
            if self.typing:                        # keep the filter, back to the list
                self.typing = False
                return None
            return "ok" if n else None
        if ch == curses.KEY_DOWN or (ch == "j" and not self.typing):
            self.index = (self.index + 1) % n if n else 0
        elif ch == curses.KEY_UP or (ch == "k" and not self.typing):
            self.index = (self.index - 1) % n if n else 0
        elif ch == curses.KEY_NPAGE:
            pages, at = self.pages(), self.page()      # the next page; on the last one its last row
            self.index = pages[at + 1][0] if at + 1 < len(pages) else max(0, n - 1)
        elif ch == curses.KEY_PPAGE:
            self.index = self.pages()[max(0, self.page() - 1)][0]
        elif self.typing:                          # the filter: a line with a cursor
            if ch in BACK and not self.query:
                self.typing = False
                return None
            got = edit_line(self.query, self.qpos, ch, 60)
            if got is not None:
                if got[0] != self.query:
                    self._type(*got)
                else:
                    self.qpos = got[1]
        elif ch in (curses.KEY_RIGHT, "\t", curses.KEY_LEFT, getattr(curses, "KEY_BTAB", -1)):
            if not self.query and n:
                step = 1 if ch in (curses.KEY_RIGHT, "\t") else -1
                self.index = self.span((self.tab() + step) % len(self.tabs))[0]
        elif ch == curses.KEY_HOME or ch == "g":
            self.index = 0
        elif ch == curses.KEY_END or ch == "G":
            self.index = max(0, n - 1)
        elif ch == "/":
            self.typing = True
        elif ch == "q":
            return "cancel"
        elif ch == ":":
            return "colon"
        elif ch in ("d", "h") and n:
            return "describe" if ch == "d" else "help"
        return None

    def _draw_tabs(self, scr, y: int, x: int, room: int) -> None:
        """The tabs on one line, the selected one always on it: ◂ and ▸ say
        there are more to that side."""
        now, labels = self.tab(), [f" {t} " for t in self.tabs]
        first, last = 0, len(labels)
        while first < now and sum(len(t) + 1 for t in labels[first:now + 1]) > room - 4:
            first += 1
        while last > now + 1 and sum(len(t) + 1 for t in labels[first:last]) > room - 4:
            last -= 1
        end = x + room
        if first:
            x = D.put(scr, y, x, D.G["left"] + " ", D.T("dim"))
        for i in range(first, last):
            text = labels[i][:max(0, end - x)]
            stop = D.put(scr, y, x, text, D.T("crumbnow" if i == now else "desc"))
            D.hit_area(y, x, stop, ("tab", i))
            x = stop + 1
        if last < len(labels):
            D.put(scr, y, x, D.G["right"], D.T("dim"))

    def draw(self, scr) -> Optional[Tuple[int, int]]:
        h, w = scr.getmaxyx()
        tabbed = len(self.tabs) > 1
        head = 2 if tabbed or self.bar else 0          # the tabs, or the filter in their place
        about = 2 if h >= 18 else 0                    # lines for the selected row's description
        # As tall as its longest tab, the same on every tab and while you type.
        longest = max([sum(1 for e in self.entries if e.section == t) for t in self.tabs] + [1])
        self.rows = max(1, min(longest, h - 6 - head - about))
        pages, at = self.pages(), self.page()
        name_w = max([len(e.id if self.query or not tabbed else e.name) for e in self.entries] + [4])
        key_w = max([len(e.key) for e in self.entries] + [0])
        lead_w = max([len(e.id) for e in self.entries] + [4]) + key_w + 13
        width = max([lead_w + len(e.description) for e in self.entries]
                    + [sum(len(t) + 3 for t in self.tabs), len(self.title) + 6, 74]) + 4
        top, left, inner = _frame(scr, self.title, self.rows + head + about + 4, min(width, self.WIDEST))
        x0, y, cursor = left + 2, top + 1, None
        if self.bar:
            D.puts(scr, y, x0, [("/", D.T("filter")), (self.query[:inner - 1], D.T("value"))])
            cursor = (y, min(x0 + 1 + self.qpos, x0 + inner - 1)) if self.typing else None
        elif tabbed:
            self._draw_tabs(scr, y, x0, inner)
        y += head
        for i in range(*pages[at]):
            e, row = self.found[i], y + i - pages[at][0]
            D.hit_area(row, x0, x0 + inner, ("option", i))
            name = (e.id if self.query or not tabbed else e.name).ljust(name_w) + "  "
            parts = [(name, "value"), (("changes" if e.changes else "").ljust(9), "bad")]
            if key_w:
                parts.append((e.key.ljust(key_w) + "  ", "key"))
            room = inner - sum(len(t) for t, _ in parts)
            text = e.description
            if len(text) > room > 1:                     # cut: all of it is below the list
                text = text[:room - 1].rstrip() + D.G["dots"]
            parts.append((text, "desc"))
            if i == self.index:
                D.put(scr, row, x0, "".join(t for t, _ in parts)[:inner].ljust(inner), D.T("sel"))
                continue
            x = x0
            for text, style in parts:
                x = D.put(scr, row, x, text[:max(0, x0 + inner - x)], D.T(style))
        if not self.found:
            D.put(scr, y, x0, "nothing matches"[:inner], D.T("dim"))
        y += self.rows
        # Under the list: where you are in it, then what the selected row does.
        first, last = self.span(self.tab()) if self.found else (0, 0)
        where = f"{self.index - first + 1 if self.found else 0}/{last - first}"
        mine = [i for i, (a, _) in enumerate(pages) if first <= a < last]
        if len(mine) > 1:
            where = f"page {mine.index(at) + 1} of {len(mine)}   {where}"
        D.puts(scr, y, x0, [(D.G["h"] * max(0, inner - len(where) - 1) + " ", D.T("border")), (where[:inner], D.T("dim"))])
        y += 1
        if about and self.picked is not None:
            e = self.picked
            tag = "changes, asks first" if e.changes else "read-only"
            lines = textwrap.wrap(f"{tag}: {e.description}", inner, break_on_hyphens=False) or [""]
            if len(lines) > about:
                lines = lines[:about]
                lines[-1] = lines[-1][:inner - 1] + D.G["dots"]
            for n, line in enumerate(lines):
                cut = min(len(tag) + 1, len(line)) if n == 0 else 0
                D.puts(scr, y + n, x0, [(line[:cut], D.T("bad" if e.changes else "ok")), (line[cut:], D.T("text"))])
        y += about
        hints = [("Enter", "back to the list"), ("Esc", "clear")] if self.typing else \
            [("j/k", "move")] + ([("Tab", "next tab")] if tabbed and not self.query else []) + \
            [("Enter", "run"), ("d", "describe"), ("h", "help"), ("/", "filter"), ("Esc", "clear" if self.query else "close")]
        x = x0
        for key, what in hints:
            if x + len(key) + 1 + len(what) > x0 + inner:
                break
            x = D.puts(scr, y, x, [(key, D.T("key")), (f" {what}", D.T("dim"))]) + 2
        return cursor


class Reorder:
    """Put a list in your own order: ↑/↓ (j/k) select, J/K or Shift-↓/↑ move
    the selected row, g/G move it to the top or bottom, r puts the default
    order back, / filters (a move then goes past the next row shown), Enter
    saves, Esc cancels. `.value` is the keys in their new order.

    With `states` (key -> one of `cycle`), Space steps the selected row to
    its next state (column views: shown, wide, hidden), except the `locked`
    keys; r puts `default_states` back too. `.states` has them."""

    def __init__(self, title: str, items: Sequence[Tuple[str, str]], default: Sequence[str],
                 states: Optional[Dict[str, str]] = None, cycle: Sequence[str] = (),
                 default_states: Optional[Dict[str, str]] = None, locked: Sequence[str] = ()):
        self.title, self.label, self.default = title, dict(items), list(default)
        self.states, self.cycle = dict(states or {}), list(cycle)
        self.default_states, self.locked = dict(default_states or self.states), set(locked)
        self.order = [k for k, _ in items]
        self.filter, self.typing = "", False
        self.fpos = 0                             # the cursor in the filter
        self.selected = self.order[0] if self.order else ""
        self.top = 0
        self.rows = 10

    @property
    def value(self) -> List[str]:
        return self.order

    def shown(self) -> List[str]:
        f = self.filter.lower()
        return [k for k in self.order if f in f"{k} {self.label[k]}".lower()]

    def _move(self, to: int) -> None:
        """Move the selected row to index `to` of the rows shown."""
        rows = self.shown()
        if self.selected not in rows:
            return
        at = rows.index(self.selected)
        to = max(0, min(to, len(rows) - 1))
        if to == at:
            return
        other = rows[to]
        self.order.remove(self.selected)
        self.order.insert(self.order.index(other) + (1 if to > at else 0), self.selected)

    def click(self, what: tuple, double: bool = False) -> Optional[str]:
        if what[0] == "button":
            return "ok" if what[1] == 0 else "cancel"
        rows = self.shown()
        if what[0] == "option" and what[1] < len(rows):
            self.selected = rows[what[1]]
        return None

    def key(self, ch) -> Optional[str]:
        if self.typing:
            if ch == "\x1b":
                self.filter, self.typing = "", False
            elif ch in ENTER:
                self.typing = False
            else:
                got = edit_line(self.filter, self.fpos, ch, 100)
                if got is not None:
                    self.filter, self.fpos = got
            rows = self.shown()
            if rows and self.selected not in rows:
                self.selected = rows[0]
            return None
        rows = self.shown()
        at = rows.index(self.selected) if self.selected in rows else 0
        if ch == "\x1b" and self.filter:
            self.filter = ""
        elif ch in ("\x1b", "q"):
            return "cancel"
        elif ch in ENTER:
            return "ok"
        elif ch == "/":
            self.typing, self.fpos = True, len(self.filter)
        elif ch == "r":
            self.order = list(self.default)
            self.states = dict(self.default_states)
        elif not rows:
            return None
        elif ch == " " and self.cycle and self.selected in self.states:
            if self.selected not in self.locked:
                now = self.states[self.selected]
                self.states[self.selected] = self.cycle[(self.cycle.index(now) + 1) % len(self.cycle)] \
                    if now in self.cycle else self.cycle[0]
        elif ch in (curses.KEY_DOWN, "j"):
            self.selected = rows[min(at + 1, len(rows) - 1)]
        elif ch in (curses.KEY_UP, "k"):
            self.selected = rows[max(at - 1, 0)]
        elif ch == curses.KEY_NPAGE:
            self.selected = rows[min(at + self.rows, len(rows) - 1)]
        elif ch == curses.KEY_PPAGE:
            self.selected = rows[max(at - self.rows, 0)]
        elif ch in (curses.KEY_SF, "J"):
            self._move(at + 1)
        elif ch in (curses.KEY_SR, "K"):
            self._move(at - 1)
        elif ch in ("g", curses.KEY_HOME):
            self._move(0)
        elif ch in ("G", curses.KEY_END):
            self._move(len(rows) - 1)
        return None

    def draw(self, scr) -> Optional[Tuple[int, int]]:
        h, _ = scr.getmaxyx()
        rows = self.shown()
        self.rows = max(1, min(len(self.order), h - 10))
        at = rows.index(self.selected) if self.selected in rows else 0
        if at < self.top:
            self.top = at
        elif at >= self.top + self.rows:
            self.top = at - self.rows + 1
        self.top = max(0, min(self.top, len(rows) - self.rows))
        id_w = max([len(k) for k in self.order] + [4]) + 2
        tag_w = max([len(c) for c in self.cycle] + [0]) + 3 if self.cycle else 0   # "[hidden] "
        width = max([id_w + tag_w + len(v) for v in self.label.values()] + [len(self.title) + 6, 70]) + 6
        top, left, inner = _frame(scr, self.title, self.rows + 7, width)
        cursor = None
        if self.filter or self.typing:
            D.put(scr, top + 1, left + 2, f"/{self.filter}"[:inner], D.T("filter"))
            cursor = (top + 1, min(left + 3 + self.fpos, left + 1 + inner)) if self.typing else None
        y = top + 2
        for i in range(self.top, min(len(rows), self.top + self.rows)):
            k = rows[i]
            D.hit_area(y, left + 2, left + 2 + inner, ("option", i))
            state = self.states.get(k, "")
            tag = (f"[{state}]".ljust(tag_w) if state else " " * tag_w) if self.cycle else ""
            D.put(scr, y, left + 2, f"{k.ljust(id_w)}{tag}{self.label[k]}"[:inner].ljust(inner),
                  curses.A_REVERSE if k == self.selected else D.T("dim") if state == "hidden" else D.T("text"))
            y += 1
        if not rows:
            D.put(scr, y, left + 2, "nothing matches"[:inner], D.T("dim"))
        y = top + 2 + self.rows + 1
        keys = ("J/K move it  Space " + "/".join(self.cycle) + "  g/G top/bottom  r default  / filter  Enter save  "
                "Esc cancel") if self.cycle else "J/K move it  g/G top/bottom  r default order  / filter  Enter save  Esc cancel"
        D.put(scr, y, left + 2, keys[:inner], D.T("dim"))
        _buttons(scr, y + 2, left, inner + 4, ["Save", "Cancel"], None)
        return cursor
