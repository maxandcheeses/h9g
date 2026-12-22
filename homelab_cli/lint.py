"""Check playbooks against docs/STANDARD.md: `python3 -m homelab_cli.lint`
[FOLDER...] [--pack NAME | --all] [--strict] [-o text|json].

Every playbook is a v3 folder with a playbook.json (§15): lint checks each
manifest (manifest.py), then what needs every playbook or the scripts:
kinds somebody declares, a pack's grants, prompts, plans, recipes, debug
staying read-only, the INT trap, and what a platform must have. Static
only: files are read, never run, so linting a pack nobody has reviewed yet
is safe. An executable outside a v3 folder is an error (`old-format`):
nothing would run it. Each finding has a level (error or warning) and a
code; a script can accept one with a comment naming the code and a reason:

    # homelab-lint: allow int-trap (Ctrl-C must reach the remote command)

Without --strict only errors make the exit status 1.
"""

import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from typing import Dict, List, Optional, Tuple

from . import discovery, manifest, packs, recipe
from .discovery import MANIFEST_FILE

# Reserved names only the core has: a pack's would never run (route.CORE_ONLY).
CORE_ONLY = ("shell", "command")
GUEST_VERBS = ("start", "shutdown", "stop", "reboot", "reset", "info")   # §7.1: shell, logs, edit where they exist
API_CALL_RE = re.compile(r"^[^#\n]*\bapi_(get|post|delete|call|header)\b", re.M)   # lib/api.sh (§16)
ALLOW_RE = re.compile(r"homelab-lint:\s*allow\s+([a-z0-9,-]+)")
INT_TRAP = re.compile(r"^\s*trap\s+.*\bINT\b")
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


# ------------------------------------------------------------------ old format

def _stray(base: str, rel_to: str) -> List[str]:
    """Executables under a playbooks folder that no v3 folder holds: the old
    format (one script with @headers, or a _group folder), never run now."""
    out = []
    for root, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith(("_", "."))
                         and not os.path.isfile(os.path.join(root, d, MANIFEST_FILE)))
        out += [os.path.relpath(os.path.join(root, f), rel_to).replace(os.sep, "/") for f in sorted(files)
                if not f.startswith(("_", ".")) and os.access(os.path.join(root, f), os.X_OK)]
    return out


def old_format(root: str, pack_names: List[str], core: bool, pack_path: Optional[str] = None) -> List[Finding]:
    out = []
    if core:
        out += [Finding(rel, 0, "error", "old-format", "not in a v3 playbook folder (playbook.json, §15): never run")
                for rel in _stray(os.path.join(root, "playbooks"), root)]
    found = dict(packs.pack_dirs(root))
    for name in pack_names:
        pack = packs.inspect(root, name, pack_path or found[name])
        if pack.manifest is None:
            continue
        books = pack.manifest.playbooks_dir
        v3 = set(packs.v3_folders(pack, books))
        for rel, _ in packs.executables_under(pack, books):
            if rel.split("/", 1)[0] not in v3:
                out.append(Finding(f"packs/{name}/{books}/{rel}", 0, "error", "old-format",
                                   "not in a v3 playbook folder (playbook.json, §15): never run"))
    return out


