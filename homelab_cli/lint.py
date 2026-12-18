"""Check playbooks against docs/STANDARD.md: `python3 -m homelab_cli.lint`
[PATH...] [--pack NAME] [--strict] [-o text|json].

Static only: files are read, never run, so linting a pack nobody has reviewed
yet is safe. Each finding has a level (error or warning) and a code. A file
can accept a finding with a comment naming the code and a reason:

    # homelab-lint: allow int-trap (Ctrl-C must reach the remote command)

Without --strict only errors make the exit status 1.
"""

import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from typing import Dict, Iterable, List, Optional, Tuple

from . import discovery, hosts as H, manifest, packs
from .discovery import MANIFEST_FILE

KINDS = ("shell", "command", "debug", "guests", "actions", "stack", "create", "chain", "script")
DRAFT_KINDS = ("snapshot", "backup", "update")
KNOWN_KEYS = {"name", "description", "usage", "flags", "tags", "order",
              "interrupt", "args", "aliases", "guests", "kind", "hidden", "asks", "terminal", "values",
              "results", "secrets", "settings", "mounts"}
GROUP_KEYS = {"name", "description", "tags", "order", "kind", "hidden", "default", "aliases"}
# The guest verbs' playbooks in a platform's guests group (route.POWER, guest_edit_call).
GUEST_FILES = ("list", "describe", "logs", "shell", "start", "stop", "force-stop", "restart",
               "force-restart", "stop-start", "edit")     # raw and rollback (edit --raw/--rollback) are optional
KNOWN_MOUNTS = {"ssh", "kube"}     # config/runtime.json's mounts and the example's extra_mounts
# Settings lib/ helpers read by name: a pack playbook calling one needs them in @settings.
LIB_READS = {"dk_target": ("DOCKER_SSH_PORT", "DOCKER_SSH_USER"),
             "dk_stacks_dir": ("UNRAID_STACKS_DIR", "DOCKER_STACKS_DIR", "PVE_CT_STACKS_DIR")}
# Settings read by a name built at run time: (pattern, the setting's name).
INDIRECT_READS = ((re.compile(r"\bpve_setting\s+([A-Z][A-Z0-9_]*)"), "PVE_{}"),)
SETTING_RE = re.compile(r"\$\{?([A-Z][A-Z0-9_]*)")
GUEST_KINDS = ("ct", "vm", "docker")
BOOL_VALUES = {"1", "0", "true", "false", "yes", "no", "on", "off"}
# A core playbook with one of these file names has a fixed role (host commands
# and the live view rely on it), so its @kind must match.
GROUP_KINDS = ("debug", "guests", "actions", "stack", "create")   # only a group (a folder) has these
RESERVED = {"shell": "shell", "command": "command", "debug": "debug", "guests": "guests"}
# Reserved names only the core's linux/ has: a pack's would never run (route.CORE_ONLY).
CORE_ONLY = ("shell", "command")
ARG_TOKEN = re.compile(r"^(\[[^\[\]<>]+\]|<[^\[\]<>]+>|[^\[\]<>]+)$")
ALT_WORD = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*(\.\.\.)?$")
ALLOW_RE = re.compile(r"homelab-lint:\s*allow\s+([a-z0-9,-]+)")
INT_TRAP = re.compile(r"^\s*trap\s+.*\bINT\b")
USAGE_EXIT = re.compile(r"\$\{[0-9]:\?|\bdie \"unknown (argument|option|action)")
SOURCES_COMMON = re.compile(r"^\s*(source|\.)\s+.*common\.sh", re.M)
HELP_RANGE = re.compile(r"sed -n '(\d+),(\d+)p' \"\$0\"")
DEBUG_WRITES = re.compile(
    r"systemctl\s+(start|stop|restart|reload|enable|disable)\b|\breboot\b|\bshutdown\s+-|"
    r"\brm\s+-|mount\s+-o\s+remount|\bumount\b|\bhdparm\b|smartctl\s+-t\b|"
    r"\bpct\s+(start|stop|shutdown|reboot)|\bqm\s+(start|stop|shutdown|reboot|reset)|"
    r"docker\s+(start|stop|restart|kill|rm)\b")


@dataclass
class Finding:
    path: str
    line: int
    level: str      # error | warning
    code: str
    message: str


