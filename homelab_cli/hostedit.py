"""Add, change and remove hosts: the live view's n/e/X (and the engine's `hosts add|edit|rm|import`), and the
live view's host popups.

A host is a <PREFIX>_HOST setting in config/local.env (hosts.py: NAS_HOST is
host "nas"). Its platform comes from the name (PVE*, UNRAID*, DOCKER*, HA_*)
or from <PREFIX>_PLATFORM; its own ssh port and user are <PREFIX>_SSH_PORT and
<PREFIX>_SSH_USER. These commands write config/local.env and nothing else
(gitignored, mode 600), and only after showing the change and asking y/n, or
with --yes. Without a terminal nothing is guessed: a missing answer is a usage error (exit 2).

Two layers: plan_add/plan_edit/plan_remove turn answers into a
Plan (no prompts, no output), and write() applies one. The CLI asks its
questions in the terminal (add/edit/remove below); the live view asks them in a popup
(ui.py) and shows Plan.lines() before writing.
"""

import argparse
import os
import re
import sys
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from . import config, hostcheck, paths
from . import hosts as H
from . import sshimport as S

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
PORT_RE = re.compile(r"^[0-9]{1,5}$")
USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,31}$")
CLEAR = ("-", "none")       # answers that remove a port/user setting
PLATFORM_HELP = {"proxmox": "Proxmox VE (VMs and containers)", "unraid": "Unraid (Docker and VMs)",
                 "docker": "a Docker host (containers)", "haos": "Home Assistant OS",
                 "linux": "any other machine with ssh"}
VERBS = ("add", "edit", "rm", "remove", "import")


class HostEditError(Exception):
    """A wrong or missing answer: exit 2."""


# ------------------------------------------------------------------ checks
# Each returns an error message, or "" when the value is fine.

def check_value(v: str) -> str:
    return "" if S.VALUE_RE.match(v) else "a hostname, IP address or ssh config Host (letters, digits, . : - _)"


def check_port(v: str) -> str:
    if v == "" or v.lower() in CLEAR:
        return ""
    return "" if PORT_RE.match(v) and 1 <= int(v) <= 65535 else "a port number, 1-65535 (or - for none)"


def check_user(v: str) -> str:
    return "" if v == "" or v.lower() in CLEAR or USER_RE.match(v) else "a user name (or - for none)"


# A host's API connection (STANDARD.md §16 rule 6): <PREFIX>_API_<suffix>,
# what e asks for each. Settings only: the token itself is never written here.
API_FIELDS = (("URL", "API URL"), ("TOKEN_FILE", "API token file"), ("TOKEN_ENV", "API token variable"),
              ("PIN", "API pin"), ("CA", "API CA"), ("PLAIN", "API plain http"))
API_PATH_RE = re.compile(r"^[A-Za-z0-9._~/+@=-]{1,1024}$")


def check_api(suffix: str, v: str) -> str:
    """One API setting's value, by itself (empty: removed)."""
    from . import connect
    v = v.strip()
    if not v:
        return ""
    if suffix == "URL":
        return "" if connect.URL_RE.match(v) else "an http(s)://host[:port][/path] URL"
    if suffix == "PIN":
        return "" if connect.PIN_RE.match(v) else "sha256//BASE64 (:<host> doctor shows the server's)"
    if suffix == "TOKEN_ENV":
        return "" if connect.ENV_NAME_RE.match(v) else "an environment variable's name (PVE_TOKEN)"
    if suffix in ("TOKEN_FILE", "CA"):
        if suffix == "CA" and v == "system":
            return ""
        return "" if API_PATH_RE.match(v) else "a file's path (letters, digits, . _ ~ / + @ = -)"
    return ""


def check_name(root: str, name: str) -> str:
    from . import route
    taken = [h.name for h in H.all_hosts(config.settings(root))]
    if not NAME_RE.match(name):
        return "host names are lowercase letters, digits and -, starting with a letter"
    if name in taken:
        return f"there already is a host '{name}' (e on its row edits it)"
    if name in route.TOOL_COMMANDS or name in H.PLATFORM_WORDS or name in ("help", "hosts"):
        return f"'{name}' is a h9g word: pick another name"
    if hostcheck.label(S.setting_name(name)) != name:
        return f"'{name}' can't round-trip through a setting name"
    return ""


def name_platform(name: str) -> str:
    """The platform a new host's name implies (pve2 -> proxmox, else linux)."""
    return H._platform(S.setting_name(name), {}) if name else "linux"


def _flag(value: Optional[str], check, what: str) -> Optional[str]:
    if value is not None:
        err = check(value)
        if err:
            raise HostEditError(f"{what}: {err}")
    return value


def _platform_word(platform: Optional[str]) -> Optional[str]:
    if platform is None:
        return None
    if platform not in H.PLATFORM_WORDS:
        raise HostEditError(f"--platform must be one of {', '.join(H.PLATFORMS)}")
    return H.PLATFORM_WORDS[platform]


