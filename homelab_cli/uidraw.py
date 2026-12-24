"""Drawing for the live view: theme, glyphs, the header (info, key hints,
logo), bordered boxes with a title, tables, breadcrumbs and the help page.

The look is inspired by k9s (a header over a framed, titled table and
breadcrumbs at the bottom) with the live view's own logo and palette. Every
function clips to the window, so a small terminal never raises.
"""

import curses
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple

# Glyphs; set_ascii() swaps them on terminals that aren't UTF-8.
G: Dict[str, str] = {"sep": "›", "dots": "…", "enter": "⏎", "up": "↑", "down": "↓",
                     "tl": "┌", "tr": "┐", "bl": "└", "br": "┘", "h": "─", "v": "│",
                     "ok": "✓", "bad": "!", "left": "◂", "right": "▸"}

LOGO = [   # h9g: h, nine letters, g (homelabbing)
    r" _       ___         ",
    r"| |__   / _ \   __ _ ",
    r"| '_ \ | (_) | / _` |",
    r"| | | | \__, || (_| |",
    r"|_| |_|   /_/  \__, |",
    r"               |___/ ",
]

HEADER_ROWS = len(LOGO)
CONTEXT_ROOM = 56    # the header's room for a context's keys before the logo gives way
CONTEXT_MIN = 36     # less than this (two columns) for them: h9g's keys shrink to one column
LOGO_SHOWN = True          # h9g --logoless: False
INFO_VALUE_W = 30   # header info values are cut to this, and the key hints start after it
INFO_VALUE_NARROW = 22   # the same when the header is narrow (h9g's keys are then one column)
MIN_ROWS_FOR_HEADER = 20

GOOD = {"running", "up", "online", "ok"}
STOPPED = {"stopped", "exited", "shut off", "paused", "created"}
BAD = {"unreachable", "error", "dead", "crashed", "unknown", "fail"}


def set_ascii() -> None:
    G.update(sep=">", dots="...", enter="Enter", up="^", down="v",
             tl="+", tr="+", bl="+", br="+", h="-", v="|", ok="*", bad="!", left="<", right=">")