class Target:
    """One file to lint. `core` is true for this repo's playbooks/. `books` is
    the playbooks folder it is in (its page and group come from its path
    there); `env` a pack's manifest settings (None for the core)."""

    def __init__(self, path: str, rel: str, core: bool, books: Optional[str] = None,
                 env: Optional[List[str]] = None):
        self.path, self.rel, self.core, self.books, self.env = path, rel, core, books, env
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                self.text = fh.read()
        except OSError:
            self.text = ""
        self.lines = self.text.splitlines()
        self.meta = discovery.parse_metadata(path)
        self.allowed = set()
        for m in ALLOW_RE.finditer(self.text):
            self.allowed.update(c for c in m.group(1).split(",") if c)
        inside = os.path.relpath(path, books).replace(os.sep, "/").split("/") if books else []
        if not inside or inside[0] == "..":
            inside = [os.path.basename(os.path.dirname(path)), os.path.basename(path)]
        self.parts = inside
        # A group's action: its _group header and shared _lib.sh count as its own text.
        self.group_meta: Dict[str, str] = {}
        self.lib = ""
        if self.group:
            folder = os.path.dirname(path)
            self.group_meta = discovery.parse_metadata(os.path.join(folder, discovery.GROUP_FILE))
            lib = os.path.join(folder, "_lib.sh")
            if os.path.exists(lib):
                with open(lib, encoding="utf-8", errors="replace") as fh:
                    self.lib = fh.read()
            if "kind" not in self.meta and self.group_meta.get("kind"):
                self.meta["kind"] = self.group_meta["kind"]
                self.kind_inherited = True
        self.full = self.text + "\n" + self.lib
        # ...and the lib/*.sh it sources, for what a helper does for it (--help, the INT trap).
        libdir = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "lib")
        seen = []
        for name in re.findall(r"(?:\$\{?LIB\}?|\$\{?HOMELAB_LIB\}?)/([a-z]+\.sh)", self.full):
            # common.sh only mentions --help (show_help): a flag loop must still handle it.
            if name not in seen and name != "common.sh" and os.path.exists(os.path.join(libdir, name)):
                seen.append(name)
        sourced = []
        for name in seen:
            with open(os.path.join(libdir, name), encoding="utf-8", errors="replace") as fh:
                sourced.append(fh.read())
        self.with_libs = "\n".join([self.full] + sourced)

    kind_inherited = False

    @property
    def page(self) -> str:
        """The page it is on: the first folder in its playbooks folder."""
        return self.parts[0] if len(self.parts) > 1 else ""

    @property
    def group(self) -> str:
        """The group it is an action of (page/group/action), or ""."""
        return self.parts[1] if len(self.parts) == 3 else ""

    @property
    def read_only(self) -> bool:
        return not re.search(r"--yes\b", self.meta.get("flags", ""))

    @property
    def stem(self) -> str:
        return os.path.splitext(os.path.basename(self.rel))[0]

    def key_line(self, key: str) -> int:
        for i, line in enumerate(self.lines[:discovery.HEADER_LINES], 1):
            m = discovery.META_RE.match(line)
            if m and m.group(1).lower() == key:
                return i
        return 1

    def code_lines(self) -> Iterable[Tuple[int, str]]:
        """Lines that aren't comments (a good enough cut for shell and python)."""
        for i, line in enumerate(self.lines, 1):
            s = line.lstrip()
            if s and not s.startswith("#"):
                yield i, line

    def is_shell(self) -> bool:
        first = self.lines[0] if self.lines else ""
        return first.startswith("#!") and re.search(r"\b(ba)?sh\b", first) is not None

    def kind(self) -> str:
        k = self.meta.get("kind", "").strip()
        if k:
            return k
        if self.stem in RESERVED:
            return RESERVED[self.stem]
        return "script"