# ------------------------------------------------------------------ plans

@dataclass
class Plan:
    """A change to config/local.env: keys to set and keys to remove."""
    root: str
    title: str                                   # "Add host nas (unraid)"
    sets: "OrderedDict[str, str]" = field(default_factory=OrderedDict)
    removes: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    comment: str = ""                            # heading for a new block of keys
    near: str = ""                               # new keys go after this group's lines
    renames: "OrderedDict[str, str]" = field(default_factory=OrderedDict)   # OLD -> NEW, in place

    def settle(self) -> None:
        """Drop what wouldn't change. Only keys config/local.env sets are
        removed: committed defaults (defaults.env) are never touched."""
        current = config.settings(self.root)
        path = _local(self.root)
        local = config.parse_env_file(path) if os.path.isfile(path) else {}
        defaults = _defaults(self.root)
        for k in dict.fromkeys(self.removes):
            if k not in local and k in defaults and k not in self.sets:
                note = f"{k}={current.get(k, '')} is a default (config/defaults.env): left as it is"
                if note not in self.notes:
                    self.notes.append(note)
        self.removes = [k for k in dict.fromkeys(self.removes) if k in local and k not in self.sets]
        self.renames = OrderedDict((o, n) for o, n in self.renames.items() if o in local and o not in self.removes)
        moved = {n: current.get(o) for o, n in self.renames.items()}
        self.sets = OrderedDict((k, v) for k, v in self.sets.items() if (moved[k] if k in moved else current.get(k)) != v)
        for k, v in self.sets.items():
            listed = k.endswith(("_PACKS", "_TAGS")) and all(S.VALUE_RE.match(w) for w in v.split(","))   # a,b
            api = next((s for s, _ in API_FIELDS if k.endswith("_API_" + s)), None)   # URLs, paths, pins: checked
            api_ok = api is not None and not check_api(api, v)
            if v and not S.VALUE_RE.match(v) and not listed and not api_ok \
                    and not (k.endswith("_GUEST_OF") and H.GUEST_OF_RE.match(v)):
                raise HostEditError(f"refusing to write {k}={v!r}: unexpected characters")

    @property
    def empty(self) -> bool:
        return not self.sets and not self.removes and not self.renames

    def lines(self) -> List[str]:
        """`KEY: old -> new` for each change (after settle())."""
        current = config.settings(self.root)
        out = [f"{o} -> {n} (renamed, {current.get(o, '')})" for o, n in self.renames.items()]
        moved = {n: current.get(o, "") for o, n in self.renames.items()}
        out += [f"{k}: {(moved[k] if k in moved else current.get(k, '(unset)')) or '(empty)'} -> {v or '(empty)'}"
                for k, v in self.sets.items()]
        out += [f"{k}: {current[k]} -> (removed)" for k in self.removes]
        return out


def write(plan: Plan) -> None:
    S.update_env_file(_local(plan.root), plan.sets, plan.comment, remove=plan.removes, near=plan.near,
                      rename=plan.renames)


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def _local(root: str) -> str:
    return paths.user_file(root, "local.env")


def _defaults(root: str) -> Dict[str, str]:
    path = os.path.join(root, "config", "defaults.env")
    return config.parse_env_file(path) if os.path.isfile(path) else {}


def find(root: str, name: str) -> H.Host:
    hosts = H.all_hosts(config.settings(root))
    host = H.find(hosts, name)
    if host is None:
        raise HostEditError(f"no host '{name}' (hosts: {', '.join(h.name for h in hosts) or 'none'})")
    return host


def _shared(host: H.Host, key: str, hosts: List[H.Host], settings: Dict[str, str]) -> List[str]:
    """Other hosts that fall back on key (a platform's default port/user,
    like PVE_SSH_PORT for every Proxmox host without its own)."""
    out = []
    for h in hosts:
        if h.key == host.key or key not in H.PLATFORM_DEFAULTS.get(h.platform, ()):
            continue
        word = "PORT" if key.endswith("PORT") else "USER"
        if not any(settings.get(k) for k in S.ssh_keys(list(settings), h.key, word) if k != key):
            out.append(h.name)
    return out


def current(root: str, name: str) -> Dict[str, object]:
    """A host's editable values: what `edit` starts from."""
    settings = config.settings(root)
    host = find(root, name)
    keys = list(settings)
    prefix = S.group_prefix(host.key)
    port_key = next(iter(S.ssh_keys(keys, host.key, "PORT")), prefix + "SSH_PORT")
    user_key = next(iter(S.ssh_keys(keys, host.key, "USER")), prefix + "SSH_USER")
    return {"host": host, "platform": host.platform, "address": host.value,
            "port": settings.get(port_key, ""), "user": settings.get(user_key, ""),
            "port_key": port_key, "user_key": user_key,
            "refresh": settings.get(prefix + "REFRESH", ""), "refresh_key": prefix + "REFRESH",
            "packs": list(host.packs) if host.packs is not None else default_packs(root, host),
            "packs_key": prefix + "PACKS", "packs_set": host.packs is not None,
            "guest_of": host.guest_of, "guest_of_key": prefix + "GUEST_OF",
            "tags": ", ".join(host.tags), "tags_key": prefix + "TAGS",
            "api": {s: settings.get(prefix + "API_" + s, "") for s, _ in API_FIELDS}, "api_prefix": prefix + "API_"}