class Theme:
    """Named attributes. 256 colours when the terminal has them, 8 otherwise,
    and plain bold/reverse/dim without colour."""

    # name: (fg256, bg256, fg8, bg8, extra attr, attr without colour)
    SPEC = {
        "logo":      (208, -1, curses.COLOR_YELLOW, -1, curses.A_BOLD, curses.A_BOLD),
        "border":    (33, -1, curses.COLOR_BLUE, -1, 0, 0),
        "title":     (51, -1, curses.COLOR_CYAN, -1, curses.A_BOLD, curses.A_BOLD),
        "count":     (201, -1, curses.COLOR_MAGENTA, -1, curses.A_BOLD, curses.A_BOLD),
        "filter":    (208, -1, curses.COLOR_YELLOW, -1, curses.A_BOLD, curses.A_BOLD),
        "label":     (208, -1, curses.COLOR_YELLOW, -1, curses.A_BOLD, 0),
        "value":     (255, -1, curses.COLOR_WHITE, -1, curses.A_BOLD, curses.A_BOLD),
        "key":       (33, -1, curses.COLOR_BLUE, -1, curses.A_BOLD, curses.A_BOLD),
        "warnkey":   (203, -1, curses.COLOR_RED, -1, curses.A_BOLD, curses.A_BOLD),
        "desc":      (250, -1, curses.COLOR_WHITE, -1, 0, 0),
        "head":      (255, -1, curses.COLOR_WHITE, -1, curses.A_BOLD, curses.A_BOLD | curses.A_UNDERLINE),
        "row":       (51, -1, curses.COLOR_CYAN, -1, 0, 0),
        "dim":       (244, -1, curses.COLOR_WHITE, -1, 0, curses.A_DIM),
        "bad":       (196, -1, curses.COLOR_RED, -1, 0, curses.A_BOLD),
        "warn":      (220, -1, curses.COLOR_YELLOW, -1, 0, 0),
        "sel":       (16, 51, curses.COLOR_BLACK, curses.COLOR_CYAN, 0, curses.A_REVERSE),
        "crumb":     (16, 33, curses.COLOR_BLACK, curses.COLOR_BLUE, 0, curses.A_REVERSE),
        "crumbnow":  (16, 208, curses.COLOR_BLACK, curses.COLOR_YELLOW, curses.A_BOLD,
                      curses.A_REVERSE | curses.A_BOLD),
        "ok":        (120, -1, curses.COLOR_GREEN, -1, 0, 0),
        "text":      (252, -1, -1, -1, 0, 0),
        "match":     (16, 220, curses.COLOR_BLACK, curses.COLOR_YELLOW, 0, curses.A_REVERSE),
    }

    def __init__(self):
        self.attrs: Dict[str, int] = {}

    ATTR_BITS = {"bold": curses.A_BOLD, "underline": curses.A_UNDERLINE, "dim": curses.A_DIM,
                 "reverse": curses.A_REVERSE}

    def init(self, skin=None) -> None:
        """Make the colour pairs: SPEC, with a skins.Skin's slots over it (its
        `plain`: the slots it doesn't colour have none). Called again, it
        repaints everything (Settings previews a skin this way)."""
        from . import skins
        skin = skin or skins.Skin(skins.DEFAULT)
        self.attrs = {}
        self.__dict__.pop("_term", None)
        colors = 0
        try:
            if curses.has_colors():
                curses.start_color()
                curses.use_default_colors()
                colors = curses.COLORS
        except curses.error:
            colors = 0
        pair = 0
        for name, (f256, b256, f8, b8, extra, plain) in self.SPEC.items():
            own = skin.colors.get(name)
            if own is not None:
                f256, b256, bits = own[0], own[1], 0
                for a in own[2]:
                    bits |= self.ATTR_BITS[a]
                f8, b8, extra = skins.to8(f256), skins.to8(b256), bits
            if colors < 8 or (own is None and skin.plain):
                self.attrs[name] = plain
                continue
            fg, bg = (f256, b256) if colors >= 256 else (f8, b8)
            pair += 1
            try:
                curses.init_pair(pair, fg, bg)
                self.attrs[name] = curses.color_pair(pair) | extra
            except curses.error:
                self.attrs[name] = plain
        if colors and colors < 256 and "dim" not in skin.colors and not skin.plain:
            self.attrs["dim"] |= curses.A_DIM    # 8 colours: grey doesn't exist, dim instead

    def __call__(self, name: str) -> int:
        return self.attrs.get(name, 0)

    def term(self, fg: int, bg: int) -> int:
        """A shell pane's colour (vterm: 0 = default, 1-16 = the basic and
        bright colours), as a curses attribute. Pairs are made as they are
        first needed, after the theme's own; none left (or no colours): 0."""
        key = (fg, bg)
        cache = self.__dict__.setdefault("_term", {})
        if key in cache:
            return cache[key]
        attr = 0
        try:
            colors = curses.COLORS if curses.has_colors() else 0
            if colors >= 8 and (fg or bg):
                def color(c: int) -> Tuple[int, int]:
                    if not c:
                        return -1, 0
                    c -= 1
                    if c >= 8 and colors < 16:
                        return c - 8, curses.A_BOLD
                    return c, 0
                (f, bold), (b, _) = color(fg), color(bg)
                pair = len(self.SPEC) + 1 + len(cache)
                if pair < curses.COLOR_PAIRS:
                    curses.init_pair(pair, f, b)
                    attr = curses.color_pair(pair) | bold
        except curses.error:
            attr = 0
        cache[key] = attr
        return attr


T = Theme()


# ------------------------------------------------------------------ the mouse

# What is where on screen, for clicks: (row, first column, column after the
# last, what). Drawing adds to it; App.draw empties it first, and again before
# a popup, so a click only ever reaches what is on top.
HITS: List[Tuple[int, int, int, tuple]] = []


def hit_area(y: int, x: int, end: int, what: tuple) -> None:
    HITS.append((y, x, end, what))


def hit(y: int, x: int) -> Optional[tuple]:
    """What was drawn last at this position, or None."""
    return next((what for hy, x0, x1, what in reversed(HITS) if hy == y and x0 <= x < x1), None)


# ------------------------------------------------------------------ primitives

