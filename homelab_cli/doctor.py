"""`:doctor` (docs/STANDARD.md §8): what might keep h9g from working, one
finding per check with a fix. No curses here; the live view draws the rows.

    local(root, settings)  # this machine: Python, the runtime, your files, packs, notifications, ssh, the terminal
    host(env, host)        # one host: its address, DNS, the port, ssh (host key, login), its guests

A host's checks never ssh from here: DNS and the port are plain socket
calls (like the hosts table's STATUS), and the ssh step runs the core's
`command` playbook with `true`, as probes do.
"""

import locale
import os
import shutil
import socket
import sys
from dataclasses import dataclass
from typing import Dict, List

from . import access, hostcheck, notify, packedit, paths, prefs, route, runtime, skins
from . import hosts as H

STATES = ("ok", "warn", "fail")


@dataclass
class Finding:
    area: str                   # python, runtime, config, packs, notify, ssh, terminal; a host's: address, dns...
    state: str                  # ok, warn, fail
    text: str
    fix: str = ""


def _try(area: str, fn) -> List[Finding]:
    """A check that broke is a finding too, never a broken doctor."""
    try:
        return fn()
    except Exception as exc:
        return [Finding(area, "fail", f"the check itself failed: {type(exc).__name__}: {exc}")]


# ------------------------------------------------------------------ this machine

def _python() -> List[Finding]:
    v = sys.version_info
    text = f"Python {v.major}.{v.minor}.{v.micro} ({sys.executable})"
    if v < (3, 9):
        return [Finding("python", "fail", text, "h9g needs Python 3.9 or newer")]
    return [Finding("python", "ok", text)]


def _runtime(root: str) -> List[Finding]:
    try:
        cfg = runtime.load_config(root)
    except runtime.RuntimeConfigError as exc:
        return [Finding("runtime", "fail", str(exc), f"fix {paths.shown(paths.user_file(root, 'runtime'))}")]
    if cfg.mode == "system":
        return [Finding("runtime", "ok", "system mode: playbooks run on this machine")]
    out = [Finding("runtime", "ok", f"container mode: {cfg.engine}, image {cfg.image}")]
    try:
        st = runtime.image_status(cfg, root)
    except runtime.ContainerError as exc:
        return out + [Finding("runtime", "fail", str(exc),
                              f"start {cfg.engine}, or use \"mode\": \"system\" in your runtime.json")]
    if st == "missing":
        out.append(Finding("runtime", "warn", f"image {cfg.image} isn't built", "h9g builds it before the first run"))
    elif st == "stale":
        out.append(Finding("runtime", "warn", f"image {cfg.image} is older than container/",
                           "h9g rebuilds it before the next run"))
    else:
        out.append(Finding("runtime", "ok", f"image {cfg.image} is current"))
    return out


def _config(root: str, settings: Dict[str, str]) -> List[Finding]:
    out = []
    local = paths.user_file(root, "local.env")
    if not os.path.exists(local):
        out.append(Finding("config", "warn", f"no {paths.shown(local)} yet", "add a host: n on the hosts table"))
    hosts = H.all_hosts(settings)
    out.append(Finding("config", "ok" if hosts else "warn", f"{len(hosts)} host(s)",
                       "" if hosts else "add one: n on the hosts table (it imports ~/.ssh/config too)"))
    try:
        p = prefs.load()
        out += [Finding("config", "warn", f"settings: {x}", f"fix {prefs.shown_path()} or save it again (,)")
                for x in p.problems] or [Finding("config", "ok", f"settings: {prefs.shown_path()}")]
        out += [Finding("config", "warn", x, "fix it, or pick another skin (, Skin)") for x in skins.load(p["skin"]).problems]
    except prefs.PrefsError as exc:
        out.append(Finding("config", "fail", f"settings: {exc}", f"fix or remove {prefs.shown_path()}"))
    try:
        rules = access.load(root)
        out.append(Finding("config", "ok", f"access rules: {len(rules)}" if rules else "access rules: none (all allowed)"))
    except Exception as exc:
        out.append(Finding("config", "fail", f"access rules: {exc}",
                           f"fix {paths.shown(paths.user_file(root, 'access'))}"))
    left = paths.legacy_files(root)
    if left and not os.environ.get("H9G_NO_MIGRATE"):
        out.append(Finding("config", "warn", f"{len(left)} of your files are still in the checkout",
                           "move them: , then Your files"))
    return out


