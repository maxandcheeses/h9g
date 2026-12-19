"""Watch notifications (docs/STANDARD.md §7.11 rule 5): notify.json in the
config folder names channels; Notifier.observe(result) is told each watch
result and sends when a finding's state changed. Standard library only.

    {"channels": [{"type": "ntfy", "url": "https://ntfy.example.org/homelab", "token_env": "NTFY_TOKEN"},
                  {"type": "email", "host": "smtp.example.org", "user": "me", "password_file": "~/.config/h9g/smtp",
                   "from": "h9g@example.org", "to": ["me@example.org"]},
                  {"type": "desktop"}],
     "send": "fail", "recoveries": true, "quiet": {"from": "22:00", "to": "07:00"}}

Secrets come only from an environment variable (*_env) or a file only you
can read (*_file, mode 0600); a literal token or password is refused.
"""

import json
import os
import re
import shutil
import smtplib
import ssl
import stat
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Callable, Dict, List, Optional, Tuple

from . import paths

TYPES = ("ntfy", "gotify", "webhook", "email", "desktop")
KEYS = {"ntfy": {"url", "token_env", "token_file"},
        "gotify": {"url", "token_env", "token_file"},
        "webhook": {"url", "token_env", "token_file"},
        "email": {"host", "port", "user", "password_env", "password_file", "from", "to"},
        "desktop": set()}
NEEDS = {"ntfy": ("url",), "gotify": ("url",), "webhook": ("url",), "email": ("host", "from", "to"), "desktop": ()}
TOP_KEYS = {"channels", "send", "recoveries", "quiet", "_comment"}
TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
URL_RE = re.compile(r"^https?://[^\s/?#]+[^\s]*$")
ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
RANK = {"ok": 0, "warn": 1, "fail": 2}
TIMEOUT = 10


class NotifyError(Exception):
    pass


def config_path() -> str:
    return os.path.join(paths.config_dir(), "notify.json")


@dataclass
class Config:
    channels: List[Dict] = field(default_factory=list)
    send: str = "fail"                     # the least a change must reach to send: fail or warn
    recoveries: bool = True
    quiet: Optional[Tuple[str, str]] = None


def check(data) -> List[str]:
    """What is wrong with notify.json's content (empty: nothing)."""
    p: List[str] = []
    if not isinstance(data, dict):
        return ["a JSON object"]
    for k in sorted(set(data) - TOP_KEYS):
        p.append(f"{k}: unknown key")
    if data.get("send", "fail") not in ("fail", "warn"):
        p.append("send: fail or warn")
    if not isinstance(data.get("recoveries", True), bool):
        p.append("recoveries: true or false")
    q = data.get("quiet")
    if q is not None and not (isinstance(q, dict) and set(q) == {"from", "to"}
                              and all(isinstance(q[k], str) and TIME_RE.match(q[k]) for k in q)):
        p.append('quiet: {"from": "22:00", "to": "07:00"}')
    chans = data.get("channels", [])
    if not isinstance(chans, list):
        return p + ["channels: a list"]
    for i, c in enumerate(chans):
        at = f"channels[{i}]"
        if not isinstance(c, dict) or c.get("type") not in TYPES:
            p.append(f"{at}.type: one of {', '.join(TYPES)}")
            continue
        t = c["type"]
        for k in sorted(set(c) - KEYS[t] - {"type", "_comment"}):
            hint = " (secrets come from *_env or *_file)" if k in ("token", "password") else ""
            p.append(f"{at}.{k}: unknown key for {t}{hint}")
        for k in NEEDS[t]:
            if not c.get(k):
                p.append(f"{at}.{k}: required for {t}")
        if "url" in c and not (isinstance(c["url"], str) and URL_RE.match(c["url"])):
            p.append(f"{at}.url: an http(s) URL")
        for k in ("token_env", "password_env"):
            if k in c and not (isinstance(c[k], str) and ENV_RE.match(c[k])):
                p.append(f"{at}.{k}: an environment variable's name")
        if t == "email":
            if "port" in c and not (isinstance(c["port"], int) and 0 < c["port"] < 65536):
                p.append(f"{at}.port: a port number")
            to = c.get("to")
            if to is not None and not (isinstance(to, list) and to and all(isinstance(x, str) and "@" in x for x in to)):
                p.append(f"{at}.to: a list of addresses")
    return p