def api_packs(root: str) -> List[str]:
    """The usable packs whose playbooks may use a host's API: e asks for its API settings only when there is one."""
    from . import packs
    return [p.name for p in packs.all_packs(root) if p.usable and "api" in p.manifest.connections]


def pack_names(root: str) -> List[str]:
    """The packs a host's form offers: those that can be used (trusted, unchanged)."""
    from . import packs
    return [p.name for p in packs.all_packs(root) if p.usable]


def default_packs(root: str, host: H.Host) -> List[str]:
    """The packs whose playbooks a host gets from its platform alone (no
    <PREFIX>_PACKS): those with an action on the host itself, not only
    inside its guests (Proxmox's docker page)."""
    import dataclasses
    from . import route
    books = route.host_playbooks(root, dataclasses.replace(host, packs=None))
    got = {s.pack.name for n, s in books.items() if s.pack is not None and n not in books.inside}
    return [p for p in pack_names(root) if p in got]


def _packs_change(plan: "Plan", root: str, host: H.Host, key: str, packs: Optional[List[str]],
                  settings: Dict[str, str]) -> None:
    """Set <PREFIX>_PACKS to the packs chosen, or remove it when they are the
    platform's own (the host then follows its platform again)."""
    if packs is None:
        return
    known = pack_names(root)
    bad = [p for p in packs if p not in known]
    if bad:
        raise HostEditError(f"--packs: no usable pack {', '.join(bad)} (packs: {', '.join(known) or 'none'})")
    chosen = [p for p in known if p in packs]
    if set(chosen) == set(default_packs(root, host)):
        if key in settings:
            plan.removes.append(key)
        return
    value = ",".join(chosen) or "none"
    if settings.get(key, "") != value:
        plan.sets[key] = value


def check_refresh(v: str) -> str:
    """A host's own refresh rate: empty (the live view's), or whole seconds."""
    from . import prefs
    return "" if not v.strip() or v.strip().lower() in CLEAR else prefs.check_refresh(v)


def check_tags(root: str, value: str, own: str = "") -> str:
    """<PREFIX>_TAGS as typed: tags, never a host's name (`own`: the host's
    new name, a host too)."""
    return H.check_tags(value, [h.name for h in H.all_hosts(config.settings(root))] + ([own] if own else []))


def tags_value(value: str) -> str:
    """What <PREFIX>_TAGS gets for tags as typed: `prod,lab` ("" for none)."""
    return ",".join(H.tags_setting(value))


def plan_add(root: str, name: str, platform: str, address: str, port: str = "", user: str = "",
             refresh: str = "", packs: Optional[List[str]] = None, guest_of: str = "", tags: str = "") -> Plan:
    for err in (check_name(root, name), check_value(address), check_port(port), check_user(user),
                check_refresh(refresh), H.check_guest_of(guest_of), check_tags(root, tags, name)):
        if err:
            raise HostEditError(err)
    platform = _platform_word(platform) or "linux"
    key = S.setting_name(name)
    prefix = S.group_prefix(key)
    plan = Plan(root, f"Add host {name} ({platform})", comment=f"host {name} (added by h9g)")
    plan.sets[key] = address
    if platform != name_platform(name):
        plan.sets[prefix + "PLATFORM"] = platform
    if port and port.lower() not in CLEAR:
        plan.sets[prefix + "SSH_PORT"] = port
    if refresh.strip() and refresh.strip().lower() not in CLEAR:
        plan.sets[prefix + "REFRESH"] = refresh.strip()
    if guest_of.strip():
        plan.sets[prefix + "GUEST_OF"] = H.guest_of_setting(guest_of)
    if tags_value(tags):
        plan.sets[prefix + "TAGS"] = tags_value(tags)
    if packs is not None:
        _packs_change(plan, root, H.Host(name, key, platform, address), prefix + "PACKS", packs, {})
    if user and user.lower() not in CLEAR:
        plan.sets[prefix + "SSH_USER"] = user
    if address in H._ssh_aliases():
        plan.notes.append(f"{address} is a Host in your ssh config: ssh takes its port and user from there")
    plan.settle()
    return plan