class Linter:
    def __init__(self):
        self.findings: List[Finding] = []

    def add(self, t: Optional[Target], line: int, level: str, code: str, message: str,
            path: str = "") -> None:
        if t is not None and code in t.allowed:
            return
        self.findings.append(Finding(t.rel if t else path, line, level, code, message))

    def err(self, t, line, code, message):
        self.add(t, line, "error", code, message)

    def warn(self, t, line, code, message):
        self.add(t, line, "warning", code, message)

    # -------------------------------------------------------------- per file

    def check(self, t: Target) -> None:
        m = t.meta
        if not os.access(t.path, os.X_OK):
            self.warn(t, 1, "not-executable", "not executable, so it never runs (chmod +x it)")
        if not t.lines or not t.lines[0].startswith("#!"):
            self.err(t, 1, "no-shebang", "first line must be a #! line")
        for key in ("name", "description"):
            if not m.get(key):
                self.err(t, 1, f"missing-{key}", f"no @{key}: header")
        for key in sorted(set(m) - KNOWN_KEYS):
            self.warn(t, t.key_line(key), "unknown-key",
                      f"@{key}: is not a standard header key (typo?)")
        if "hidden" in m and m["hidden"].strip().lower() not in BOOL_VALUES:
            self.err(t, t.key_line("hidden"), "bad-hidden", "@hidden: must be true or false")
        if "order" in m and not m["order"].strip().lstrip("-").isdigit():
            self.err(t, t.key_line("order"), "bad-order", "@order: must be an integer")
        if "interrupt" in m and m["interrupt"].strip() != "passthrough":
            self.err(t, t.key_line("interrupt"), "bad-interrupt", "@interrupt: must be passthrough")
        if "guests" in m:
            kinds = [k.strip() for k in m["guests"].split(",")]
            if not all(k in GUEST_KINDS for k in kinds):
                self.err(t, t.key_line("guests"), "bad-guests",
                         f"@guests: must be one or more of {', '.join(GUEST_KINDS)} (comma-separated)")
            elif not re.search(r"--vmid|--guest", t.full):
                self.err(t, t.key_line("guests"), "guests-flag",
                         "@guests: playbooks take the guest as --vmid ID or --guest NAME")
        if "results" in m:
            keys = [k.strip() for k in m["results"].split(",")]
            if not all(re.match(r"^[a-z][a-z0-9-]*$", k) for k in keys):
                self.err(t, t.key_line("results"), "bad-results",
                         "@results: comma-separated keys (lowercase letters, digits, '-')")
            elif t.is_shell() and not re.search(r"^\s*(result|chain_done)\b|[;&|{]\s*result\s", t.full, re.M):
                self.err(t, t.key_line("results"), "bad-results",
                         "@results: the playbook never reports one (result KEY VALUE, lib/common.sh)")
        if m.get("usage") and m.get("flags"):
            self.warn(t, t.key_line("usage"), "usage-and-flags",
                      "both @usage and @flags: @usage makes the live view leave the screen to ask for raw arguments")
        if "args" in m:
            self._check_args(t)
        if "asks" in m or "terminal" in m or "values" in m or "secrets" in m:
            self._check_asks(t)

        if len(t.parts) > 3:
            self.err(t, 1, "deep-folder", "playbooks go at most one folder below a page: "
                     "page/name or page/group/action")
        if t.group and (t.meta.get("aliases") or t.meta.get("hidden")):
            self.err(t, t.key_line("aliases" if t.meta.get("aliases") else "hidden"), "group-key",
                     "an action's @aliases/@hidden go in its group's _group")
        if not t.core:
            self._check_grants(t)
        kind = t.kind()
        if "kind" not in m:
            self.warn(t, 1, "missing-kind", f"no @kind: header (taken as '{kind}')")
        elif t.group and t.group_meta.get("kind") and m["kind"] != t.group_meta["kind"]:
            self.err(t, t.key_line("kind"), "kind-mismatch",
                     f"@kind: {m['kind']}, but its group {t.group} is {t.group_meta['kind']} (leave it out)")
        elif kind in DRAFT_KINDS:
            self.warn(t, t.key_line("kind"), "draft-kind",
                      f"@kind: {kind} is a draft in docs/STANDARD.md; its rules may change")
        elif kind not in KINDS:
            self.err(t, t.key_line("kind"), "bad-kind",
                     f"@kind: must be one of {', '.join(KINDS + DRAFT_KINDS)}")
        if not t.group and t.stem in RESERVED and kind != RESERVED[t.stem]:
            self.err(t, t.key_line("kind"), "kind-mismatch",
                     f"{t.stem} is a reserved name: its @kind must be {RESERVED[t.stem]}")
        if not t.core and (t.group or t.stem) in CORE_ONLY:
            self.err(t, 1, "pack-reserved",
                     f"{t.stem} is the core's alone (linux/{t.stem}): a pack's would never run")

        if t.is_shell():
            if not SOURCES_COMMON.search(t.full):
                self.warn(t, 1, "no-common", "doesn't source lib/common.sh (Ctrl-C trap, prompts)")
            for i, line in t.code_lines():
                if INT_TRAP.match(line):
                    self.warn(t, i, "int-trap",
                              "overrides the INT trap from lib/common.sh (allow it with a reason)")
                if USAGE_EXIT.search(line):
                    self.warn(t, i, "usage-exit",
                              "usage errors exit 2: use need_value / usage_error from lib/common.sh")
            for m in HELP_RANGE.finditer(t.text):
                a, b = int(m.group(1)), int(m.group(2))
                body = t.lines[a - 1:b]
                if len(body) != b - a + 1 or not all(l.startswith("#") and not discovery.META_RE.match(l)
                                                     for l in body):
                    line = t.text[:m.start()].count("\n") + 1
                    self.warn(t, line, "help-range",
                              f"--help prints lines {a}-{b}, which aren't all help comments (header moved?)")
            if "--help" not in t.with_libs:
                self.warn(t, 1, "no-help", "no -h/--help: it should print help and exit 0")

        # Command names never look like a guest word (kind/name, a VMID).
        for word, line in [(t.stem, 1)] + ([(t.group, 1)] if t.group else []) + [(a.strip(), t.key_line("aliases"))
                                           for a in t.meta.get("aliases", "").split(",") if a.strip()]:
            if not re.match(r"^[a-z][a-z0-9_-]*$", word):
                self.err(t, line, "bad-name", f"'{word}': command names are lowercase letters, digits, - "
                         "and _, starting with a letter (a slash or leading digit is a guest)")

        if t.group:
            self._grouped(t, kind)
        elif kind in GROUP_KINDS:
            self.err(t, t.key_line("kind") or 1, "needs-group",
                     f"@kind: {kind} is a group's kind: make it a folder {t.page}/{t.stem}/ with a _group "
                     "and one playbook per action (§2.1)")
        else:
            getattr(self, "_kind_" + kind.replace("-", "_"), lambda _t: None)(t)

    def _grouped(self, t: Target, kind: str) -> None:
        """Per-file rules for a group's action (the group's own are in check_group)."""
        if kind == "debug":
            if not t.read_only:
                self.err(t, t.key_line("flags"), "debug-writes",
                         "debug playbooks stay read-only: no --yes in @flags")
            for i, line in t.code_lines():
                if DEBUG_WRITES.search(line):
                    self.warn(t, i, "debug-writes",
                              "debug playbooks stay read-only; this looks like it changes state")
        if kind in ("shell", "command"):
            self.err(t, 1, "kind-mismatch", f"a {kind} playbook isn't a group's action")

    def _check_grants(self, t: Target) -> None:
        """A pack playbook gets only the manifest settings its @settings names
        and the mounts its @mounts names (docs/PACKS.md): what it reads, in
        its own text or its group's _lib.sh, must be granted."""
        env = set(t.env or [])
        granted = set(discovery.words(t.meta.get("settings", "")))
        for key in sorted(granted - env):
            self.err(t, t.key_line("settings"), "pack-grant",
                     f"@settings: {key} isn't in the pack's homelab-pack.json env")
        used = set(SETTING_RE.findall(t.full))
        for fn, keys in LIB_READS.items():
            if re.search(r"\b" + fn + r"\b", t.full):
                used |= set(keys)
        for pattern, name in INDIRECT_READS:
            used |= {name.format(m) for m in pattern.findall(t.full)}
        used = {k for k in used if k in env and not k.startswith("TARGET_")}
        for key in sorted(used - granted):
            self.err(t, t.key_line("settings") if "settings" in t.meta else 1, "pack-grant",
                     f"reads {key} but @settings doesn't name it, so it never gets it")
        for name in discovery.words(t.meta.get("mounts", "")):
            if name not in KNOWN_MOUNTS:
                self.warn(t, t.key_line("mounts"), "pack-grant",
                          f"@mounts: '{name}' isn't a mount h9g ships ({', '.join(sorted(KNOWN_MOUNTS))})")

    def check_group(self, folder: str, rel: str, actions: List[Target], core: bool) -> None:
        """A group's own rules: its _group, its @default (a read-only action),
        and what its kind needs (debug: overview; guests: the guest verbs)."""
        head_path = os.path.join(folder, discovery.GROUP_FILE)
        if not os.path.exists(head_path):
            self.add(None, 0, "error", "group-default", f"{rel}: a group needs a _group header "
                     "(@name, @description, @kind, @default)", path=rel)
            return
        head = discovery.parse_metadata(head_path)
        where = rel + "/" + discovery.GROUP_FILE
        for key in ("name", "description", "kind"):
            if not head.get(key):
                self.add(None, 0, "error", f"missing-{key}", f"no @{key}: in the group's _group", path=where)
        for key in sorted(set(head) - GROUP_KEYS):
            self.add(None, 0, "warning", "unknown-key", f"@{key}: isn't a _group key", path=where)
        by_name = {t.stem: t for t in actions}
        name = os.path.basename(folder)
        kind = head.get("kind", "")
        if name in RESERVED and kind != RESERVED[name]:
            self.add(None, 0, "error", "kind-mismatch", f"{name} is a reserved name: its @kind must be "
                     f"{RESERVED[name]}", path=where)
        default = head.get("default", "").strip()
        if not default:
            self.add(None, 0, "error", "group-default", "no @default: (the read-only action it runs "
                     "when no action is named)", path=where)
        elif default not in by_name:
            self.add(None, 0, "error", "group-default", f"@default: {default}: no such action", path=where)
        elif not by_name[default].read_only:
            self.add(None, 0, "error", "group-default", f"@default: {default} changes things (--yes): "
                     "the default must be read-only", path=where)
        if kind == "debug" and default and default != "overview":
            self.add(None, 0, "error", "debug-default", f"the default must be overview, not {default}", path=where)
        if kind == "debug" and "overview" not in by_name:
            self.add(None, 0, "error", "debug-default", "a debug group needs an overview action", path=where)
        if kind == "guests":
            if not discovery.is_true(head.get("hidden", "")):
                self.add(None, 0, "error", "guests-hidden", "guests groups are the backend of the live view "
                         "and guest commands: @hidden: true", path=where)
            for verb in GUEST_FILES:
                if verb not in by_name:
                    self.add(None, 0, "error", "guests-flags", f"guests needs a {verb} action (§7.1)", path=rel)
            lst = by_name.get("list")
            if lst is not None and not all(re.search(re.escape(f) + r"\b", lst.meta.get("flags", ""))
                                           for f in ("--list", "--kind")):
                self.err(lst, lst.key_line("flags"), "guests-flags", "@flags: needs --list and --kind")
            ed = by_name.get("edit")
            if ed is not None and (not discovery.is_true(ed.meta.get("values", ""))
                                   or not re.search(r"--values\b", ed.meta.get("flags", ""))):
                self.err(ed, 1, "guests-edit", "the edit guest verb: @values: true and --values in @flags (§7.8)")
        if kind in ("stack", "create") and not any(re.search(r"--list\b", t.meta.get("flags", ""))
                                                   for t in actions):
            self.add(None, 0, "error", f"{kind}-flags", f"a {kind} group needs an action with --list", path=rel)
        if kind == "create" and not ({"ct", "vm"} & set(by_name)):
            self.add(None, 0, "error", "create-flags", "a create group has a ct or vm action", path=rel)

    def _check_asks(self, t: Target) -> None:
        """@asks / @terminal / @values (the live view's popups, STANDARD.md §5.1):
        known actions and flags only."""
        from . import playform
        if t.group:
            self._check_group_asks(t)
            return
        flags = playform.parse_flags(t.meta.get("flags", ""))
        try:
            asks = playform.parse_asks(t.meta.get("asks", ""))
        except ValueError as exc:
            self.err(t, t.key_line("asks"), "bad-asks", f"@asks: {exc}")
            return
        if set(asks) - {""}:
            self.err(t, t.key_line("asks"), "bad-asks",
                     "@asks: a playbook is one form: a bare flag list (one action per file: a group, §2.1)")
        for name, _ in asks.get("", []):
            if name not in flags:
                self.err(t, t.key_line("asks"), "bad-asks", f"@asks: --{name} isn't in @flags")
        for key in ("values", "terminal"):
            if key in t.meta and t.meta[key].strip().lower() not in BOOL_VALUES:
                self.err(t, t.key_line(key), "bad-asks", f"@{key}: true or false")
        if discovery.is_true(t.meta.get("values", "")) and "values" not in flags:
            self.err(t, t.key_line("values"), "bad-asks", "@values: --values isn't in @flags")
        for name in playform.parse_list(t.meta.get("secrets", "")):
            if name not in flags:
                self.err(t, t.key_line("secrets"), "bad-asks", f"@secrets: --{name} isn't in @flags")

    def _check_group_asks(self, t: Target) -> None:
        """A group's action is one form: @asks is a bare flag list, @values and
        @terminal are true or false."""
        from . import playform
        flags = playform.parse_flags(t.meta.get("flags", ""))
        try:
            asks = playform.parse_asks(t.meta.get("asks", ""))
        except ValueError as exc:
            self.err(t, t.key_line("asks"), "bad-asks", f"@asks: {exc}")
            return
        if set(asks) - {""}:
            self.err(t, t.key_line("asks"), "bad-asks", "@asks: an action is one form: a bare flag list")
        for name, _ in asks.get("", []):
            if name not in flags:
                self.err(t, t.key_line("asks"), "bad-asks", f"@asks: --{name} isn't in @flags")
        for key in ("values", "terminal"):
            if key in t.meta and t.meta[key].strip().lower() not in BOOL_VALUES:
                self.err(t, t.key_line(key), "bad-asks", f"@{key}: true or false in a group's action")
        if discovery.is_true(t.meta.get("values", "")) and "values" not in flags:
            self.err(t, t.key_line("values"), "bad-asks", "@values: --values isn't in @flags")
        for name in playform.parse_list(t.meta.get("secrets", "")):
            if name not in flags:
                self.err(t, t.key_line("secrets"), "bad-asks", f"@secrets: --{name} isn't in @flags")

    def _check_args(self, t: Target) -> None:
        line = t.key_line("args")
        for tok in t.meta["args"].split():
            body = tok.strip("[]<>")
            alts = body.split("|")
            if not ARG_TOKEN.match(tok) or not all(ALT_WORD.match(a) for a in alts):
                self.err(t, line, "bad-args",
                         f"@args: can't read '{tok}' (use [word|WORD], <WORD...> or WORD)")

    # -------------------------------------------------------------- per kind

    def _kind_shell(self, t: Target) -> None:
        if t.meta.get("interrupt", "").strip() != "passthrough":
            self.err(t, 1, "shell-interrupt", "shell playbooks need @interrupt: passthrough")

    def _kind_command(self, t: Target) -> None:
        self._kind_shell(t)

    def _kind_chain(self, t: Target) -> None:
        flags = t.meta.get("flags", "")
        if not re.search(r"\[--then [A-Z]+\]\.\.\.", flags):
            self.err(t, t.key_line("flags"), "chain-flags", "@flags: needs [--then STEP]... (§7.9)")
        if not re.search(r"--yes\b", flags):
            self.err(t, t.key_line("flags"), "chain-flags", "@flags: needs --yes")
        if not re.search(r"^\s*(source|\.)\s+.*chain\.sh", t.text, re.M):
            self.err(t, 1, "chain-flags", "chains source lib/chain.sh and run their steps with chain_step")
        # Steps come from the chain's own playbooks folder: the core's, or its pack's.
        books = t.books or os.path.dirname(os.path.dirname(t.path))
        page = t.page
        for i, line in t.code_lines():
            for m in re.finditer(r"\bchain_step\s+([A-Za-z0-9_/-]+)", line):
                ref = m.group(1)
                cands = [ref] if "/" in ref else [f"{page}/{ref}", f"linux/{ref}"]
                if not any(_playbook_exists(books, c) for c in cands):
                    self.err(t, i, "chain-step", f"chain_step {ref}: no such playbook "
                             + ("in playbooks/" if t.core else "in this pack"))

    # ---------------------------------------------------------- platforms

    def check_platforms(self, targets: List[Target], where: str, books: str = "") -> None:
        """The core's linux/ has what every host gets. A page that is a guest
        platform's (in the core or a pack) has that platform's guests and
        debug. Platform pages themselves come from packs (§10)."""
        by_page: Dict[str, List[str]] = {}
        for t in targets:
            by_page.setdefault(t.page, []).append(t.kind())
        books = books or (targets[0].books if targets and targets[0].books else "")
        v3_pages: Dict[str, List[str]] = {}            # v3 playbooks: the pages (platforms) their `for` names
        for d in sorted(os.listdir(books)) if books and os.path.isdir(books) else []:
            if os.path.isfile(os.path.join(books, d, MANIFEST_FILE)):
                m, _ = manifest.load_dir(os.path.join(books, d))
                if m is not None:
                    kind = m.kind or ("shell" if d == "shell" else "command" if d == "command" else "script")
                    for page in m.platforms:
                        v3_pages.setdefault(H.PAGE.get(page, page), []).append(kind)
        if where == "playbooks":
            linux = by_page.get(H.SHARED_PAGE, []) + v3_pages.get(H.SHARED_PAGE, [])
            for kind in ("shell", "command", "debug"):
                if kind not in linux:
                    self.add(None, 0, "error", "platform-missing",
                             f"playbooks/{H.SHARED_PAGE}/ needs a {kind} playbook (every host gets it)",
                             path=f"playbooks/{H.SHARED_PAGE}")
        for platform in H.GUEST_PLATFORMS:
            page = H.PAGE[platform]
            if page not in by_page:
                continue
            for kind in ("guests", "debug"):
                if kind not in by_page[page] + v3_pages.get(page, []):
                    self.add(None, 0, "error", "platform-missing",
                             f"guest platform {platform} needs a {kind} playbook in {where}/{page}/",
                             path=f"{where}/{page}")