def pack_findings(root: str, name: str, path: Optional[str] = None) -> List[Finding]:
    """Every finding for one pack (what `lint --pack NAME` prints, and the
    pack review shows before a commit is trusted)."""
    found = dict(packs.pack_dirs(root))
    if path is None and name not in found:
        raise FileNotFoundError(f"no pack '{name}' in packs/")
    pack = packs.inspect(root, name, path or found[name])
    if pack.manifest is None:
        raise ValueError(f"pack {name}: {pack.problem}")
    return old_format(root, [name], False, path) + v3_findings(root, [name], core=False, pack_path=path)[0]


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
                helpers = {}
                for f in sorted(os.listdir(folder)):
                    if f.startswith("_") and f.endswith(".sh"):
                        with open(os.path.join(folder, f), encoding="utf-8", errors="replace") as fh:
                            helpers[f] = fh.read()
                out.append((f"playbooks/{d}/{MANIFEST_FILE}", m, probs, None, texts, helpers))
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
            prefix = f"{books}/{d}/_"
            helpers = {f.path.rsplit("/", 1)[1]: packs.read_committed(pack, f.path) or "" for f in pack.files
                       if f.path.startswith(prefix) and f.path.endswith(".sh") and "/" not in f.path[len(prefix):]}
            probs = [p.split(": ", 1)[1] if p.startswith(f"{d}/playbook.json: ") else p for p in probs]
            out.append((f"packs/{name}/{books}/{d}/{MANIFEST_FILE}", m, probs, pack, texts, helpers))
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
    for _, m, _, _, _, _ in every + every_kinds:
        if m is not None:
            kinds |= set(m.resources)
    out: List[Finding] = []
    sources: Dict[Optional[str], list] = {}       # the Scripts of each source (a pack, or the core: None)
    for _, m, _, pack, _, _ in every:
        if m is not None:
            name = pack.name if pack is not None else None
            sources.setdefault(name, []).extend(discovery.v3_scripts(m, f"{name}:" if name else "", pack))
    for where, m, probs, pack, texts, helpers in every:
        for p in probs:
            out.append(Finding(where, 0, "error", "bad-key" if ".key: " in p else "manifest", p))
        if m is None:
            continue
        env = set(pack.manifest.env) if pack is not None else None
        shared = "\n".join(helpers.values())        # _lib.sh and friends: every action sources them
        out += _script_rules(where, m, texts, helpers)
        if not any("api" in a.uses for a in m.actions.values()):
            for name, text in sorted(helpers.items()):
                if API_CALL_RE.search(text) and not _allowed(text, "api-uses"):
                    out.append(Finding(where, 0, "error", "api-uses",
                                       f"{name} calls api_* but none of its actions' \"uses\" names api (§16)"))
        for a in m.actions.values():
            at = f"actions.{a.name}"
            if a.on and a.on not in kinds:
                out.append(Finding(where, 0, "error", "unknown-kind", f"{at}.on: no playbook declares a '{a.on}' resource"))
            for i in a.inputs:
                if i.type == "ref" and i.of not in kinds:
                    out.append(Finding(where, 0, "error", "unknown-kind",
                                       f"{at}.inputs ({i.name}).of: no playbook declares a '{i.of}' resource"))
            if env is not None:
                for i in a.inputs:
                    if i.local:                     # a path on your machine: only the core's get one mounted
                        out.append(Finding(where, 0, "error", "pack-grant",
                                           f"{at}.inputs ({i.name}).local: a pack's action never gets a path "
                                           "on this machine (only the core's files playbook does)"))
                for s in a.settings:
                    if s not in env:
                        out.append(Finding(where, 0, "error", "pack-grant",
                                           f"{at}: setting {s} isn't in the pack's homelab-pack.json env"))
                text = texts.get(a.name, "")
                for s in sorted({n for n in SETTING_READ_RE.findall(text + "\n" + shared)
                                 if n in env and n not in a.settings and not n.startswith("TARGET_")}):
                    out.append(Finding(where, 0, "error", "pack-grant",
                                       f"{at}: {a.run} (or a _*.sh beside it) reads {s}, which isn't in its \"settings\""))
            text = texts.get(a.name, "")
            if "api" not in a.uses and API_CALL_RE.search(text) and not _allowed(text, "api-uses"):
                out.append(Finding(where, 0, "error", "api-uses",
                                   f"{at}: {a.run} calls api_* but its \"uses\" doesn't name api (§16)"))
            if pack is not None and "api" in a.uses and "api" not in pack.manifest.connections:
                out.append(Finding(where, 0, "error", "pack-grant",
                                   f"{at}: uses api, which the pack's homelab-pack.json \"connections\" doesn't name"))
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
            if a.recipe:                                  # its steps, against its source's playbooks
                mine = sources.get(pack.name if pack is not None else None, [])
                rs = next((x for x in mine if x.v3 is a), None)
                for problem in (recipe.check(rs, mine) if rs is not None else []):
                    out.append(Finding(where, 0, "error", "recipe", f"{at}: {problem}"))
                continue
            if a.changes and not a.terminal and not V3_PLAN_RE.search(text):
                out.append(Finding(where, 0, "warning", "v3-plan",
                                   f"{at}: changes things but {a.run} never plans (h9g_plan in H9G_PHASE=plan)"))
    out += _platform_rules(every, core)
    return out, len(every)


def _allowed(text: str, code: str) -> bool:
    return any(code in m.group(1).split(",") for m in ALLOW_RE.finditer(text))