def plan_edit(root: str, name: str, platform: Optional[str] = None, address: Optional[str] = None,
              port: Optional[str] = None, user: Optional[str] = None, new_name: Optional[str] = None,
              refresh: Optional[str] = None, packs: Optional[List[str]] = None,
              guest_of: Optional[str] = None, tags: Optional[str] = None,
              api: Optional[Dict[str, str]] = None) -> Plan:
    """None leaves a value as it is; "" or "-" removes a port or user.
    api: <PREFIX>_API_* by suffix (URL, TOKEN_FILE, ...; "" removes one): checked
    together (connect.problems) before anything is planned.
    new_name renames the host: its own settings move to the new prefix on the
    same lines (NAS_HOST, NAS_SSH_PORT, NAS_STACKS_DIR -> BOX_*). Settings other hosts fall back
    on (PVE_SSH_PORT) and committed defaults stay where they are."""
    platform = _platform_word(platform)
    _flag(address, check_value, "--address")
    _flag(port, check_port, "--port")
    _flag(user, check_user, "--user")
    _flag(refresh, check_refresh, "--refresh")
    _flag(guest_of, H.check_guest_of, "--guest-of")
    now = current(root, name)
    host: H.Host = now["host"]  # type: ignore[assignment]
    settings = config.settings(root)
    hosts = H.all_hosts(settings)
    prefix = S.group_prefix(host.key)
    renaming = new_name is not None and new_name != host.name
    if renaming and check_name(root, new_name):
        raise HostEditError(f"--name: {check_name(root, new_name)}")
    if tags is not None and check_tags(root, tags, new_name or ""):
        raise HostEditError(f"--tags: {check_tags(root, tags, new_name or '')}")
    title = f"Rename host {host.name} to {new_name}" if renaming else f"Edit host {host.name}"
    plan = Plan(root, title, comment=f"host {new_name if renaming else host.name} (edited by h9g)", near=prefix)
    if address is not None:
        plan.sets[host.key] = address
    if renaming:
        pass                                      # the platform follows the new name below
    elif platform is not None and platform != host.platform:
        if platform == H._platform(host.key, {}):
            plan.removes.append(prefix + "PLATFORM")    # the name says it again
        else:
            plan.sets[prefix + "PLATFORM"] = platform
    for value, key in ((port, now["port_key"]), (user, now["user_key"])):
        if value is None or value == settings.get(key, ""):
            continue
        others = _shared(host, key, hosts, settings)
        if others:
            plan.notes.append(f"note: {key} is also the default for {', '.join(others)}")
        if value == "" or value.lower() in CLEAR:
            plan.removes.append(key)
        else:
            plan.sets[key] = value
    if refresh is not None and refresh.strip() != settings.get(now["refresh_key"], ""):   # its own, never shared
        if refresh.strip() == "" or refresh.strip().lower() in CLEAR:
            plan.removes.append(now["refresh_key"])
        else:
            plan.sets[now["refresh_key"]] = refresh.strip()
    if guest_of is not None and H.guest_of_setting(guest_of) != host.guest_of:   # its own, never shared
        if guest_of.strip():
            plan.sets[now["guest_of_key"]] = H.guest_of_setting(guest_of)
        else:
            plan.removes.append(now["guest_of_key"])
    if tags is not None and tags_value(tags) != ",".join(host.tags):   # its own, never shared
        if tags_value(tags):
            plan.sets[now["tags_key"]] = tags_value(tags)
        else:
            plan.removes.append(now["tags_key"])
    if api:
        _api_change(plan, now, api, settings)
    _packs_change(plan, root, host, now["packs_key"], packs, settings)
    if renaming:
        _rename(plan, host, new_name, platform or host.platform, settings)
    plan.settle()
    return plan


def _api_change(plan: Plan, now: Dict[str, object], api: Dict[str, str], settings: Dict[str, str]) -> None:
    """<PREFIX>_API_* changes (its own, never shared), refused when the
    result can't work; a missing pin is a note (doctor shows the server's)."""
    from . import connect
    prefix = str(now["api_prefix"])
    want = dict(now["api"])  # type: ignore[arg-type]
    for suffix, label in API_FIELDS:
        if suffix not in api:
            continue
        v = (api[suffix] or "").strip()
        if suffix == "PLAIN":
            v = "yes" if v.lower() in ("yes", "1", "true", "on") else ""
        bad = check_api(suffix, v)
        if bad:
            raise HostEditError(f"{label}: {bad}")
        want[suffix] = v
    if not want.get("URL") and any(want.get(s) for s, _ in API_FIELDS):   # no URL: no API connection at all
        if now["api"].get("URL"):  # type: ignore[union-attr]
            plan.notes.append("no API URL: its API settings go too (ssh only)")
        want = {s: "" for s, _ in API_FIELDS}
    if want.get("URL"):
        a = connect.Api(prefix[:-4], want["URL"].rstrip("/"), want.get("PIN", ""), want.get("CA", ""),
                        want.get("PLAIN") == "yes", os.path.expanduser(want.get("TOKEN_FILE", "")),
                        want.get("TOKEN_ENV", ""))
        for p in connect.problems(a):
            if "never used unverified" in p:
                plan.notes.append(f"note: {p}; until then its API actions refuse to run")
            else:
                raise HostEditError(p)
    for suffix, _ in API_FIELDS:
        key, v = prefix + suffix, want.get(suffix, "")
        if v == settings.get(key, ""):
            continue
        if v:
            plan.sets[key] = v
        else:
            plan.removes.append(key)