# ------------------------------------------------------------------ targets

def _playbook_exists(books: str, ref: str) -> bool:
    """A playbook `page/name` or `page/group/action` (any extension), or a
    group `page/group`, exists under books."""
    if "/" not in ref:
        return False
    folder, name = os.path.join(books, os.path.dirname(ref)), os.path.basename(ref)
    if os.path.isfile(os.path.join(books, ref, discovery.GROUP_FILE)):
        return True
    if not os.path.isdir(folder):
        return False
    return any(os.path.splitext(f)[0] == name for f in os.listdir(folder) if not f.startswith((".", "_")))


def _walk(base: str, rel_to: str, core: bool, books: Optional[str] = None) -> List[Target]:
    out = []
    for root, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith(("_", "."))
                         and not os.path.isfile(os.path.join(root, d, MANIFEST_FILE)))   # v3: v3_findings
        for f in sorted(files):
            if f.startswith(("_", ".")):
                continue
            path = os.path.join(root, f)
            if not os.access(path, os.X_OK) and not discovery.parse_metadata(path):
                continue    # plain data files, READMEs
            out.append(Target(path, os.path.relpath(path, rel_to).replace(os.sep, "/"), core, books or base))
    return out


def core_targets(root: str, paths: List[str]) -> List[Target]:
    root = os.path.realpath(root)
    books = os.path.join(root, "playbooks")
    if not paths:
        return _walk(books, root, True, books)
    out: List[Target] = []
    for p in paths:
        full = os.path.realpath(p)
        if not os.path.exists(full):
            raise FileNotFoundError(f"no such file or folder: {p}")
        core = os.path.commonpath([full, books]) == books
        rel_to = root if core else os.getcwd()
        if os.path.isdir(full):
            found = _walk(full, rel_to, core, books if core else None)
        else:
            found = [Target(full, os.path.relpath(full, rel_to).replace(os.sep, "/"), core,
                            books if core else None)]
        for t in found:
            if t.rel.startswith("../"):
                t.rel = t.path
        out += found
    return out


