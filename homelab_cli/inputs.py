"""A v3 action's inputs (docs/STANDARD.md, inputs): their types, the
`--name VALUE` flags h9g makes from them, terminal prompts, and the
H9G_IN_<NAME> environment a script gets.

Scripts never parse flags or prompt: h9g checks every value against its type
(or `pattern`) before the script starts, so a value that reaches a script is
one its type allows. A list is one item per line in its variable; a bool is
"1" or "0"; an input with no value and no default is unset.
"""

import ipaddress
import os
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple, Union

TYPES = ("text", "name", "int", "port", "ip", "cidr", "bool", "choice", "list", "ref", "secret", "path")
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
# Names h9g itself uses as flags, or that would read like them.
RESERVED = {"yes", "y", "help", "h", "action", "list", "values", "phase", "target", "row"}
INTERNAL_PREFIX = "--h9g-"           # --h9g-target ID, --h9g-row COL=VALUE, --h9g-phase plan, --h9g-guest ID,
                                     # --h9g-inner PREFIX, --h9g-context PATH (route's, STANDARD.md §7.10),
                                     # --h9g-fresh 1 (run a cached action anyway, §15 cache)
# A context's exec prefix (route.Context.inner): constant words and checked
# row values, shell-quoted: no ; | & $ ` ( ) < > or newlines can be in it.
INNER_RE = re.compile(r"^[A-Za-z0-9_./:=@+' -]*$")
CONTEXT_RE = re.compile(r"^[A-Za-z0-9_.:@/-]+$")

_PATTERNS = {
    "name": re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"),
    "ref": re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@/-]*$"),
    "int": re.compile(r"^-?[0-9]+$"),
}
TRUE = {"1", "true", "yes", "on", "y"}
FALSE = {"0", "false", "no", "off", "n", ""}

Value = Union[str, List[str]]


class InputError(ValueError):
    """A value its type refuses, an unknown flag, a missing required input:
    a usage error (exit 2)."""
    code = 2


@dataclass
class Input:
    name: str
    type: str = "text"
    label: str = ""
    help: str = ""
    required: bool = False
    default: Optional[Value] = None
    default_setting: str = ""        # {"setting": "X"}: X's value, when set
    pattern: str = ""
    choices: List[str] = field(default_factory=list)
    of: str = ""                     # ref: the resource kind it names
    item: str = "text"               # list: the type of each item
    min: Optional[int] = None
    max: Optional[int] = None
    local: str = ""                  # a path on this machine (core playbooks only): read or write (STANDARD.md §7.13)

    @property
    def flag(self) -> str:
        return "--" + self.name

    @property
    def env(self) -> str:
        return "H9G_IN_" + self.name.upper().replace("-", "_")

    @property
    def title(self) -> str:
        return self.label or self.name.replace("-", " ").replace("_", " ")

    @property
    def secret(self) -> bool:
        return self.type == "secret"

    def placeholder(self) -> str:
        if self.type == "choice":
            return "|".join(self.choices)
        if self.type == "ref":
            return (self.of or "id").upper()
        if self.type == "list":
            return (self.item if self.item != "text" else "item").upper()
        return {"text": "TEXT", "secret": "SECRET"}.get(self.type, self.type.upper())


def from_json(raw: dict) -> Input:
    """An Input from its manifest entry (manifest.py has already checked its shape)."""
    d = raw.get("default")
    setting = ""
    if isinstance(d, dict):
        setting, d = str(d.get("setting", "")), None
    elif isinstance(d, bool):
        d = "1" if d else "0"
    elif isinstance(d, (int, float)):
        d = str(d)
    return Input(name=raw["name"], type=raw.get("type", "text"), label=raw.get("label", ""),
                 help=raw.get("help", ""), required=bool(raw.get("required", False)), default=d,
                 default_setting=setting, pattern=raw.get("pattern", ""),
                 choices=[str(c) for c in raw.get("choices", [])], of=raw.get("of", ""),
                 item=raw.get("item", "text"), min=raw.get("min"), max=raw.get("max"),
                 local=str(raw.get("local", "") or ""))


# ------------------------------------------------------------------ checking