def _packs(root: str) -> List[Finding]:
    out = []
    for p in packedit.list_packs(root):
        if p.state in packedit.OFFERED:
            continue                                # offered, not added: nothing to fix
        if p.state == "trusted":
            out.append(Finding("packs", "ok", f"{p.name}: trusted at {(p.commit or '')[:12]}"))
        elif p.state == "disabled":
            out.append(Finding("packs", "ok", f"{p.name}: disabled"))
        else:
            out.append(Finding("packs", "warn", f"{p.name}: {p.state}",
                               ":packs, then e on it (review and trust its commit)" if p.state in ("changed", "dirty")
                               else ":packs, then e or X on it"))
    return out or [Finding("packs", "ok", "no packs added (:packs offers the platform packs)")]


def _notify() -> List[Finding]:
    try:
        cfg = notify.load()
    except notify.NotifyError as exc:
        return [Finding("notify", "fail", str(exc), "fix it: docs/notify.example.json shows every key")]
    if cfg is None or not cfg.channels:
        return [Finding("notify", "ok", "no notification channels (docs/notify.example.json)")]
    out = []
    for c in cfg.channels:
        where = c.get("url") or c.get("host") or ""
        try:
            for name in ("token", "password"):
                notify.secret(c, name)
            out.append(Finding("notify", "ok", f"{c['type']} {where}".rstrip()))
        except notify.NotifyError as exc:
            out.append(Finding("notify", "fail", str(exc), "set the variable, or chmod 600 the file"))
    return out


def _api_files(settings: Dict[str, str]) -> List[Finding]:
    """Every host's API settings (STANDARD.md §16): token files 0600 and
    yours, a pin or CA for https, plain http only when allowed."""
    from . import connect
    out = []
    for h in H.all_hosts(settings):
        api = connect.api_of(h.settings(settings)) if h.api else None
        if api is None:
            continue
        bad = connect.problems(api)
        out += [Finding("api", "fail", f"{h.name}: {b}", "fix it in its settings (e on the host)") for b in bad]
        if not bad:
            out.append(Finding("api", "ok", f"{h.name}: {api.url} ({'pin' if api.pin else 'CA' if api.ca else 'plain http'})"))
        if api.plain and api.url.startswith("http://"):
            out.append(Finding("api", "warn", f"{h.name}: plain http: its token crosses the network unencrypted",
                               "an https URL and a pin (:<host> doctor shows it)"))
    return out


def _der(data: bytes, at: int):
    """One DER element at `at`: (tag, start of its content, end)."""
    tag, n = data[at], data[at + 1]
    at += 2
    if n & 0x80:
        size = int.from_bytes(data[at:at + (n & 0x7f)], "big")
        at += n & 0x7f
    else:
        size = n
    return tag, at, at + size


def server_pin(addr: str, port: int, timeout: float = 5) -> str:
    """The pin of the key an https server presents (sha256// of its
    certificate's SubjectPublicKeyInfo, curl's --pinnedpubkey form). Only the
    TLS handshake: nothing is sent, nothing verified (that's what the pin is for)."""
    import base64
    import hashlib
    import ssl
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2   # what curl asks of it too
    with socket.create_connection((addr, port), timeout=timeout) as raw:
        with ctx.wrap_socket(raw, server_hostname=addr if not addr.replace(".", "").isdigit() else None) as s:
            cert = s.getpeercert(binary_form=True)
    _, at, _ = _der(cert, 0)                       # Certificate
    _, at, _ = _der(cert, at)                      # tbsCertificate: its fields
    fields = []
    while len(fields) < 7:
        tag, start, end = _der(cert, at)
        fields.append((tag, at, end))
        at = end
    if fields[0][0] != 0xA0:                       # no [0] version (v1): one field fewer
        fields.insert(0, (0xA0, 0, 0))
    _, spki_at, spki_end = fields[6]               # version, serial, signature, issuer, validity, subject, SPKI
    return "sha256//" + base64.b64encode(hashlib.sha256(cert[spki_at:spki_end]).digest()).decode()


PIN_HOW = ("check it is the server's own first (on it: openssl x509 -in CERT -pubkey -noout | openssl pkey -pubin "
           "-outform der | openssl dgst -sha256 -binary | base64; Proxmox's CERT: /etc/pve/local/pve-ssl.pem)")