def pack_targets(root: str, name: str, path: Optional[str] = None) -> Tuple[List[Target], str]:
    """A pack's playbooks as committed at its checkout's HEAD (read, not run),
    and where they are (packs/<name>/<playbooks_dir>). `path`: a checkout
    elsewhere (packedit's clone, before it is trusted)."""
    found = dict(packs.pack_dirs(root))
    if path is None and name not in found:
        raise FileNotFoundError(f"no pack '{name}' in packs/")
    pack = packs.inspect(root, name, path or found[name])
    if pack.manifest is None:
        raise ValueError(f"pack {name}: {pack.problem}")
    where = f"packs/{name}/{pack.manifest.playbooks_dir}"
    books = os.path.join(pack.path, pack.manifest.playbooks_dir)
    out = []
    v3 = set(packs.v3_folders(pack, pack.manifest.playbooks_dir))
    for rel, full in packs.executables_under(pack, pack.manifest.playbooks_dir):
        if rel.split("/", 1)[0] in v3:
            continue                                   # v3 playbooks: v3_findings
        out.append(Target(full, f"{where}/{rel}", False, books, list(pack.manifest.env)))
    return out, where


def pack_findings(root: str, name: str, path: Optional[str] = None) -> List[Finding]:
    """Every finding for one pack (what `lint --pack NAME` prints)."""
    targets, where = pack_targets(root, name, path)
    linter = Linter()
    for t in targets:
        linter.check(t)
    by_folder: Dict[str, List[Target]] = {}
    for t in targets:
        if t.group:
            by_folder.setdefault(os.path.dirname(t.path), []).append(t)
    for folder, actions in sorted(by_folder.items()):
        linter.check_group(folder, os.path.dirname(actions[0].rel), actions, False)
    linter.check_platforms(targets, where)
    return linter.findings + v3_findings(root, [name], core=False, pack_path=path)[0]


