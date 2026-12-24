"""Hosts and guests: the things `h9g <host> ...` acts on.

Hosts are the *_HOST settings in config/local.env (PVE_HA_HOST -> host
"pve-ha"). Their platform comes from <PREFIX>_PLATFORM if set, else the
setting's name: PVE* is proxmox, UNRAID* unraid, HA_* haos, DOCKER_* docker,
anything else linux. Guests are a Proxmox host's VMs and containers, an Unraid
host's Docker containers and VMs, or a Docker host's containers, as listed by
the platform's guests playbook.
"""

import json
import os
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from . import hostcheck, sshimport

PLATFORMS = ("proxmox", "unraid", "haos", "docker", "linux")
GUEST_PLATFORMS = ("proxmox", "unraid", "docker")
# Guest kinds per platform: the `kind` in `h9g <host> kind/name <verb>`.
GUEST_KINDS = {"proxmox": ("ct", "vm"), "unraid": ("docker", "vm"), "docker": ("docker",)}
# Words that name a platform on the command line.
PLATFORM_WORDS = {"proxmox": "proxmox", "pve": "proxmox", "unraid": "unraid",
                  "haos": "haos", "home-assistant": "haos", "docker": "docker", "linux": "linux"}
# Playbook page per platform; every platform also gets playbooks/linux.
PAGE = {"proxmox": "proxmox", "unraid": "unraid", "haos": "home-assistant", "docker": "docker",
        "linux": "linux"}
# A host's capabilities (STANDARD.md §7.10): the words a v3 playbook's `for`
# matches, in rank order (the first wins a name clash; linux, which every
# host has, last). An Unraid server runs Docker, so it is `docker` too.
CAPS = {"proxmox": ("proxmox", "linux"), "unraid": ("unraid", "docker", "linux"), "docker": ("docker", "linux"),
        "haos": ("haos", "linux"), "linux": ("linux",)}
SHARED_PAGE = "linux"
# A host's own choice of packs: <PREFIX>_PACKS=docker,proxmox (none: no pack).
# Unset, it gets its platform's (its page's pack, the extras, the guest pages).
# Variables the docker CLI itself reads: never a host, even in local.env.
NOT_HOSTS = ("DOCKER_HOST",)
PLATFORM_DEFAULTS = {"proxmox": ("PVE_SSH_PORT", "PVE_SSH_USER"),
                     "unraid": ("UNRAID_SSH_PORT", "UNRAID_SSH_USER"),
                     "haos": ("HA_SSH_PORT", "HA_SSH_USER"),   # the SSH add-on, not 22222
                     "docker": ("DOCKER_SSH_PORT", "DOCKER_SSH_USER"),
                     "linux": ("", "")}
HOST_KEY = re.compile(r"^[A-Z][A-Z0-9_]*_HOST$")
GUEST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$")   # guest names/ids passed on
FORMATS = ("table", "wide", "json", "name")


class HostError(Exception):
    pass


@dataclass
class Host:
    name: str
    key: str
    platform: str
    value: str
    port: str = ""
    user: str = ""
    alias: bool = False   # value is a Host in the ssh config
    packs: Optional[Tuple[str, ...]] = None   # <PREFIX>_PACKS: only these packs (None: its platform's)
    guest_of: str = ""    # <PREFIX>_GUEST_OF: "HOST:KIND/ID", the guest this host is (its shell comes here)
    tags: Tuple[str, ...] = ()   # <PREFIX>_TAGS: prod,lab (the live view's 1-9, :hosts TAG, Ctrl-G)
    api: bool = False     # <PREFIX>_API_URL is set: it has an API connection beside ssh (STANDARD.md §16)

    @property
    def page(self) -> str:
        return PAGE[self.platform]

    @property
    def caps(self) -> Tuple[str, ...]:
        """Its capabilities, first wins: its platform's, then (with
        <PREFIX>_PACKS) each pack it names as a word (docker on a linux host
        that runs Docker), then linux."""
        own = CAPS.get(self.platform, ("linux",))[:-1]
        extra = tuple(p for p in (self.packs or ()) if p not in own and p not in (SHARED_PAGE, self.page))
        return own + extra + (SHARED_PAGE,)

    def shows_pack(self, name: str) -> bool:
        """Whether a pack's playbooks are offered on it (<PREFIX>_PACKS)."""
        return self.packs is None or name in self.packs

    @property
    def has_guests(self) -> bool:
        return self.platform in GUEST_PLATFORMS

    def target(self) -> Dict[str, str]:
        """TARGET_* settings that make a playbook use this host without asking."""
        # TARGET_KEY: its setting, so playbooks can read <PREFIX>_* (NAS_STACKS_DIR).
        # TARGET_PLATFORM: so a pack, which can't name per-host settings, can
        # fall back on the platform's (UNRAID_STACKS_DIR).
        if self.alias:
            return {"TARGET_ALIAS": self.value, "TARGET_KEY": self.key, "TARGET_PLATFORM": self.platform}
        out = {"TARGET_HOST": self.value, "TARGET_KEY": self.key, "TARGET_PLATFORM": self.platform}
        if self.port:
            out["TARGET_PORT"] = self.port
        if self.user:
            out["TARGET_USER"] = self.user
        return out

    def settings(self, settings: Dict[str, str]) -> Dict[str, str]:
        s = dict(settings)
        s.update(self.target())
        return s

    def as_dict(self) -> Dict:
        return {"name": self.name, "platform": self.platform, "setting": self.key, "value": self.value,
                "port": self.port, "user": self.user, "ssh_alias": self.alias, "tags": list(self.tags)}


