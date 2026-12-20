#!/usr/bin/env python3
"""`:doctor` (docs/STANDARD.md §8, homelab_cli/doctor.py): this machine's
findings, each broken file found (settings, access rules, notify.json, a
loose secret file); a host step by step (DNS, the port, each ssh failure
named with its fix, then guests) against local sockets and a fake ssh; and
the live view's :doctor and :<host> doctor."""

import json
import os
import shutil
import socket
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from hosts_cli import Screen  # noqa: E402
from repo_copy import SYSTEM_RUNTIME, copy_repo  # noqa: E402

# ssh: -G answers like ssh; a login prints what $DOCTOR_SSH says (a file), or runs the command
FAKE_SSH = r"""#!/bin/sh
if [ "$1" = -G ]; then
  shift; [ "$1" = -F ] && shift 2; [ "$1" = -- ] && shift
  echo "hostname $1"; echo "port 22"; exit 0
fi
how=$(cat "__HOW__" 2>/dev/null)
if [ -n "$how" ]; then echo "$how" >&2; exit 255; fi
while [ $# -gt 0 ]; do
  case "$1" in -o|-p|-F|-l|-J) shift 2 ;; --) shift; break ;; -*) shift ;; *) break ;; esac
done
shift
exec sh -c "$*"
"""