# ------------------------------------------------------------------ v3 manifests

V3_PROMPTS_RE = re.compile(r"^\s*(?:[^#]*[;&|]\s*)?(confirm|choose|ask|read)\b")
V3_PLAN_RE = re.compile(r"h9g_plan|h9g_planning|h9g_nothing|h9g_change|edit3_apply|edit3_rollback|H9G_PHASE")
SETTING_READ_RE = re.compile(r"\$\{?([A-Z][A-Z0-9_]*)")


def _v3_manifests(root: str, pack_names: List[str], core: bool, pack_path: Optional[str] = None):
    """(where, Manifest or None, problems, pack or None, run file texts) for
    each v3 playbook: the core's from disk, a pack's as committed."""
    out = []
    if core:
        books = os.path.join(root, "playbooks")
        for d in sorted(os.listdir(books)) if os.path.isdir(books) else []:
            folder = os.path.join(books, d)
            if os.path.isfile(os.path.join(folder, MANIFEST_FILE)):
                m, probs = manifest.load_dir(folder)
                texts = {}
                for a in (m.actions.values() if m else []):
                    try:
                        with open(a.path, encoding="utf-8", errors="replace") as fh:
                            texts[a.name] = fh.read()
                    except OSError:
                        texts[a.name] = ""
                out.append((f"playbooks/{d}/{MANIFEST_FILE}", m, probs, None, texts))
    found = dict(packs.pack_dirs(root))
    for name in pack_names:
        pack = packs.inspect(root, name, pack_path or found[name])
        if pack.manifest is None:
            continue
        books = pack.manifest.playbooks_dir
        for d in packs.v3_folders(pack, books):
            got, probs = discovery.v3_pack(pack, books, d)
            m = got[0].v3 if got else None
            texts = {a.name: packs.read_committed(pack, f"{books}/{d}/{a.run}") or "" for a in (m.actions.values() if m else [])}
            probs = [p.split(": ", 1)[1] if p.startswith(f"{d}/playbook.json: ") else p for p in probs]
            out.append((f"packs/{name}/{books}/{d}/{MANIFEST_FILE}", m, probs, pack, texts))
    return out


