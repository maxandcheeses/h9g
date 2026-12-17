#!/usr/bin/env python3
"""Compose files for h9g's docker playbooks (docs/STANDARD.md §7.2.2).
Runs locally (python3 3.9+, standard library), never on the host; the host
checks what it writes with `docker compose config` before anything is saved.

  compose.py file --service S --image I [--restart R] [--command C]
                  [--publish P]... [--env K=V]... [--mount SRC:DST[:ro]]...
      a docker-compose.yaml with one service, on stdout
  compose.py tunnel --service S --image I [--after SERVICE]... [--token-var VAR]
      a docker-compose.override.yaml that adds a Cloudflare Tunnel (cloudflared)
  compose.py envset FILE KEY
      sets KEY in the .env file FILE to $HOMELAB_ENV_VALUE (in place, mode 600):
      the value never goes through argv

Exit 0 done, 2 a refusal: the message on stderr starts with the --flag, so
The live view focuses that field (as lib/edit.py does).
"""

import argparse
import os
import re
import sys
from typing import List, NoReturn, Optional

SERVICE_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,62}$")
IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,254}$")
PORT = r"\d{1,5}(-\d{1,5})?"
PUBLISH_RE = re.compile(r"^(?:(?P<ip>\d{1,3}(?:\.\d{1,3}){3}):)?(?P<host>" + PORT + r"):(?P<ctr>" + PORT + r")(?:/(?:tcp|udp))?$")
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
PATH_PART = r"[A-Za-z0-9_./ +@-]+"
MOUNT_RE = re.compile(r"^(?P<src>" + PATH_PART + r"):(?P<dst>/" + r"[A-Za-z0-9_./ +@-]*" + r")(?::(?P<mode>ro|rw))?$")
VOLUME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
RESTARTS = ("no", "always", "unless-stopped", "on-failure")
TOKEN_VAR = "TUNNEL_TOKEN"
TOKEN_RE = re.compile(r"^[A-Za-z0-9+/=_-]{32,4096}$")


def refuse(flag: str, message: str) -> NoReturn:
    print(f"{flag}: {message}", file=sys.stderr)
    sys.exit(2)


