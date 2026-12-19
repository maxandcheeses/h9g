"""Light syntax colouring for the live view's view pane (`y`, STANDARD.md
§5.2 rule 14): keys, strings, numbers and comments, one line at a time (a
comment or string that spans lines isn't followed). An action's `lang`
picks the rules: json, yaml, ini, xml, sh; text (or none) colours nothing.

spans(lang, line) -> [(start, end, part)] with part one of PARTS, in order
and never overlapping. Nothing here draws: uipane.TextPane maps the parts to
the theme's slots (PART_SLOT).
"""

import re
from typing import List, Tuple

LANGS = ("json", "yaml", "ini", "xml", "sh", "text")
PARTS = ("key", "string", "number", "comment", "tag")
PART_SLOT = {"key": "label", "string": "ok", "number": "warn", "comment": "dim", "tag": "key"}

_STR = r'"(?:\\.|[^"\\])*"'
_SQ = r"'[^']*'"
_NUM = r"(?<![\w.])-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?![\w.])"
_WORDS = r"\b(?:true|false|null|yes|no|on|off)\b"

# Each language: (regex, part) in priority order; the first that matches at a
# position wins. A pattern with a group colours only the group.
RULES = {
    "json": [(rf"({_STR})\s*:", "key"), (_STR, "string"), (_NUM, "number"), (r"\b(?:true|false|null)\b", "number")],
    "yaml": [(r"(?:^|(?<=\s))#.*$", "comment"), (r"^\s*(?:-\s+)?([^\s#:'\"][^:#]*?)\s*:(?=\s|$)", "key"),
             (_STR, "string"), (_SQ, "string"), (_NUM, "number"), (_WORDS, "number")],
    "ini": [(r"^\s*[#;].*$", "comment"), (r"^\s*(\[[^\]]*\])", "tag"), (r"^\s*([\w.\-]+)\s*[:=]", "key"),
            (_STR, "string"), (_NUM, "number")],
    "xml": [(r"<!--.*?(?:-->|$)", "comment"), (r"</?[\w:.\-]+|/?>|<\?[\w:.\-]*|\?>", "tag"),
            (r"([\w:.\-]+)(?==)", "key"), (_STR, "string"), (_SQ, "string")],
    "sh": [(r"(?:^|(?<=\s))#.*$", "comment"), (_STR, "string"), (_SQ, "string"),
           (r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?", "key"), (_NUM, "number")],
}
_COMPILED = {lang: [(re.compile(rx), part) for rx, part in rules] for lang, rules in RULES.items()}


def spans(lang: str, line: str) -> List[Tuple[int, int, str]]:
    """Where line's keys, strings, numbers, comments and tags are."""
    rules = _COMPILED.get(lang or "")
    if not rules or not line:
        return []
    out: List[Tuple[int, int, str]] = []
    at = 0
    while at < len(line):
        best = None
        for rx, part in rules:
            m = rx.search(line, at)
            if m is None:
                continue
            start, end = (m.start(1), m.end(1)) if m.re.groups else (m.start(), m.end())
            if end <= start or start < at:
                continue
            if best is None or m.start() < best[0]:
                best = (m.start(), start, end, part)
        if best is None:
            break
        _, start, end, part = best
        out.append((start, end, part))
        at = max(end, at + 1)
    return out