def v3_findings(root: str, pack_names: List[str], core: bool = True,
                pack_path: Optional[str] = None) -> Tuple[List[Finding], int]:
    """Findings for every v3 playbook (and how many there are): the
    manifest's own problems (manifest.py), then what needs all of them or
    the scripts: `on`/`ref` kinds somebody declares, a pack's grants within
    its manifest `env`, scripts that read a pack setting they aren't
    granted, scripts that prompt, a changes action that never plans."""
    every = _v3_manifests(root, pack_names, core, pack_path)
    if pack_names and not core:                   # kinds may come from the core or other packs
        every_kinds = _v3_manifests(root, [n for n, _ in packs.pack_dirs(root) if n not in pack_names], True)
    else:
        every_kinds = []
    kinds = set(manifest.BUILTIN_KINDS) | {"guest"}
    for _, m, _, _, _ in every + every_kinds:
        if m is not None:
            kinds |= set(m.resources)
    out: List[Finding] = []
    for where, m, probs, pack, texts in every:
        for p in probs:
            out.append(Finding(where, 0, "error", "manifest", p))
        if m is None:
            continue
        env = set(pack.manifest.env) if pack is not None else None
        for a in m.actions.values():
            at = f"actions.{a.name}"
            if a.on and a.on not in kinds:
                out.append(Finding(where, 0, "error", "unknown-kind", f"{at}.on: no playbook declares a '{a.on}' resource"))
            for i in a.inputs:
                if i.type == "ref" and i.of not in kinds:
                    out.append(Finding(where, 0, "error", "unknown-kind",
                                       f"{at}.inputs ({i.name}).of: no playbook declares a '{i.of}' resource"))
            if env is not None:
                for s in a.settings:
                    if s not in env:
                        out.append(Finding(where, 0, "error", "pack-grant",
                                           f"{at}: setting {s} isn't in the pack's homelab-pack.json env"))
                text = texts.get(a.name, "")
                for s in sorted({n for n in SETTING_READ_RE.findall(text) if n in env and n not in a.settings
                                 and not n.startswith("TARGET_")}):
                    out.append(Finding(where, 0, "error", "pack-grant",
                                       f"{at}: {a.run} reads {s}, which isn't in its \"settings\""))
            text = texts.get(a.name, "")
            for n, line in enumerate(text.splitlines(), 1):
                m_ = V3_PROMPTS_RE.match(line)
                if m_ and not (m_.group(1) == "read" and "<" in line) \
                        and "# homelab-lint: allow v3-prompt" not in line:     # read <<<"$x" reads data
                    out.append(Finding(where, 0, "error", "v3-prompt",
                                       f"{at}: {a.run}:{n} prompts; a v3 script gets its answers as inputs"))
                    break
            if m.kind in ("shell", "command") and not a.hidden and a.interrupt != "passthrough":
                out.append(Finding(where, 0, "error", "shell-interrupt",
                                   f"{at}: a {m.kind} playbook's action needs \"interrupt\": \"passthrough\""))
            if pack is not None and m.name in CORE_ONLY:
                out.append(Finding(where, 0, "error", "pack-reserved",
                                   f"'{m.name}' is the core's alone: a pack's would never run"))
            if a.changes and not a.terminal and not V3_PLAN_RE.search(text):
                out.append(Finding(where, 0, "warning", "v3-plan",
                                   f"{at}: changes things but {a.run} never plans (h9g_plan in H9G_PHASE=plan)"))
            if a.watch and a.output != "checks":
                pass                                  # manifest.py says so
    return out, len(every)


