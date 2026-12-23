#!/usr/bin/env python3
"""Watches (docs/STANDARD.md §7.11): which actions are watches, a run's
result, the scheduler (two at a time, never overlapping, now(), hosts that
go), the core's `debug health` against a fake host (fake df, fake ssh), and
the live view: the header's Checks line, the hosts' CHECKS column, :checks,
its describe, and the setting that turns them off. Lint's watch rules are in
tests/v3.py."""

import json
import os
import shutil
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from hosts_cli import Screen  # noqa: E402
from proxmox_guests import FAKE_SSH  # noqa: E402
from repo_copy import SYSTEM_RUNTIME, copy_repo  # noqa: E402

# df -P (and -Pi): / is fine, /srv is nearly full; inodes are fine.
FAKE_DF = r"""#!/bin/sh
case " $* " in
  *" -Pi "*) printf 'Filesystem Inodes IUsed IFree IUse%% Mounted on\n/dev/sda1 1000 10 990 1%% /\n' ;;
  *) printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\n'
     printf '/dev/sda1 1000 400 600 40%% /\n'; printf "/dev/sdb1 1000 970 30 __SRV__%% /srv\\n" ;;
esac
"""


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="h9g-watches-")
    try:
        work = os.path.join(tmp, "r")
        copy_repo(work, symlinks=True)
        for name in ("local.env", "runtime.local.json"):
            if os.path.exists(os.path.join(work, "config", name)):
                os.remove(os.path.join(work, "config", name))
        with open(os.path.join(work, "config", "runtime.local.json"), "w") as fh:
            fh.write(SYSTEM_RUNTIME)
        with open(os.path.join(work, "config", "local.env"), "w") as fh:
            fh.write("BOXA_HOST=192.0.2.21\nBOXB_HOST=192.0.2.22\n")
        bin_dir = os.path.join(tmp, "bin")
        os.makedirs(bin_dir)
        srv = os.path.join(tmp, "srv")              # the fake /srv's use, changed by the test
        with open(srv, "w") as fh:
            fh.write("97")
        for name, body in (("ssh", FAKE_SSH), ("df", FAKE_DF.replace("__SRV__", f"$(cat {srv})")),
                           ("systemctl", "#!/bin/sh\n")):   # no failed units (a CI runner has its own)
            with open(os.path.join(bin_dir, name), "w") as fh:
                fh.write(body)
            os.chmod(os.path.join(bin_dir, name), 0o755)
        os.environ["PATH"] = bin_dir + os.pathsep + os.environ["PATH"]
        os.environ["HOMELAB_SSH_CONFIG"] = os.path.join(tmp, "no-ssh-config")
        os.environ["H9G_HISTORY"] = ""
        sys.path.insert(0, work)
        from homelab_cli import hosts as H, protocol, watch
        from homelab_cli import _route_env
        env = _route_env()
        hosts = H.all_hosts(env.settings())
        a = H.find(hosts, "boxa")

        # which actions are watches: every host gets the core's debug check, every 10 minutes,
        # and updates' (12 hours: quiet where there's no apt, dnf or apk)
        ws = watch.watches(work, a)
        assert sorted((w.id, w.every) for w in ws) == [("debug/health", 600), ("updates/watch", 43200)], ws
        health = next(w for w in ws if w.id == "debug/health")

        # access rules: a denied watch isn't one
        access = os.path.join(work, "config", "access.local.json")
        with open(access, "w") as fh:
            json.dump({"rules": [{"match": "debug/health", "allow": "none"}]}, fh)
        assert [w.id for w in watch.watches(work, a)] == ["updates/watch"], watch.watches(work, a)
        os.remove(access)

        # one run: a finding per line; /srv over 95% fails; memory and services only where they exist
        r = watch.run_once(env, health)
        by = {c.target: c for c in r.checks}
        assert r.rc == 0 and by["/"].state == "ok" and by["/"].text == "40% used", (r.checks, r.output)
        assert by["/srv"].state == "fail" and by["/srv"].text == "97% used", r.checks
        assert r.state == "fail" and "✗ 97% used (/srv)" in r.output, r.output
        with open(srv, "w") as fh:
            fh.write("90")
        r = watch.run_once(env, health)
        assert {c.target: c.state for c in r.checks}["/srv"] == "warn" and r.state in ("warn", "fail"), r.checks

        # a run that fails without a fail check: one is added, with its last error line
        def fake_capture(book, args, settings):
            return 255, "::h9g check\tok\tfine\tx\n", "ssh: connect to host 192.0.2.21 port 22: timed out\n"
        import dataclasses
        broken = watch.run_once(dataclasses.replace(env, capture=fake_capture), health)
        assert broken.state == "fail" and broken.checks[-1].text == "exit 255: ssh: connect to host 192.0.2.21 " \
            "port 22: timed out", broken.checks

        # the scheduler: two at a time, a watch never alongside itself, now(), gone hosts' results go
        watch.FIRST_AFTER = 0.05
        b = H.find(hosts, "boxb")
        listed = [a, b]
        running, most, calls, gate = [], [0], [], threading.Event()
        lock = threading.Lock()

        def fake_run(env_, w, fresh=False):
            with lock:
                assert (w.host.name, w.id) not in running, "a watch overlapped itself"
                running.append((w.host.name, w.id))
                most[0] = max(most[0], len(running))
                calls.append(w.host.name)
            gate.wait(5)
            with lock:
                running.remove((w.host.name, w.id))
            return watch.Result(w, time.time(), 0, [protocol.Check("warn" if w.host.name == "boxb" else "ok", "t", w.host.name)])

        def three(root, host):                       # three watches per host: more than AT_MOST
            return [watch.Watch(host, "debug", n, 600) for n in ("one", "two", "three")]
        real = watch.watches
        watch.watches = three
        try:
            wr = watch.Watcher(env, lambda: list(listed), run=fake_run, tick=0.05)
            wr.start()
            time.sleep(0.5)
            assert most[0] == 2 and len(calls) == 2, (most, calls)    # the rest wait for a slot
            assert wr.waiting()
            gate.set()
            deadline = time.time() + 5
            while len(wr.results()) < 6 and time.time() < deadline:
                time.sleep(0.05)
            assert len(wr.results()) == 6 and len(calls) == 6, (wr.results(), calls)
            time.sleep(0.3)
            assert len(calls) == 6, calls                             # not due again for 600s
            assert watch.summary(wr.results()) == {"fail": 0, "warn": 3, "ok": 3}
            assert watch.host_state(wr.results(), "boxb") == ("warn", 3)
            assert watch.host_state(wr.results(), "nobody") is None
            rows = watch.rows(wr.results())
            assert [r.watch.host.name for r, _ in rows][:3] == ["boxb"] * 3, rows    # the worst first
            wr.now()
            deadline = time.time() + 5
            while len(calls) < 12 and time.time() < deadline:
                time.sleep(0.05)
            assert len(calls) == 12, calls
            listed.remove(b)                                          # a host that goes: its results go
            deadline = time.time() + 5
            while any(h == "boxb" for h, _ in wr.results()) and time.time() < deadline:
                time.sleep(0.05)
            assert {h for h, _ in wr.results()} == {"boxa"}, wr.results()
            wr.stop()
        finally:
            watch.watches = real

        # the live view: the header, the CHECKS column, :checks, its describe, ^R
        with open(srv, "w") as fh:
            fh.write("97")
        with open(access, "w") as fh:            # updates' watch reads this machine's apt/dnf/apk (Linux): not here
            json.dump({"rules": [{"match": "updates/watch", "allow": "none"}]}, fh)
        L = "\x0c"

        def until(t, pattern, timeout=40):
            """Repaint (^L) until the screen shows pattern: curses sends only changed cells."""
            deadline = time.time() + timeout
            while True:
                t.send(L)
                try:
                    return t.expect(pattern, timeout=1.5)
                except AssertionError:
                    if time.time() > deadline:
                        raise
        t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
        t.expect(r"hosts\[2\]")
        until(t, r"Checks:?\s+2 fail, \d+ ok")
        t.send(L); t.expect(r"NAME\s*PLATFORM\s*STATUS\s*ADDRESS\s*CHECKS"); t.expect(r"boxa.*fail 1")
        t.send(":boxa describe\r"); t.expect(r"describe\(boxa\)")         # the host's describe: its findings
        until(t, r"checks: fail \(1\)"); until(t, r"fail\s*debug health\s*/srv\s*97% used\s*\((\d+s|\d+m) ago\)")
        t.send("\x1b"); time.sleep(0.3)
        t.send(":checks\r"); t.expect(r"checks\[\d+\]")
        t.send(L); t.expect(r"HOST\s*CHECK\s*STATE\s*TEXT\s*TARGET\s*AGE")
        t.expect(r"box[ab]\s*debug health\s*fail\s*97% used\s*/srv")
        t.send("/boxb"); time.sleep(0.3); t.send("\r"); t.send(L); t.expect(r"checks\[\d+\] </boxb>")
        t.send("\r"); t.expect(r"describe\(boxb debug health\)"); t.send(L); t.expect(r"exit 0")
        t.expect(r"✗ 97% used \(/srv\)")
        t.send("\x1b"); time.sleep(0.3)
        with open(srv, "w") as fh:
            fh.write("50")
        t.send("\x12"); t.expect(r"running every watch now")
        until(t, r"Checks:\s+\d+ ok\b")                      # no fail or warn left: the count is ok's
        t.send("\x1b"); t.send(":boxa checks\r"); t.send(L); t.expect(r"checks\(boxa\)\[\d+\]")
        t.quit_ui()

        # off: the setting, then nothing runs and the header says so
        cfg = os.path.join(os.environ["XDG_CONFIG_HOME"], "h9g", "config.json")
        os.makedirs(os.path.dirname(cfg), exist_ok=True)
        with open(cfg, "w") as fh:
            json.dump({"watches": False}, fh)
        t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
        t.expect(r"hosts\[2\]"); until(t, r"Checks:?\s+off")
        t.send(":checks\r"); until(t, r"watches are off")
        t.send(":boxa describe\r"); until(t, r"checks: off")
        t.send("\x1b"); time.sleep(0.3)
        t.quit_ui()
        print("WATCHES-OK")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(tmp + "-home", ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
