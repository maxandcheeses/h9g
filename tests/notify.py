#!/usr/bin/env python3
"""Watch notifications (docs/STANDARD.md §7.11 rule 5, homelab_cli/notify.py):
notify.json's checks, secrets (env, 0600 files, never literals), once per
state change, recoveries, quiet hours and the digest; real sends to a local
HTTP server (ntfy, Gotify, webhook), email refusing a server without
STARTTLS, desktop through a fake osascript/notify-send; and the live view:
a failing watch notifies, `t` in :checks sends a test after a confirm."""

import http.server
import json
import os
import shutil
import socket
import socketserver
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from hosts_cli import Screen  # noqa: E402
from proxmox_guests import FAKE_SSH  # noqa: E402
from repo_copy import SYSTEM_RUNTIME, copy_repo  # noqa: E402
from watches import FAKE_DF  # noqa: E402

GOT = []          # (path, headers, body) the fake HTTP server received


class Hook(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        GOT.append((self.path, dict(self.headers), self.rfile.read(n).decode()))
        self.send_response(500 if self.path == "/broken" else 200)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


class PlainSMTP(socketserver.StreamRequestHandler):
    """An SMTP server that offers no STARTTLS: email must refuse to go on."""
    def handle(self):
        self.wfile.write(b"220 fake ESMTP\r\n")
        for line in self.rfile:
            cmd = line.decode(errors="replace").strip().upper()
            if cmd.startswith(("EHLO", "HELO")):
                self.wfile.write(b"250-fake\r\n250 SIZE 1000\r\n")
            elif cmd.startswith("QUIT"):
                self.wfile.write(b"221 bye\r\n")
                return
            elif cmd.startswith(("MAIL", "RCPT", "DATA", "AUTH")):
                GOT.append(("smtp", {}, cmd))            # anything past EHLO: sent in the clear
                self.wfile.write(b"250 ok\r\n")
            else:
                self.wfile.write(b"502 no\r\n")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="h9g-notify-")
    try:
        work = os.path.join(tmp, "r")
        copy_repo(work, symlinks=True)
        sys.path.insert(0, work)
        from homelab_cli import notify, protocol, watch
        from homelab_cli import hosts as H

        # notify.json's checks
        assert notify.check(json.load(open(os.path.join(work, "docs", "notify.example.json")))) == []
        bad = {"channels": [{"type": "ntfy", "url": "ftp://x", "token": "s3cret"}, {"type": "email", "host": "h"},
                            {"type": "pager"}], "send": "ok", "quiet": {"from": "25:00", "to": "07:00"}, "x": 1}
        got = "\n".join(notify.check(bad))
        for want in ("x: unknown key", "send: fail or warn", "quiet:", "channels[0].url: an http(s) URL",
                     "channels[0]." + "token" + ": unknown key for ntfy (secrets come from *_env or *_file)",
                     "channels[1].from: required", "channels[1].to: required", "channels[2].type: one of"):
            assert want in got, (want, got)

        # secrets: env, a 0600 file; a looser file or an unset variable is refused
        os.environ["H9G_TEST_TOKEN"] = "tok-env"
        assert notify.secret({"type": "ntfy", "token_env": "H9G_TEST_TOKEN"}, "token") == "tok-env"
        f = os.path.join(tmp, "tok")
        with open(f, "w") as fh:
            fh.write("tok-file\n")
        os.chmod(f, 0o600)
        assert notify.secret({"type": "gotify", "token_file": f}, "token") == "tok-file"
        os.chmod(f, 0o644)
        for c in ({"type": "gotify", "token_file": f}, {"type": "ntfy", "token_env": "H9G_TEST_UNSET"}):
            try:
                notify.secret(c, "token")
                raise AssertionError(f"not refused: {c}")
            except notify.NotifyError as exc:
                assert "mode 0600" in str(exc) or "is not set" in str(exc), exc
        os.chmod(f, 0o600)

        # once per state change; recoveries; a finding that goes away after a clean run recovered
        sent = []
        clock = [time.mktime((2026, 12, 18, 12, 0, 0, 0, 0, -1))]
        cfg = notify.Config([{"type": "desktop"}], "fail", True, ("22:00", "07:00"))
        n = notify.Notifier(cfg, sender=lambda c, m: sent.append(m) or [], clock=lambda: clock[0])
        n._send = lambda m: sent.append(m)                      # in this thread, for the test
        host = H.Host("boxa", "BOXA_HOST", "linux", "192.0.2.21")
        w = watch.Watch(host, "debug", "health", 600)

        def run(*checks, rc=0):
            n.observe(watch.Result(w, clock[0], rc, [protocol.Check(*c) for c in checks]))
            out = list(sent)
            sent.clear()
            return out
        assert run(("ok", "40% used", "/"), ("ok", "50% used", "/srv")) == []          # first seen ok: nothing
        m = run(("ok", "40% used", "/"), ("fail", "97% used", "/srv"))
        assert len(m) == 1 and m[0].level == "fail" and m[0].title == "h9g: boxa failing" \
            and m[0].body == "✗ boxa debug/health: 97% used (/srv)", m
        assert run(("ok", "40% used", "/"), ("fail", "98% used", "/srv")) == []        # still failing: quiet
        assert run(("ok", "40% used", "/"), ("warn", "90% used", "/srv")) == []        # fail -> warn: below send
        assert run(("warn", "88% used", "/"), ("warn", "90% used", "/srv")) == []      # a new warn: below send
        m = run(("ok", "40% used", "/"), ("fail", "97% used", "/srv"), ("fail", "failed", "nginx.service"))
        assert len(m) == 1 and m[0].body.count("\n") == 1, m                          # one message per run
        m = run(("ok", "40% used", "/"), ("ok", "50% used", "/srv"))                   # nginx's line is gone
        assert len(m) == 1 and m[0].level == "ok" and "recovered (/srv)" in m[0].body \
            and "nginx.service" in m[0].body and m[0].title == "h9g: boxa recovered", m
        m = run(("fail", "97% used", "/srv"), rc=255)                                  # a failed run: nothing "gone"
        assert len(m) == 1 and "/srv" in m[0].body, m
        assert run(rc=255) == []
        assert run(("ok", "50% used", "/srv")) and run() == []

        # quiet hours: failures now, the rest in one digest after
        clock[0] = time.mktime((2026, 12, 18, 23, 30, 0, 0, 0, -1))
        cfg.send = "warn"
        m = run(("warn", "90% used", "/srv"))
        assert m == [] and len(n.held) == 1, (m, n.held)
        m = run(("fail", "97% used", "/srv"))
        assert len(m) == 1 and m[0].level == "fail", m
        assert run(("ok", "50% used", "/srv")) == [] and len(n.held) == 2
        n.tick()
        assert sent == [], sent                                                        # still quiet
        clock[0] = time.mktime((2026, 12, 19, 7, 5, 0, 0, 0, -1))
        n.tick()
        assert len(sent) == 1 and sent[0].title == "h9g: 2 changes during quiet hours" and not n.held, sent
        sent.clear()
        assert notify.in_quiet(("22:00", "07:00"), time.mktime((2026, 12, 18, 6, 59, 0, 0, 0, -1)))
        assert not notify.in_quiet(("01:00", "03:00"), time.mktime((2026, 12, 18, 3, 0, 0, 0, 0, -1)))

        # real sends: ntfy, Gotify and the webhook to a local server; a broken one reports, the others still go
        port = free_port()
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), Hook)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"
        live = notify.Config([{"type": "ntfy", "url": base + "/topic", "token_env": "H9G_TEST_TOKEN"},
                              {"type": "webhook", "url": base + "/broken"},
                              {"type": "gotify", "url": base + "/", "token_file": f},
                              {"type": "webhook", "url": base + "/hook"}])
        msg = notify.message([{"host": "boxa", "check": "debug/health", "state": "fail", "was": "ok",
                               "text": "97% used", "target": "/srv"}])
        errors = notify.send(live, msg)
        assert len(errors) == 1 and errors[0].startswith("webhook: HTTP Error 500"), errors
        by = {p: (h, b) for p, h, b in GOT}
        h, b = by["/topic"]
        assert h["Title"] == "h9g: boxa failing" and h["Priority"] == "4" and h["Authorization"] == "Bearer tok-env" \
            and b == "✗ boxa debug/health: 97% used (/srv)", (h, b)
        h, b = by["/message"]
        assert h["X-Gotify-Key"] == "tok-file" and json.loads(b) == {"title": "h9g: boxa failing", "message": msg.body,
                                                                     "priority": 8}, (h, b)
        h, b = by["/hook"]
        d = json.loads(b)
        assert "Authorization" not in h and d["level"] == "fail" and d["events"][0]["target"] == "/srv", (h, d)

        # email: a server without STARTTLS is refused before anything is sent
        sport = free_port()
        smtp = socketserver.ThreadingTCPServer(("127.0.0.1", sport), PlainSMTP)
        threading.Thread(target=smtp.serve_forever, daemon=True).start()
        GOT.clear()
        errors = notify.send(notify.Config([{"type": "email", "host": "127.0.0.1", "port": sport, "user": "u",
                                             "password_file": f, "from": "h9g@example.org",
                                             "to": ["you@example.org"]}]), msg)
        assert len(errors) == 1 and "STARTTLS" in errors[0] and not GOT, (errors, GOT)

        # desktop: osascript on macOS, notify-send elsewhere, with the text as arguments (never a script)
        bin_dir = os.path.join(tmp, "bin")
        os.makedirs(bin_dir)
        log = os.path.join(tmp, "desktop.log")
        for name in ("osascript", "notify-send"):
            with open(os.path.join(bin_dir, name), "w") as fh:
                fh.write(f'#!/bin/sh\nprintf "%s|" "$(basename "$0")" "$@" >> {log}\necho >> {log}\n')
            os.chmod(os.path.join(bin_dir, name), 0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = bin_dir + os.pathsep + old_path
        quote = notify.Message('h9g: "x"; do shell script "touch /tmp/no"', "body $(id)", "fail")
        assert notify.send(notify.Config([{"type": "desktop"}]), quote) == []
        line = open(log).read()
        assert line.endswith('|h9g: "x"; do shell script "touch /tmp/no"|body $(id)|\n'), line

        # the live view: a failing watch notifies the webhook; t in :checks sends a test after a confirm
        for name in ("local.env", "runtime.local.json"):
            if os.path.exists(os.path.join(work, "config", name)):
                os.remove(os.path.join(work, "config", name))
        with open(os.path.join(work, "config", "runtime.local.json"), "w") as fh:
            fh.write(SYSTEM_RUNTIME)
        with open(os.path.join(work, "config", "local.env"), "w") as fh:
            fh.write("BOXA_HOST=192.0.2.21\n")
        for name, body in (("ssh", FAKE_SSH), ("df", FAKE_DF.replace("__SRV__", "97"))):
            with open(os.path.join(bin_dir, name), "w") as fh:
                fh.write(body)
            os.chmod(os.path.join(bin_dir, name), 0o755)
        os.environ["HOMELAB_SSH_CONFIG"] = os.path.join(tmp, "no-ssh-config")
        os.environ["H9G_HISTORY"] = ""
        cfgdir = os.path.join(os.environ["XDG_CONFIG_HOME"], "h9g")
        os.makedirs(cfgdir, exist_ok=True)
        with open(os.path.join(cfgdir, "notify.json"), "w") as fh:
            json.dump({"channels": [{"type": "webhook", "url": base + "/live"}]}, fh)
        GOT.clear()
        L = "\x0c"
        t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
        t.expect(r"hosts\[1\]")
        deadline = time.time() + 40
        while not any(p == "/live" for p, _, _ in GOT) and time.time() < deadline:
            time.sleep(0.5)
        live_got = [json.loads(b) for p, _, b in GOT if p == "/live"]
        assert live_got and live_got[0]["level"] == "fail" and live_got[0]["events"][0]["target"] == "/srv", live_got
        t.send(":checks\r"); t.send(L); t.expect(r"checks\[\d+\]")
        t.send("t"); t.send(L); t.expect(r"Send a test message to:"); t.expect(r"webhook " + base.replace(".", r"\.") + "/live")
        t.send("\x1b"); t.send(L); t.expect(r"cancelled: nothing sent")
        assert len([p for p, _, _ in GOT if p == "/live"]) == 1
        t.send("t"); t.send(L); t.expect(r"Send a test message to:"); t.send("y")
        t.send(L); t.expect(r"test notification sent to 1 channel")
        tests = [json.loads(b) for p, _, b in GOT if p == "/live"][1:]
        assert len(tests) == 1 and tests[0]["title"] == "h9g: test notification", tests
        t.quit_ui()

        # a broken notify.json: the live view says so in :checks, watches still run
        with open(os.path.join(cfgdir, "notify.json"), "w") as fh:
            json.dump({"channels": [{"type": "ntfy", "url": base, "token": "x"}]}, fh)
        t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
        t.expect(r"hosts\[1\]"); t.send(":checks\r"); t.send(L)
        t.expect(r"notifications are off: \S*notify\.json: ch")    # the screen cuts the rest
        t.quit_ui()
        os.environ["PATH"] = old_path
        srv.shutdown()
        smtp.shutdown()
        print("NOTIFY-OK")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(tmp + "-home", ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