def _api_host(env: "route.Env", h: H.Host, settings: Dict[str, str]) -> List[Finding]:
    """A host's API connection (STANDARD.md §16 rule 5): its settings, the
    URL's DNS and port, the server's key pin, then its platform's hidden
    api-check action (the token and what it may do)."""
    import urllib.parse
    from . import connect, protocol
    api = connect.api_of(h.settings(settings))
    if api is None:
        return []
    u = urllib.parse.urlsplit(api.url)
    addr, port = u.hostname or "", u.port or (443 if u.scheme == "https" else 80)
    out: List[Finding] = []
    bad = [b for b in connect.problems(api) if "never used unverified" not in b]
    if bad:
        return [Finding("api", "fail", b, "fix it in its settings (e on the host)") for b in bad]
    try:
        socket.getaddrinfo(addr, port, proto=socket.IPPROTO_TCP)
        with socket.create_connection((addr, port), timeout=4):
            out.append(Finding("api", "ok", f"{api.url}: {addr}:{port} answers"))
    except OSError as exc:
        return out + [Finding("api", "fail", f"{api.url}: {exc.strerror or exc}", f"is its API up? {api.setting('URL')}?")]
    if u.scheme == "https" and (api.pin or not api.ca):          # a CA (or the system's) verifies it instead
        try:
            pin = server_pin(addr, port)
        except (OSError, ValueError, IndexError) as exc:
            return out + [Finding("api", "fail", f"no TLS from {addr}:{port}: {exc}", "is the URL https?")]
        if api.pin and api.pin != pin:
            return out + [Finding("api", "fail", f"the server's key pin is {pin}, not {api.setting('PIN')}'s",
                                  f"if it was renewed: {PIN_HOW}, then set {api.setting('PIN')}={pin}")]
        if not api.pin and not api.ca:
            return out + [Finding("api", "fail", f"no {api.setting('PIN')} or {api.setting('CA')}: the server's pin is {pin}",
                                  f"{PIN_HOW}, then set {api.setting('PIN')}={pin}")]
        if api.pin:
            out.append(Finding("api", "ok", f"the server's key matches {api.setting('PIN')}"))
    check = next(((n, s) for n, s in route.host_playbooks(env.root, h).items()
                  if s.is_group and "api-check" in s.allowed_actions()), None)
    if check is None:
        return out + [Finding("api", "warn", f"{h.platform}'s pack has no api-check action: the token isn't tried",
                              "its actions say what they need when they run")]
    try:
        rc, got, err = env.capture(check[1].id, ["--action", "api-check"], h.settings(settings))
    except Exception as exc:
        return out + [Finding("api", "fail", f"api-check didn't run: {exc}")]
    checks = protocol.parse(got).checks
    out += [Finding("api", c.state, c.text) for c in checks]
    if rc != 0 and not checks:
        last = [l for l in err.splitlines() if l.strip()]
        out.append(Finding("api", "fail", f"api-check: exit {rc}: {last[-1] if last else 'no message'}"))
    return out


def _ssh() -> List[Finding]:
    if not shutil.which("ssh"):
        return [Finding("ssh", "fail", "no ssh client", "install OpenSSH's client")]
    out = [Finding("ssh", "ok", f"ssh: {shutil.which('ssh')}")]
    cfg = os.environ.get("HOMELAB_SSH_CONFIG") or os.path.expanduser("~/.ssh/config")
    if os.path.exists(cfg) and not os.access(cfg, os.R_OK):
        out.append(Finding("ssh", "warn", f"can't read {cfg}", f"chmod 600 {cfg}"))
    if not os.environ.get("SSH_AUTH_SOCK"):
        keys = [k for k in ("id_ed25519", "id_ecdsa", "id_rsa") if os.path.exists(os.path.expanduser(f"~/.ssh/{k}"))]
        if not keys:
            out.append(Finding("ssh", "warn", "no ssh agent and no key in ~/.ssh",
                               "ssh-keygen -t ed25519, then ssh-copy-id to your hosts"))
    return out


def _terminal(colors: int = 0) -> List[Finding]:
    out = []
    term = os.environ.get("TERM", "")
    if not term or term == "dumb":
        out.append(Finding("terminal", "warn", f"TERM is '{term}'", "use a terminal that sets TERM (xterm-256color)"))
    else:
        out.append(Finding("terminal", "ok" if colors == 0 or colors >= 8 else "warn",
                           f"TERM={term}" + (f", {colors} colours" if colors else "")))
    enc = locale.getpreferredencoding(False).lower().replace("-", "")
    if enc != "utf8":
        out.append(Finding("terminal", "warn", f"the locale's encoding is {enc}, not UTF-8",
                           "export LANG=en_US.UTF-8 (or another UTF-8 locale)"))
    return out


