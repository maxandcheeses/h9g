#!/usr/bin/env python3
"""API connections (docs/STANDARD.md §16) against a local fake API server.

A core test playbook's action `uses` ["api", "ssh"]: on a host with
<PREFIX>_API_* it runs over the API (lib/api.sh: the header from the
token, nothing of the token in its environment, its copy gone after the
run); without them over ssh; an api-only action is refused there. Refused
settings: plain http without _API_PLAIN, https without a pin or CA, a token
file that isn't 0600, both or neither token sources. A token from
_API_TOKEN_ENV; a 401; a crashed run's copy swept; a pack without the api
connection refused. With openssl: a TLS server and its pin (a wrong pin
fails). Writes only to scratch copies.
"""

import base64
import hashlib
import http.server
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from repo_copy import SYSTEM_RUNTIME, copy_repo  # noqa: E402

TOKEN = "user@pam!h9g=0f0e0d0c-test-token"
SEEN = []


class Api(http.server.BaseHTTPRequestHandler):
    def _answer(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode() if n else ""
        SEEN.append((self.command, self.path, self.headers.get("Authorization", ""), body))
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            code, out = 401, {"error": "no ticket"}
        elif self.path == "/api/version":
            code, out = 200, {"data": {"version": "9.1", "release": "test"}}
        else:
            code, out = 404, {"error": "not here"}
        data = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_DELETE = _answer

    def log_message(self, *a):
        pass


def serve(tls_ctx=None):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Api)
    srv.handle_error = lambda *a: None                   # a client that hangs up on a wrong pin: expected
    if tls_ctx is not None:
        srv.socket = tls_ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