def check_one(inp: Input, value: str, kind: Optional[str] = None) -> str:
    """`value` as its type keeps it, or InputError naming the flag."""
    kind = kind or inp.type
    v = value.strip() if kind not in ("text", "secret") else value
    bad = f"{inp.flag}: "
    if "\n" in v or "\r" in v or "\0" in v:
        raise InputError(bad + "one line only")
    if kind in ("text", "secret"):
        pass
    elif kind in _PATTERNS:
        if not _PATTERNS[kind].match(v):
            what = {"name": "a name (letters, digits, _ . -)", "ref": "an id",
                    "int": "a whole number"}[kind]
            raise InputError(bad + f"must be {what}: {value!r}")
        if kind == "int":
            n = int(v)
            if inp.min is not None and n < inp.min:
                raise InputError(bad + f"at least {inp.min}: {v}")
            if inp.max is not None and n > inp.max:
                raise InputError(bad + f"at most {inp.max}: {v}")
            v = str(n)
    elif kind == "port":
        if not v.isdigit() or not 1 <= int(v) <= 65535:
            raise InputError(bad + f"must be a port (1-65535): {value!r}")
        v = str(int(v))
    elif kind == "ip":
        try:
            v = str(ipaddress.ip_address(v))
        except ValueError:
            raise InputError(bad + f"must be an IP address: {value!r}")
    elif kind == "cidr":
        try:
            ipaddress.ip_network(v, strict=False)
        except ValueError:
            raise InputError(bad + f"must be a network like 192.0.2.0/24: {value!r}")
        if "/" not in v:
            raise InputError(bad + f"must be a network like 192.0.2.0/24: {value!r}")
    elif kind == "bool":
        low = v.lower()
        if low not in TRUE | FALSE:
            raise InputError(bad + f"must be yes or no: {value!r}")
        v = "1" if low in TRUE else "0"
    elif kind == "choice":
        if v not in inp.choices:
            raise InputError(bad + f"must be one of {', '.join(inp.choices)}: {value!r}")
    elif kind == "path":
        if inp.local and v.startswith("~"):          # this machine's: ~/ is your home
            v = os.path.expanduser(v)
        if not v.startswith("/") or ".." in v.split("/") or re.search(r"[^A-Za-z0-9_./ +@:-]", v):
            raise InputError(bad + f"must be an absolute path without quotes or '..': {value!r}")
    if inp.pattern and kind not in ("bool", "choice") and v != "" and not re.fullmatch(inp.pattern, v):
        raise InputError(bad + f"doesn't match {inp.pattern}: {value!r}")
    return v


def check(inp: Input, value: Value) -> Value:
    if inp.type == "list":
        items = value if isinstance(value, list) else [value]
        return [check_one(inp, i, inp.item) for i in items if i != ""]
    if isinstance(value, list):
        raise InputError(f"{inp.flag}: give it once")
    if value.strip() == "" and inp.type not in ("text", "secret", "bool"):
        return ""                                   # given empty: cleared (an edit), or missing if required
    return check_one(inp, value)


# ------------------------------------------------------------------ flags

def parse_args(inputs: List[Input], args: List[str]) -> Tuple[Dict[str, Value], Dict[str, object]]:
    """`--name VALUE` words -> (values by input name, h9g's own: yes, help,
    target, rows, phase). A list input is given once per item (`--x ''`
    alone: an empty list); a bool is `--x`, `--no-x` or `--x=yes|no`.
    Values are checked (check); anything else is an InputError."""
    by = {i.name: i for i in inputs}
    values: Dict[str, Value] = {}
    own: Dict[str, object] = {"yes": False, "help": False, "target": "", "rows": {}, "phase": "", "guest": "",
                              "inner": "", "inner_tty": "", "context": "", "fresh": False}
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--yes", "-y"):
            own["yes"] = True
        elif a in ("--help", "-h"):
            own["help"] = True
        elif a.startswith(INTERNAL_PREFIX):
            key, eq, val = a[len(INTERNAL_PREFIX):].partition("=")
            if not eq:
                if i + 1 >= len(args):
                    raise InputError(f"{a} needs a value")
                i += 1
                val = args[i]
            if key == "target":
                own["target"] = val
            elif key == "row":
                col, _, cell = val.partition("=")
                if not re.match(r"^[A-Za-z][A-Za-z0-9_-]*$", col):
                    raise InputError(f"{a}: COLUMN=VALUE")
                own["rows"][col] = cell                      # type: ignore[index]
            elif key == "guest":
                if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", val):
                    raise InputError(f"{a}: not a guest id: {val}")
                own["guest"] = val
            elif key == "inner":
                if not INNER_RE.match(val):
                    raise InputError(f"{a}: not a context prefix")
                own["inner"] = val
            elif key == "inner-tty":
                if not INNER_RE.match(val):
                    raise InputError(f"{a}: not a context prefix")
                own["inner_tty"] = val
            elif key == "context":
                if not CONTEXT_RE.match(val):
                    raise InputError(f"{a}: not a context path: {val}")
                own["context"] = val
            elif key == "phase" and val == "plan":
                own["phase"] = "plan"
            elif key == "fresh" and val == "1":            # a cached action runs anyway (runner, actcache.py)
                own["fresh"] = True
            else:
                raise InputError(f"unknown argument: {a}")
        elif a.startswith("--"):
            name, eq, val = a[2:].partition("=")
            inp = by.get(name)
            if inp is None and name.startswith("no-") and by.get(name[3:]) and by[name[3:]].type == "bool" and not eq:
                values[name[3:]] = "0"
            elif inp is None:
                raise InputError(f"unknown argument: {a} (try --help)")
            elif inp.type == "bool" and not eq:
                values[name] = "1"
            else:
                if not eq:
                    if i + 1 >= len(args):
                        raise InputError(f"{a} needs a value")
                    i += 1
                    val = args[i]
                if inp.type == "list":
                    values.setdefault(name, [])
                    if val != "":
                        values[name].append(check_one(inp, val, inp.item))   # type: ignore[union-attr]
                else:
                    if name in values:
                        raise InputError(f"{a}: given twice")
                    values[name] = check(inp, val)
        else:
            raise InputError(f"unexpected '{a}' (inputs are --flags; try --help)")
        i += 1
    return values, own


