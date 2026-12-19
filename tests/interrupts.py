#!/usr/bin/env python3
"""Ctrl-C behaviour test: runs host commands (`h9g box <playbook>`) on a
pseudo-terminal like a person.

Usage: tests/interrupts.py [system|container ...]   (default: both)
Works on a scratch copy of the repo; needs docker/podman for container mode.

Checks:
  polite    a playbook that exits on Ctrl-C stops at once, exit 130
  stubborn  a playbook ignoring Ctrl-C is force-stopped after the grace period
  double    a second Ctrl-C stops a stubborn playbook immediately
  handled   a playbook that handles Ctrl-C itself (on_interrupt_return) keeps running
  forced    ...but two quick Ctrl-C still stop it
  leftovers no h9g containers left running (container mode)
"""

import json
import os
import pty
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from repo_copy import copy_repo  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
# CSI sequences, charset selection (ESC ( B, which curses sends with every
# colour change) and other two-byte escapes.
ANSI = re.compile(rb"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][0-9A-Za-z]|\x1b[=>78DEHMc]")

POLITE = """#!/usr/bin/env bash
source "$HOMELAB_LIB/common.sh"
echo "polite-running"
sleep 60
echo "polite-finished"
"""
FOLLOW = """#!/usr/bin/env bash
source "$HOMELAB_LIB/common.sh"
echo "follow-running"
on_interrupt_return sleep 60 || true
echo "follow-returned"
sleep 4
echo "follow-finished"
"""
STUBBORN = """#!/usr/bin/env bash
trap '' INT
echo "stubborn-running"
for i in $(seq 1 60); do sleep 1; done
echo "stubborn-finished"
"""


class Term:
    def __init__(self, argv, cwd):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.chdir(cwd)
            os.environ["TERM"] = "xterm"
            os.execvp(argv[0], argv)
        self.buf = b""

    def expect(self, pattern, timeout=30):
        rx = re.compile(pattern.encode())
        end = time.time() + timeout
        while time.time() < end:
            m = rx.search(ANSI.sub(b"", self.buf))
            if m:
                self.buf = ANSI.sub(b"", self.buf)[m.end():]
                return True
            r, _, _ = select.select([self.fd], [], [], 0.2)
            if r:
                try:
                    data = os.read(self.fd, 65536)
                except OSError:
                    data = b""
                if not data:
                    break
                self.buf += data
        tail = ANSI.sub(b"", self.buf)[-int(os.environ.get("TERM_TAIL", "400")):].decode(errors="replace")
        raise AssertionError(f"timed out waiting for {pattern!r}; last output:\n{tail}")

    def send(self, text):
        os.write(self.fd, text.encode())

    def quit_ui(self):
        """Leave the live view from any table: :q, then y in its Quit popup."""
        self.send(":q\r"); self.expect(r"Quit h9g\?"); self.send("y")

    def wait(self, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            try:
                os.read(self.fd, 65536)
            except OSError:
                pass
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                return os.WEXITSTATUS(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status)
            time.sleep(0.1)
        os.kill(self.pid, 9)
        raise AssertionError("process didn't exit")


def check(name, fn):
    t0 = time.time()
    try:
        detail = fn() or ""
        print(f"  ok    {name:<10} {time.time() - t0:5.1f}s {detail}")
        return True
    except AssertionError as exc:
        print(f"  FAIL  {name:<10} {exc}")
        return False


def run_mode(mode, work):
    with open(os.path.join(work, "config", "runtime.local.json"), "w") as fh:
        fh.write('{"mode": "%s", "allow_packs_on_system": true}\n' % mode)
    hl = os.path.join(work, "h9g-dev")
    results = []

    def run(name, ready, presses, min_s, max_s):
        t = Term([hl, "box", name], work)                 # a host command: playbooks/linux/<name>.sh
        t.expect(ready)
        start = time.time()
        for delay in presses:
            time.sleep(delay)
            t.send("\x03")
        code = t.wait(timeout=20)
        took = time.time() - start
        assert code == 130, f"exit code {code}"
        assert "finished" not in t.buf.decode(errors="replace"), "playbook kept running"
        assert min_s <= took <= max_s, f"stopped after {took:.1f}s, expected {min_s}-{max_s}s"
        return f"(stopped after {took:.1f}s)"

    def handled():
        t = Term([hl, "box", "follow"], work)
        t.expect("follow-running")
        time.sleep(0.5); t.send("\x03")
        t.expect("follow-returned")
        t.expect("follow-finished", timeout=15)   # survived past the 3 s grace
        code = t.wait()
        assert code == 0, f"exit code {code}"

    def forced():
        t = Term([hl, "box", "follow"], work)
        t.expect("follow-running")
        time.sleep(0.5); t.send("\x03"); time.sleep(0.3); t.send("\x03")
        code = t.wait(timeout=10)
        assert code == 130, f"exit code {code}"
        assert "follow-finished" not in t.buf.decode(errors="replace")

    def running_containers():
        engine = shutil.which("docker") or shutil.which("podman")
        out = subprocess.run([engine, "ps", "-q", "--no-trunc", "--filter", "name=homelab-"],
                             capture_output=True, text=True).stdout.split()
        return set(out)

    before = running_containers() if mode == "container" else set()

    def leftovers():
        # Only containers started during this test (you may have your own running).
        end = time.time() + 10                      # a stopped playbook's container may take a moment to go
        new = running_containers() - before
        while new and time.time() < end:
            time.sleep(0.5)
            new = running_containers() - before
        assert not new, f"containers still running: {', '.join(c[:12] for c in new)}"

    print(f"[{mode}]")
    results.append(check("polite", lambda: run("polite", "polite-running", [0.5], 0, 2.5)))
    results.append(check("stubborn", lambda: run("stubborn", "stubborn-running", [0.5], 2.5, 7)))
    results.append(check("double", lambda: run("stubborn", "stubborn-running", [0.5, 0.5], 0, 2.5)))
    results.append(check("handled", handled))
    results.append(check("forced", forced))
    if mode == "container":
        results.append(check("leftovers", leftovers))
    return all(results)


def main():
    modes = sys.argv[1:] or ["system", "container"]
    work = tempfile.mkdtemp(prefix="homelab-int-")
    try:
        copy_repo(os.path.join(work, "r"))
        work = os.path.join(work, "r")
        for name in ("local.env",):
            path = os.path.join(work, "config", name)
            if os.path.exists(path):
                os.remove(path)
        with open(os.path.join(work, "config", "local.env"), "w") as fh:
            fh.write("BOX_HOST=192.0.2.1\n")                # a linux host: playbooks for linux are its commands
        for name, body in (("follow", FOLLOW), ("polite", POLITE), ("stubborn", STUBBORN)):
            folder = os.path.join(work, "playbooks", name)       # a v3 playbook every host gets
            os.makedirs(folder)
            with open(os.path.join(folder, "playbook.json"), "w") as fh:
                json.dump({"name": name, "description": f"{name} (a test)", "for": ["linux"],
                           "actions": {"run": {"run": "run.sh", "description": name}}}, fh)
            with open(os.path.join(folder, "run.sh"), "w") as fh:
                fh.write(body)
            os.chmod(os.path.join(folder, "run.sh"), 0o755)
        ok = all([run_mode(m, work) for m in modes])
    finally:
        shutil.rmtree(os.path.dirname(work), ignore_errors=True)
    print("INTERRUPTS-OK" if ok else "INTERRUPTS-FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
