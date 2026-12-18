"""The shared part of h9g's edit plans (docs/STANDARD.md §7.8): Spec,
Plan, sizes, quoting and the command line (run()). The plans themselves are
the packs': each pack's module imports this one and calls run() with its
kinds (the docker pack's lib/dkedit.py: containers, compose files, Unraid
templates, networks, volumes, images; the proxmox pack's lib/pveedit.py:
containers and VMs; the unraid pack's lib/vmedit.py: libvirt VMs), and the
pack's lib/ points EDIT_PY at it for lib/edit.sh.

A playbook fetches what something is now (docker inspect, a Proxmox config,
a libvirt domain...) into local files and asks the module, which only reads
those files and writes a plan:

  MODULE values KIND [inputs]                  -> field and value rows (§9)
  MODULE plan KIND --want F --script S [inputs] -> the plan on stdout, the
                                                  remote sh script in S

`--want` holds the requested fields, one `flag<TAB>value` line each; a list
flag has one line per item and a lone empty item means an empty list. Fields
that aren't given keep what they are, and given fields equal to what is there
change nothing. Exit 0: a plan; 3: nothing to change (the reason on stdout);
2: refused or a bad value (the reason on stderr, naming the --flag).

Everything that reaches the remote script is shell-quoted here; free-form
values (commands, environment values, labels) are never pasted unquoted.
Python 3.9+, standard library only: it runs wherever the playbooks run.
"""

import argparse
import difflib
import json
import re
import shlex
import sys
import xml.etree.ElementTree as ET
from typing import Callable, Dict, List, Optional, Tuple

NOTHING = 3
CTRL = re.compile(r"[\x00-\x1f\x7f]")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]*$")


class Refused(Exception):
    """A value or a change this can't do: exit 2 with the message."""


def q(s) -> str:
    return shlex.quote(str(s))


# ------------------------------------------------------------------ input


def read_want(path: Optional[str]) -> Dict[str, List[str]]:
    want: Dict[str, List[str]] = {}
    if not path:
        return want
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line:
                continue
            flag, _, value = line.partition("\t")
            if CTRL.search(value):
                raise Refused(f"--{flag}: control characters aren't allowed")
            want.setdefault(flag, []).append(value)
    return want


def read(path: Optional[str], default: str = "") -> str:
    if not path:
        return default
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def read_json(path: Optional[str], default=None):
    text = read(path).strip()
    if not text:
        return default
    data = json.loads(text)
    return data


UNITS = {"": 1, "b": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3, "t": 1024 ** 4}


def parse_size(s: str, flag: str) -> int:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([kmgt]?)(?:i?b)?", s.strip().lower())
    if not m:
        raise Refused(f"--{flag} must be a size like 512m or 2g: {s}")
    return int(float(m.group(1)) * UNITS[m.group(2)])


def fmt_size(n: int) -> str:
    if n <= 0:
        return ""
    for unit, size in (("t", 1024 ** 4), ("g", 1024 ** 3), ("m", 1024 ** 2), ("k", 1024)):
        if n % size == 0:
            return f"{n // size}{unit}"
    return str(n)


def fmt_num(x: float) -> str:
    return ("%g" % x) if x else ""


def yesno(v) -> str:
    return "yes" if v else "no"


def parse_yesno(s: str, flag: str) -> bool:
    if s in ("yes", "true", "1", "on"):
        return True
    if s in ("no", "false", "0", "off"):
        return False
    raise Refused(f"--{flag} must be yes or no: {s}")


# ------------------------------------------------------------------ fields

class Spec:
    """An object's editable fields: (flag, "one"|"list") in form order, and
    each field's current value (a string, or a list of strings)."""

    def __init__(self, fields: List[Tuple[str, str]], now: Dict[str, object], notes: List[str] = (),
                 options: List[str] = ()):
        self.fields, self.now, self.notes, self.options = fields, now, list(notes), list(options)

    def kind(self, flag: str) -> str:
        return dict(self.fields).get(flag, "")

    def values(self) -> str:
        out = [f"field\t{f}\t{k}" for f, k in self.fields] + [f"option\t{o}" for o in self.options]
        for f, k in self.fields:
            v = self.now.get(f, [] if k == "list" else "")
            for item in (v if k == "list" else [v]):
                out.append(f"value\t{f}\t{item}")
        out += [f"note\t{n}" for n in self.notes]
        return "\n".join(out)

    def wanted(self, want: Dict[str, List[str]], same=None) -> Dict[str, object]:
        """The fields asked for that differ from now. `same(flag, a, b)`
        compares scalars (sizes, numbers) when plain equality isn't enough."""
        unknown = [f for f in want if f not in dict(self.fields)]
        if unknown:
            raise Refused(f"--{unknown[0]} isn't a setting this has ({', '.join('--' + f for f, _ in self.fields)})")
        out: Dict[str, object] = {}
        for f, k in self.fields:
            if f not in want:
                continue
            if k == "list":
                new = [v.strip() for v in want[f] if v.strip()]
                if sorted(new) != sorted(self.now.get(f, [])):
                    out[f] = new
            else:
                new = want[f][-1].strip()
                old = str(self.now.get(f, ""))
                if new != old and not (same and new and old and same(f, new, old)):
                    out[f] = new
        return out