def listener():
    """A local TCP port that accepts (the host's 'ssh port'), and one that doesn't."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(16)

    def serve():
        while True:
            try:
                c, _ = s.accept()
                c.close()
            except OSError:
                return
    threading.Thread(target=serve, daemon=True).start()
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    port_closed = closed.getsockname()[1]
    closed.close()
    return s, s.getsockname()[1], port_closed


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="h9g-doctor-")
    try:
        work = os.path.join(tmp, "r")
        copy_repo(work, symlinks=True)
        for name in ("local.env", "runtime.local.json", "access.local.json"):
            if os.path.exists(os.path.join(work, "config", name)):
                os.remove(os.path.join(work, "config", name))
        with open(os.path.join(work, "config", "runtime.local.json"), "w") as fh:
            fh.write(SYSTEM_RUNTIME)
        srv, port, closed = listener()
        with open(os.path.join(work, "config", "local.env"), "w") as fh:
            fh.write(f"BOXA_HOST=127.0.0.1\nBOXA_SSH_PORT={port}\nSHUT_HOST=127.0.0.1\nSHUT_SSH_PORT={closed}\n"
                     "NOWHERE_HOST=nowhere.invalid\n")
        how = os.path.join(tmp, "ssh-how")
        bin_dir = os.path.join(tmp, "bin")
        os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, "ssh"), "w") as fh:
            fh.write(FAKE_SSH.replace("__HOW__", how))
        os.chmod(os.path.join(bin_dir, "ssh"), 0o755)
        os.environ["PATH"] = bin_dir + os.pathsep + os.environ["PATH"]
        os.environ["HOMELAB_SSH_CONFIG"] = os.path.join(tmp, "no-ssh-config")
        os.environ["H9G_HISTORY"] = ""
        sys.path.insert(0, work)
        from homelab_cli import _route_env, doctor, hosts as H
        env = _route_env()

        def by(findings):
            return {(f.area, f.state): f for f in findings}

        def texts(findings):
            return "\n".join(f"{f.area} {f.state} {f.text} | {f.fix}" for f in findings)

        # this machine: fine as copied (system mode, three hosts); CI runners have no TERM
        os.environ["TERM"] = "xterm-256color"
        got = doctor.local(work, env.settings(), 256)
        t = texts(got)
        assert ("python", "ok") in by(got) and "system mode" in t and "3 host(s)" in t and \
            "TERM=" in t and doctor.worst([f for f in got if f.area != "terminal"]) != "fail", t

        # broken files: each a finding with a fix, none a crash
        cfg = os.path.join(os.environ["XDG_CONFIG_HOME"], "h9g")
        os.makedirs(cfg, exist_ok=True)
        with open(os.path.join(cfg, "config.json"), "w") as fh:
            fh.write('{"refresh": "often", "mouse": 3}')
        with open(os.path.join(work, "config", "access.local.json"), "w") as fh:
            fh.write('{"rules": [{"match": "x"}]}')
        secret_path = os.path.join(tmp, "token")
        with open(secret_path, "w") as fh:
            fh.write("x")
        os.chmod(secret_path, 0o644)
        with open(os.path.join(cfg, "notify.json"), "w") as fh:
            json.dump({"channels": [{"type": "gotify", "url": "https://gotify.example.org", "token_file": secret_path}]}, fh)
        got = doctor.local(work, env.settings(), 256)
        t = texts(got)
        for want in ("config.json: refresh: expected whole seconds", "config fail access rules:", "notify fail gotify:",
                     "mode 0600 (chmod 600 "):
            assert want in t, (want, t)
        with open(os.path.join(cfg, "notify.json"), "w") as fh:
            fh.write("{not json")
        assert "notify fail" in texts(doctor.local(work, env.settings(), 256))
        for f in ("config.json", "notify.json"):
            os.remove(os.path.join(cfg, f))
        os.remove(os.path.join(work, "config", "access.local.json"))

        # a host, step by step
        hosts = H.all_hosts(env.settings())
        boxa, shut, nowhere = (H.find(hosts, n) for n in ("boxa", "shut", "nowhere"))
        got = doctor.host(env, nowhere)
        assert [f.area for f in got] == ["address", "dns"] and got[-1].state == "fail" \
            and "NOWHERE_HOST" in got[-1].fix, texts(got)
        got = doctor.host(env, shut)
        assert [f.area for f in got] == ["address", "dns", "port"] and got[-1].state == "fail", texts(got)
        for said, want, fix in (
                ("Permission denied (publickey).", "login refused", "ssh-copy-id"),
                ("Host key verification failed.", "host key not accepted", "once by hand"),
                ("@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @", "host key changed", "ssh-keygen -R 127.0.0.1"),
                ("kex_exchange_identification: something new", "exit 255: kex_exchange_identification", "")):
            with open(how, "w") as fh:
                fh.write(said)
            got = doctor.host(env, boxa)
            last = got[-1]
            assert [f.area for f in got] == ["address", "dns", "port", "ssh"] and last.state == "fail" \
                and want in last.text and fix in last.fix, (said, texts(got))
        os.remove(how)
        got = doctor.host(env, boxa)
        assert [f.state for f in got] == ["ok"] * 4 and "logged in with a key" in got[-1].text, texts(got)

        # the live view
        L = "\x0c"

        def until(t, pattern, timeout=30):
            """Repaint (^L) until the screen shows pattern: the checks take a moment."""
            import time
            deadline = time.time() + timeout
            while True:
                t.send(L)
                try:
                    return t.expect(pattern, timeout=1.5)
                except AssertionError:
                    if time.time() > deadline:
                        raise
        t = Screen([os.path.join(work, "h9g-dev"), "ui"], work, cols=260)   # wide: temp paths make DETAIL long
        t.expect(r"hosts\[3\]")
        t.send(":doctor\r"); until(t, r"doctor\[[1-9]\d*\]")          # its checks done (doctor[0] while they run)
        until(t, r"CHECK\s*STATE\s*DETAIL\s*FIX"); t.expect(r"python\s*ok\s*Python 3")
        t.send("/system\r"); t.send(L); t.expect(r"runtime\s*ok\s*system mode")
        t.send("\r"); t.send(L); t.expect(r"describe\(doctor runtime\)"); t.expect(r"ok: system mode")
        t.send("\x1b"); t.send("\x1b")
        t.send(":shut doctor\r"); until(t, r"doctor\(shut\)\[3\]")
        t.send(L); t.expect(r"port\s*fail\s*127\.0\.0\.1:\d+")
        t.send("\x1b"); t.send(":boxa doctor\r"); until(t, r"doctor\(boxa\)\[4\]")
        t.send(L); t.expect(r"ssh\s*ok\s*logged in with a key")
        t.quit_ui()
        srv.close()
        print("DOCTOR-OK")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(tmp + "-home", ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