BOOK = {
    "name": "apidemo", "description": "Asks a host's API for its version (test fixture)", "for": ["linux"],
    "kind": "actions", "default": "version", "uses": ["api", "ssh"],
    "actions": {
        "version": {"run": "version.sh", "description": "Its version, over the API where it has one"},
        "only": {"run": "version.sh", "description": "Over the API only", "uses": ["api"]},
        "missing": {"run": "missing.sh", "description": "A path the API doesn't have", "uses": ["api"]},
    },
}
VERSION = r'''#!/usr/bin/env bash
set -euo pipefail
source "$HOMELAB_LIB/common.sh"
source "$HOMELAB_LIB/h9g.sh"
source "$HOMELAB_LIB/api.sh"
env > "@OUT@/env"
ps -o args= -ax > "@OUT@/ps" 2>/dev/null || true
echo "via=$H9G_VIA"
if [ "$H9G_VIA" = api ]; then
  [ "$(stat -c %a "$TARGET_API_TOKEN_FILE" 2>/dev/null || stat -f %Lp "$TARGET_API_TOKEN_FILE")" = 600 ] && echo "copy 0600"
  api_header 'Authorization: Bearer %s'
  api_get /api/version
fi
'''
MISSING = r'''#!/usr/bin/env bash
set -euo pipefail
source "$HOMELAB_LIB/common.sh"
source "$HOMELAB_LIB/api.sh"
api_header 'Authorization: Bearer %s'
api_get /api/nope
'''


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="homelab-conn-")
    ok = True
    srv, port = serve()
    try:
        work = os.path.join(tmp, "r")
        copy_repo(work)
        with open(os.path.join(work, "config", "runtime.local.json"), "w") as fh:
            fh.write(SYSTEM_RUNTIME)
        book = os.path.join(work, "playbooks", "apidemo")
        os.makedirs(book)
        with open(os.path.join(book, "playbook.json"), "w") as fh:
            json.dump(BOOK, fh)
        for name, text in (("version.sh", VERSION), ("missing.sh", MISSING)):
            with open(os.path.join(book, name), "w") as fh:
                fh.write(text.replace("@OUT@", os.path.join(tmp, "out")))
            os.chmod(os.path.join(book, name), 0o755)
        out = os.path.join(tmp, "out")
        os.makedirs(out)
        tok = os.path.join(tmp, "pve.token")
        with open(tok, "w") as fh:
            fh.write(TOKEN + "\n")
        os.chmod(tok, 0o600)
        bindir = os.path.join(tmp, "bin")                    # ssh never answers: nothing here reaches a host
        os.makedirs(bindir)
        with open(os.path.join(bindir, "ssh"), "w") as fh:
            fh.write("#!/bin/sh\nexit 255\n")
        os.chmod(os.path.join(bindir, "ssh"), 0o755)
        base = {"MYBOX_HOST": "192.0.2.9", "MYBOX_API_URL": f"http://127.0.0.1:{port}",
                "MYBOX_API_PLAIN": "yes", "MYBOX_API_TOKEN_FILE": tok, "OTHER_HOST": "192.0.2.10"}
        env = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"])
        copies = os.path.join(os.environ["XDG_CACHE_HOME"], "h9g", "api-tokens")

        def config(**over):
            vals = dict(base, **over)
            with open(os.path.join(work, "config", "local.env"), "w") as fh:
                fh.write("".join(f"{k}={v}\n" for k, v in vals.items() if v is not None))

        def run(*args, extra=None):
            e = dict(env, **(extra or {}))
            e["H9G_TEST_OUT"] = out
            return subprocess.run([os.path.join(work, "h9g-dev"), *args], cwd=work, capture_output=True,
                                  text=True, env=e, stdin=subprocess.DEVNULL, timeout=60)

        def check(name, fn):
            nonlocal ok
            try:
                fn()
                print(f"  ok    {name}")
            except AssertionError as exc:
                ok = False
                print(f"  FAIL  {name}: {exc}")

        def over_api():
            """The API: its header from the token; the token nowhere else; the copy gone after."""
            config()
            SEEN.clear()
            r = run("mybox", "apidemo")
            assert r.returncode == 0 and "via=api" in r.stdout and '"version": "9.1"' in r.stdout, r.stdout + r.stderr
            assert "copy 0600" in r.stdout, r.stdout
            assert SEEN == [("GET", "/api/version", f"Bearer {TOKEN}", "")], SEEN
            seen_env = open(os.path.join(out, "env")).read()
            assert TOKEN not in seen_env and "MYBOX_API_TOKEN_FILE" not in seen_env, "the token reached the env"
            assert "TARGET_API_TOKEN_FILE=" in seen_env and f"TARGET_API_URL=http://127.0.0.1:{port}" in seen_env
            assert TOKEN not in open(os.path.join(out, "ps")).read(), "the token was on a command line"
            assert TOKEN not in r.stdout + r.stderr
            assert os.listdir(copies) == [], os.listdir(copies)

        def over_ssh():
            """A host without an API: ["api", "ssh"] runs over ssh; ["api"] alone is refused."""
            config()
            r = run("other", "apidemo")
            assert r.returncode == 0 and "via=ssh" in r.stdout, r.stdout + r.stderr
            r = run("other", "apidemo", "only")
            assert r.returncode == 126 and "needs an API connection" in r.stderr, r.stdout + r.stderr

        def refused():
            """Settings h9g won't use: each says which setting and why; nothing reaches the server."""
            SEEN.clear()
            for over, why in (({"MYBOX_API_PLAIN": None}, "plain http:// is refused unless MYBOX_API_PLAIN=yes"),
                              ({"MYBOX_API_URL": "https://127.0.0.1:1", "MYBOX_API_PLAIN": None},
                               "an https API is never used unverified"),
                              ({"MYBOX_API_TOKEN_FILE": None}, "says where its token is"),
                              ({"MYBOX_API_TOKEN_ENV": "H9G_T"}, "not both"),
                              ({"MYBOX_API_URL": "https://127.0.0.1:1", "MYBOX_API_PLAIN": None, "MYBOX_API_PIN": "sha256//short"},
                               "MYBOX_API_PIN: sha256//BASE64")):
                config(**over)
                r = run("mybox", "apidemo", "only")
                assert r.returncode == 126 and why in r.stderr, (over, r.stdout + r.stderr)
            os.chmod(tok, 0o644)
            try:
                config()
                r = run("mybox", "apidemo", "only")
                assert r.returncode == 126 and f"chmod 600 {tok}" in r.stderr, r.stdout + r.stderr
            finally:
                os.chmod(tok, 0o600)
            assert SEEN == [], SEEN

        def token_env():
            """A token from an environment variable named in _API_TOKEN_ENV."""
            config(MYBOX_API_TOKEN_FILE=None, MYBOX_API_TOKEN_ENV="H9G_TEST_TOKEN")
            r = run("mybox", "apidemo", extra={"H9G_TEST_TOKEN": TOKEN})
            assert r.returncode == 0 and '"version": "9.1"' in r.stdout, r.stdout + r.stderr
            assert TOKEN not in open(os.path.join(out, "env")).read()
            r = run("mybox", "apidemo", "only")
            assert r.returncode == 126 and "$H9G_TEST_TOKEN is empty" in r.stderr, r.stdout + r.stderr

        def answers():
            """A refusal from the API says the method, path and status; a wrong token is a 401."""
            config()
            r = run("mybox", "apidemo", "missing")
            assert r.returncode != 0 and "api: GET /api/nope answered 404" in r.stderr, r.stdout + r.stderr
            bad = os.path.join(tmp, "bad.token")
            with open(bad, "w") as fh:
                fh.write("wrong\n")
            os.chmod(bad, 0o600)
            config(MYBOX_API_TOKEN_FILE=bad)
            r = run("mybox", "apidemo", "only")
            assert r.returncode != 0 and "answered 401" in r.stderr, r.stdout + r.stderr
            assert os.listdir(copies) == [], os.listdir(copies)

        def sweep():
            """A copy left by an h9g that is gone (a crash) is removed by the next run."""
            os.makedirs(copies, exist_ok=True)
            p = subprocess.Popen(["true"])
            p.wait()
            stale = os.path.join(copies, f"{p.pid}-stale")
            with open(stale, "w") as fh:
                fh.write("x")
            config()
            r = run("mybox", "apidemo")
            assert r.returncode == 0 and not os.path.exists(stale), (r.stderr, os.listdir(copies))

        def unit():
            """connect.pick: the first of `uses` the host has; inside a context only ssh; a pack's connections."""
            sys.path.insert(0, work)
            from homelab_cli import connect as C
            api = C.Api("PVE_", "https://192.0.2.5:8006")
            assert C.pick(["api", "ssh"], api) == "api" and C.pick(["api", "ssh"], None) == "ssh"
            assert C.pick(["ssh", "api"], api) == "ssh"
            try:
                C.pick(["api"], api, allowed=("ssh",))
                raise AssertionError("a pack without the api connection got it")
            except C.ConnectError as exc:
                assert "connections" in str(exc)
            assert C.TOKEN_KEY_RE.search("PVE_API_TOKEN_FILE") and C.TOKEN_KEY_RE.search("X_API_TOKEN_ENV")
            from homelab_cli import discovery, hosts as H, route
            config()
            hs = {h.name: h for h in H.all_hosts(dict(base))}
            assert hs["mybox"].api and not hs["other"].api, hs
            book = discovery.discover_all(work)[0]
            demo = next(x for x in book if x.id == "apidemo")
            only, both = demo.actions["only"], demo.actions["version"]
            assert route.reachable(only, hs["mybox"]) and not route.reachable(only, hs["other"])
            assert route.reachable(both, hs["other"]) and not route.reachable(only, None)   # a context: ssh only

        def tls():
            """https with a pin: the right one connects, a wrong one fails before any request."""
            if shutil.which("openssl") is None:
                print("  skip  tls: no openssl")
                return
            key, crt = os.path.join(tmp, "k.pem"), os.path.join(tmp, "c.pem")
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", crt,
                            "-days", "1", "-subj", "/CN=h9g-test"], check=True, capture_output=True)
            der = subprocess.run(["openssl", "x509", "-in", crt, "-pubkey", "-noout"], check=True,
                                 capture_output=True).stdout
            spki = subprocess.run(["openssl", "pkey", "-pubin", "-outform", "der"], input=der, check=True,
                                  capture_output=True).stdout
            pin = "sha256//" + base64.b64encode(hashlib.sha256(spki).digest()).decode()
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(crt, key)
            s2, p2 = serve(ctx)
            try:
                config(MYBOX_API_URL=f"https://127.0.0.1:{p2}", MYBOX_API_PLAIN=None, MYBOX_API_PIN=pin)
                SEEN.clear()
                r = run("mybox", "apidemo", "only")
                assert r.returncode == 0 and '"version": "9.1"' in r.stdout, r.stdout + r.stderr
                wrong = "sha256//" + base64.b64encode(hashlib.sha256(b"other").digest()).decode()
                config(MYBOX_API_URL=f"https://127.0.0.1:{p2}", MYBOX_API_PLAIN=None, MYBOX_API_PIN=wrong)
                SEEN.clear()
                r = run("mybox", "apidemo", "only")
                assert r.returncode != 0 and "no answer" in r.stderr and SEEN == [], r.stdout + r.stderr
                config(MYBOX_API_URL=f"https://127.0.0.1:{p2}", MYBOX_API_PLAIN=None, MYBOX_API_CA="system")
                r = run("mybox", "apidemo", "only")                # a self-signed cert isn't the system's
                assert r.returncode != 0 and SEEN == [], r.stdout + r.stderr
            finally:
                s2.shutdown()

        check("over_api", over_api)
        check("over_ssh", over_ssh)
        check("refused", refused)
        check("token_env", token_env)
        check("answers", answers)
        check("sweep", sweep)
        check("unit", unit)
        check("tls", tls)
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    print("CONNECTIONS-OK" if ok else "CONNECTIONS-FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