def _script_rules(where: str, m, texts: Dict[str, str], helpers: Dict[str, str]) -> List[Finding]:
    """Rules on a v3 playbook's scripts: debug stays read-only (§8: no
    writes, restarts or waking disks; `overview` the default), and nothing
    overrides lib/common.sh's INT trap without saying why."""
    out = []
    files = {a.run: texts.get(a.name, "") for a in m.actions.values() if a.run}
    files.update(helpers)
    if m.kind == "debug":
        if m.default != "overview" or "overview" not in m.actions:
            out.append(Finding(where, 0, "error", "debug-default",
                               "a debug playbook's default action is overview (§8)"))
        for a in m.actions.values():
            if a.changes:
                out.append(Finding(where, 0, "error", "debug-writes",
                                   f"actions.{a.name}: debug playbooks stay read-only (no \"changes\")"))
        for name, text in sorted(files.items()):
            if _allowed(text, "debug-writes"):
                continue
            for n, line in enumerate(text.splitlines(), 1):
                if not line.lstrip().startswith("#") and DEBUG_WRITES.search(line):
                    out.append(Finding(where, 0, "warning", "debug-writes",
                                       f"{name}:{n}: debug playbooks stay read-only; this looks like it changes state"))
    for name, text in sorted(files.items()):
        if _allowed(text, "int-trap"):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if INT_TRAP.match(line):
                out.append(Finding(where, 0, "warning", "int-trap",
                                   f"{name}:{n}: overrides lib/common.sh's INT trap (allow it with a reason)"))
    return out


def _platform_rules(every, core: bool) -> List[Finding]:
    """What every host gets (the core's shell, command and debug), and what a
    platform with guests has: its v3 debug (§8) and the power verbs and info on its
    guests resource (§7.1; shell, logs, edit, raw, rollback, update, attach where they exist)."""
    out = []
    by_source: Dict[str, list] = {}
    for where, m, _, pack, _, _ in every:
        if m is not None:
            by_source.setdefault(pack.name if pack is not None else "", []).append((where, m))
    if core:
        names = {m.name for _, m in by_source.get("", [])}
        for need in ("shell", "command", "debug"):
            if need not in names:
                out.append(Finding("playbooks", 0, "error", "platform-missing",
                                   f"the core needs a v3 {need} playbook (every host gets it)"))
    for source, books in by_source.items():
        debugs = {p for _, m in books if m.kind == "debug" for p in m.platforms}
        for where, m in books:
            for kind, r in m.resources.items():
                if not r.guests:
                    continue
                for p in m.platforms:
                    if p not in debugs:
                        out.append(Finding(where, 0, "error", "platform-missing",
                                           f"platform {p} has guests ({kind}) but no v3 debug playbook for it here"))
                have = {a.name for a in m.actions.values() if a.on == kind}
                missing = [v for v in GUEST_VERBS if v not in have]
                if missing:
                    out.append(Finding(where, 0, "error", "platform-verbs",
                                       f"resources.{kind}: guests need the power verbs and info (§7.1); "
                                       f"missing {', '.join(missing)}"))
    return out


# ------------------------------------------------------------------ entry point

def run(root: str, paths: List[str], pack: Optional[str], strict: bool, output: str,
        every: bool = False) -> int:
    """Lint the core's playbooks (or the playbook folders in `paths`), one
    pack's (`pack`), or with `every` the core's and every pack in packs/."""
    try:
        if pack:
            found, count = pack_findings(root, pack), len(_pack_folders(root, pack))
        else:
            names = [n for n, _ in packs.pack_dirs(root)] if every else []
            found, count = v3_findings(root, names, core=True)
            found = old_format(root, names, True) + found + own_ssh_findings(root)
            if paths:
                wanted = [os.path.relpath(os.path.realpath(p), root).replace(os.sep, "/").rstrip("/") for p in paths]
                for p, w in zip(paths, wanted):
                    if not os.path.isfile(os.path.join(root, w, MANIFEST_FILE)):
                        raise FileNotFoundError(f"{p}: not a playbook folder (no {MANIFEST_FILE})")
                found = [f for f in found if any(f.path == w or f.path.startswith(w + "/") for w in wanted)]
                count = len(wanted)
    except (OSError, ValueError, packs.PackError) as exc:
        print(f"lint: {exc}")
        return 2
    errors = sum(f.level == "error" for f in found)
    warnings = len(found) - errors
    if output == "json":
        print(json.dumps({"files": count, "errors": errors, "warnings": warnings,
                          "findings": [asdict(f) for f in found]}, indent=2))
    else:
        for f in found:
            where = f"{f.path}:{f.line}" if f.line else f.path
            print(f"{where}: {f.level} [{f.code}] {f.message}")
        print(f"{count} playbook(s): {errors} error(s), {warnings} warning(s)")
    return 1 if errors or (strict and warnings) else 0


