"""Hosts from ~/.ssh/config (the live view's n, From ssh config; the engine's `hosts import`): fill config/local.env from a Host in ~/.ssh/config.

Asks instead of assuming: which Host, which setting gets its address (an
existing *_HOST setting or a new name), which of that group's *_PORT / *_USER
settings get the port and user (or none), and whether to store the resolved
address or the alias. Shows old -> new and asks before writing. Every
question has a flag; without a terminal nothing is guessed: the alias and
--host-key are required and --yes is needed to write.
"""

import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import OrderedDict
from typing import Dict, List, Optional, Sequence, Tuple

from . import config, paths

KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
VALUE_RE = re.compile(r"^[A-Za-z0-9._:%@\[\]-]+$")   # hostnames, IPv4/IPv6, users, ports
ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
EXAMPLE_LINE_RE = re.compile(r"^\s*#\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=")
MAX_INCLUDE_DEPTH = 8


class SshImportError(Exception):
    pass


# ------------------------------------------------------------------ ssh config

def ssh_hosts(path: Optional[str] = None) -> "OrderedDict[str, Dict[str, str]]":
    """Host aliases in the ssh config (Include followed, wildcards skipped),
    each with the HostName/Port/User written in its own block (fallback when
    `ssh -G` isn't available)."""
    ssh_dir = os.path.expanduser("~/.ssh")
    hosts: "OrderedDict[str, Dict[str, str]]" = OrderedDict()

    def read(file: str, depth: int) -> None:
        if depth > MAX_INCLUDE_DEPTH or not os.path.isfile(file):
            return
        current: List[str] = []
        with open(file, "r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                parts = re.split(r"\s*=\s*|\s+", line, maxsplit=1)
                key = parts[0].lower()
                value = parts[1].strip() if len(parts) > 1 else ""
                if key == "include":
                    for pattern in value.split():
                        pattern = os.path.expanduser(pattern)
                        if not os.path.isabs(pattern):
                            pattern = os.path.join(ssh_dir, pattern)
                        for inc in sorted(glob.glob(pattern)):
                            read(inc, depth + 1)
                elif key == "host":
                    current = [h for h in value.split() if not re.search(r"[*?!]", h)]
                    for h in current:
                        hosts.setdefault(h, {})
                elif key == "match":
                    current = []
                elif key in ("hostname", "port", "user") and current:
                    for h in current:
                        hosts[h].setdefault(key, value)

    read(path or os.path.join(ssh_dir, "config"), 0)
    return hosts


def resolve(alias: str, fallback: Dict[str, str], config_path: Optional[str] = None) -> Dict[str, str]:
    """hostname/port/user for `alias` as ssh itself sees it (`ssh -G` applies
    every matching block and default), else what its own block says."""
    result = {"hostname": fallback.get("hostname", alias), "port": fallback.get("port", ""),
              "user": fallback.get("user", "")}
    result["specific"] = ",".join(k for k in ("port", "user") if fallback.get(k))
    if shutil.which("ssh") and not alias.startswith("-"):
        resolved = _ssh_g(alias, config_path)
        baseline = _ssh_g("homelab-no-such-host.invalid", config_path)
        for k in ("hostname", "port", "user"):
            if resolved.get(k):
                result[k] = resolved[k]
        # Values this Host gets from its own blocks, not ssh's defaults or `Host *`.
        result["specific"] = ",".join(k for k in ("port", "user")
                                      if fallback.get(k) or (resolved.get(k) and resolved.get(k) != baseline.get(k)))
    return result


def _ssh_g(alias: str, config_path: Optional[str]) -> Dict[str, str]:
    """hostname/port/user from `ssh -G` (ssh's own resolution of the config)."""
    values: Dict[str, str] = {}
    argv = ["ssh", "-G"] + (["-F", config_path] if config_path else []) + ["--", alias]
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=10,
                             stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    for line in out.splitlines():
        k, _, v = line.partition(" ")
        if k in ("hostname", "port", "user") and v:
            values[k] = v.strip()
    return values


# ------------------------------------------------------------------ settings

def known_keys(root: str) -> List[str]:
    """Setting names in defaults.env, local.env.example (commented ones too)
    and local.env, in file order."""
    keys: "OrderedDict[str, None]" = OrderedDict()
    for path in (os.path.join(root, "config", "defaults.env"), os.path.join(root, "config", "local.env.example"),
                 paths.user_file(root, "local.env")):
        if not os.path.isfile(path):
            continue
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                m = ENV_LINE_RE.match(line) or EXAMPLE_LINE_RE.match(line)
                if m and KEY_RE.match(m.group(1)) and not m.group(1).startswith("HOMELAB_"):
                    keys.setdefault(m.group(1), None)
    return list(keys)


def setting_name(alias: str, suffix: str = "HOST") -> str:
    """Env-safe setting name for an ssh alias: pve-ha -> PVE_HA_HOST.
    Anything but A-Z/0-9 becomes _, and a name that would start with a digit
    or with the reserved HOMELAB_ gets an SSH_ prefix (3dprinter ->
    SSH_3DPRINTER_HOST)."""
    base = re.sub(r"[^A-Z0-9]+", "_", alias.upper()).strip("_") or "SSH"
    if base.endswith("_" + suffix) or base == suffix:
        base = base[: -len(suffix)].rstrip("_") or "SSH"
    if base[0].isdigit() or base.startswith("HOMELAB"):
        base = "SSH_" + base
    return f"{base}_{suffix}"


def group_prefix(host_key: str) -> str:
    """HA_HOST -> HA_ ; NAS -> NAS_"""
    return host_key[: -len("HOST")] if host_key.endswith("_HOST") else host_key + "_"


def related(keys: List[str], host_key: str, kind: str) -> List[str]:
    """Keys in host_key's group (same prefix) whose name contains PORT/USER;
    those mentioning SSH first."""
    prefix = group_prefix(host_key)
    found = [k for k in keys if k.startswith(prefix) and kind in k[len(prefix):] and k != host_key]
    return sorted(found, key=lambda k: (0 if "SSH" in k else 1, keys.index(k)))


# Settings for a second SSH endpoint on the same machine, used by one playbook
# only, so never a host's own ssh port or user: HAOS's host debug shell (port
# 22222) belongs to the home-assistant pack's recovery; the Home Assistant host's ssh is
# the SSH add-on (HA_SSH_PORT, or the ssh config alias in HA_HOST).
OTHER_ENDPOINT = ("HA_OS_SSH_PORT", "HA_OS_SSH_USER")


def ssh_keys(keys: List[str], host_key: str, kind: str) -> List[str]:
    """The settings that hold host_key's own ssh PORT/USER: its group's keys
    that mention SSH (or are exactly <PREFIX>PORT/USER), not HA_HTTP_PORT and
    not another endpoint's (OTHER_ENDPOINT)."""
    prefix = group_prefix(host_key)
    return [k for k in related(keys, host_key, kind)
            if k not in OTHER_ENDPOINT and ("SSH" in k[len(prefix):] or k == prefix + kind)]


def update_env_file(path: str, updates: "OrderedDict[str, str]", note: str,
                    remove: Sequence[str] = (), near: str = "",
                    rename: Optional[Dict[str, str]] = None) -> None:
    """Set keys in a KEY=VALUE file: replace each key's active line in place,
    and delete the active lines of `remove`. New keys go after the last line
    whose key starts with `near` (a host's group, NAS_), else at the end under
    a `# --- note ---` comment. `rename` moves OLD=value to NEW=value on the
    same line (then `updates` may still set NEW). Comments and other lines are
    kept. The file is written atomically with mode 600 (it holds real hosts)."""
    lines: List[str] = []
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    pending = OrderedDict(updates)
    gone = set(remove)
    moves = dict(rename or {})
    kept: List[str] = []
    for line in lines:
        m = ENV_LINE_RE.match(line)
        if m and m.group(1) in gone:
            continue
        if m and m.group(1) in moves:
            old = m.group(1)
            line = moves[old] + line[line.index("=", m.end(1)):]   # NEW=value ("export" dropped)
            m = ENV_LINE_RE.match(line)
        if m and m.group(1) in pending:
            line = f"{m.group(1)}={pending.pop(m.group(1))}"
        kept.append(line)
    lines = kept
    if pending and near:
        last = max((i for i, l in enumerate(lines)
                    if ENV_LINE_RE.match(l) and ENV_LINE_RE.match(l).group(1).startswith(near)), default=-1)
        if last >= 0:
            lines[last + 1:last + 1] = [f"{k}={v}" for k, v in pending.items()]
            pending.clear()
    if pending:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(f"# --- {note} ---")
        lines.extend(f"{k}={v}" for k, v in pending.items())
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".local.env.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ------------------------------------------------------------------ prompts

def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _input(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        return ""


def _choose(title: str, options: List[str], default: int = 1) -> int:
    print(f"\n{title}")
    for i, opt in enumerate(options, 1):
        print(f"  {i:>2}) {opt}")
    while True:
        raw = _input(f"choice [{default}]: ").strip()
        if not raw:
            return default
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return int(raw)
        # Or a name: the option's first word (pve-ha, docker, ...).
        named = [i for i, opt in enumerate(options, 1) if opt.split() and opt.split()[0].lower() == raw.lower()]
        if len(named) == 1:
            return named[0]
        print(f"  enter 1-{len(options)} or a name")


def _ask_key(question: str) -> str:
    while True:
        key = _input(f"{question}: ").strip().upper()
        if KEY_RE.match(key) and not key.startswith("HOMELAB_"):
            return key
        print("  use CAPITALS, digits and _ (e.g. NAS_HOST); HOMELAB_* is reserved")


def _confirm(question: str) -> bool:
    """Ask until the answer is yes or no: Enter or anything else asks again.
    End of input (Ctrl-D) counts as no."""
    while True:
        try:
            answer = input(f"{question} [y/n] ").strip().lower()
        except EOFError:
            print()
            return False
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print("  please answer y or n")


# ------------------------------------------------------------------ commands

def import_ssh(root: str, alias: Optional[str], host_key: Optional[str], port_key: Optional[str],
               user_key: Optional[str], store: Optional[str], yes: bool,
               ssh_config: Optional[str] = None, platform: Optional[str] = None) -> int:
    from . import hosts as H   # hosts imports this module
    interactive = _interactive()
    ssh_config = ssh_config or os.environ.get("HOMELAB_SSH_CONFIG") or None
    # Check flags before asking anything.
    if host_key is not None and host_key.lower() != "auto":
        host_key = _valid_key(host_key)
    for flag in (port_key, user_key):
        if flag is not None and flag.lower() != "none":
            _valid_key(flag)
    hosts = ssh_hosts(ssh_config)
    if not hosts:
        raise SshImportError(f"no Host entries found in {ssh_config or '~/.ssh/config'}")

    # 1. which Host
    if alias is None:
        if not interactive:
            raise SshImportError("which Host? pass it: h9g hosts import <alias> --host-key KEY|auto")
        names = list(hosts)
        resolved = [resolve(n, hosts[n], ssh_config) for n in names]
        labels = [f"{n:<24} {_describe(r)}" for n, r in zip(names, resolved)]
        alias = names[_choose("Import which ssh config Host?", labels) - 1]
        target = resolved[names.index(alias)]
    else:
        if alias not in hosts:
            raise SshImportError(f"no Host '{alias}' in the ssh config (have: {', '.join(hosts)})")
        target = resolve(alias, hosts[alias], ssh_config)
    print(f"\n{alias}: {_describe(target)}")

    keys = known_keys(root)
    current = _current(root)

    # 2. which setting gets the address
    suggested = setting_name(alias)
    if host_key is not None and host_key.lower() == "auto":
        host_key = suggested
    if host_key is None:
        if not interactive:
            raise SshImportError(f"which setting gets the address? pass --host-key (e.g. {suggested}, or auto)")
        host_key = _pick_host_key(keys, current, alias, suggested)
    host_key = _valid_key(host_key)
    if not host_key.endswith("_HOST") and platform:
        raise SshImportError(f"--platform needs a *_HOST setting to be a host ({host_key} isn't)")

    # 2b. what it is: the name decides (PVE*, UNRAID*, ...) unless <PREFIX>_PLATFORM says otherwise
    resolved_platform = H._platform(host_key, current)
    if platform is None and interactive and host_key.endswith("_HOST"):
        from .hostedit import PLATFORM_HELP
        labels = [f"{p:<8} {PLATFORM_HELP[p]}" for p in H.PLATFORMS]
        platform = H.PLATFORMS[_choose(f"What is {alias}?", labels,
                                       H.PLATFORMS.index(resolved_platform) + 1) - 1]

    # 3. port and user: which related setting, or none
    specific = target["specific"].split(",")
    port_key = _pick_related(keys, current, host_key, "PORT", port_key,
                             target["port"] if "port" in specific else "", interactive)
    user_key = _pick_related(keys, current, host_key, "USER", user_key,
                             target["user"] if "user" in specific else "", interactive)

    # 4. address or alias
    if store is None:
        if interactive and target["hostname"] != alias:
            pick = _choose(f"Store {host_key} as?", [
                f"the alias: {alias} (follows later edits to your ssh config)",
                f"the address: {target['hostname']} (fixed; works without your ssh config)"])
            store = "alias" if pick == 1 else "address"
        else:
            store = "alias"
    if store not in ("address", "alias"):
        raise SshImportError("--store must be 'address' or 'alias'")

    updates: "OrderedDict[str, str]" = OrderedDict()
    updates[host_key] = target["hostname"] if store == "address" else alias
    if platform and platform != resolved_platform:
        updates[group_prefix(host_key) + "PLATFORM"] = platform
    if port_key and target["port"]:
        updates[port_key] = target["port"]
    if user_key and target["user"]:
        updates[user_key] = target["user"]
    for k, v in updates.items():
        if not VALUE_RE.match(v):
            raise SshImportError(f"refusing to write {k}={v!r}: unexpected characters")

    path = paths.user_file(root, "local.env")
    print(f"\nChanges to {paths.shown(path, root)}:")
    changed = False
    for k, v in updates.items():
        old = current.get(k)
        if old == v:
            print(f"  {k}={v}  (unchanged)")
        else:
            changed = True
            print(f"  {k}: {old if old is not None else '(unset)'} -> {v}")
    if not changed:
        print("Nothing to change.")
        return 0
    # Only write what changes: a value equal to the default stays a default.
    updates = OrderedDict((k, v) for k, v in updates.items() if current.get(k) != v)
    if not yes:
        if not interactive:
            print("Not written (no terminal to confirm): add --yes to write.")
            return 1
        if not _confirm("Write these?"):
            print("Not written.")
            return 1
    update_env_file(path, updates, f"imported from ssh config Host {alias}")
    print(f"Wrote {paths.shown(path, root)} (mode 600).")
    return 0


# ------------------------------------------------------------------ helpers

def _describe(r: Dict[str, str]) -> str:
    who = f"{r['user']}@" if r["user"] else ""
    port = f" port {r['port']}" if r["port"] else ""
    return f"{who}{r['hostname']}{port}"


def _current(root: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for path in config.files(root):
        if os.path.isfile(path):
            values.update(config.parse_env_file(path))
    return values


def _valid_key(key: str) -> str:
    key = key.strip().upper()
    if not KEY_RE.match(key) or key.startswith("HOMELAB_"):
        raise SshImportError(f"bad setting name {key!r}: use CAPITALS, digits and _; HOMELAB_* is reserved")
    return key


def _pick_related(keys: List[str], current: Dict[str, str], host_key: str, kind: str,
                  given: Optional[str], value: str, interactive: bool) -> Optional[str]:
    """Which setting gets the port/user. A flag wins ('none' skips); without a
    terminal and without a flag nothing is written for it."""
    if given is not None:
        return None if given.lower() == "none" else _valid_key(given)
    if not value or not interactive:
        return None
    candidates = ssh_keys(keys, host_key, kind)   # never HA_HTTP_PORT or HA_OS_SSH_PORT
    prefix = group_prefix(host_key)
    # Don't repeat SSH_: SSH_3DPRINTER_HOST -> SSH_3DPRINTER_PORT; PVE_HA_HOST -> PVE_HA_SSH_PORT
    derived = f"{prefix}{kind}" if prefix.startswith("SSH_") else f"{prefix}SSH_{kind}"
    options: List[Tuple[str, Optional[str]]] = [(_now(k, current), k) for k in candidates]
    if derived not in candidates:
        options.append((_suggest(derived, keys, current), derived))
    options += [("a new setting", "?"), ("don't store it", None)]
    pick = _choose(f"Store the {kind.lower()} ({value}) in which setting?", [o[0] for o in options])
    key = options[pick - 1][1]
    if key == "?":
        return _ask_key(f"New setting name (e.g. {derived})")
    return key


def _now(key: str, current: Dict[str, str]) -> str:
    return f"{key:<24} now: {current.get(key) or '(unset)'}"


def _suggest(key: str, keys: List[str], current: Dict[str, str]) -> str:
    if key in keys or key in current:
        return f"{key:<24} existing, now: {current.get(key) or '(unset)'}"
    return f"{key:<24} new (from the Host name)"


def _pick_host_key(keys: List[str], current: Dict[str, str], alias: str, suggested: str) -> str:
    """The derived name, an existing *_HOST setting, or a name you type."""
    existing = [k for k in keys if k.endswith("_HOST") and k != suggested]
    options = [_suggest(suggested, keys, current)]
    if existing:
        options.append("replace an existing setting")
    options.append("a new setting")
    pick = _choose(f"Store the address of {alias} in which setting?", options)
    if pick == 1:
        return suggested
    if existing and pick == 2:
        labels = [_now(k, current) for k in existing]
        return existing[_choose("Replace which setting?", labels) - 1]
    return _ask_key(f"New setting name (e.g. {suggested})")