def local(root: str, settings: Dict[str, str], colors: int = 0) -> List[Finding]:
    out: List[Finding] = []
    for area, fn in (("python", _python), ("runtime", lambda: _runtime(root)),
                     ("config", lambda: _config(root, settings)), ("packs", lambda: _packs(root)),
                     ("notify", _notify), ("api", lambda: _api_files(settings)), ("ssh", _ssh),
                     ("terminal", lambda: _terminal(colors))):
        out += _try(area, fn)
    return out


# ------------------------------------------------------------------ one host

SSH_PROBLEMS = (   # (stderr text, state, what it means, the fix; {dest} {addr} {key} filled in)
    ("REMOTE HOST IDENTIFICATION HAS CHANGED", "host key changed: it isn't the machine ssh knew",
     "if you reinstalled it: ssh-keygen -R {addr}; otherwise find out why first"),
    ("Host key verification failed", "host key not accepted",
     "ssh {dest} once by hand to check and accept its key"),
    ("Permission denied", "login refused (h9g never asks for a password)",
     "ssh-copy-id {dest}, or the right user in {key}'s settings"),
    ("Too many authentication failures", "login refused: too many keys offered",
     "IdentitiesOnly yes and the key in ~/.ssh/config"),
    ("Connection refused", "the ssh port refused the connection", "is sshd running there?"),
    ("timed out", "timed out", "is it up? a firewall?"),
    ("Could not resolve hostname", "can't resolve the name", "fix {key}, or an ~/.ssh/config Host"),
)


def host(env: "route.Env", h: H.Host) -> List[Finding]:
    """A host, step by step; a step that fails ends it (the next would only
    fail too). Its API connection, when it has one, is checked on its own."""
    settings = env.settings()
    out = _ssh_host(env, h, settings)
    if h.api:
        out += _try("api", lambda: _api_host(env, h, settings))
    return out


def _ssh_host(env: "route.Env", h: H.Host, settings: Dict[str, str]) -> List[Finding]:
    out = []
    try:
        addr, port = hostcheck.target(h.key, settings)
    except Exception as exc:
        return [Finding("address", "fail", f"{h.key}: {exc}", "fix it: e on the hosts table")]
    if h.port.isdigit() and not h.alias:
        port = int(h.port)
    via = " (an ~/.ssh/config Host)" if h.alias else ""
    out.append(Finding("address", "ok", f"{h.key}={h.value}: {addr} port {port}{via}"))
    try:
        ips = sorted({i[4][0] for i in socket.getaddrinfo(addr, port, proto=socket.IPPROTO_TCP)})
        out.append(Finding("dns", "ok", f"{addr}: {', '.join(ips[:4])}"))
    except (OSError, UnicodeError) as exc:
        return out + [Finding("dns", "fail", f"can't resolve {addr}: {exc}",
                              f"fix {h.key} (e on the hosts table), or your DNS")]
    try:
        with socket.create_connection((addr, port), timeout=4):
            out.append(Finding("port", "ok", f"{addr}:{port} answers"))
    except OSError as exc:
        return out + [Finding("port", "fail", f"{addr}:{port}: {exc.strerror or exc}",
                              "is it up and sshd running? a firewall? the port in its settings?")]
    try:
        rc, _, err = env.capture("command", ["--command", "true"], h.settings(settings))
    except Exception as exc:
        return out + [Finding("ssh", "fail", f"didn't run: {exc}")]
    dest = h.value if h.alias else f"{h.user + '@' if h.user else ''}{addr}"
    if rc != 0:
        for needle, what, fix in SSH_PROBLEMS:
            if needle in err:
                return out + [Finding("ssh", "fail", what, fix.format(dest=dest, addr=addr, key=h.key))]
        last = [l for l in err.splitlines() if l.strip()]
        return out + [Finding("ssh", "fail", f"exit {rc}: {last[-1].strip() if last else 'no message'}")]
    out.append(Finding("ssh", "ok", "logged in with a key (host key known)"))
    if h.has_guests:
        try:
            _, guests = route.list_guests(env, h)
            out.append(Finding("guests", "ok", f"{len(guests)} guest(s) listed"))
        except Exception as exc:
            out.append(Finding("guests", "fail", f"listing its guests: {exc}",
                               f"a d on it shows more; {h.platform}'s pack in :packs"))
    return out


def worst(findings: List[Finding]) -> str:
    return max((f.state for f in findings), key=STATES.index, default="ok")