def _platform(key: str, settings: Dict[str, str]) -> str:
    explicit = settings.get(sshimport.group_prefix(key) + "PLATFORM", "").strip().lower()
    if explicit in PLATFORM_WORDS:
        return PLATFORM_WORDS[explicit]
    name = key[4:] if key.startswith("SSH_") else key
    if name.startswith(("PVE", "PROXMOX")):
        return "proxmox"
    if name.startswith("UNRAID"):
        return "unraid"
    if name.startswith(("HA_", "HAOS")):
        return "haos"
    if name.startswith("DOCKER"):
        return "docker"
    return "linux"


def _ssh_aliases() -> set:
    try:
        return set(sshimport.ssh_hosts(os.environ.get("HOMELAB_SSH_CONFIG") or None))
    except Exception:  # an unreadable ssh config just means no aliases
        return set()


def all_hosts(settings: Dict[str, str]) -> List[Host]:
    aliases = _ssh_aliases()
    keys = list(settings)
    out: List[Host] = []
    seen = set()
    for key in keys:
        value = settings.get(key, "").strip()
        if not value or not HOST_KEY.match(key) or key.startswith(("HOMELAB_", "TARGET_")) or key in NOT_HOSTS:
            continue
        platform = _platform(key, settings)

        def pick(word: str, default_key: str) -> str:
            # Only the host's own ssh port/user (sshimport.ssh_keys).
            for k in sshimport.ssh_keys(keys, key, word):
                if settings.get(k):
                    return settings[k]
            return settings.get(default_key, "") if default_key else ""

        port_key, user_key = PLATFORM_DEFAULTS[platform]
        name = hostcheck.label(key)
        if name in seen:
            name = key.lower()
        seen.add(name)
        out.append(Host(name, key, platform, value, pick("PORT", port_key), pick("USER", user_key),
                        alias=value in aliases, packs=packs_setting(settings.get(sshimport.group_prefix(key) + "PACKS")),
                        guest_of=guest_of_setting(settings.get(sshimport.group_prefix(key) + "GUEST_OF", "")),
                        tags=tags_setting(settings.get(sshimport.group_prefix(key) + "TAGS", "")),
                        api=bool(settings.get(sshimport.group_prefix(key) + "API_URL", "").strip())))
    return out