def describe_change(flag: str, old, new) -> str:
    if isinstance(new, list):
        old = old or []
        add = [x for x in new if x not in old]
        rm = [x for x in old if x not in new]
        parts = [f"+ {x}" for x in add] + [f"- {x}" for x in rm]
        return f"{flag}: " + (", ".join(parts) if parts else "(order)")
    return f"{flag}: {old or '(none)'} -> {new or '(none)'}"


def same_ct(flag: str, a: str, b: str) -> bool:
    try:
        if flag == "memory":
            return parse_size(a, flag) == parse_size(b, flag)
        if flag == "cpus":
            return float(a) == float(b)
    except (Refused, ValueError):
        return False
    return False


class Plan:
    """What an edit will do: the changes, notes, file diffs and the commands
    shown, and the remote script that does it."""

    HEAD = ("say() { printf '    %s\\n' \"$*\"; }\n"
            "fail() { printf '    ! %s\\n' \"$*\" >&2; exit 1; }\n")

    def __init__(self):
        self.changes: List[str] = []
        self.notes: List[str] = []
        self.files: List[Tuple[str, str, str]] = []
        self.shown: List[str] = []
        self.script: List[str] = []
        self.how = ""

    def change(self, flag, old, new) -> None:
        self.changes.append(describe_change(flag, old, new))

    def run(self, cmd: str, on_fail: str = "", show: bool = True) -> None:
        """A step: shown in the plan, and in the script; a failing step runs
        on_fail (sh code that ends with fail ...)."""
        if show:
            self.shown.append(re.sub(r" >/dev/null( 2>&1)?", "", cmd))
        self.script.append(f"{cmd} || {{ {on_fail or 'fail ' + q('failed: ' + cmd[:60])}; }}")

    def raw(self, code: str) -> None:
        self.script.append(code)

    def write_file(self, path: str, old: str, new: str, validate: str = "", what: str = "") -> None:
        """Replace a remote file: write it next to the old one, validate it,
        keep the old one as .homelab-bak, then move it in place."""
        self.files.append((path, old, new))
        tmp = path + ".homelab-new"
        mark = "HOMELAB_EOF_7f3a"
        while mark in new:
            mark += "x"
        self.script.append(f"cat > {q(tmp)} <<'{mark}'\n{new}{'' if new.endswith(chr(10)) else chr(10)}{mark}")
        if validate:
            self.script.append(f"{validate.replace('{}', q(tmp))} || {{ rm -f {q(tmp)}; fail {q((what or path) + ' was rejected (above): nothing changed')}; }}")
        self.script.append(f"{{ [ ! -f {q(path)} ] || cp -p {q(path)} {q(path + '.homelab-bak')}; }} && mv {q(tmp)} {q(path)} "
                           f"|| fail {q('could not write ' + path)}")
        self.shown.append(f"write {path} (the old one kept as {path}.homelab-bak)")

    def emit(self, script_path: str, title: str = "") -> None:
        out = []
        out.append("Changes:")
        out += [f"  {c}" for c in self.changes]
        if self.how:
            out.append(self.how)
        out += [f"  ! {n}" for n in self.notes]
        for path, old, new in self.files:
            out.append(f"Changes to {path}:")
            diff = list(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=1))[2:]
            out += [f"  {d}" for d in diff] or ["  (only whitespace)"]
        out.append("Commands:")
        out += [f"  {c}" for c in self.shown]
        print("\n".join(out))
        with open(script_path, "w", encoding="utf-8") as fh:
            fh.write(self.HEAD + "\n".join(self.script) + "\nexit 0\n")


# ------------------------------------------------------------------ main

def parser(prog: str, kinds, options: Dict[str, dict]) -> argparse.ArgumentParser:
    """`values|plan|rollback KIND --want F --script S`, plus the module's own
    options (`{"--inspect": {}, "--drop": {"action": "store_true"}}`)."""
    p = argparse.ArgumentParser(prog=prog)
    p.add_argument("mode", choices=["values", "plan", "rollback"])
    p.add_argument("kind", choices=list(kinds))
    p.add_argument("--want")
    p.add_argument("--script", default="/dev/null")
    for flag, kw in options.items():
        p.add_argument(flag, **kw)
    return p


def run(argv: List[str], handlers: Dict[str, Callable], options: Optional[Dict[str, dict]] = None,
        rollback: Optional[Callable] = None, prog: str = "edit.py", errors: Tuple[type, ...] = ()) -> int:
    """The command line: `values|plan KIND ...` runs handlers[KIND](args,
    want); `rollback KIND ...` runs rollback(args) where there is one. Exit 0
    a plan, 3 nothing to change, 2 refused (the reason on stderr), 1 when
    what is there now can't be read."""
    args = parser(prog, handlers, options or {}).parse_args(argv)
    try:
        want = read_want(args.want)
        if args.mode == "rollback":
            if rollback is None:
                raise Refused(f"a {args.kind} has no rollback")
            return rollback(args)
        return handlers[args.kind](args, want)
    except Refused as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (ValueError, KeyError, ET.ParseError) + tuple(errors) as exc:
        print(f"can't read what is there now: {exc}", file=sys.stderr)
        return 1