def put(scr, y: int, x: int, text: str, attr: int = 0) -> int:
    """Write text clipped to the window (never the bottom-right cell). Returns
    the x after it."""
    h, w = scr.getmaxyx()
    if not (0 <= y < h) or x >= w - 1 or not text:
        return x + len(text)
    if x < 0:
        text, x = text[-x:], 0
    try:
        scr.addnstr(y, x, text, max(0, w - 1 - x), attr)
    except curses.error:
        pass
    return x + len(text)


def puts(scr, y: int, x: int, parts: Sequence[Tuple[str, int]]) -> int:
    for text, attr in parts:
        x = put(scr, y, x, text, attr)
    return x


def box(scr, y: int, x: int, height: int, width: int, title: Sequence[Tuple[str, int]] = ()) -> None:
    """A frame with `title` (styled parts) centred in its top edge."""
    if height < 2 or width < 4:
        return
    b = T("border")
    put(scr, y, x, G["tl"] + G["h"] * (width - 2) + G["tr"], b)
    for i in range(1, height - 1):
        put(scr, y + i, x, G["v"], b)
        put(scr, y + i, x + width - 1, G["v"], b)
    put(scr, y + height - 1, x, G["bl"] + G["h"] * (width - 2) + G["br"], b)
    if title:
        parts = [(" ", 0)] + list(title) + [(" ", 0)]
        length = sum(len(t) for t, _ in parts)
        if length <= width - 4:
            puts(scr, y, x + (width - length) // 2, parts)


# ------------------------------------------------------------------ header

def header(scr, info: List[Tuple[str, str]],
           groups: Sequence[Tuple[str, List[Tuple[str, str, object]]]]) -> int:
    """Info block, key hints, logo; as much as fits. Returns the rows used
    (0 when the window is too short). The hints come in groups, each under
    its name (the context in view, then h9g's own keys: STANDARD.md §5.2),
    in columns; the first group gets the room first. A hint's third item:
    False a plain key, True one that changes something (red), "off" a key
    that does nothing for the selected row (greyed out)."""
    h, w = scr.getmaxyx()
    if h < MIN_ROWS_FOR_HEADER:
        return 0
    lw = max(len(k) for k, _ in info) + 2 if info else 0
    per = max(1, HEADER_ROWS - 1)                    # the group's name takes the first row

    def widths(name: str, hints) -> List[int]:
        cols = [hints[i:i + per] for i in range(0, len(hints), per)]
        return [max([len(name) + 1 if i == 0 else 0] + [len(f"<{k}> {d}") for k, d, _ in col]) + 3
                for i, col in enumerate(cols)]
    # From the width alone (so the header never shifts between views): when
    # h9g's keys and a context's don't both fit, the info values get less
    # room and h9g's group keeps its first column (esc a : / ?; `?` has the
    # rest), so the context's keys show (STANDARD.md §5.2).
    vw, gap = INFO_VALUE_W, 4
    own = sum(widths(*groups[0])) if groups and groups[0][1] else 0
    narrow = bool(groups and groups[0][1]) and 1 + lw + vw + gap + own + 2 + CONTEXT_MIN > w - 1
    if narrow:
        vw, gap = INFO_VALUE_NARROW, 2
        groups = [(groups[0][0], groups[0][1][:per])] + list(groups[1:])
    # A fixed value column: the hints start in the same place whether the
    # refresh line says "3s ago" or "loading..." (or a value grows).
    for i, (label, value) in enumerate(info[:HEADER_ROWS]):
        put(scr, i, 1, f"{label}:".ljust(lw), T("label"))
        put(scr, i, 1 + lw, value[:vw], T("value"))
    x = 1 + lw + vw + gap
    # The logo shows when h9g's group (always the same, first) and room for
    # a context's keys fit beside it: from the width alone, never from the
    # view's keys, so it doesn't come and go as you move between views.
    need = (sum(widths(*groups[0])) if groups and groups[0][1] else 0) + 2 + CONTEXT_ROOM
    logo_w = len(LOGO[0])
    show_logo = LOGO_SHOWN and not narrow and w - 1 >= x + need + logo_w + 2
    limit = (w - 1 - logo_w - 2) if show_logo else (w - 1)
    for name, hints in groups:
        if not hints:
            continue
        cols = [hints[i:i + per] for i in range(0, len(hints), per)]
        first = True
        for col, cw in zip(cols, widths(name, hints)):
            if x + cw > limit:
                break
            if first:
                put(scr, 0, x, name[:cw - 2], T("label"))
                first = False
            for i, (key, desc, warn) in enumerate(col):
                hit_area(i + 1, x, x + len(f"<{key}> {desc}"), ("key", key))
                if warn == "off":
                    puts(scr, i + 1, x, [(f"<{key}>", T("dim")), (f" {desc}", T("dim"))])
                else:
                    puts(scr, i + 1, x, [(f"<{key}>", T("warnkey" if warn else "key")), (f" {desc}", T("desc"))])
            x += cw
        x += 2                                      # a gap between the groups
    if show_logo:
        for i, line in enumerate(LOGO):
            put(scr, i, w - 1 - logo_w, line, T("logo"))
    return HEADER_ROWS


# ------------------------------------------------------------------ table

def status_attr(status: str) -> int:
    s = status.lower()
    if s in GOOD:
        return T("row")
    if s in STOPPED:
        return T("dim")
    if s in BAD:
        return T("bad")
    return T("warn")


class Shown(NamedTuple):
    """What table() drew: how many columns are scrolled off to the left (the
    wanted number, cut to what there is), and how many fit beside the first."""
    left: int
    page: int


def fit_columns(widths: Sequence[int], inner: int, left: int) -> Shown:
    """The first column always shows. The furthest scroll is the one that just
    brings the last column fully into view."""
    rest = [w + 2 for w in widths[1:]]             # with the gap before each
    room = inner - 1 - (widths[0] if widths else 0)
    most = 0
    while most < len(rest) - 1 and sum(rest[most:]) > room:
        most += 1
    left = max(0, min(left, most))
    page = used = 0
    for w in rest[left:]:
        used += w
        if used > room:
            break
        page += 1
    return Shown(left, max(1, page))


def table(scr, y: int, height: int, title: Sequence[Tuple[str, int]], headers: List[str],
          cells: List[List[str]], selected: int, status_col: Optional[int],
          sort_col: Optional[int], reverse: bool, empty: str = "", left: int = 0,
          letters: Optional[Dict[str, int]] = None) -> Shown:
    """A framed table filling rows y..y+height-1, with `left` columns after the
    first scrolled off. ◂ and ▸ in the frame say there are more that way.
    `letters`: each header's sort letter (its index), underlined."""
    h, w = scr.getmaxyx()
    width = w - 1
    box(scr, y, 0, height, width, title)
    inner = width - 2
    marks = [hd + ((G["down"] if reverse else G["up"]) if i == sort_col else "") for i, hd in enumerate(headers)]
    widths = [max([len(m)] + [len(c[i]) for c in cells]) for i, m in enumerate(marks)]

    shown = fit_columns(widths, inner, left)
    cols = [0] + list(range(1 + shown.left, len(widths))) if widths else []

    def line(vals: List[str]) -> str:
        return (" " + "  ".join(vals[i].ljust(widths[i]) for i in cols))[:inner].ljust(inner)

    put(scr, y + 1, 1, line(marks), T("head"))
    x = 2
    for i in cols:
        hit_area(y + 1, x, min(x + widths[i], width - 1), ("column", headers[i]))
        at = (letters or {}).get(headers[i])
        if at is not None and x + at < width - 1:
            put(scr, y + 1, x + at, headers[i][at], T("head") | curses.A_UNDERLINE)
        x += widths[i] + 2
    if shown.left:
        put(scr, y + 1, 0, G["left"], T("filter"))
    if x - 2 > width - 1:
        put(scr, y + 1, width - 1, G["right"], T("filter"))
    room = max(1, height - 3)
    first = max(0, selected - room + 1)
    for i, c in enumerate(cells[first:first + room]):
        idx = first + i
        if idx == selected:
            attr = T("sel")
        else:
            attr = status_attr(c[status_col]) if status_col is not None else T("row")
        put(scr, y + 2 + i, 1, line(c), attr)
        hit_area(y + 2 + i, 1, width - 1, ("row", idx))
    if not cells and empty:
        put(scr, y + 2, 2, empty, T("dim"))
    return shown


# ------------------------------------------------------------------ bottom line, prompt, help

def crumbs(scr, names: List[str], flash: str = "", flash_bad: bool = False) -> None:
    h, w = scr.getmaxyx()
    x = 1
    for i, name in enumerate(names):
        end = put(scr, h - 1, x, f" <{name}> ", T("crumbnow" if i == len(names) - 1 else "crumb"))
        hit_area(h - 1, x, end, ("crumb", i))
        x = end + 1
    if flash:
        text = f"{G['bad'] if flash_bad else G['ok']} {flash.strip()}"
        start = max(x + 2, w - 2 - len(text))
        put(scr, h - 1, start, text[: max(0, w - 2 - start)], T("bad" if flash_bad else "ok"))


def prompt_box(scr, y: int, label: str, text: str, ghost: str = "", count: str = "",
               pos: Optional[int] = None) -> None:
    """A one-line input in a frame (3 rows from y), the cursor at `pos`
    (None: after the text); a long line scrolls to keep it in view. `ghost`
    (the rest of the suggestion) is dimmed after the text and `count`
    ("1/3") sits at the right edge."""
    h, w = scr.getmaxyx()
    box(scr, y, 0, 3, w - 1)
    if count:
        put(scr, y + 1, max(2, w - 3 - len(count)), count, T("dim"))
    pos = len(text) if pos is None else max(0, min(pos, len(text)))
    room = max(4, w - 6 - len(count) - 2 - len(label))
    start = 0 if len(text) < room else max(0, min(pos - room // 2, len(text) - room + 1))
    end = puts(scr, y + 1, 2, [(label, T("filter")), (text[start:start + room], T("value"))])
    if ghost:
        put(scr, y + 1, end, ghost[:max(0, w - 6 - len(count) - end)], T("dim"))
    try:
        scr.move(y + 1, min(2 + len(label) + pos - start, w - 3))
    except curses.error:
        pass


HELP_ROWS = 7     # a help group's keys per column


def help_page(scr, parts: List[Tuple[str, List[Tuple[str, List[Tuple[str, str]]]]]], top: int = 0) -> Tuple[int, int]:
    """Parts (the context in view, then h9g's own keys), each a heading over
    its key groups side by side (wrapping to more rows of groups), from row
    `top` of the page on. Returns (the page's rows, the rows shown): when it
    doesn't fit, the caller scrolls it (UI.help)."""
    scr.erase()
    h, w = scr.getmaxyx()
    box(scr, 0, 0, h - 1, w - 1, [("help", T("title"))])
    ops: List[Tuple[int, int, list]] = []                # (page row, x, parts): laid out first, then drawn
    y = 0
    for title, groups in parts:
        ops.append((y, 2, [(f"{title} ", T("title")), (G["h"] * max(0, w - 6 - len(title)), T("border"))]))
        x, y, tallest = 3, y + 1, 0
        cut = [(n, i > 0, keys[i:i + HELP_ROWS]) for n, keys in groups
               for i in range(0, len(keys), HELP_ROWS)]   # a long group goes on in the next column
        for group, more, keys in cut:
            name = "" if more else group
            kw = max(len(k) for k, _ in keys)
            cw = max([len(group) + 7] + [kw + 3 + len(d) for _, d in keys]) + 3
            if x + cw > w - 2 and x > 3:
                x, y, tallest = 3, y + tallest + 1, 0
                name = f"{group} (more)" if more else name   # on a row of its own: whose keys these are
            ops.append((y, x, [(name.upper(), T("label"))]))
            for i, (k, d) in enumerate(keys):
                ops.append((y + 1 + i, x, [(f"<{k}>".ljust(kw + 3), T("key")), (d, T("desc"))]))
            tallest = max(tallest, len(keys) + 1)
            x += cw
        y += tallest + 1
    total, room = y, max(1, h - 3)                        # the frame's rows, less its top and bottom
    top = max(0, min(top, total - room))
    for row, x, segs in ops:
        if top <= row < top + room:
            for t, a in segs:                             # clipped inside the frame
                x = put(scr, 1 + row - top, x, t[:max(0, w - 2 - x)], a)
    if total > room:
        put(scr, h - 1, 2, f"j/k PgDn/PgUp scroll  any other key goes back   "
                           f"{top + 1}-{min(total, top + room)} of {total}", T("dim"))
    else:
        put(scr, h - 1, 2, "any key to go back", T("dim"))
    return total, room
