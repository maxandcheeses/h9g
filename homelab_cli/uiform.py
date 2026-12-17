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
action, n/Esc = cancel, ↑/↓ PgUp/PgDn scroll a long plan. ChainEdit keys:
↑/↓ (j/k) move, n add a step, Enter edit it (on "+ add step": add), X
remove, J/K move it down/up, r run, Esc cancel.
"""

import curses
import textwrap
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import uidraw as D

ENTER = ("\n", "\r", curses.KEY_ENTER)
BACK = ("\x7f", "\b", curses.KEY_BACKSPACE)


class Field:
    """kind "text" (value, check -> error or ""), "choice" (options: (value,
    label) pairs), "toggle" (value True/False) or "list" (value: a list of
    strings, edited in a ListEdit)."""

    def __init__(self, key: str, label: str, kind: str = "text", value=None,
                 options: Sequence[Tuple[str, str]] = (), check: Optional[Callable[[str], str]] = None,
                 hint: str = "", listed: bool = False):
        self.key, self.label, self.kind, self.hint, self.check = key, label, kind, hint, check
        self.listed = kind == "choice"              # every choice opens a Pick list (Enter/Space)
        self.options = list(options)
        self.touched = False                      # changed by the user (not by a default)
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

    def key_in(self, ch) -> bool:
        """Edit with ch; True if it changed the value."""
        if self.kind == "text":
            if ch in BACK:
                self.value = self.value[:-1]
            elif ch == "\x15":                     # ^U
                self.value = ""
            elif isinstance(ch, str) and ch.isprintable() and len(self.value) < 200:
                self.value += ch
            else:
                return False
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
        x = D.put(scr, y, x, p, D.T("crumbnow") if i == focus else D.T("crumb")) + 2


class Form:
    def __init__(self, title: str, fields: List[Field], ok: str = "OK",
                 on_change: Optional[Callable[["Form", Field], None]] = None, intro: str = ""):
        self.title, self.fields, self.ok, self.on_change, self.intro = title, fields, ok, on_change, intro
        self.focus = 0                           # fields, then OK, then Cancel
        self.error = ""
        self.sub = None                          # an open Pick (a choice) or ListEdit (a list)
        self.top = 0                             # first field shown, when they don't all fit

    def values(self) -> Dict[str, object]:
        return {f.key: f.get() for f in self.fields}

    def field(self, key: str) -> Field:
        return next(f for f in self.fields if f.key == key)

    def key(self, ch) -> Optional[str]:
        n = len(self.fields)
        if self.sub is not None:                 # the list answers first; Esc closes only it
            answer = self.sub.key(ch)
            if answer:
                f = self.fields[self.focus]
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
        if f.kind == "list" and (ch in ENTER or ch == " "):
            self.sub = ListEdit(f.label, f.value, f.hint)
            return None
        if f.listed and (ch in ENTER or ch == " "):
            self.sub = Pick(f.label, f.options, f.get(), filtering=len(f.options) > 8)
            return None
        if ch in ENTER:
            self.focus += 1                      # on to the next field (then OK)
            return None
        if f.key_in(ch):
            self.error = ""
            if self.on_change:
                self.on_change(self, f)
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
        room_rows = max(3, h - 2 - 6 - len(intro))
        shown_n = min(len(self.fields), room_rows)
        if self.focus < len(self.fields):        # keep the focus in view
            if self.focus < self.top:
                self.top = self.focus
            elif self.focus >= self.top + shown_n:
                self.top = self.focus - shown_n + 1
        self.top = max(0, min(self.top, len(self.fields) - shown_n))
        rows = len(intro) + shown_n + 6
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
            D.put(scr, y, left + 2, f.label, D.T("value") if focused else D.T("text"))
            x = left + 2 + label_w
            room = max(4, inner - label_w)
            text = f.shown()
            if f.kind == "list":
                text = f"{text}  [Enter: {len(f.value)} item{'s' if len(f.value) != 1 else ''}]" if focused else text
            elif f.listed:
                text = f"{text}  [Enter: list of {len(f.options)}]" if focused else text
            elif f.kind == "toggle":
                text = f"[{'x' if f.value else ' '}] {text}"
            shown = text[-room:] if f.kind == "text" else text[:room]
            attr = curses.A_REVERSE if focused and f.kind == "text" else (D.T("filter") if focused else D.T("text"))
            end = D.put(scr, y, x, shown.ljust(room) if f.kind == "text" else shown, attr)
            if focused and f.kind == "text":
                cursor = (y, min(x + len(shown), x + room - 1))
            elif focused and f.hint:
                D.put(scr, y, end + 2, f.hint[:max(0, left + 2 + inner - end - 2)], D.T("dim"))
            y += 1
        y += 1
        focus_f = self.fields[self.focus] if self.focus < len(self.fields) else None
        msg = self.error or (focus_f.hint if focus_f is not None and focus_f.kind == "text" else "")
        D.put(scr, y, left + 2, msg[:inner], D.T("bad") if self.error else D.T("dim"))
        _buttons(scr, y + 1, left, inner + 4, [self.ok, "Cancel"],
                 self.focus - len(self.fields) if self.focus >= len(self.fields) else None)
        if self.sub is not None:
            return self.sub.draw(scr)
        return cursor


class ListEdit:
    """A list field's items: ↑/↓ (j/k) move, Enter edits the item (on "+ add":
    adds one), n adds, X or Delete removes, Esc/q is done (keeping the
    changes). While typing: Enter keeps it (empty removes it), Esc drops the
    typing, ^U clears. `.value` is the items."""

    def __init__(self, title: str, items: Sequence[str], hint: str = ""):
        self.title, self.items, self.hint = title, list(items), hint
        self.index = 0
        self.typing: Optional[str] = None
        self.adding = False
        self.top = 0

    @property
    def value(self) -> List[str]:
        return self.items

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
            elif ch in BACK:
                self.typing = self.typing[:-1]
            elif ch == "\x15":
                self.typing = ""
            elif isinstance(ch, str) and ch.isprintable() and len(self.typing) < 300:
                self.typing += ch
            return None
        if ch in ("\x1b", "q"):
            return "ok"
        if ch in (curses.KEY_DOWN, "j", "\t"):
            self.index = (self.index + 1) % (n + 1)
        elif ch in (curses.KEY_UP, "k", getattr(curses, "KEY_BTAB", -1)):
            self.index = (self.index - 1) % (n + 1)
        elif ch in ENTER and self.index < n:
            self.typing, self.adding = self.items[self.index], False
        elif ch in ENTER or ch in ("n", "a"):
            self.typing, self.adding = "", True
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
            text = rows[i]
            if self.typing is not None and i == self.index:
                shown = self.typing[-(inner - 1):]
                D.put(scr, y, left + 2, shown.ljust(inner), curses.A_REVERSE)
                cursor = (y, left + 2 + len(shown))
                continue
            attr = curses.A_REVERSE if i == self.index else (D.T("dim") if i == len(self.items) else D.T("text"))
            D.put(scr, y, left + 2, text[:inner].ljust(inner), attr)
        keys = ("Enter keep  Esc drop  ^U clear" if self.typing is not None
                else "Enter edit  n add  X remove  Esc done")
        D.put(scr, top + page + 3, left + 2, (keys + ("  " + self.hint if self.hint else ""))[:inner], D.T("dim"))
        return cursor


class Confirm:
    """The changes, notes, and [Write] [Cancel]; Cancel has the focus."""

    def __init__(self, title: str, lines: List[str], notes: Sequence[str] = (), ok: str = "Write",
                 heading: str = "Changes to config/local.env:"):
        self.title, self.lines, self.notes, self.ok, self.heading = title, lines, list(notes), ok, heading
        self.focus = 1
        self.scroll = 0
        self.page = 10                            # body rows shown, from the last draw

    def key(self, ch) -> Optional[str]:
        if ch in ("\x1b", "n", "N", "q"):
            return "cancel"
        if ch in ("y", "Y"):
            return "ok"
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
        raw = ([(n, D.T("dim")) for n in self.notes] + ([("", 0)] if self.notes else [])
               + [(self.heading, D.T("text"))] + [("  " + l, D.T("value")) for l in self.lines])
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
                 filtering: bool = False):
        self.title, self.all, self.intro = title, list(options), intro
        self.filter, self.typing = "", False     # / filters the rows (long lists)
        self.filtering = filtering
        self.options = list(self.all)
        keys = [k for k, _ in self.options]
        self.index = keys.index(value) if value in keys else 0
        self.top = 0
        self.rows = 10                            # visible rows, from the last draw

    @property
    def value(self) -> str:
        return self.options[self.index][0] if self.options else ""

    def _refilter(self) -> None:
        keep = self.value
        f = self.filter.lower()
        self.options = [o for o in self.all if f in f"{o[0]} {o[1]}".lower()]
        keys = [k for k, _ in self.options]
        self.index, self.top = (keys.index(keep) if keep in keys else 0), 0

    def key(self, ch) -> Optional[str]:
        if self.typing:                           # typing a filter
            if ch == "\x1b":
                self.filter, self.typing = "", False
            elif ch in ENTER:
                self.typing = False
            elif ch in BACK:
                self.filter = self.filter[:-1]
            elif ch == "\x15":
                self.filter = ""
            elif isinstance(ch, str) and ch.isprintable():
                self.filter += ch
            else:
                return None
            self._refilter()
            return None
        if ch == "/":
            self.typing = True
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
            intro = intro + [f"/{self.filter}" + ("_" if self.typing else "")]
        self.rows = max(1, min(max(len(self.all), 1), h - 8 - len(intro)))
        if self.index < self.top:
            self.top = self.index
        elif self.index >= self.top + self.rows:
            self.top = self.index - self.rows + 1
        id_w = max([len(k) for k, _ in self.all] + [4]) + 2
        width = max([len(l) if l.startswith(k) else id_w + len(l) for k, l in self.all] + [len(self.title) + 6, 44]) + 6
        top, left, inner = _frame(scr, self.title, self.rows + len(intro) + 4, width)
        y = top + 1
        for line in intro:
            D.put(scr, y, left + 2, line[:inner], D.T("dim"))
            y += 1
        y += 1
        for i in range(self.top, min(len(self.options), self.top + self.rows)):
            k, label = self.options[i]
            text = (label if label.startswith(k) else f"{k.ljust(id_w)}{label}")[:inner].ljust(inner)
            D.put(scr, y, left + 2, text, curses.A_REVERSE if i == self.index else D.T("text"))
            y += 1
        if not self.options:
            D.put(scr, y, left + 2, "nothing matches"[:inner], D.T("dim"))
        y = top + 1 + len(intro) + 1 + self.rows
        more = f"{self.index + 1}/{len(self.options)}" if len(self.options) > self.rows or self.filter else ""
        keys = "↑/↓ move  Enter pick  " + ("/ filter  " if self.filtering else "") + "Esc cancel  "
        D.put(scr, y + 1, left + 2, (keys + more)[:inner], D.T("dim"))
        return None


class ChainEdit:
    """The live view's chain popup: the context it runs in, the steps (text, then what
    the step reports, dimmed) and "+ add step". The App owns the steps: key()
    answers "add", "edit", "remove", "down", "up", "run" or "cancel", the
    App changes its list, sets .items again and reopens the popup. .index
    is the selected row (len(items): "+ add step")."""

    def __init__(self, title: str, context: Sequence[str], items: Sequence[Tuple[str, str]] = ()):
        self.title, self.context = title, list(context)
        self.items: List[Tuple[str, str]] = list(items)
        self.index = 0
        self.top = 0
        self.error = ""

    def key(self, ch) -> Optional[str]:
        n = len(self.items)
        self.error = ""
        if ch in ("\x1b", "q"):
            return "cancel"
        if ch in (curses.KEY_DOWN, "j", "\t"):
            self.index = (self.index + 1) % (n + 1)
        elif ch in (curses.KEY_UP, "k", getattr(curses, "KEY_BTAB", -1)):
            self.index = (self.index - 1) % (n + 1)
        elif ch in ("g", curses.KEY_HOME):
            self.index = 0
        elif ch in ("G", curses.KEY_END):
            self.index = n
        elif ch in ("n", "a") or (ch in ENTER and self.index == n):
            return "add"
        elif ch in ENTER:
            return "edit"
        elif ch in ("X", "d", curses.KEY_DC) and self.index < n:
            return "remove"
        elif ch == "J" and self.index < n - 1:
            return "down"
        elif ch == "K" and 0 < self.index < n:
            return "up"
        elif ch in ("r", "R"):
            if not self.items:
                self.error = "add a step first (n)"
                return None
            return "run"
        return None

    def draw(self, scr) -> Optional[Tuple[int, int]]:
        h, w = scr.getmaxyx()
        rows = [(f"{i + 1}. {t}", extra) for i, (t, extra) in enumerate(self.items)] + [("+ add step", "")]
        width = max(20, min(w - 2, max([len(t) + len(e) + 4 for t, e in rows]
                                       + [len(c) for c in self.context] + [len(self.title) + 6, 64]) + 6))
        page = max(1, min(len(rows), h - 10 - len(self.context)))
        if self.index < self.top:
            self.top = self.index
        elif self.index >= self.top + page:
            self.top = self.index - page + 1
        top, left, inner = _frame(scr, self.title, page + len(self.context) + 6, width)
        y = top + 1
        for c in self.context:
            D.put(scr, y, left + 2, c[:inner], D.T("dim"))
            y += 1
        y += 1
        for i in range(self.top, min(len(rows), self.top + page)):
            text, extra = rows[i]
            sel = i == self.index
            attr = curses.A_REVERSE if sel else (D.T("dim") if i == len(self.items) else D.T("text"))
            end = D.put(scr, y, left + 2, text[:inner].ljust(min(inner, len(text) + 1)) if sel else text[:inner], attr)
            if extra and end < left + 2 + inner - 3:
                D.put(scr, y, end + 2, extra[:left + 2 + inner - end - 2], D.T("dim"))
            y += 1
        y += 1
        if self.error:
            D.put(scr, y, left + 2, self.error[:inner], D.T("bad"))
        else:
            D.put(scr, y, left + 2, "n add  Enter edit  X remove  J/K move  r run  Esc cancel"[:inner], D.T("dim"))
        return None
