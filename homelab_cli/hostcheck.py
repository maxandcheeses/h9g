"""Host names and addresses from settings: `label` turns a setting name into
the host name you type (PVE_HA_HOST -> pve-ha), `target` the (address, port)
to reach it (its port setting, else what ssh would use, else 22). A value
that is an ssh config alias is resolved with `ssh -G` (reading
$HOMELAB_SSH_CONFIG instead of ~/.ssh/config when set).
"""

import os
import shutil
import subprocess
from typing import Dict, Tuple

from .sshimport import ssh_keys

def label(key: str) -> str:
    """PVE_HA_HOST -> pve-ha ; SSH_3DPRINTER_HOST -> 3dprinter"""
    name = key[: -len("_HOST")] if key.endswith("_HOST") else key
    if name.startswith("SSH_") and len(name) > 4:
        name = name[4:]
    return name.lower().replace("_", "-")


def _ssh_g(name: str) -> Dict[str, str]:
    if not shutil.which("ssh") or name.startswith("-"):
        return {}
    cfg = os.environ.get("HOMELAB_SSH_CONFIG")  # same file `config import-ssh` reads
    argv = ["ssh", "-G"] + (["-F", cfg] if cfg else []) + ["--", name]
    try:
        out = subprocess.run(argv, capture_output=True, text=True,
                             timeout=5, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    values = {}
    for row in out.splitlines():
        k, _, v = row.partition(" ")
        if k in ("hostname", "port", "proxyjump", "proxycommand") and v and v.strip().lower() != "none":
            values[k] = v.strip()
    return values


def target(key: str, settings: Dict[str, str]) -> Tuple[str, int]:
    """(address, port) to check for the host in setting `key`."""
    addr, port, _, _ = route(key, settings)
    return addr, port


def route(key: str, settings: Dict[str, str]) -> Tuple[str, int, str, bool]:
    """(address, port, its ssh config ProxyJump ("" none), whether a
    ProxyCommand reaches it) for the host in setting `key`."""
    value = settings.get(key, "")
    resolved = _ssh_g(value)
    ports = ssh_keys(list(settings), key, "PORT")
    port = settings.get(ports[0], "") if ports else ""
    port = port or resolved.get("port", "") or "22"
    return (resolved.get("hostname", value), int(port) if port.isdigit() else 22,
            resolved.get("proxyjump", ""), "proxycommand" in resolved)


def first_jump(jump: str) -> Tuple[str, str, int]:
    """A ProxyJump's first hop ([user@]host[:port], or an ssh config Host):
    (its name as written, the address, the port) to check."""
    hop = jump.split(",")[0].strip()
    if hop.startswith("ssh://"):
        hop = hop[len("ssh://"):]
    name = hop.rpartition("@")[2]
    port = ""
    if name.startswith("[") and "]" in name:          # [v6]:port
        inner, _, rest = name[1:].partition("]")
        name, port = inner, rest.lstrip(":")
    elif name.count(":") == 1:
        name, _, port = name.partition(":")
    resolved = _ssh_g(name)
    port = port or resolved.get("port", "") or "22"
    return name, resolved.get("hostname", name), int(port) if port.isdigit() else 22