def load(path: Optional[str] = None) -> Optional[Config]:
    """notify.json, checked (None: there is none). NotifyError says what is wrong."""
    path = path or config_path()
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise NotifyError(f"{paths.shown(path)}: {exc}")
    problems = check(data)
    if problems:
        raise NotifyError(f"{paths.shown(path)}: " + "; ".join(problems))
    q = data.get("quiet")
    return Config(list(data.get("channels", [])), data.get("send", "fail"), data.get("recoveries", True),
                  (q["from"], q["to"]) if q else None)


def secret(c: Dict, name: str) -> str:
    """A channel's secret (its token or password) comes from its *_env variable, or its *_file
    (yours, mode 0600: anything looser is refused). "" when it has none."""
    env, path = c.get(f"{name}_env"), c.get(f"{name}_file")
    if env:
        value = os.environ.get(env, "")
        if not value:
            raise NotifyError(f"{c['type']}: ${env} is not set")
        return value
    if path:
        path = os.path.expanduser(path)
        try:
            st = os.stat(path)
        except OSError as exc:
            raise NotifyError(f"{c['type']}: {name}_file: {exc.strerror}")
        if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO) or (hasattr(os, "getuid") and st.st_uid != os.getuid()):
            raise NotifyError(f"{c['type']}: {path} must be yours and mode 0600 (chmod 600 {path})")
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    return ""


@dataclass
class Message:
    title: str
    body: str
    level: str                  # fail, warn or ok (a recovery)
    events: List[Dict] = field(default_factory=list)


def _post(url: str, data: bytes, headers: Dict[str, str]) -> None:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:     # nosec: the user's own channel
        r.read(1024)


def send_one(c: Dict, m: Message) -> None:
    t = c["type"]
    if t == "ntfy":
        h = {"Title": m.title.encode("ascii", "replace").decode(), "Priority": {"fail": "4", "warn": "3"}.get(m.level, "2"),
             "Tags": {"fail": "rotating_light", "warn": "warning"}.get(m.level, "white_check_mark")}
        tok = secret(c, "token")
        if tok:
            h["Authorization"] = f"Bearer {tok}"
        _post(c["url"], m.body.encode(), h)
    elif t == "gotify":
        body = json.dumps({"title": m.title, "message": m.body,
                           "priority": {"fail": 8, "warn": 5}.get(m.level, 2)}).encode()
        _post(c["url"].rstrip("/") + "/message", body,
              {"Content-Type": "application/json", "X-Gotify-Key": secret(c, "token")})
    elif t == "webhook":
        h = {"Content-Type": "application/json"}
        tok = secret(c, "token")
        if tok:
            h["Authorization"] = f"Bearer {tok}"
        _post(c["url"], json.dumps({"title": m.title, "message": m.body, "level": m.level,
                                    "events": m.events}).encode(), h)
    elif t == "email":
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = m.title, c["from"], ", ".join(c["to"])
        msg.set_content(m.body)
        with smtplib.SMTP(c["host"], c.get("port", 587), timeout=TIMEOUT) as s:
            s.starttls(context=ssl.create_default_context())      # never in the clear
            if c.get("user"):
                s.login(c["user"], secret(c, "password"))
            s.send_message(msg)
    elif t == "desktop":
        if sys.platform == "darwin":
            argv = ["osascript", "-e", "on run argv", "-e",
                    "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run",
                    m.title, m.body]
        elif shutil.which("notify-send"):
            argv = ["notify-send", m.title, m.body]
        else:
            raise NotifyError("desktop: no notify-send here")
        subprocess.run(argv, check=True, capture_output=True, timeout=TIMEOUT)


def send(cfg: Config, m: Message) -> List[str]:
    """To every channel; the errors, one per channel that failed."""
    errors = []
    for c in cfg.channels:
        try:
            send_one(c, m)
        except Exception as exc:       # one channel down never stops the others
            errors.append(f"{c['type']}: {exc}")
    return errors