# ------------------------------------------------------------------ entry point

def run(root: str, paths: List[str], pack: Optional[str], strict: bool, output: str,
        every: bool = False) -> int:
    """Lint the core's playbooks (or `paths`), one pack's (`pack`), or with
    `every` the core's and every pack in packs/."""
    groups: List[Tuple[List[Target], Optional[str]]] = []
    try:
        if pack:
            groups.append(pack_targets(root, pack))
        else:
            groups.append((core_targets(root, paths), None if paths else "playbooks"))
            if every:
                groups += [pack_targets(root, name) for name, _ in packs.pack_dirs(root)]
    except (OSError, ValueError, packs.PackError) as exc:
        print(f"lint: {exc}")
        return 2
    linter = Linter()
    targets: List[Target] = []
    for found, where in groups:
        targets += found
        for t in found:
            linter.check(t)
        by_folder: Dict[str, List[Target]] = {}
        for t in found:
            if t.group:
                by_folder.setdefault(os.path.dirname(t.path), []).append(t)
        for folder, actions in sorted(by_folder.items()):
            rel = os.path.dirname(actions[0].rel)
            linter.check_group(folder, rel, actions, actions[0].core)
        if where:
            linter.check_platforms(found, where, os.path.join(root, "playbooks") if where == "playbooks" else "")
    names = [pack] if pack else ([n for n, _ in packs.pack_dirs(root)] if every else [])
    more, count = v3_findings(root, names, core=not pack and not paths) if (names or not paths) else ([], 0)
    found = linter.findings + more
    targets += [None] * count                                  # type: ignore[list-item]
    errors = sum(f.level == "error" for f in found)
    warnings = len(found) - errors
    if output == "json":
        print(json.dumps({"files": len(targets), "errors": errors, "warnings": warnings,
                          "findings": [asdict(f) for f in found]}, indent=2))
    else:
        for f in found:
            where = f"{f.path}:{f.line}" if f.line else f.path
            print(f"{where}: {f.level} [{f.code}] {f.message}")
        print(f"{len(targets)} file(s): {errors} error(s), {warnings} warning(s)")
    return 1 if errors or (strict and warnings) else 0


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="python3 -m homelab_cli.lint", description="check playbooks against docs/STANDARD.md")
    p.add_argument("paths", nargs="*", help="files or folders (default: every playbook in playbooks/)")
    p.add_argument("--pack", help="lint a pack's playbooks instead (read, never run)")
    p.add_argument("--all", action="store_true", dest="every",
                   help="the core's playbooks and every pack in packs/ (read, never run)")
    p.add_argument("--strict", action="store_true", help="warnings fail too")
    p.add_argument("-o", "--output", choices=["text", "json"], default="text")
    o = p.parse_args(argv)
    root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    return run(root, o.paths, o.pack, o.strict, o.output, o.every)


if __name__ == "__main__":
    sys.exit(main())