def _rename(plan: Plan, host: H.Host, new_name: str, platform: str, settings: Dict[str, str]) -> None:
    """Turn plan's edits of host into the same edits under new_name's prefix."""
    root = plan.root
    prefix = S.group_prefix(host.key)
    new_key = S.setting_name(new_name)
    new_prefix = S.group_prefix(new_key)
    path = _local(root)
    local = config.parse_env_file(path) if os.path.isfile(path) else {}
    parts = removal(root, host.name)
    movable = [k for k in parts["own"] + parts["rest"]
               if k in local and k != prefix + "PLATFORM" and k.startswith(prefix)]
    def moved(k: str) -> str:
        return new_prefix + k[len(prefix):]
    taken = [moved(k) for k in movable if moved(k) in settings]
    if taken:
        raise HostEditError(f"can't rename to {new_name}: {', '.join(taken)} already set")
    plan.renames = OrderedDict((k, moved(k)) for k in movable)
    plan.notes += [n for n in parts["shared"] if "read it by name" in n]
    if host.key not in local:                     # from defaults.env: write the new one, blank the old
        plan.sets.setdefault(host.key, host.value)
        plan.sets[new_key] = plan.sets.pop(host.key)
        plan.sets[host.key] = ""
    # Edits made under the old names go to the new ones, except keys another
    # host falls back on (PVE_SSH_PORT for pve-ha): those keep their name.
    hosts = H.all_hosts(settings)
    shared = {k for word in ("PORT", "USER") for k in S.ssh_keys(list(settings), host.key, word)
              if _shared(host, k, hosts, settings)}
    sets: "OrderedDict[str, str]" = OrderedDict()
    for k, v in plan.sets.items():
        if k in plan.renames:
            sets[plan.renames[k]] = v
        elif k.startswith(prefix) and k != host.key and k not in shared:
            sets[moved(k)] = v
        else:
            sets[k] = v
    plan.sets = sets
    for k in plan.removes:
        plan.renames.pop(k, None)                 # removed, not moved
    # The platform: the new name may say it, or need <NEW>_PLATFORM.
    if prefix + "PLATFORM" in local:
        plan.removes.append(prefix + "PLATFORM")
    if platform != name_platform(new_name):
        plan.sets[new_prefix + "PLATFORM"] = platform
    plan.near = new_prefix
    plan.notes.append(f"h9g {host.name} ... becomes h9g {new_name} ...")


EXPANSION_RE = re.compile(r"\$\{?([A-Z][A-Z0-9_]*)")


def read_by_name(root: str) -> set:
    """Settings the playbooks (the core's and the packs') and lib/ expand by
    name (${PVE_SHUTDOWN_TIMEOUT:-180}): platform settings every host of that
    platform uses, so never moved with a host or purged with it. Comments
    don't count (the stack playbooks only mention UNRAID_STACKS_DIR as an example).
    Pack files are only read, trusted or not."""
    import glob
    found = set()
    for pattern in ("playbooks/*/*.sh", "playbooks/*/*/*.sh", "lib/*.sh",
                    "packs/*/playbooks/*/*.sh", "packs/*/playbooks/*/*/*.sh", "packs/*/lib/*.sh"):
        for path in glob.glob(os.path.join(root, pattern)):
            for line in _read(path).splitlines():
                if not line.lstrip().startswith("#"):
                    found.update(EXPANSION_RE.findall(line))
    return found


def removal(root: str, name: str, going: Sequence[str] = ()) -> Dict[str, List[str]]:
    """What removing a host takes ("own"), keeps for others ("shared": notes)
    and could also take with purge ("rest": its other <PREFIX>_* settings).
    `going`: hosts removed with it, so a default only they share goes too."""
    settings = config.settings(root)
    host = find(root, name)
    hosts = H.all_hosts(settings)
    staying = [h for h in hosts if h.name == name or h.name not in going]
    keys = list(settings)
    prefix = S.group_prefix(host.key)
    own, shared = [host.key, prefix + "PLATFORM"], []
    for word in ("PORT", "USER"):
        for k in S.ssh_keys(keys, host.key, word):
            others = _shared(host, k, staying, settings)
            if others:
                shared.append(f"keeping {k}: the default for {', '.join(others)}")
            else:
                own.append(k)
    # Keys of other hosts sharing the prefix (PVE_HA_* under PVE_) aren't this host's.
    theirs = [S.group_prefix(h.key) for h in hosts if h.key != host.key and S.group_prefix(h.key).startswith(prefix)]
    rest = [k for k in keys if k.startswith(prefix) and k not in own and not H.HOST_KEY.match(k)
            and not any(k.startswith(p) for p in theirs)
            and not any(k in H.PLATFORM_DEFAULTS.get(h.platform, ()) for h in hosts if h.key != host.key)]
    platform_wide = read_by_name(root)
    for k in [k for k in rest if k in platform_wide]:
        rest.remove(k)
        shared.append(f"keeping {k}: playbooks read it by name (a {host.platform} setting)")
    return {"own": own, "shared": shared, "rest": rest}