def in_quiet(quiet: Optional[Tuple[str, str]], now: float) -> bool:
    if not quiet:
        return False
    hm = time.strftime("%H:%M", time.localtime(now))
    a, b = quiet
    return a <= hm < b if a <= b else hm >= a or hm < b


class Notifier:
    """Remembers each finding's last state and sends when it changes.
    observe() is called from the watcher's threads; sending runs in its
    own thread so a slow channel never holds a watch up."""

    def __init__(self, cfg: Config, sender: Callable[[Config, Message], List[str]] = send,
                 clock: Callable[[], float] = time.time):
        self.cfg, self.sender, self.clock = cfg, sender, clock
        self.lock = threading.Lock()
        self.last: Dict[Tuple[str, str, str], str] = {}
        self.held: List[Dict] = []            # changes waiting for the end of quiet hours
        self.errors: List[str] = []
        self.sent = 0

    def changes(self, host: str, watch_id: str, findings: List[Tuple[str, str, str]], clean: bool) -> List[Dict]:
        """The findings (state, text, target) of one run against what was
        known; clean: the run exited 0 (a finding missing from it recovered)."""
        out = []
        with self.lock:
            seen = set()
            for state, text, target in findings:
                k = (host, watch_id, target or text)
                seen.add(k)
                before = self.last.get(k)
                self.last[k] = state
                if before == state or (before is None and state == "ok"):
                    continue
                out.append({"host": host, "check": watch_id, "state": state, "was": before or "",
                            "text": text, "target": target})
            if clean:
                for k in [k for k in self.last if k[:2] == (host, watch_id) and k not in seen]:
                    was = self.last.pop(k)
                    if was != "ok":
                        out.append({"host": host, "check": watch_id, "state": "ok", "was": was, "text": "gone",
                                    "target": k[2]})
        return out

    def wanted(self, e: Dict) -> bool:
        """A change worth a message: reaching `send`, or (recoveries) back to
        ok from a state that was itself worth one."""
        floor = RANK[self.cfg.send]
        if e["state"] == "ok":
            return self.cfg.recoveries and e["was"] in RANK and RANK[e["was"]] >= floor
        return RANK[e["state"]] >= floor

    def observe(self, result) -> None:
        """A watch.Result: send what changed (fail now; the rest held in quiet hours)."""
        w = result.watch
        events = [e for e in self.changes(w.host.name, w.id, [(c.state, c.text, c.target) for c in result.checks],
                                          result.rc == 0) if self.wanted(e)]
        now = self.clock()
        if in_quiet(self.cfg.quiet, now):
            urgent = [e for e in events if e["state"] == "fail"]
            with self.lock:
                self.held += [e for e in events if e["state"] != "fail"]
            events = urgent
        if events:
            self._send(message(events))

    def tick(self) -> None:
        """Once quiet hours are over: one digest of what was held."""
        if self.held and not in_quiet(self.cfg.quiet, self.clock()):
            with self.lock:
                held, self.held = self.held, []
            self._send(message(held, digest=True))

    def test(self) -> List[str]:
        """A test message to every channel, now (the errors)."""
        return self.sender(self.cfg, Message("h9g: test notification", "Watch notifications reach you here.", "ok"))

    def _send(self, m: Message) -> None:
        def go():
            errors = self.sender(self.cfg, m)
            with self.lock:
                self.sent += 1
                self.errors = errors
        threading.Thread(target=go, daemon=True).start()


def message(events: List[Dict], digest: bool = False) -> Message:
    level = max((e["state"] for e in events), key=lambda s: RANK[s])
    hosts = sorted({e["host"] for e in events})
    word = {"fail": "failing", "warn": "warning", "ok": "recovered"}[level]
    title = (f"h9g: {len(events)} changes during quiet hours" if digest else
             f"h9g: {', '.join(hosts)} {word}")
    lines = []
    for e in events:
        mark = {"fail": "✗", "warn": "!", "ok": "✓"}[e["state"]]
        what = "recovered" if e["state"] == "ok" else e["text"]
        lines.append(f"{mark} {e['host']} {e['check']}: {what}" + (f" ({e['target']})" if e["target"] else ""))
    return Message(title, "\n".join(lines), level, events)
