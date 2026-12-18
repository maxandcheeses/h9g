#!/usr/bin/env python3
"""Tests the Shell playbook (linux/shell, which every host gets) with a stand-in
ssh: Ctrl-C must reach the remote shell, not stop the playbook, and `exit`
returns with status 0. No real host is contacted.

Usage: tests/shell.py
"""

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from repo_copy import SYSTEM_RUNTIME, copy_repo  # noqa: E402
from interrupts import Term  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
FAKE_SSH = """#!/usr/bin/env bash
if [ "$1" = -G ]; then echo "hostname x"; exit 0; fi
trap 'echo got-ctrl-c' INT
echo remote-shell-ready
while read -r line; do [ "$line" = exit ] && { echo bye; exit 0; }; echo "ran: $line"; done
"""


def main():
    tmp = tempfile.mkdtemp(prefix="homelab-shell-")
    ok = True
    try:
        work = os.path.join(tmp, "r")
        copy_repo(work)
        for name in ("local.env", "runtime.local.json", "header.local.toml"):
            path = os.path.join(work, "config", name)
            if os.path.exists(path):
                os.remove(path)
        with open(os.path.join(work, "config", "runtime.local.json"), "w") as fh:
            fh.write(SYSTEM_RUNTIME)
        with open(os.path.join(work, "config", "local.env"), "w") as fh:
            fh.write("PVE_HOST=192.0.2.20\nUNRAID_HOST=192.0.2.30\n")
        bin_dir = os.path.join(tmp, "bin")
        os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, "ssh"), "w") as fh:
            fh.write(FAKE_SSH)
        os.chmod(os.path.join(bin_dir, "ssh"), 0o755)
        os.environ["PATH"] = bin_dir + os.pathsep + os.environ["PATH"]
        for pb in ("pve", "unraid"):          # `h9g <host> shell`: the host is given, no question
            try:
                t = Term([os.path.join(work, "h9g-dev"), pb, "shell"], work)
                t.expect("remote-shell-ready", timeout=10)
                t.send("\x03"); t.expect("got-ctrl-c", timeout=5)
                t.send("uptime\r"); t.expect("ran: uptime", timeout=5)
                t.send("exit\r"); t.expect("bye", timeout=5)
                rc = t.wait()
                assert rc == 0, f"exit status {rc}"
                print(f"  ok    {pb}")
            except AssertionError as exc:
                ok = False
                print(f"  FAIL  {pb}: {exc}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("SHELL-OK" if ok else "SHELL-FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