def plan_remove(root: str, name: str, purge: bool = False) -> Plan:
    host = find(root, name)
    parts = removal(root, name)
    plan = Plan(root, f"Remove host {host.name} ({host.platform}, {host.key}={host.value})")
    plan.notes += parts["shared"]
    plan.removes = parts["own"] + (parts["rest"] if purge else [])
    if parts["rest"] and not purge:
        plan.notes.append(f"keeping {', '.join(parts['rest'])} (--purge removes them)")
    if host.key in _defaults(root):
        plan.sets[host.key] = ""        # set by defaults.env: blank it here, or it comes back
    plan.settle()
    return plan


def plan_remove_many(root: str, names: Sequence[str], purge: bool = False) -> Plan:
    """Several hosts in one plan (the live view's marked hosts): each one's
    settings, and the defaults only they share (removal's `going`)."""
    names = list(dict.fromkeys(names))
    if len(names) == 1:
        return plan_remove(root, names[0], purge)
    hosts = [find(root, n) for n in names]
    plan = Plan(root, f"Remove {len(hosts)} hosts: " + ", ".join(f"{h.name} ({h.platform})" for h in hosts))
    defaults = _defaults(root)
    kept: List[str] = []
    for h in hosts:
        parts = removal(root, h.name, going=names)
        plan.notes += [n for n in parts["shared"] if n not in plan.notes]
        plan.removes += parts["own"] + (parts["rest"] if purge else [])
        kept += [] if purge else [k for k in parts["rest"] if k not in kept]
        if h.key in defaults:
            plan.sets[h.key] = ""        # set by defaults.env: blank it here, or it comes back
    kept = [k for k in kept if k not in plan.removes]
    if kept:
        plan.notes.append(f"keeping {', '.join(kept)} (their other settings: Also remove takes them)")
    plan.settle()
    return plan


def plan_link(root: str, name: str, kind: str, ident: str, alias: str) -> Plan:
    """Link a host's guest to an ssh config Host (STANDARD.md §7.10 rule 5:
    entering it then uses that entry), or with alias "" unlink it."""
    from . import route
    host = find(root, name)
    key = route.link_key(host, kind, ident)
    if alias and not route.ALIAS_RE.match(alias):
        raise HostEditError(f"not an ssh config Host: {alias!r}")
    title = f"Link {host.name} {kind}/{ident} to ssh entry {alias}" if alias else f"Unlink {host.name} {kind}/{ident}"
    plan = Plan(root, title, comment=f"{host.name}'s guests entered through ssh config entries", near=host.key)
    if alias:
        plan.sets[key] = alias
    else:
        plan.removes.append(key)
    plan.settle()
    return plan


def ssh_choices(ssh_config: Optional[str] = None) -> "OrderedDict[str, Dict[str, str]]":
    """ssh config Hosts, each resolved (ssh -G): what import offers."""
    ssh_config = ssh_config or os.environ.get("HOMELAB_SSH_CONFIG") or None
    hosts = S.ssh_hosts(ssh_config)
    return OrderedDict((n, S.resolve(n, hosts[n], ssh_config)) for n in hosts)


def import_platform(root: str, alias: str) -> str:
    """The platform an imported Host gets by default: what its setting's name
    (and an existing <PREFIX>_PLATFORM) says."""
    return H._platform(S.setting_name(alias), config.settings(root))


# ------------------------------------------------------------------ terminal questions

def _ask(question: str, default: str = "", check=None, empty_ok: bool = False) -> str:
    """Ask until the answer passes check (which returns an error or "")."""
    while True:
        raw = S._input(f"{question}{f' [{default}]' if default else ''}: ").strip()
        raw = raw or default
        if not raw and empty_ok:
            return ""
        err = check(raw) if check else ("" if raw else "an answer is needed")
        if not err:
            return raw
        print(f"  {err}")


def _choose_platform(name: str, default: str) -> str:
    labels = [f"{p:<8} {PLATFORM_HELP[p]}" for p in H.PLATFORMS]
    i = S._choose(f"What is {name}?", labels, H.PLATFORMS.index(default) + 1)
    return H.PLATFORMS[i - 1]