def with_defaults(inputs: List[Input], given: Dict[str, Value], settings: Dict[str, str]) -> Dict[str, Value]:
    """given, plus each missing input's default (its setting's value, when
    set and allowed by its type)."""
    out = dict(given)
    for inp in inputs:
        if inp.name in out:
            continue
        d: Optional[Value] = None
        if inp.default_setting and settings.get(inp.default_setting, "") != "":
            d = settings[inp.default_setting]
        elif inp.default is not None:
            d = inp.default
        if d is not None:
            try:
                out[inp.name] = check(inp, d)
            except InputError:
                pass                                     # a bad setting counts as no default
    return out


def missing(inputs: List[Input], values: Dict[str, Value]) -> List[Input]:
    return [i for i in inputs if i.required and values.get(i.name) in (None, "", [])]


def to_env(inputs: List[Input], values: Dict[str, Value]) -> Dict[str, str]:
    out = {}
    for inp in inputs:
        if inp.name in values:
            v = values[inp.name]
            out[inp.env] = "\n".join(v) if isinstance(v, list) else v
    return out


def flags_text(inputs: List[Input], changes: bool) -> str:
    """The flags in today's @flags form (`[--driver a|b] [--x N]... [--yes]`),
    for help and the live view's forms while both formats live together."""
    parts = []
    for inp in inputs:
        if inp.type == "bool":
            parts.append(f"[{inp.flag}]")
        elif inp.type == "list":
            parts.append(f"[{inp.flag} {inp.placeholder()}]...")
        else:
            parts.append(f"[{inp.flag} {inp.placeholder()}]")
    if changes:
        parts.append("[--yes]")
    return " ".join(parts)


def to_args(inputs: List[Input], values: Dict[str, Value]) -> List[str]:
    out: List[str] = []
    by = {i.name: i for i in inputs}
    for name, v in values.items():
        inp = by.get(name)
        if inp is None:
            continue
        if isinstance(v, list):
            for item in v:
                out += [inp.flag, item]
        elif inp.type == "bool":
            out.append(inp.flag if v == "1" else f"--no-{name}")
        else:
            out += [inp.flag, v]
    return out


# ------------------------------------------------------------------ prompts

def prompt(inputs: List[Input], values: Dict[str, Value],
           read: Callable[[str], str] = input, read_hidden: Optional[Callable[[str], str]] = None,
           choices_of: Optional[Callable[[Input], List[str]]] = None,
           say: Callable[[str], None] = print) -> Dict[str, Value]:
    """Ask in the terminal for each required input that has no value yet: a
    choice (or a ref with known choices) by number or name, anything else
    typed and checked again until its type takes it. Empty answers to a
    required question repeat it; EOF is an InputError."""
    import getpass
    read_hidden = read_hidden or getpass.getpass
    out = dict(values)
    for inp in missing(inputs, out):
        options = inp.choices if inp.type == "choice" else (choices_of(inp) if choices_of and inp.type == "ref" else [])
        if options:
            say(f"{inp.title}:" + (f" ({inp.help})" if inp.help else ""))
            for n, o in enumerate(options, 1):
                say(f"  {n}) {o}")
        while True:
            q = f"{inp.title}" + (f" [{inp.placeholder()}]" if not options else "") + ": "
            try:
                ans = (read_hidden if inp.secret else read)(q)
            except EOFError:
                raise InputError(f"{inp.flag} is required")
            ans = ans.strip() if not inp.secret else ans
            if options and ans.isdigit() and 1 <= int(ans) <= len(options):
                ans = options[int(ans) - 1]
            if ans == "":
                say(f"  {inp.title} is required")
                continue
            try:
                out[inp.name] = check(inp, [s for s in ans.split(",")] if inp.type == "list" else ans)
                break
            except InputError as exc:
                say(f"  {exc}")
    return out
