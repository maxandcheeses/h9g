"""Port-forwards (docs/STANDARD.md §5.2 rule 10): Ctrl-F on a host, a guest or
a row with ports. The one place h9g itself starts ssh, on your machine:

    ssh -N -L 127.0.0.1:LOCAL:TO:PORT [-J JUMP] [-p P] DEST

built only from the TARGET_* settings a playbook there would get (the host's,
or a VM's entered over ssh with its TARGET_JUMP: the context chain), with
every value checked; never a remote command (-N), keys only (BatchMode), and
bound to 127.0.0.1. A forward lasts until it is stopped (`:pf` Ctrl-D) or the
live view quits. Lint `own-ssh` keeps every other ssh in playbooks.
"""

import os
import re
import socket
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

ADDRESS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:%-]*$")      # route.ADDRESS_RE: never starts with -
IPV6_RE = re.compile(r"^[0-9A-Fa-f:]*:[0-9A-Fa-f:.]*(%[A-Za-z0-9]+)?$")   # ::1, fe80::1%eth0
ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9._-]*$")
JUMP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@%\[\]-]*$")     # lib/common.sh's TARGET_JUMP check
PUBLISHED_RE = re.compile(r"(?:^|[\s,])(?:[0-9.]+:|\[[0-9a-f:]*\]:)?(\d+)->(\d+)/(tcp|udp)")


class ForwardError(Exception):
    pass


def port(text) -> int:
    try:
        n = int(str(text).strip())
    except ValueError:
        raise ForwardError(f"not a port: {text!r}")
    if not 1 <= n <= 65535:
        raise ForwardError(f"not a port: {n}")
    return n


def ssh_argv(target: Dict[str, str], local: int, to: str, remote: int,
             ssh_config: Optional[str] = None) -> List[str]:
    """The ssh command of one forward, from TARGET_* settings only."""
    local, remote = port(local), port(remote)
    if not (ADDRESS_RE.match(to) or IPV6_RE.match(to)):
        raise ForwardError(f"not an address: {to!r}")
    argv = ["ssh", "-N", "-o", "ExitOnForwardFailure=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "-o", "StrictHostKeyChecking=accept-new", "-o", "ServerAliveInterval=30"]
    if ssh_config:
        argv += ["-F", ssh_config]
    jump = target.get("TARGET_JUMP", "")
    if jump:
        if not JUMP_RE.match(jump):
            raise ForwardError(f"not a jump host: {jump!r}")
        argv += ["-J", jump]
    tail = f"[{to}]" if ":" in to else to
    argv += ["-L", f"127.0.0.1:{local}:{tail}:{remote}"]
    alias = target.get("TARGET_ALIAS", "")
    if alias:
        if not ALIAS_RE.match(alias):
            raise ForwardError(f"not an ssh config Host: {alias!r}")
        return argv + ["--", alias]
    host, user, p = target.get("TARGET_HOST", ""), target.get("TARGET_USER", ""), target.get("TARGET_PORT", "")
    if not host or not ADDRESS_RE.match(host):
        raise ForwardError(f"no address to reach: {host!r}")
    if user and not USER_RE.match(user):
        raise ForwardError(f"not a user name: {user!r}")
    if p:
        argv += ["-p", str(port(p))]
    return argv + ["--", f"{user}@{host}" if user else host]


def published(text: str) -> List[int]:
    """The host ports a container publishes ("0.0.0.0:8080->80/tcp" -> 8080), tcp only."""
    return list(dict.fromkeys(int(h) for h, _, proto in PUBLISHED_RE.findall(text or "") if proto == "tcp"))


def free(want: int) -> int:
    """`want` when nothing listens on it here, else the next free port above it."""
    for n in list(range(max(1024, want), min(65536, max(1024, want) + 200))) + [0]:
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", n))
                return s.getsockname()[1]
            except OSError:
                continue
    raise ForwardError("no free local port")


@dataclass(eq=False)
class Forward:
    host: str                     # the h9g host it goes through
    what: str                     # what it reaches: "vm/101 web", "container plex", "pve"
    local: int
    to: str
    remote: int
    argv: List[str]
    started: float = field(default_factory=time.time)
    proc: Optional[subprocess.Popen] = None
    error: str = ""

    @property
    def state(self) -> str:
        if self.proc is None:
            return "stopped"
        rc = self.proc.poll()
        return "open" if rc is None else self.error or f"ended (exit {rc})"

    @property
    def url(self) -> str:
        return f"127.0.0.1:{self.local}"


class Forwards:
    """The live view's forwards: started, listed, stopped (all of them on quit)."""

    def __init__(self) -> None:
        self.all: List[Forward] = []
        self.lock = threading.Lock()

    def start(self, f: Forward, wait: float = 1.5) -> Forward:
        """Run its ssh; wait a moment so a refused forward says why."""
        errlog = os.path.join(_state(), f"forward-{os.getpid()}-{f.local}.err")
        with open(errlog, "w") as err:
            f.proc = subprocess.Popen(f.argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
                                      start_new_session=True)   # the live view's Ctrl-C never reaches it
        end = time.time() + wait
        while time.time() < end and f.proc.poll() is None:
            time.sleep(0.05)
        if f.proc.poll() is not None:
            try:
                lines = [ln.strip() for ln in open(errlog, errors="replace") if ln.strip()]
            except OSError:
                lines = []
            f.error = lines[-1] if lines else f"ssh ended (exit {f.proc.returncode})"
        try:
            os.remove(errlog)
        except OSError:
            pass
        with self.lock:
            self.all.append(f)
        return f

    def stop(self, f: Forward) -> None:
        if f.proc is not None and f.proc.poll() is None:
            f.proc.terminate()
            try:
                f.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                f.proc.kill()
        with self.lock:
            if f in self.all:
                self.all.remove(f)

    def stop_all(self) -> None:
        for f in list(self.all):
            self.stop(f)

    def rows(self) -> List[Forward]:
        with self.lock:
            return list(self.all)

    def open_on(self, host: str) -> int:
        return sum(1 for f in self.rows() if f.host == host and f.state == "open")


def _state() -> str:
    from . import paths
    d = paths.state_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d