def _pick(root: str, name: Optional[str], verb: str) -> str:
    hosts = H.all_hosts(config.settings(root))
    if not hosts:
        raise HostEditError("no hosts yet: h9g hosts add")
    if name is not None:
        return find(root, name).name
    if not S._interactive():
        raise HostEditError(f"which host? h9g hosts {verb} NAME")
    labels = [f"{h.name:<16} {h.platform:<8} {h.key}={h.value}" for h in hosts]
    return hosts[S._choose(f"{verb.capitalize()} which host?", labels) - 1].name


def apply(plan: Plan, yes: bool = False) -> int:
    """Print the plan, ask, write: the CLI's end of add/edit/remove."""
    print(f"\n{plan.title}")
    for note in plan.notes:
        print(f"  {note}")
    if plan.empty:
        print("Nothing to change.")
        return 0
    print(f"\nChanges to {paths.shown(_local(plan.root), plan.root)}:")
    for line in plan.lines():
        print(f"  {line}")
    if not yes:
        if not S._interactive():
            print("Not written (no terminal to confirm): add --yes to write.")
            return 1
        if not S._confirm("Write these?"):
            print("Not written.")
            return 1
    write(plan)
    print(f"Wrote {paths.shown(_local(plan.root), plan.root)} (mode 600).")
    return 0


def add(root: str, name: Optional[str] = None, platform: Optional[str] = None,
        address: Optional[str] = None, port: Optional[str] = None, user: Optional[str] = None,
        yes: bool = False, tags: str = "") -> int:
    interactive = S._interactive()
    settings = config.settings(root)
    # Check every flag before asking anything.
    if name is not None and check_name(root, name):
        raise HostEditError(check_name(root, name))
    platform = _platform_word(platform)
    _flag(address, check_value, "--address")
    _flag(port, check_port, "--port")
    _flag(user, check_user, "--user")
    usage = "h9g hosts add NAME --platform P --address HOST [--port N] [--user U] --yes"
    if name is None:
        if not interactive:
            raise HostEditError(f"which name? {usage}")
        name = _ask("Name of the new host (what you type: h9g NAME ...)", check=lambda v: check_name(root, v))
    detected = name_platform(name)
    if platform is None:
        if interactive:
            platform = _choose_platform(name, detected)
        elif detected != "linux":
            platform = detected                    # the name says it: PVE*, UNRAID*, DOCKER*, HA_*
        else:
            raise HostEditError(f"which platform? --platform {'|'.join(H.PLATFORMS)} ({usage})")
    if address is None:
        if not interactive:
            raise HostEditError(f"which address? --address HOST ({usage})")
        address = _ask(f"Address of {name}: hostname, IP or ssh config Host", check=check_value)
    defaults = H.PLATFORM_DEFAULTS[platform]
    if address not in H._ssh_aliases() and interactive:
        def default_of(i: int) -> str:
            k = defaults[i]
            return f"{k}={settings[k]}" if k and settings.get(k) else "ssh's default"
        if port is None:
            port = _ask(f"ssh port (Enter: {default_of(0)})", check=check_port, empty_ok=True)
        if user is None:
            user = _ask(f"ssh user (Enter: {default_of(1)})", check=check_user, empty_ok=True)
    plan = plan_add(root, name, platform, address, port or "", user or "", tags=tags)
    print(f"\nNew host {name} ({platform}): h9g {name} help")
    return apply(plan, yes)


def edit(root: str, name: Optional[str] = None, platform: Optional[str] = None,
         address: Optional[str] = None, port: Optional[str] = None, user: Optional[str] = None,
         new_name: Optional[str] = None, yes: bool = False, packs: Optional[str] = None, guest_of: Optional[str] = None,
         tags: Optional[str] = None, api: Optional[Dict[str, str]] = None) -> int:
    platform = _platform_word(platform)
    _flag(address, check_value, "--address")
    _flag(port, check_port, "--port")
    _flag(user, check_user, "--user")
    given = any(v is not None for v in (platform, address, port, user, new_name, packs, guest_of, tags)) or bool(api)
    if not given and not S._interactive():
        raise HostEditError("what to change? --name, --address, --port, --user (- removes), --platform")
    name = _pick(root, name, "edit")
    if not given:
        now = current(root, name)
        host: H.Host = now["host"]  # type: ignore[assignment]
        print(f"\n{host.name}: {host.platform}, {host.key}={host.value}"
              + (f", port {now['port']}" if now["port"] else "") + (f", user {now['user']}" if now["user"] else ""))
        print("Enter keeps a value; - removes a port or user.")
        new_name = _ask("Name", host.name, lambda v: "" if v == host.name else check_name(root, v))
        platform = _choose_platform(new_name, host.platform)
        address = _ask("Address (hostname, IP or ssh config Host)", host.value, check_value)
        port = _ask(f"ssh port ({now['port_key']})", str(now["port"]), check_port, empty_ok=True)
        user = _ask(f"ssh user ({now['user_key']})", str(now["user"]), check_user, empty_ok=True)
    chosen = None
    if packs is not None:      # --packs docker,proxmox | none | auto (the platform's: removes the setting)
        chosen = default_packs(root, find(root, name)) if packs.strip() == "auto" else \
            list(H.packs_setting(packs) or ())
    return apply(plan_edit(root, name, platform, address, port, user, new_name, packs=chosen, guest_of=guest_of,
                           tags=tags, api=api), yes)


