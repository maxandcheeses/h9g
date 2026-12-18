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
from typing import Dict, List, Optional, Tuple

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
# More pages a platform gets after its own (and before playbooks/linux): an
# Unraid server runs Docker, so it also gets the docker page. Its own page wins
# on a name clash (unraid/guests/, unraid/debug/).
EXTRA_PAGES = {"unraid": ("docker",)}
# Pages a platform gets for its guests only: a playbook there is offered only
# when its @guests names one of the platform's guest kinds (docker/compose,
# docker/tunnel and docker/stack run Docker inside a Proxmox container with
# `pct exec`, STANDARD.md §7.2.3). Its own and the extra pages win on a clash.
GUEST_PAGES = {"proxmox": ("docker",)}
SHARED_PAGE = "linux"
# The platform a page is for (`for` in a v3 manifest names platforms): the
# home-assistant page is haos's.
PAGE_PLATFORM = {page: platform for platform, page in PAGE.items()}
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

    @property
    def page(self) -> str:
        return PAGE[self.platform]

    @property
    def pages(self) -> Tuple[str, ...]:
        """Its playbook pages, first wins: its own, extras (with packs: the
        page of each pack it names: docker on a linux host), then linux,
        then the pages it gets for its guests."""
        if self.packs is None:
            extra = EXTRA_PAGES.get(self.platform, ())
        else:
            extra = tuple(p for p in self.packs if p not in (self.page, SHARED_PAGE))
        return (self.page,) + extra + (SHARED_PAGE,) + self.guest_pages

    @property
    def guest_pages(self) -> Tuple[str, ...]:
        """Pages it gets only for its guests (Proxmox's docker page, for its
        CTs); one its packs name is its own page instead."""
        return tuple(p for p in GUEST_PAGES.get(self.platform, ()) if self.packs is None or p not in self.packs)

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
                "port": self.port, "user": self.user, "ssh_alias": self.alias}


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
                        guest_of=guest_of_setting(settings.get(sshimport.group_prefix(key) + "GUEST_OF", ""))))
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


def find(hosts: List[Host], word: str) -> Optional[Host]:
    for match in (lambda h: h.name == word, lambda h: h.key == word,
                  lambda h: h.value == word, lambda h: h.name.lower() == word.lower()):
        found = [h for h in hosts if match(h)]
        if found:
            return found[0]
    return None


def reachable(host: Host, settings: Dict[str, str], timeout: float = 2.0) -> Tuple[bool, str]:
    addr, port = hostcheck.target(host.key, settings)
    if host.port.isdigit() and not host.alias:
        port = int(host.port)
    try:
        with socket.create_connection((addr, port), timeout=timeout):
            return True, f"{addr}:{port}"
    except (OSError, ValueError):
        return False, f"{addr}:{port}"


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


def parse_guests(text: str) -> Tuple[str, List[Guest]]:
    """The guests playbooks' --list output -> (hostname, guests)."""
    local = ""
    guests: List[Guest] = []
    for line in text.splitlines():
        if line.startswith("#host\t"):
            local = line.split("\t", 1)[1].strip()
            continue
        f = line.rstrip("\r\n").split("\t")
        if len(f) < 4 or f[0] not in ("vm", "ct", "docker"):
            continue   # status messages from the playbook
        f += [""] * (11 - len(f))
        num = lambda v: int(v) if v.isdigit() else 0   # noqa: E731
        guests.append(Guest(f[0], f[1], f[2], f[3], f[4], f[5], num(f[6]), num(f[7]), num(f[8]), f[9], f[10]))
    return local, guests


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
        r = [h.name, h.platform, "up" if up else "unreachable", addr]
        if fmt == "wide":
            via = "ssh config" if h.alias else ""
            r += [h.key, h.value + (" (ssh alias)" if h.alias else ""), via or h.port or "-", via or h.user or "-"]
        rows.append(r)
    return table(headers, rows) if rows else "No hosts: add one in h9g (n on the hosts table)"