def _pack_folders(root: str, name: str) -> List[str]:
    pack = packs.inspect(root, name, dict(packs.pack_dirs(root))[name])
    return packs.v3_folders(pack, pack.manifest.playbooks_dir) if pack.manifest else []


# The one module of h9g's own that may start ssh itself (docs/STANDARD.md §5.2
# rule 10): the live view's port-forwards. `ssh -G` (print the config) may be anywhere.
OWN_SSH_OK = {"homelab_cli/forward.py"}


def own_ssh_findings(root: str, base: str = "homelab_cli") -> List[Finding]:
    """`own-ssh`: a command line that starts with "ssh" (a list with a flag or
    a variable after it) in h9g's Python, other than `ssh -G` or in
    forward.py: remote behaviour belongs in a playbook."""
    import ast
    out: List[Finding] = []
    for dirpath, _, files in os.walk(os.path.join(root, base)):
        for name in sorted(files):
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if rel in OWN_SSH_OK:
                continue
            try:
                text = open(path, encoding="utf-8").read()
                tree = ast.parse(text)
            except (OSError, SyntaxError, ValueError):
                continue
            lines = text.splitlines()
            for node in ast.walk(tree):
                if not isinstance(node, ast.List) or len(node.elts) < 2:
                    continue
                first, second = node.elts[0], node.elts[1]
                if not (isinstance(first, ast.Constant) and first.value == "ssh"):
                    continue
                if not any(not isinstance(e, ast.Constant) or str(e.value).startswith("-") for e in node.elts[1:]):
                    continue                                  # ["ssh", "kube"]: names, not a command line
                if isinstance(second, ast.Constant) and second.value == "-G":
                    continue
                line = lines[node.lineno - 1] if node.lineno <= len(lines) else ""
                if _allowed(line, "own-ssh"):
                    continue
                out.append(Finding(rel, node.lineno, "error", "own-ssh",
                                   "h9g starts ssh only for port-forwards (forward.py); "
                                   "run a playbook (TARGET_* settings) for anything remote"))
    return out


def hotkey_findings(root: str, file: str) -> List[Finding]:
    """`bad-hotkey`: the hotkeys file (STANDARD.md §5.2 rule 7) against the
    core's and every usable pack's playbooks (read, never run)."""
    from . import discovery, hotkeys
    try:
        with open(file, encoding="utf-8") as fh:
            keys, problems = hotkeys.parse(json.load(fh))
    except (OSError, ValueError) as exc:
        return [Finding(file, 0, "error", "bad-hotkey", str(exc))]
    scripts, _ = discovery.discover_all(root)
    problems += hotkeys.check(keys, scripts)
    return [Finding(file, 0, "error", "bad-hotkey", p) for p in problems]


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="python3 -m homelab_cli.lint", description="check playbooks against docs/STANDARD.md")
    p.add_argument("paths", nargs="*", metavar="FOLDER", help="playbook folders (default: every playbook in playbooks/)")
    p.add_argument("--pack", help="lint a pack's playbooks instead (read, never run)")
    p.add_argument("--all", action="store_true", dest="every",
                   help="the core's playbooks and every pack in packs/ (read, never run)")
    p.add_argument("--strict", action="store_true", help="warnings fail too")
    p.add_argument("-o", "--output", choices=["text", "json"], default="text")
    p.add_argument("--hotkeys", nargs="?", const="", metavar="FILE",
                   help="check your hotkeys file instead (default ~/.config/h9g/hotkeys.json)")
    o = p.parse_args(argv)
    root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    if o.hotkeys is not None:
        from . import hotkeys
        file = o.hotkeys or hotkeys.path()
        if not os.path.exists(file):
            print(f"lint: {file}: no such file")
            return 2
        found = hotkey_findings(root, file)
        if o.output == "json":
            print(json.dumps({"files": 1, "errors": len(found), "warnings": 0,
                              "findings": [asdict(f) for f in found]}, indent=2))
        else:
            for f in found:
                print(f"{f.path}: {f.level} [{f.code}] {f.message}")
            print(f"hotkeys: {len(found)} error(s)")
        return 1 if found else 0
    return run(root, o.paths, o.pack, o.strict, o.output, o.every)


if __name__ == "__main__":
    sys.exit(main())