def remove(root: str, name: Optional[str] = None, purge: Optional[bool] = None,
           yes: bool = False) -> int:
    """Remove a host's setting, its PLATFORM and its own ssh port/user (not a
    platform default other hosts use). Its other <PREFIX>_* settings
    (UNRAID_STACKS_DIR, ...) stay unless --purge, or a yes when asked."""
    name = _pick(root, name, "remove")
    rest = removal(root, name)["rest"]
    if rest and purge is None and S._interactive():
        purge = S._confirm(f"Also remove its other settings ({', '.join(rest)})?")
    return apply(plan_remove(root, name, bool(purge)), yes)


# ------------------------------------------------------------------ CLI

def main(root: str, argv: List[str]) -> int:
    """`h9g hosts add|edit|rm|import ...`"""
    p = argparse.ArgumentParser(prog="h9g hosts", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="verb", required=True)

    def common(sp):
        sp.add_argument("--yes", "-y", action="store_true", help="write without asking (needed without a terminal)")

    for verb, text in (("add", "add a host"), ("edit", "change a host's address, ssh port/user, platform")):
        sp = sub.add_parser(verb, help=text)
        sp.add_argument("name", nargs="?", help="host name (asked if omitted)")
        sp.add_argument("--platform", choices=sorted(H.PLATFORM_WORDS))
        sp.add_argument("--address", help="hostname, IP or ssh config Host")
        sp.add_argument("--port", help="ssh port (- removes it)")
        sp.add_argument("--user", help="ssh user (- removes it)")
        sp.add_argument("--tags", help="its tags: prod,lab (- removes them)")
        if verb == "edit":
            sp.add_argument("--name", dest="new_name", help="rename it: its own settings move to the new name")
            sp.add_argument("--packs", help="only these packs on it: docker,proxmox | none | auto (its platform's)")
            sp.add_argument("--guest-of", help="HOST:KIND/ID: the guest of another host it is (its shell comes here; - removes)")
            for suffix, label in API_FIELDS:      # STANDARD.md §16: settings only, never a token
                sp.add_argument("--api-" + suffix.lower().replace("_", "-"), dest="api_" + suffix.lower(),
                                help=f"<PREFIX>_API_{suffix}: its {label} (empty removes it)"
                                + (" (yes or no)" if suffix == "PLAIN" else ""))
        common(sp)
    sp = sub.add_parser("rm", aliases=["remove"], help="remove a host")
    sp.add_argument("name", nargs="?")
    sp.add_argument("--purge", dest="purge", action="store_true", default=None,
                    help="also remove its other <PREFIX>_* settings")
    sp.add_argument("--keep", dest="purge", action="store_false", help="keep them (don't ask)")
    common(sp)
    sp = sub.add_parser("import", help="add or update a host from a Host in ~/.ssh/config")
    sp.add_argument("alias", nargs="?", help="the ssh config Host (asked if omitted)")
    sp.add_argument("--platform", choices=sorted(H.PLATFORM_WORDS))
    sp.add_argument("--host-key", help="setting that gets the address ('auto': from the Host's name)")
    sp.add_argument("--port-key", help="setting that gets the port, or 'none'")
    sp.add_argument("--user-key", help="setting that gets the user, or 'none'")
    sp.add_argument("--store", choices=["address", "alias"])
    sp.add_argument("--ssh-config", help="ssh config file (default ~/.ssh/config)")
    sp.add_argument("--yes", "-y", action="store_true")
    o = p.parse_args(argv)
    try:
        if o.verb == "add":
            return add(root, o.name, o.platform, o.address, o.port, o.user, o.yes,
                       "" if o.tags in (None, "-", "none") else o.tags)
        if o.verb == "edit":
            return edit(root, o.name, o.platform, o.address, o.port, o.user, o.new_name, o.yes, o.packs,
                        None if o.guest_of is None else ("" if o.guest_of in ("-", "none") else o.guest_of),
                        None if o.tags is None else ("" if o.tags in ("-", "none") else o.tags),
                        {s: getattr(o, "api_" + s.lower()) for s, _ in API_FIELDS
                         if getattr(o, "api_" + s.lower()) is not None})
        if o.verb in ("rm", "remove"):
            return remove(root, o.name, o.purge, o.yes)
        return S.import_ssh(root, o.alias, o.host_key, o.port_key, o.user_key, o.store, o.yes,
                            o.ssh_config, platform=H.PLATFORM_WORDS[o.platform] if o.platform else None)
    except (HostEditError, S.SshImportError) as exc:
        print(f"h9g hosts {o.verb}: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\ncancelled: nothing written")
        return 130