GUEST_OF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}:[a-z][a-z0-9]{0,15}/[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def guest_of_setting(value: str) -> str:
    """<PREFIX>_GUEST_OF as written (`pve:vm/100`, or `pve vm/100` by hand)
    -> `pve:vm/100`; "" when empty or not that shape."""
    v = ":".join(value.split()) if ":" not in value else value.strip()
    return v if GUEST_OF_RE.match(v) else ""


def check_guest_of(value: str) -> str:
    """<PREFIX>_GUEST_OF: empty, or `HOST:KIND/ID` (pve:vm/100)."""
    if not value.strip() or guest_of_setting(value):
        return ""
    return "HOST:KIND/ID, like: pve:vm/100 (the guest this host is)"


def guest_host(hosts: List[Host], host: Host, refs) -> Optional[Host]:
    """The host that says it is one of host's guests (<PREFIX>_GUEST_OF:
    `HOST:KIND/ID`), by any of refs (kind/id, kind/name); None if none does."""
    refs = {r for r in refs if r}
    for h in hosts:
        parent, _, ref = h.guest_of.partition(":")
        if h is not host and ref in refs and find([host], parent) is host:
            return h
    return None


def packs_setting(value: Optional[str]) -> Optional[Tuple[str, ...]]:
    """<PREFIX>_PACKS -> the pack names (`none`: no pack), or None when unset."""
    if value is None or not value.strip():
        return None
    words = [w for w in re.split(r"[\s,]+", value.strip()) if w]
    return () if words == ["none"] else tuple(dict.fromkeys(words))


TAG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def tags_setting(value: Optional[str]) -> Tuple[str, ...]:
    """<PREFIX>_TAGS (`prod,lab` or `prod lab`) -> its tags, in order, once
    each; words that aren't tags (a-z, 0-9, _ and -) are left out."""
    words = [w.lower() for w in re.split(r"[\s,]+", (value or "").strip()) if w]
    return tuple(dict.fromkeys(w for w in words if TAG_RE.match(w)))


def check_tags(value: str, names: Sequence[str] = ()) -> str:
    """<PREFIX>_TAGS as typed: empty, or tags separated by commas or spaces.
    A tag can't be a host's name (`:hosts WORD` means either)."""
    words = [w.lower() for w in re.split(r"[\s,]+", (value or "").strip()) if w]
    bad = [w for w in words if not TAG_RE.match(w)]
    if bad:
        return f"tags are a-z, 0-9, _ and - (up to 32), separated by commas: not {', '.join(bad)}"
    clash = [w for w in words if w in names]
    return f"{', '.join(clash)} is a host's name: pick another tag" if clash else ""


def all_tags(hosts: List[Host], order: Sequence[str] = ()) -> List[str]:
    """Every tag the hosts have: those `order` names first (the Tag order
    setting), then the rest alphabetically."""
    have = sorted({t for h in hosts for t in h.tags})
    return [t for t in order if t in have] + [t for t in have if t not in order]


def find(hosts: List[Host], word: str) -> Optional[Host]:
    for match in (lambda h: h.name == word, lambda h: h.key == word,
                  lambda h: h.value == word, lambda h: h.name.lower() == word.lower()):
        found = [h for h in hosts if match(h)]
        if found:
            return found[0]
    return None


def reachable(host: Host, settings: Dict[str, str], timeout: float = 2.0) -> Tuple[Optional[bool], str]:
    """(up, the address shown): its ssh port answers. Through an ssh config
    ProxyJump: its first jump's does ("... via JUMP"). Through a ProxyCommand
    h9g can't tell: None (status_word: "via proxy")."""
    addr, port, jump, proxy = hostcheck.route(host.key, settings)
    if host.port.isdigit() and not host.alias:
        port = int(host.port)
    shown = f"{addr}:{port}"
    if proxy:
        return None, f"{shown} (ProxyCommand)"
    check = (addr, port)
    if jump:
        name, jaddr, jport = hostcheck.first_jump(jump)
        check, shown = (jaddr, jport), f"{shown} via {name}"
    try:
        with socket.create_connection(check, timeout=timeout):
            return True, shown
    except (OSError, ValueError):
        return False, shown


def status_word(up: Optional[bool]) -> str:
    """A checked host's STATUS: up, unreachable, or via proxy (a ProxyCommand: h9g can't tell)."""
    return "up" if up else "unreachable" if up is False else "via proxy"


def status(hosts: List[Host], settings: Dict[str, str]) -> Dict[str, Tuple[bool, str]]:
    if not hosts:
        return {}
    with ThreadPoolExecutor(max_workers=min(8, len(hosts))) as pool:
        return dict(zip([h.name for h in hosts], pool.map(lambda h: reachable(h, settings), hosts)))


def pick(hosts: List[Host], platform: Optional[str] = None) -> Host:
    """The one host of a platform; with several, say which there are."""
    fits = [h for h in hosts if platform is None or h.platform == platform]
    what = f"{platform} host" if platform else "host"
    if len(fits) == 1:
        return fits[0]
    if not fits:
        raise HostError(f"no {what} configured: add one in h9g (n on the hosts table)")
    raise HostError(f"which {what}? name it: {', '.join(h.name for h in fits)}")


# ------------------------------------------------------------------ guests

@dataclass
class Guest:
    kind: str       # vm, ct, docker
    id: str
    status: str
    name: str
    host: str = ""  # the Proxmox cluster member / hostname it runs on
    cpu: str = ""
    mem: int = 0
    maxmem: int = 0
    uptime: int = 0
    info: str = ""
    addresses: str = ""   # comma-separated IPs (Docker: one per network)
    via: Optional["Host"] = field(default=None, repr=False, compare=False)   # the host it was listed through

    @property
    def ref(self) -> str:
        """How the CLI names it: kind/id (`ct/101`, `docker/plex`)."""
        return f"{self.kind}/{self.id}"

    def as_dict(self) -> Dict:
        return {"kind": self.kind, "id": self.id, "name": self.name, "status": self.status,
                "host": self.host, "cpu_percent": float(self.cpu) if self.cpu else None,
                "mem": self.mem or None, "maxmem": self.maxmem or None,
                "uptime": self.uptime or None, "info": self.info,
                "addresses": [a for a in self.addresses.split(",") if a]}


def human_bytes(n: int) -> str:
    if not n:
        return "-"
    for unit in ("B", "K", "M", "G", "T"):
        if n < 1024 or unit == "T":
            return f"{n:.0f}{unit}" if unit in ("B", "K") else f"{n:.1f}{unit}"
        n /= 1024
    return "-"


def human_age(sec: int) -> str:
    if not sec:
        return "-"
    d, rest = divmod(sec, 86400)
    h, rest = divmod(rest, 3600)
    m = rest // 60
    return f"{d}d{h}h" if d else f"{h}h{m}m" if h else f"{m}m"


KIND_LABEL = {"vm": "vm", "ct": "container", "docker": "docker"}


def table(headers: List[str], rows: List[List[str]]) -> str:
    widths = [max([len(h)] + [len(r[i]) for r in rows]) for i, h in enumerate(headers)]
    fmt = "   ".join("{:<%d}" % w for w in widths)
    return "\n".join(fmt.format(*r).rstrip() for r in [headers] + rows)


def render_guests(guests: List[Guest], fmt: str, show_host: bool) -> str:
    if fmt == "json":
        return json.dumps([g.as_dict() for g in guests], indent=2)
    if fmt == "name":
        return "\n".join(g.id for g in guests)
    same = all(g.id == g.name for g in guests)
    headers = ([] if same else ["ID"]) + ["NAME", "KIND", "STATUS"]
    if show_host or fmt == "wide":
        headers.append("ON")
    ips = any(g.addresses for g in guests)
    if fmt == "wide":
        headers += (["IP"] if ips else []) + ["CPU", "MEM", "UPTIME", "INFO"]
    rows = []
    for g in guests:
        r = ([] if same else [g.id]) + [g.name, KIND_LABEL.get(g.kind, g.kind), g.status]
        if show_host or fmt == "wide":
            r.append(g.host or "-")
        if fmt == "wide":
            mem = f"{human_bytes(g.mem)}/{human_bytes(g.maxmem)}" if g.maxmem else "-"
            r += ([g.addresses or "-"] if ips else []) \
                + [f"{g.cpu}%" if g.cpu else "-", mem, human_age(g.uptime), g.info or "-"]
        rows.append(r)
    return table(headers, rows) if rows else "No guests."


def render_hosts(hosts: List[Host], st: Dict[str, Tuple[bool, str]], fmt: str) -> str:
    if fmt == "json":
        out = []
        for h in hosts:
            d = h.as_dict()
            if h.name in st:
                d["reachable"], d["address"] = st[h.name]
            out.append(d)
        return json.dumps(out, indent=2)
    if fmt == "name":
        return "\n".join(h.name for h in hosts)
    headers = ["NAME", "PLATFORM", "STATUS", "ADDRESS"]
    if fmt == "wide":
        headers += ["SETTING", "VALUE", "PORT", "USER"]
    rows = []
    for h in hosts:
        up, addr = st.get(h.name, (False, "?"))
        r = [h.name, h.platform, status_word(up), addr]
        if fmt == "wide":
            via = "ssh config" if h.alias else ""
            r += [h.key, h.value + (" (ssh alias)" if h.alias else ""), via or h.port or "-", via or h.user or "-"]
        rows.append(r)
    return table(headers, rows) if rows else "No hosts: add one in h9g (n on the hosts table)"