def q(text: str) -> str:
    """A YAML double-quoted scalar. Control characters are refused before this."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def printable(flag: str, value: str) -> str:
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        refuse(flag, "no tabs, line breaks or control characters")
    return value


def compose_file(o) -> str:
    if not SERVICE_RE.match(o.service):
        refuse("--service", f"'{o.service}' isn't a service name (lowercase letters, digits, . _ -)")
    if not IMAGE_RE.match(o.image):
        refuse("--image", f"'{o.image}' isn't an image reference (nginx:1.27, ghcr.io/org/app@sha256:...)")
    if o.restart not in RESTARTS:
        refuse("--restart", f"one of {', '.join(RESTARTS)}")
    lines = ["# Written by h9g (docker/compose create). Deploy it with:",
             "#   h9g <host> stack up <stack>",
             "services:",
             f"  {o.service}:",
             f"    image: {q(o.image)}",
             f"    restart: {o.restart}"]
    if o.command:
        lines.append(f"    command: {q(printable('--command', o.command))}")
    ports = []
    for p in o.publish:
        m = PUBLISH_RE.match(p)
        if not m or (m.group("ip") and any(int(x) > 255 for x in m.group("ip").split("."))) \
                or any(int(n) > 65535 for n in re.findall(r"\d+", f"{m.group('host')}-{m.group('ctr')}")):
            refuse("--publish", f"'{p}' isn't [IP:]HOST:CONTAINER[/udp] (8080:80, 192.0.2.5:53:53/udp)")
        ports.append(p)
    if ports:
        lines.append("    ports:")
        lines += [f"      - {q(p)}" for p in ports]
    env = []
    for kv in o.env:
        key, eq, val = kv.partition("=")
        if not eq or not ENV_KEY_RE.match(key):
            refuse("--env", f"'{kv}' isn't KEY=VALUE (KEY: letters, digits, _)")
        if key in [k for k, _ in env]:
            refuse("--env", f"{key} is given twice")
        # $ is Compose's interpolation: a literal $ in a value is $$.
        env.append((key, printable("--env", val).replace("$", "$$")))
    if env:
        lines.append("    environment:")
        lines += [f"      {k}: {q(v)}" for k, v in env]
    mounts, named = [], []
    for spec in o.mount:
        m = MOUNT_RE.match(spec)
        if not m or ".." in spec.split(":")[0].split("/") or ".." in m.group("dst").split("/"):
            refuse("--mount", f"'{spec}' isn't SRC:DST[:ro] (./data:/data, /srv/media:/media:ro, a volume name)")
        src = m.group("src")
        if not src.startswith(("/", "./")):
            if not VOLUME_RE.match(src):
                refuse("--mount", f"'{src}' isn't a path (/abs, ./rel) or a volume name")
            if src not in named:
                named.append(src)
        mounts.append(spec)
    if mounts:
        lines.append("    volumes:")
        lines += [f"      - {q(m)}" for m in mounts]
    if named:
        lines.append("volumes:")
        lines += [f"  {v}: {{}}" for v in named]
    return "\n".join(lines) + "\n"


def tunnel_file(o) -> str:
    if not SERVICE_RE.match(o.service):
        refuse("--service", f"'{o.service}' isn't a service name (lowercase letters, digits, . _ -)")
    if not IMAGE_RE.match(o.image):
        refuse("--image", f"'{o.image}' isn't an image reference")
    if not ENV_KEY_RE.match(o.token_var):
        refuse("--token-var", f"'{o.token_var}' isn't a variable name")
    after = []
    for a in o.after:
        if not SERVICE_RE.match(a):
            refuse("--after", f"'{a}' isn't a service name")
        if a == o.service:
            refuse("--after", f"the tunnel service can't wait for itself ({a})")
        if a not in after:
            after.append(a)
    lines = ["# Written by h9g (docker/tunnel add): a Cloudflare Tunnel for this stack.",
             f"# The token is {o.token_var} in this folder's .env. In the Cloudflare dashboard, route",
             "# each public hostname to a service of this stack by name: http://<service>:<port>.",
             "services:",
             f"  {o.service}:",
             f"    image: {q(o.image)}",
             "    restart: unless-stopped",
             '    command: "tunnel --no-autoupdate run"',
             "    environment:",
             f"      TUNNEL_TOKEN: \"${{{o.token_var}:?set {o.token_var} in .env}}\""]
    if after:
        lines.append("    depends_on:")
        lines += [f"      - {a}" for a in after]
    return "\n".join(lines) + "\n"


def env_lines(path: str) -> List[str]:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().splitlines()
    except FileNotFoundError:
        return []


def envset(path: str, key: str) -> None:
    if not ENV_KEY_RE.match(key):
        refuse("--token-var", f"'{key}' isn't a variable name")
    value = os.environ.get("HOMELAB_ENV_VALUE", "")
    printable("--token", value)
    if not TOKEN_RE.match(value):
        refuse("--token", "a tunnel token is one word of letters, digits and + / = _ - (from the Cloudflare dashboard)")
    out, done = [], False
    for line in env_lines(path):
        if re.match(r"^\s*(?:export\s+)?" + re.escape(key) + r"\s*=", line):
            if not done:
                out.append(f"{key}={value}")
                done = True
            continue                               # a second definition goes
        out.append(line)
    if not done:
        out.append(f"{key}={value}")
    fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")
    os.replace(path + ".new", path)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="compose.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("file")
    f.add_argument("--service", required=True)
    f.add_argument("--image", required=True)
    f.add_argument("--restart", default="unless-stopped")
    f.add_argument("--command", default="")
    f.add_argument("--publish", action="append", default=[])
    f.add_argument("--env", action="append", default=[])
    f.add_argument("--mount", action="append", default=[])
    t = sub.add_parser("tunnel")
    t.add_argument("--service", required=True)
    t.add_argument("--image", required=True)
    t.add_argument("--after", action="append", default=[])
    t.add_argument("--token-var", default=TOKEN_VAR)
    e = sub.add_parser("envset")
    e.add_argument("file")
    e.add_argument("key")
    o = ap.parse_args(argv)
    if o.cmd == "file":
        sys.stdout.write(compose_file(o))
    elif o.cmd == "tunnel":
        sys.stdout.write(tunnel_file(o))
    else:
        envset(o.file, o.key)
    return 0


if __name__ == "__main__":
    sys.exit(main())
