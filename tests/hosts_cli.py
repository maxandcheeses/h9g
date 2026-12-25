#!/usr/bin/env python3
"""Tests the host-first command line (h9g [platform] <host> <command>
[args]), the guest verbs and the live view against a fake Proxmox host: a
stand-in `ssh` runs commands locally and stand-in `qm`/`pct` keep guest state
in files. No real host is touched.

Usage: tests/hosts_cli.py   (HOSTS_ONLY=<check> runs one check)
"""

import curses
import fcntl
import glob
import json
import os
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import types

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from repo_copy import SYSTEM_RUNTIME, copy_repo  # noqa: E402
from interrupts import ANSI, Term  # noqa: E402
from proxmox_guests import FAKE_CREATE, FAKE_SSH, FAKE_TOOL  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))

# journalctl -f: numbered lines until killed; records its pid so the test can
# check that closing the logs pane really stopped it.
FAKE_JOURNAL = r"""#!/bin/sh
echo $$ > "$HOMELAB_FAKE_PVE/journal.pid"
echo "journal args: $*"
n=0
while :; do n=$((n + 1)); echo "journal line $n"; sleep 0.2; done
"""


class Screen(Term):
    """Term with a window size, which curses needs."""

    def __init__(self, argv, cwd, rows=30, cols=130):
        super().__init__(argv, cwd)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def main():
    tmp = tempfile.mkdtemp(prefix="homelab-hosts-")
    ok = True
    try:
        work = os.path.join(tmp, "r")
        copy_repo(work, symlinks=True)
        for name in ("local.env", "runtime.local.json", "header.local.toml"):
            path = os.path.join(work, "config", name)
            if os.path.exists(path):
                os.remove(path)
        with open(os.path.join(work, "config", "runtime.local.json"), "w") as fh:
            fh.write(SYSTEM_RUNTIME)
        with open(os.path.join(work, "config", "local.env"), "w") as fh:
            fh.write("PVE_HOST=pve-test\nMYBOX_HOST=192.0.2.9\n")
        def book(name, manifest, scripts):
            """A core v3 test playbook: playbooks/<name>/ with its manifest and scripts."""
            folder = os.path.join(work, "playbooks", name)
            os.makedirs(folder)
            with open(os.path.join(folder, "playbook.json"), "w") as fh:
                json.dump(dict({"name": name}, **manifest), fh)
            for fname, body in scripts.items():
                with open(os.path.join(folder, fname), "w") as fh:
                    fh.write('#!/usr/bin/env bash\nsource "$HOMELAB_LIB/common.sh"\nsource "$HOMELAB_LIB/h9g.sh"\n' + body)
                os.chmod(os.path.join(folder, fname), 0o755)

        # A playbook about VMs (for guest:vm), for the live view's action menu on a guest.
        book("inside", {"description": "Runs inside one guest (test fixture)", "for": ["guest:vm"],
                        "actions": {"run": {"run": "run.sh", "description": "Runs inside one guest"}}},
             {"run.sh": 'touch "$HOMELAB_FAKE_PVE/inside-ran"; echo "inside guest $H9G_GUEST"\n'})
        # A change about a VM that asks for a safety snapshot first (STANDARD.md §7.7 rule 3).
        book("tweak", {"description": "Tweaks a VM (test fixture)", "for": ["guest:vm"],
                       "actions": {"run": {"run": "run.sh", "description": "Tweaks it", "changes": True,
                                           "snapshot": "always"}}},
             {"run.sh": 'if h9g_planning; then h9g_plan "tweak $H9G_GUEST"; exit 0; fi\n'
                        'echo "tweak $H9G_GUEST" >> "$HOMELAB_FAKE_PVE/log"; echo "tweaked $H9G_GUEST"\n'})
        # One action with inputs: one form, in the live view's popups.
        book("greet", {"description": "Says hello (test fixture)", "for": ["proxmox"],
                       "actions": {"run": {"run": "run.sh", "description": "Says hello", "changes": True,
                                           "inputs": [{"name": "who", "type": "text", "default": "world"},
                                                      {"name": "loud", "type": "bool"}]}}},
             {"run.sh": 'msg="hello $H9G_IN_WHO"; [ "${H9G_IN_LOUD:-0}" = 0 ] || msg=$(printf %s "$msg" | tr a-z A-Z)\n'
                        'if h9g_planning; then h9g_plan "echo $msg"; exit 0; fi\necho "$msg"\n'})
        # A slow change (an upgrade's stand-in): closing its pane leaves it running.
        book("slow", {"description": "Takes a while (test fixture)", "for": ["proxmox"],
                      "actions": {"run": {"run": "run.sh", "description": "Takes a while", "changes": True}}},
             {"run.sh": 'if h9g_planning; then h9g_plan "count to 150"; exit 0; fi\n'
                        'for n in $(seq 1 150); do echo "slow line $n"; sleep 0.2; done; touch "$HOMELAB_FAKE_PVE/slow-done"\n'})
        # A shorter one: it ends while no h9g is open. It reads its stdin: nobody can answer there.
        book("brief", {"description": "Takes a moment (test fixture)", "for": ["proxmox"],
                       "actions": {"run": {"run": "run.sh", "description": "Takes a moment", "changes": True}}},
             {"run.sh": 'if h9g_planning; then h9g_plan "count to 20"; exit 0; fi\n'
                        'IFS= read -r answer || echo "nobody to ask"\n'
                        'for n in $(seq 1 20); do echo "brief line $n"; sleep 0.2; done; touch "$HOMELAB_FAKE_PVE/brief-done"\n'})
        # Actions about containers that report a value (results: a recipe's later steps can use it).
        book("stamp", {"description": "Marks a container (test fixture)", "for": ["guest:ct"], "kind": "actions",
                       "default": "show",
                       "actions": {"show": {"run": "show.sh", "description": "Show (read-only)", "results": ["stamp"]},
                                   "mark": {"run": "mark.sh", "description": "Mark it", "changes": True,
                                            "results": ["stamp"], "inputs": [{"name": "note", "type": "text"}]}}},
             {"show.sh": 'echo "stamp shows $H9G_GUEST"; h9g_result stamp "s-$H9G_GUEST"\n',
              "mark.sh": 'if h9g_planning; then h9g_plan "mark $H9G_GUEST"; exit 0; fi\n'
                         'echo "marked $H9G_GUEST with $H9G_IN_NOTE"; echo "mark $H9G_GUEST $H9G_IN_NOTE" >> "$HOMELAB_FAKE_PVE/log"\n'
                         'h9g_result stamp "s-$H9G_GUEST"\n'})
        bin_dir = os.path.join(tmp, "bin")
        os.makedirs(bin_dir)
        for name, body in (("ssh", FAKE_SSH), ("qm", FAKE_TOOL.replace("__KIND__", "vm")),
                           ("pct", FAKE_TOOL.replace("__KIND__", "ct")), ("journalctl", FAKE_JOURNAL),
                           *FAKE_CREATE.items()):
            path = os.path.join(bin_dir, name)
            with open(path, "w") as fh:
                # The state folder written in: a pack's playbook doesn't get HOMELAB_FAKE_PVE.
                fh.write(body.replace("$HOMELAB_FAKE_PVE", os.path.join(tmp, "pve")))
            os.chmod(path, 0o755)
        state = os.path.join(tmp, "pve")
        os.environ["PATH"] = bin_dir + os.pathsep + os.environ["PATH"]
        os.environ["HOMELAB_FAKE_PVE"] = state
        os.environ["HOMELAB_SSH_CONFIG"] = os.path.join(tmp, "no-ssh-config")
        history = os.path.join(tmp, "state", "ui_history")   # never the real ~/.local/state
        os.environ["H9G_HISTORY"] = history
        hl = os.path.join(work, "h9g-dev")
        only = os.environ.get("HOSTS_ONLY")

        def reset():
            shutil.rmtree(state, ignore_errors=True)
            os.makedirs(state)
            for vmid, line in (("101", "vm running web"), ("102", "vm running db"), ("200", "ct stopped dns")):
                with open(os.path.join(state, vmid), "w") as fh:
                    fh.write(line + "\n")
            open(os.path.join(state, "log"), "w").close()

        def changes():
            with open(os.path.join(state, "log")) as fh:
                return [l.strip() for l in fh if l.split()[1] not in ("list", "status", "config", "pending", "guest", "listsnapshot")]

        def run(*args, exe=None):
            return subprocess.run([exe or hl, *args], cwd=work, capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL)

        def check(name, fn):
            nonlocal ok
            if only and name != only:
                return
            reset()
            try:
                fn()
                print(f"  ok    {name}")
            except AssertionError as exc:
                ok = False
                print(f"  FAIL  {name}: {exc!r} line {exc.__traceback__.tb_next.tb_lineno if exc.__traceback__.tb_next else '?'}")

        def hosts():
            data = {h["name"]: h for h in json.loads(run("hosts", "-o", "json").stdout)}
            assert data["pve"]["platform"] == "proxmox" and data["mybox"]["platform"] == "linux", data
            assert run("hosts", "-o", "name").stdout.split() == ["pve", "mybox"]
            assert run("hosts", "linux", "-o", "name").stdout.split() == ["mybox"]
            r = run("proxmox")                                   # a platform alone lists its hosts
            assert r.returncode == 0 and r.stdout.splitlines()[1].split()[:2] == ["pve", "proxmox"], r.stdout
            r = run("nope")
            assert r.returncode != 0 and "isn't a command or a host" in r.stderr, r.stderr

        def guests():
            r = run("pve", "guests")
            assert r.returncode == 0, r.stderr
            lines = r.stdout.splitlines()
            assert lines[0].split() == ["ID", "NAME", "KIND", "STATUS"], lines
            assert lines[1].split() == ["101", "web", "vm", "running"], lines
            assert lines[3].split() == ["200", "dns", "container", "stopped"], lines
            assert [g["id"] for g in json.loads(run("pve", "guests", "-o", "json").stdout)] == ["101", "102", "200"]
            assert run("proxmox", "pve", "guests", "-o", "name").stdout.split() == ["101", "102", "200"]
            assert run("pve", "guests", "-o", "name").stdout == run("proxmox", "guests", "-o", "name").stdout
            r = run("mybox", "guests")
            assert r.returncode != 0 and "has no guests" in r.stderr, r.stderr

        def help_text():
            r = run("pve", "help")
            for word in ("info", "logs", "guests", "shell", "debug", "-- CMD", "VMID",
                         "start|shutdown|stop|reboot|reset|info|shell|logs"):
                assert word in r.stdout, (word, r.stdout)
            assert " ct " not in r.stdout and "pct" not in r.stdout, r.stdout   # removed playbooks
            r = run("mybox")                                     # no command: lists them
            assert r.returncode == 0 and "shell" in r.stdout and "guests" not in r.stdout, r.stdout
            assert "VMID" not in r.stdout, r.stdout
            r = run("pve", "help")                               # guests.sh is @hidden: not listed
            assert "  guests.sh" not in r.stdout and "debug" in r.stdout, r.stdout
            for gone in ("list", "run", "info", "open", "status", "config", "new", "lint",
                         "image", "completion"):                 # not h9g commands: hosts
                r = run(gone)
                assert r.returncode == 2 and f"'{gone}' isn't a command or a host" in r.stderr, (gone, r.stdout, r.stderr)
            r = run("packs")                                     # a h9g command (tests/packs_cli.py)
            assert r.returncode == 0 and r.stdout.startswith("NAME") and "proxmox" in r.stdout, r.stdout + r.stderr

        def groups():
            """Groups (STANDARD.md §2.1): the folder is the command, its files the actions."""
            r = run("pve", "help")
            assert "debug [overview|" in r.stdout and "(debug alone: overview)" in r.stdout, r.stdout
            assert "guests [" not in r.stdout, r.stdout                      # a hidden group isn't listed
            r = run("pve", "debug", "help")
            assert r.returncode == 0 and "overview" in r.stdout and "(default)" in r.stdout, r.stdout
            assert "gets: PVE_HOST" in r.stdout and "mounts: ssh" in r.stdout, r.stdout   # a pack's grants
            r = run("mybox", "debug", "help")
            assert r.returncode == 0 and "dmesg" in r.stdout and "gets:" not in r.stdout, r.stdout   # the core's
            r = run("pve", "debug", "nope")
            assert r.returncode == 2 and "no action 'nope'" in r.stderr, r.stderr
            r = run("pve", "ct/200", "stamp")                                   # alone: its default (show)
            assert r.returncode == 0 and "stamp shows 200" in r.stdout, r.stdout + r.stderr
            r = run("pve", "ct/200", "stamp", "mark", "--note", "n")          # changes: no --yes, no terminal: not applied
            assert r.returncode == 1 and "mark 200" in r.stdout and changes() == [], r.stdout + r.stderr
            r = run("pve", "ct/200", "stamp", "--action", "mark", "--note", "n", "--yes")
            assert r.returncode == 0 and changes() == ["mark 200 n"], r.stdout + r.stderr

        def access():
            """config/access.local.json: allow, read-only or none, first match wins."""
            path = os.path.join(work, "config", "access.local.json")

            def rules(*pairs):
                with open(path, "w") as fh:
                    json.dump({"rules": [{"match": m, "allow": a} for m, a in pairs]}, fh)
            try:
                rules(("greet/run", "none"))                                 # a host's whole playbook
                r = run("pve", "help")
                assert "(1 playbook(s) hidden by config/access.local.json)" in r.stdout and "greet" not in r.stdout, r.stdout
                rules(("updates/upgrade", "none"))                           # one action of several
                r = run("pve", "updates", "help")
                assert "refresh" in r.stdout and "\n  upgrade" not in r.stdout and "1 action(s) hidden" in r.stdout, r.stdout
                rules(("stamp/mark", "none"))
                r = run("pve", "ct/200", "stamp", "mark", "--note", "n", "--yes")
                assert r.returncode != 0 and "denied by config/access.local.json" in r.stderr, (r.returncode, r.stdout, r.stderr)
                assert changes() == [], changes()
                rules(("core:stamp/*", "read-only"))                         # the core's, by core: id
                r = run("pve", "ct/200", "stamp", "mark", "--note", "n", "--yes")
                assert r.returncode != 0 and "read-only" in r.stderr and changes() == [], r.stderr
                r = run("pve", "ct/200", "stamp")
                assert r.returncode == 0 and "stamp shows 200" in r.stdout, r.stdout + r.stderr
                rules(("stamp/mark", "all"), ("stamp", "none"))                 # first match wins
                r = run("pve", "ct/200", "stamp", "mark", "--note", "n", "--yes")
                assert r.returncode == 0 and changes() == ["mark 200 n"], r.stdout + r.stderr
                r = run("pve", "ct/200", "stamp", "show")
                assert r.returncode != 0 and "denied" in r.stderr, r.stdout + r.stderr
                rules(("proxmox:debug", "none"))                             # a pack's whole playbook
                r = run("pve", "help")
                assert "  debug " not in r.stdout and "hidden by config/access.local.json" in r.stdout, r.stdout
                r = run("pve", "debug")
                assert r.returncode != 0 and "denied" in r.stderr, r.stderr
                # The runner refuses it however it was started: a recipe's step goes through it too.
                code = ("import sys; sys.path.insert(0, '.'); from homelab_cli import discovery, runner\n"
                        "s = discovery.find(discovery.discover_all('.')[0], 'proxmox:debug/tasks')\n"
                        "try:\n    runner.prepare(s, [], {}, '.', False)\nexcept runner.PrepareError as e:\n"
                        "    print('refused:', e)\n")
                r = subprocess.run([sys.executable, "-c", code], cwd=work, capture_output=True, text=True)
                assert "refused:" in r.stdout and "denied" in r.stdout, r.stdout + r.stderr
                with open(path, "w") as fh:
                    fh.write('{"rules": [{"match": "x", "allow": "maybe"}]}')
                r = run("pve", "help")
                assert r.returncode == 2 and "access.local.json" in r.stderr, r.stdout + r.stderr
                with open(path, "w") as fh:
                    fh.write("not json")
                r = run("pve", "help")
                assert r.returncode == 2 and "access.local.json" in r.stderr, r.stdout + r.stderr
            finally:
                os.remove(path)

        def grants():
            """A pack playbook gets only its @settings (and TARGET_*), and a
            "packs": true mount only when its @mounts names it."""
            code = ("import sys, json; sys.path.insert(0, '.')\n"
                    "from homelab_cli import discovery, packs, runtime\n"
                    "all_ = discovery.discover_all('.')[0]\n"
                    "s = discovery.find(all_, 'proxmox:debug/tasks')\n"
                    "env = packs.pack_settings({'PVE_HOST': 'h', 'PVE_CT_STORAGE': 'x', 'MYBOX_HOST': 'm',"
                    " 'TARGET_HOST': 't'}, s.pack, s.settings)\n"
                    "cfg = runtime.load_config('.')\n"
                    "cfg.mode = 'container'\n"
                    "m = runtime.Mount(source='/tmp', target='/run/host-ssh', readonly=True, packs=True, name='ssh')\n"
                    "cfg.mounts = [m]\n"
                    "with_ = runtime.prepare(cfg, '.', s.path, [], {}, pack_path=s.pack.path, mounts=['ssh']).argv\n"
                    "without = runtime.prepare(cfg, '.', s.path, [], {}, pack_path=s.pack.path, mounts=[]).argv\n"
                    "print(json.dumps({'env': sorted(env), 'with': '/run/host-ssh' in ' '.join(with_),"
                    " 'without': '/run/host-ssh' in ' '.join(without)}))\n")
            r = subprocess.run([sys.executable, "-c", code], cwd=work, capture_output=True, text=True)
            got = json.loads(r.stdout or "{}") if r.returncode == 0 else r.stderr
            if isinstance(got, dict):
                got["env"] = [k for k in got["env"] if not k.startswith("HOMELAB_")]
            assert got == {"env": ["PVE_HOST", "TARGET_HOST"], "with": True, "without": False}, got

        def power():
            r = run("pve", "101", "reboot", "--dry-run")             # gone: a usage error
            assert r.returncode == 2 and changes() == [], r.stdout + r.stderr
            r = run("pve", "101", "reboot")
            assert r.returncode == 1 and "Nothing changed" in r.stdout + r.stderr and changes() == [], r.stdout + r.stderr
            r = run("pve", "101", "reboot", "--yes")
            assert r.returncode == 0 and changes() == ["qm reboot 101"], (r.stdout, r.stderr, changes())
            r = run("proxmox", "200", "start", "-y")               # only proxmox host, so it's used
            assert r.returncode == 0 and changes()[-1] == "pct start 200", (r.stdout, r.stderr, changes())
            r = run("pve", "102", "reboot", "--force", "--yes", "--timeout", "5")
            assert changes()[-2:] == ["qm shutdown 102 --timeout 5", "qm start 102"], (r.stderr, changes())
            run("pve", "ct/200", "stop", "--yes")                    # kind/name; stop is the hard stop
            assert changes()[-1] == "pct stop 200", changes()
            run("pve", "vm/101", "reset", "-y")
            assert changes()[-2:] == ["qm stop 101", "qm start 101"], changes()
            r = run("pve", "101", "explode")
            assert r.returncode == 2 and "no guest verb 'explode'" in r.stderr, r.stderr
            r = run("pve", "web", "start")                           # a bare name is only a command...
            assert r.returncode == 2 and "'web' is a guest, not a command: h9g pve vm/101 start" in r.stderr, r.stderr
            r = run("pve", "ct/101", "start", "--yes")               # ...and the kind is checked
            assert r.returncode != 0 and changes()[-1] != "pct start 101", (r.stderr, changes())
            r = run("pve", "lxc/101", "start")
            assert r.returncode == 2 and "no 'lxc' guests: kind/name: ct/..., vm/..." in r.stderr, r.stderr
            r = run("pve", "vm/", "start")
            assert r.returncode == 2 and "which vm?" in r.stderr, r.stderr
            r = run("pve", "nonesuch")
            assert r.returncode == 2 and "guests are KIND/NAME (ct/..., vm/...)" in r.stderr, r.stderr
            assert "KIND/NAME" in run("pve", "help").stdout
            r = run("pve", "101", "start", "--bogus")
            assert r.returncode == 2, r.stderr
            r = run("mybox", "101", "start")                         # no guests: not a command
            assert r.returncode == 2 and "no command '101'" in r.stderr, r.stderr

        def command():
            r = run("pve", "--", "echo", "hello-from", "$(hostname)")
            assert r.returncode == 0 and "hello-from" in r.stdout, r.stdout + r.stderr
            r = run("mybox", "--")
            assert r.returncode == 2 and "-- COMMAND" in r.stderr, r.stderr
            assert "Run a command" not in run("mybox", "help").stdout, "command is @hidden"

        def bare():
            for old in ("homelab", "homelabctl", "h5b"):                      # one launcher: h9g
                assert not os.path.lexists(os.path.join(work, old)), old
            r = run("mybox")                                                  # no command: its help, no question
            assert r.returncode == 0 and "shell" in r.stdout and "choice" not in r.stdout + r.stderr, r.stdout + r.stderr

        def ui():
            ui = os.path.join(work, "h9g-dev")
            L = "\x0c"                                       # ^L: full repaint, so text arrives whole
            t = Screen([ui, "ui"], work)
            t.expect(r"hosts\[2\]"); t.expect(r"NAME\s*PLATFORM\s*STATUS\s*ADDRESS")
            t.expect(r"proxmox"); t.expect(r"mybox"); t.expect(r"<hosts>")
            t.send("\r")                                     # open pve -> guests
            t.expect(r"dns")
            t.send(L); t.expect(r"h9g[^\n]*guests\(pve\)"); t.expect(r"<esc> back"); t.expect(r"<u> start")   # hints: h9g's, then the context's
            t.expect(r"guests\(pve\)\[3\]"); t.expect(r"web"); t.expect(r"<guests>")
            for key in "Oip":                                # gone: the sort menu, i, the playbooks view (o enters now)
                t.send(key); time.sleep(0.2)
            t.send(L); t.expect(r"guests\(pve\)\[3\]"); assert b"sorted by" not in t.buf and b"playbooks(" not in t.buf
            iflag, _, _, lflag, _, _, cc = termios.tcgetattr(t.fd)   # the terminal hands it ^S ^Q ^Z ^Y ^T ^V ^O
            assert not iflag & termios.IXON and not lflag & termios.IEXTEN, (iflag, lflag)
            off = max(0, os.fpathconf(t.fd, "PC_VDISABLE")) & 0xFF
            assert cc[termios.VSUSP] == bytes([off]), cc[termios.VSUSP]
            t.send("\x13"); t.expect(r"Save guests")          # and they arrive as keys: ^S (no freeze) opens Save
            t.send("\x1b"); time.sleep(0.3)
            t.send("\x1a\x19\x16\x0f\x1a")                      # ^Z twice: bad rows, all; ^Y copies the row (^T: attach)
            time.sleep(0.3); t.buf = b""; t.send(L); t.expect(r"guests\(pve\)\[3\]")
            t.send("/"); t.send("web\r")                     # filter, shown in the title
            time.sleep(0.5); t.send(L); t.expect(r"guests\(pve\)\[1\] </web>")
            t.send("d")                                      # describe pane: qm config
            t.expect(r"memory: 2048")
            t.send(L); t.expect(r"describe\(pve/web\)"); t.expect(r"memory: 2048"); t.expect(r"<describe>")
            t.send("\x1b")
            time.sleep(0.3); t.send(L); t.expect(r"guests\(pve\)\[1\] </web>")
            t.send("a")                                      # the action menu: verbs, then playbooks for VMs
            t.expect(r"actions on pve/web"); t.send(L); t.expect(r"guest\s+power"); t.expect(r"describe\s+d "); t.expect(r"inside run")
            t.send("\t"); time.sleep(0.2); t.send(L); t.expect(r"reboot\s*changes"); t.expect(r"changes, asks first: ")
            assert b"stamp" not in t.buf, "a ct playbook offered on a VM"
            t.send("/insi"); time.sleep(0.3); t.send(L); t.expect(r"/insi")
            t.expect(r"(?s)inside run.*?reboot\s*changes"); t.expect(r"1/\d")   # its name first, then descriptions
            t.send("\rd")                                    # Enter: back to the list, d: its description
            t.expect(r"describe\(inside run\)"); t.send(L); t.expect(r"Runs inside one guest"); t.expect(r"on\s*pve/web")
            t.expect(r"read-only: it changes nothing")
            assert not os.path.exists(os.path.join(state, "inside-ran")), "d ran the playbook"
            t.send("\x1b"); t.expect(r"actions on pve/web")    # closing it brings the menu back
            t.send("h"); t.expect(r"describe\(inside run --help\)"); t.send(L); t.expect(r"Runs inside one guest")
            t.send("\x1b"); t.expect(r"actions on pve/web")
            t.send("\r")                                     # Enter runs it: run.sh with H9G_GUEST 101, in a pane
            t.expect(r"inside guest 101"); t.send(L); t.expect(r"describe\(pve/web inside run\)"); t.send("\x1b")
            t.expect(r"actions on pve/web"); t.send(L); t.expect(r"/insi"); t.expect(r" 1/\d")   # leaving it: the menu as it was
            t.send("q"); time.sleep(0.3); t.send(L); t.expect(r"guests\(pve\)\[1\] </web>")
            t.send(":"); time.sleep(0.3); t.send(L); t.expect(r"pve:")   # : under pve starts in pve
            t.send("ct/200\r"); time.sleep(0.5); t.send(L); t.expect(r"describe\(pve/dns\)"); t.send("\x1b")
            for line, said in (("info", r"no host or command 'info'"), ("pve info", r"no action 'info' on pve")):
                time.sleep(0.3); t.send(":"); t.send(line + "\r")
                t.send(L); t.expect(said)
                time.sleep(0.2); t.send("j")                  # any key clears the message
            time.sleep(0.3); t.send(":"); t.send("vm/101 reboot\r")  # : does what a key does: R asks first
            t.expect(r"The plan"); t.expect(r"qm reboot 101"); t.send("n"); t.expect(r"cancelled: nothing changed")
            time.sleep(0.2); t.send("j")                      # clears the message (the next cancel says it again)
            time.sleep(0.3); t.send(":"); t.send("ve logs\x01p\r"); t.send(L); t.expect(r"logs\(pve\)")   # ^A: the start
            t.send("\x1b"); time.sleep(0.3)
            t.send(":"); t.send("pve describe\r"); t.send(L); t.expect(r"describe\(pve\)"); t.send("\x1b"); time.sleep(0.3)
            t.send(":"); t.send("pve actions\r"); t.expect(r"actions on pve"); t.send("\x1b"); time.sleep(0.3)
            t.send(L); t.expect(r"hosts\[2\]")
            t.send(":"); t.send("pve vm/101\r"); t.expect(r"Pending changes"); t.send(L); t.expect(r"describe\(pve/(web|101)\)")
            t.send("\x1b"); time.sleep(0.5); t.send(L); t.expect(r"guests\(pve\)\[\d")   # loaded again
            t.send("r")                                      # power keys: Run/Cancel first
            t.expect(r"The plan"); t.expect(r"qm reboot 101"); t.send("n"); time.sleep(0.3); t.send(L)
            t.expect(r"cancelled: nothing changed")
            t.send("r"); t.expect(r"The plan"); t.send("y")
            t.expect(r"VM 101 \(web\) is now running"); t.send(L); t.expect(r"reboot")
            t.send("\x1b"); time.sleep(0.3); t.send(L); t.expect(r"web")
            t.send("\x1b"); t.send("\x1b")                   # clear filter, back to hosts
            time.sleep(0.3); t.send(L); t.expect(r"hosts\[2\]")
            t.send("a"); t.expect(r"actions on pve")          # a host: its rows, and a tab per playbook
            t.send(L); t.expect(r"host .*debug"); t.expect(r"read-only: OS, uptime")
            assert b"versions" not in t.buf, "another tab's actions listed"
            t.send("\x1b"); time.sleep(0.3)
            t.send(":"); t.send("pve deb\t\r"); time.sleep(0.3); t.send(L)   # : goes there too
            t.expect(r"debug\(pve\)\[\d+\]"); t.expect(r"debug overview\s+read-only"); t.expect(r"debug versions")
            t.send("/versions\r"); time.sleep(0.3); t.send("\r")             # Enter runs it
            t.send(L); t.expect(r"describe\(pve debug versions\)"); t.send("\x1b"); time.sleep(0.3)
            t.send("\x1b\x1b"); time.sleep(0.3); t.send(L); t.expect(r"hosts\[2\]")
            t.send("a"); t.expect(r"actions on pve")
            t.send(L); t.expect(r"edit host\s*changes"); t.expect(r"add host\s*changes"); t.expect(r" 1/\d+")
            t.send("\t"); time.sleep(0.3); t.buf = b""; t.send(L); t.expect(r" 1/\d+")   # Tab: the next tab
            assert b"add host" not in t.buf, "still on the first tab"
            t.send("k"); time.sleep(0.3); t.send(L); t.expect(r"add host\s*changes"); t.expect(r" (\d+)/\1\b")   # k: back to the last row
            t.send("j"); time.sleep(0.3); t.buf = b""; t.send(L); t.expect(r" 1/\d+")    # j past it: the next tab, not the first row
            assert b"add host" not in t.buf, "back on the first row"
            t.send("\x1b[Z"); time.sleep(0.3); t.send(L); t.expect(r"add host\s*changes"); t.expect(r" 1/\d+")   # Shift-Tab: back
            t.send("/")
            t.send("dlog"); time.sleep(0.3); t.send(L); t.expect(r"debug logs")   # letters in order
            t.send("\x15debug logs\r\r"); t.expect(r"debug logs on pve"); t.expect(r"Mode\s*\(default: recent\)"); t.expect(r"Service")   # the manifest's label, its default
            t.send("\x1b"); time.sleep(0.3); t.send(L); t.expect(r"/debug logs"); t.expect(r"cancelled: nothing changed")   # a cancelled form: the menu again
            t.send("\x1b\t"); time.sleep(0.2); t.send("j"); time.sleep(0.2); t.buf = b""; t.send(L); t.expect(r" 2/(\d+)")   # no filter: the second tab's second row
            t.send("d"); t.expect(r"describe\("); t.send("\x1b"); time.sleep(0.3); t.buf = b""; t.send(L); t.expect(r" 2/\d+")   # the same row
            t.send("q"); time.sleep(0.3); t.send("a"); t.send("/versions\r\r")                # read-only: no questions, its output in a pane
            t.send(L); t.expect(r"describe\(pve debug versions\)"); t.send("\x1b")
            t.expect(r"actions on pve"); t.send("q"); time.sleep(0.3); t.send("a"); t.send("/zzzz"); time.sleep(0.3); t.send(L); t.expect(r"nothing matches")
            t.send("\x1b\x1b"); time.sleep(0.3); t.send(L); t.expect(r"hosts\[2\]")
            t.send("l")                                      # logs pane follows a live stream
            t.expect(r"journal line 3")
            t.send(L); t.expect(r"logs\(pve\) <following · tail>"); t.expect(r"journal line")
            t.send("2"); time.sleep(0.6); t.buf = b""; t.send(L); t.expect(r"journal args: -f -n all -S -5min")   # 0-9: a time range, the stream again
            t.send("t"); time.sleep(0.6); t.buf = b""; t.send(L); t.expect(r"journal args: -f -n all -S -5min -o short-iso-precise")   # t: timestamps
            t.send(L); t.expect(r"<following · since 5m · timestamps>")
            t.send("0"); time.sleep(0.6); t.buf = b""; t.send(L); t.expect(r"journal args: -f -n 20 -o short-iso-precise")   # 0: the last lines again
            t.expect(r"journal line 2"); t.send("m"); t.send(L); t.expect(r"──── \d\d:\d\d:\d\d ────")   # m: a marker
            time.sleep(0.3)
            t.send("p"); time.sleep(0.6); t.buf = b""; t.send(L); t.expect(r"journal args: --no-pager -n 100 -o short-iso-precise -b -1")   # p: the boot before
            t.send(L); t.expect(r"<following · tail · timestamps · previous>"); t.send("p")
            t.expect(r"journal args: -f -n 20 -o short-iso-precise")   # the stream is back (however long it took), then the whole row
            t.buf = b""; t.send(L); t.expect(r"journal args: -f -n 20 -o short-iso-precise\s*│")
            t.send("m"); t.send("\x13"); t.expect(r"saved \d+ line\(s\) to ")          # ^S: saved, 0600
            logdir = os.path.join(os.environ["XDG_STATE_HOME"], "h9g", "logs")
            saved = [os.path.join(logdir, f) for f in os.listdir(logdir)]
            assert len(saved) == 1 and os.path.basename(saved[0]).startswith("pve-"), saved
            assert os.stat(saved[0]).st_mode & 0o777 == 0o600 and "────" in open(saved[0]).read(), saved
            t.send("f"); time.sleep(0.4); t.buf = b""; t.send(L)   # full view: only the text
            t.expect(r"journal line \d+"); time.sleep(0.5)
            full = ANSI.sub(b"", t.buf).decode(errors="replace")
            assert "│" not in full and "└" not in full and "<hosts>" not in full and "Machine:" not in full, full[-500:]
            t.send("k"); time.sleep(0.3); t.send(L); t.expect(r"paused · f exit")   # paused: one dim line says so
            t.send("s"); time.sleep(0.4); t.buf = b""; t.send(L); time.sleep(0.5)  # s: autoscroll again
            assert b"paused" not in ANSI.sub(b"", t.buf), t.buf[-300:]
            t.send("\x1b"); time.sleep(0.3); t.send(L); t.expect(r"logs\(pve\) <following")   # Esc: out of full view only
            t.expect(r"journal line 9")
            pidfile = os.path.join(state, "journal.pid")
            assert os.path.exists(pidfile), "fake journalctl never ran"
            pid = int(open(pidfile).read())
            t.send("\x1b")                                   # closing the pane stops the stream
            time.sleep(0.3); t.send(L); t.expect(r"hosts\[2\]")
            for _ in range(50):
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.1)
            else:
                raise AssertionError(f"journalctl {pid} still running after the pane closed")
            t.send("\x05"); time.sleep(0.5)                  # ^E hides the header (logo goes)
            t.send("?"); t.expect(r"here: hosts"); t.expect(r"HOSTS"); t.expect(r"h9g: everywhere")   # the context's, then h9g's
            t.expect(r"NAVIGATION"); t.expect(r"any other key goes back\s+1-\d+ of \d+"); t.send("x")   # scrolls
            t.send(":"); t.send("pv")                       # : completes: pve shows as a ghost
            time.sleep(0.3); t.send(L); t.expect(r":pv\S*e"); t.send("\t\r")   # Tab takes it ("pve ")
            t.expect(r"web"); t.send(L); t.expect(r"guests\(pve\)")
            t.send("\x1b"); time.sleep(0.3)
            t.send(":"); t.send("myb\r")                    # unique prefix runs; no guests: describe
            t.expect(r"describe\(mybox\)"); t.send("\x1b")
            time.sleep(0.3); t.send(L); t.expect(r"hosts\[2\]")
            t.send("/mybox\r"); time.sleep(0.4); t.send(L); t.expect(r"hosts\S*\[1\]")
            t.send("\r"); t.expect(r"describe\(mybox\)")    # Enter on a host without guests: its description
            t.send("\x1b"); time.sleep(0.3)
            t.send("\x1b"); time.sleep(0.3); t.send(L); t.expect(r"hosts\[2\]")   # Esc clears the filter
            t.send("0"); t.expect(r"guests\(all hosts\)"); t.send(L); t.expect(r"ON"); t.expect(r"web\s*vm\s*\S+\s*pve")
            t.send("0"); time.sleep(0.3); t.send(L); t.expect(r"hosts\[2\]")   # 0 again: back
            t.send(":"); t.send("pve\r")                     # :<host> opens its guests
            t.expect(r"web"); t.send(L); t.expect(r"guests\(pve\)")
            # Under pve the prompt is "pve:"; pve's own lines come back without "pve ".
            t.send(":"); t.send("\x1bOA\x1bOA")              # ↑↑: the command before last
            time.sleep(0.3); t.send(L); t.expect(r"pve:mybox(?![\w/]| [\w/])")
            t.send("\x1bOB"); time.sleep(0.3); t.send(L); t.expect(r"pve:pve(?![\w/]| [\w/])")   # ↓: newer (a jump: stays whole)
            t.send("\x1bOB"); time.sleep(0.3); t.send("z\x10"); time.sleep(0.3)  # ↓ past newest: typing; ^P: older
            t.send(L); t.expect(r"pve:pve(?![\w/]| [\w/])"); t.send("\x0e\x0e")                 # ^N^N: back to the typed "z"
            time.sleep(0.3); t.send(L); t.expect(r"pve:z(?![\w/]| [\w/])"); t.send("\x1b")
            time.sleep(0.3); t.send(":"); t.send("ct/200\r"); t.expect(r"describe\(pve/dns\)"); t.send("\x1b")
            time.sleep(0.3); t.send(":"); t.send("\x1bOA")    # ↑: "ct/200", not "pve ct/200"
            time.sleep(0.3); t.send(L); t.expect(r"pve:ct/200(?![\w/]| [\w/])"); t.send("\x1bOA\x1bOA")   # ct/200, pve, mybox
            time.sleep(0.3); t.send(L); t.expect(r"pve:mybox(?![\w/]| [\w/])"); t.send("\r")    # another host: from here
            t.expect(r"describe\(mybox\)"); t.send("\x1b")
            time.sleep(0.3); t.send(L); t.expect(r"<hosts>"); t.send(":"); t.send("\x1bOA")   # no context: whole
            time.sleep(0.3); t.send(L); t.expect(r":mybox(?![\w/]| [\w/])"); t.send("\x1bOA")
            time.sleep(0.3); t.send(L); t.expect(r":pve ct/200(?![\w/]| [\w/])"); t.send("\x1b")
            time.sleep(0.3)
            t.send("/pve\r\r"); t.expect(r"guests\(pve\)")  # into pve...
            t.send("q"); time.sleep(0.3); t.send(L); t.expect(r"hosts\S*\[1\]")   # ...q under a host: back, not out
            t.send("\x1b"); time.sleep(0.3)
            t.send("q"); t.expect(r"Quit h9g\?"); t.send("n")   # on the hosts table: asks first
            time.sleep(0.3); t.send("\x0c"); t.expect(r"still here")
            assert os.waitpid(t.pid, os.WNOHANG)[0] == 0, "n quit anyway"
            t.send("q"); t.expect(r"Quit h9g\?"); t.send("q")   # q in the popup stays too
            time.sleep(0.3); t.send(":q\r"); t.expect(r"Quit h9g\?"); t.send("y")
            assert t.wait() == 0
            with open(history) as fh:                         # kept, deduplicated, newest last
                kept = fh.read().split("\n")[:-1]                # context lines kept with their host
                assert kept[-3:] == ["pve", "pve ct/200", "mybox"] and "info" in kept, kept
            assert oct(os.stat(history).st_mode & 0o777) == "0o600"
            assert changes() == ["qm reboot 101"], changes()
            t = Screen([ui, "ui"], work, rows=16, cols=80)    # small: no header, still works
            t.expect(r"hosts\[2\]"); t.quit_ui()
            assert t.wait() == 0
            t = Screen([ui, "ui", "-c", "pve"], work, cols=170)          # straight to a host's guests (wide: the logo too)
            t.expect(r"h9g: loading"); t.expect(r"dns"); t.send(L)
            t.expect(r"\|_\|\s*\|_\|\s*/_/\s*\\__,\s*\|"); t.expect(r"guests\(pve\)"); t.quit_ui()
            assert t.wait() == 0

        def runs_history():
            """:runs keeps what you ran (r runs it again through its plan), and
            [ ] - step through the views visited, each as it was left."""
            folder = os.path.join(work + "-home", "state", "h9g", "runs")
            shutil.rmtree(folder, ignore_errors=True)
            ui = os.path.join(work, "h9g-dev")
            L = "\x0c"
            t = Screen([ui, "ui"], work)
            t.expect(r"hosts\[2\]")
            t.send(":pve\r"); t.expect(r"web")
            t.send("/web\r"); time.sleep(0.5); t.send(L); t.expect(r"guests\(pve\)\[1\] </web>")
            t.send("r"); t.expect(r"The plan"); t.send("y")
            t.expect(r"VM 101 \(web\) is now running"); t.send("\x1b"); time.sleep(0.5)
            t.send(":runs\r"); time.sleep(0.5); t.send(L); t.expect(r"runs\[1\]")
            t.expect(r"WHEN\s*WHERE\s*ACTION\s*EXIT\s*TOOK\s*UNDO\s*ARGS"); t.expect(r"pve/web\s*reboot\s*0\s*\S+s\s*-")
            names = sorted(os.listdir(folder))
            assert len(names) == 2 and all(oct(os.stat(os.path.join(folder, n)).st_mode & 0o777) == "0o600"
                                           for n in names), names
            assert "--yes" not in open(os.path.join(folder, names[0])).read()
            t.send("\r"); t.expect(r"describe\(run pve/web reboot\)"); t.send(L)
            t.expect(r"exit 0"); t.expect(r"is now running"); t.send("\x1b"); time.sleep(0.3)
            t.send("r"); t.expect(r"The plan"); t.expect(r"qm reboot 101"); t.send("y")   # again: plan, confirm
            t.expect(r"is now running"); t.send("\x1b"); time.sleep(0.5)
            for _ in range(20):                               # it loads again once the run is kept
                t.buf = b""; t.send(L)
                try:
                    t.expect(r"runs\[2\]", timeout=1)
                    break
                except AssertionError:
                    pass
            else:
                raise AssertionError("the second run isn't listed")
            assert changes() == ["qm reboot 101", "qm reboot 101"], changes()
            t.send("["); time.sleep(0.5); t.send(L); t.expect(r"guests\(pve\)\[1\] </web>")   # as it was left
            t.send("["); time.sleep(0.5); t.send(L); t.expect(r"hosts\[2\]")
            t.send("["); time.sleep(0.3); t.send(L); t.expect(r"no earlier view")
            t.send("]"); time.sleep(0.3); t.send("]"); time.sleep(0.5); t.send(L); t.expect(r"runs\[2\]")
            t.send("]"); time.sleep(0.3); t.send(L); t.expect(r"no later view")
            t.send("-"); time.sleep(0.5); t.send(L); t.expect(r"guests\(pve\)\[1\] </web>")   # the last view
            t.send("-"); time.sleep(0.5); t.send(L); t.expect(r"runs\[2\]")                   # and back
            t.send("["); time.sleep(0.5); t.send("\x01"); time.sleep(0.5); t.send(L)   # ^A under pve: its aliases
            t.expect(r"aliases\(pve\)"); t.expect(r"NAME\s*ALIASES\s*KEY\s*WHAT"); t.expect(r"guests\s*-\s*enter")
            t.send("\x01"); time.sleep(0.5); t.send(L); t.expect(r"guests\(pve\)")     # ^A again: closed
            t.send("\x01"); time.sleep(0.3); t.send("/^runs\r"); time.sleep(0.4); t.send("\r")   # Enter goes there
            time.sleep(0.5); t.send(L); t.expect(r"runs\[2\]")
            t.quit_ui()
            assert t.wait() == 0
            os.environ["H9G_RUNS"] = "0"                   # off: says so, keeps nothing
            try:
                t = Screen([ui, "ui", "-c", "runs"], work)
            finally:
                del os.environ["H9G_RUNS"]
            t.expect(r"runs\[0\]"); t.send(L); t.expect(r"the runs history is off"); t.quit_ui()
            assert t.wait() == 0

        def runs_live():
            """A run that changes things keeps going when its pane closes:
            :runs lists it as running, Enter shows it live, ^K stops it, and
            ^R doesn't start it again while it runs."""
            ui = os.path.join(work, "h9g-dev")
            L = "\x0c"
            done = os.path.join(state, "slow-done")
            t = Screen([ui, "ui"], work)
            t.expect(r"hosts\[2\]"); t.send("a"); t.expect(r"actions on pve")
            t.send("/slow\r\r"); t.expect(r"The plan"); t.expect(r"count to 150"); t.send("y")
            t.expect(r"slow line 2"); t.send("\x12"); t.expect(r"still running: \^K stops it")
            t.send("\x1b"); t.expect(r"still running; :runs reopens it")
            t.send(":runs\r"); time.sleep(0.5); t.send(L); t.expect(r"\bpve\s+\S.*\srunning\s")
            t.send("\r"); t.expect(r"logs\(pve "); t.buf = b""; t.expect(r"slow line (1[0-9]|[2-9][0-9])")   # live, still counting
            t.send("\x0b"); t.expect(r"stopped"); t.send("\x1b"); time.sleep(0.3)
            for _ in range(20):                               # kept once it ended: an exit code, not running
                t.buf = b""; t.send(L)
                try:
                    t.expect(r"\bpve\s+\S.*\s-?\d+\s+\d+\.\ds", timeout=1)
                    break
                except AssertionError:
                    pass
            else:
                raise AssertionError("the stopped run is still listed as running")
            assert not os.path.exists(done)
            t.quit_ui()
            assert t.wait() == 0

        def runs_quit():
            """A run that changes things outlives h9g: the quit confirm says so,
            another h9g lists it, follows it and stops it (not a --readonly
            one); a closed terminal (SIGHUP) doesn't end one either; and one
            that ends while no h9g is open has its exit code and output."""
            ui = os.path.join(work, "h9g-dev")
            L = "\x0c"
            folder = os.path.join(work + "-home", "state", "h9g", "runs")
            shutil.rmtree(folder, ignore_errors=True)

            def newest(ext):
                return os.path.join(folder, max(n for n in os.listdir(folder) if n.endswith(ext)))
            t = Screen([ui, "ui"], work)
            t.expect(r"hosts\[2\]"); t.send("a"); t.expect(r"actions on pve")
            t.send("/slow\r\r"); t.expect(r"count to 150"); t.send("y"); t.expect(r"slow line 2")
            t.send("\x1b"); time.sleep(0.3); t.send(":q\r"); t.expect(r"keeps running after you quit \(:runs has it\): pve slow")
            t.send("y"); t.expect(r"h9g: still running: pve slow"); assert t.wait() == 0
            before = os.path.getsize(newest(".log")); time.sleep(1)
            assert os.path.getsize(newest(".log")) > before, "quitting stopped it"
            files = [os.path.join(folder, n) for n in os.listdir(folder)]
            assert all(os.stat(f).st_mode & 0o777 == 0o600 for f in files), files
            pid = open(newest(".lock")).read()
            if os.path.isdir("/proc/self"):                     # Alpine's ps has no -p
                cmd = open(f"/proc/{pid}/cmdline").read()
            else:
                cmd = subprocess.run(["ps", "-ww", "-o", "command=", "-p", pid], capture_output=True, text=True).stdout
            assert "keeper" in cmd and "slow" not in cmd and "--yes" not in cmd, cmd   # its call isn't on its command line
            t = Screen([ui, "ui", "--readonly", "-c", "runs"], work)
            t.expect(r"\bpve\s+\S.*\srunning\s"); t.send("\r"); t.expect(r"slow line \d"); t.send("\x0b")
            t.expect(r"read-?only"); t.send("\x1b"); time.sleep(0.3); t.quit_ui(); assert t.wait() == 0
            t = Screen([ui, "ui", "-c", "runs"], work)
            t.expect(r"\bpve\s+\S.*\srunning\s"); t.send("\r"); t.expect(r"slow line \d"); t.send("\x0b")
            t.expect(r"stopped"); t.send("\x1b"); time.sleep(0.3); t.quit_ui(); assert t.wait() == 0
            assert json.load(open(newest(".json")))["exit_code"] not in (None, 0)
            assert not os.path.exists(os.path.join(state, "slow-done"))
            t = Screen([ui, "ui"], work)                        # the terminal closes
            t.expect(r"hosts\[2\]"); t.send("a"); t.expect(r"actions on pve")
            t.send("/brief\r\r"); t.expect(r"count to 20"); t.send("y"); t.expect(r"brief line 2")
            os.kill(t.pid, signal.SIGHUP); t.wait()
            assert not os.path.exists(os.path.join(state, "brief-done")), "too late: it had ended"
            for _ in range(100):
                if json.load(open(newest(".json")))["exit_code"] is not None:
                    break
                time.sleep(0.1)
            assert json.load(open(newest(".json")))["exit_code"] == 0 and os.path.exists(os.path.join(state, "brief-done"))
            said = open(newest(".log")).read()
            assert "nobody to ask" in said and "brief line 20" in said, said
            time.sleep(0.2); assert not [n for n in os.listdir(folder) if not n.endswith((".json", ".log"))]
            os.environ["H9G_RUNS"] = "0"                        # no history, nothing to reopen it from: quitting stops it
            try:
                t = Screen([ui, "ui"], work)
            finally:
                del os.environ["H9G_RUNS"]
            os.unlink(os.path.join(state, "brief-done")); count = len(os.listdir(folder))
            t.expect(r"hosts\[2\]"); t.send("a"); t.expect(r"actions on pve")
            t.send("/brief\r\r"); t.expect(r"count to 20"); t.send("y"); t.expect(r"brief line 2")
            t.send("\x1b"); time.sleep(0.3); t.send(":q\r"); t.expect(r"quitting stops it: pve brief"); t.send("y")
            assert t.wait() == 0; time.sleep(5)
            assert not os.path.exists(os.path.join(state, "brief-done")) and len(os.listdir(folder)) == count

        def bulk_detach():
            """Quitting with marked rows running: the started ones aren't
            stopped, no other starts, and nothing holds h9g back."""
            sys.path.insert(0, work)
            from homelab_cli import bulk as B

            class Going:
                running, exit_code, stops = True, None, 0

                def snapshot(self):
                    return [], 0

                def stop(self):
                    Going.stops += 1
            started = []
            jobs = [B.Job(str(n), f"pve/{n}", "x", [], {}) for n in range(B.CONCURRENCY + 3)]
            r = B.BulkRun("reboot", jobs, lambda j: started.append(j.key) or Going(), kept=True)
            time.sleep(0.5)
            assert len(started) == B.CONCURRENCY and r.waiting == 3, (started, r.waiting)
            r.detach(); time.sleep(0.5)
            assert len(started) == B.CONCURRENCY and Going.stops == 0, (started, Going.stops)
            import threading
            assert not [th for th in threading.enumerate() if "ThreadPool" in th.name], "a row still holds a thread"

        def marked():
            """Marked guests (STANDARD.md §5.2): a key runs on all of them with one
            combined plan; the menu offers what all of them have; the marks go
            once every row is done."""
            L = "\x0c"
            t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "pve"], work)
            t.expect(r"web"); t.send("/kind=vm\r"); time.sleep(0.5); t.send(L); t.expect(r"guests\(pve\)\[2\]")
            t.send("g  "); time.sleep(0.3); t.send(L); t.expect(r"2 marked")
            t.send("a"); t.expect(r"actions on 2 marked guests"); t.expect(r"reboot 2 marked"); t.expect(r"clear marks")
            t.send("\x1b"); time.sleep(0.3)
            t.send("l"); time.sleep(1.5); t.send(L); t.expect(r"logs\(2 marked\)")   # l: their logs, merged
            t.expect(r"\[(web|db)\] .*VMs have no log"); t.expect(r"\[(web|db)\] .*VMs have no log")
            t.send("\x1b"); time.sleep(0.3)
            t.send("r"); t.expect(r"reboot on 2 marked rows"); t.expect(r"── pve/(web|db) ──")
            t.expect(r"qm reboot 10[12]"); t.send("y")
            t.expect(r"reboot: 2 ok, 0 failed"); t.send(L); t.expect(r"logs\(reboot on 2 rows\)")
            assert sorted(changes()) == ["qm reboot 101", "qm reboot 102"], changes()
            t.send("\x1b"); time.sleep(0.5); t.buf = b""; t.send(L); t.expect(r"guests\(pve\)\[2\]")
            time.sleep(0.5); assert b"marked" not in ANSI.sub(b"", t.buf).split(b"guests(pve)[2]")[-1], "marks kept"
            t.send(" \x00"); time.sleep(0.3); t.send(L); t.expect(r"cleared 1 mark")      # ^Space clears them
            t.quit_ui()
            assert t.wait() == 0

        def xray_tree():
            """:xray (STANDARD.md §5.2 rule 8): one tree; a host opens into its
            guests and tables (loaded as it opens), ← closes, d describes a guest,
            o opens its own view, the tree doesn't sort."""
            L = "\x0c"
            t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "xray"], work)
            t.expect(r"xray\[2\]"); t.expect(r"▸ pve\s+proxmox")
            t.send("\x1bOC"); time.sleep(1.5); t.send(L)                   # →: pve opens, its guests load
            t.expect(r"▾ pve"); t.expect(r"vm/101 web\s+vm\s+running"); t.expect(r"ct/200 dns\s+ct\s+stopped")
            t.expect(r"▸ updates\s+table")                                 # its tables too, not loaded yet
            t.send("/web\r"); time.sleep(0.3); t.send("d"); t.expect(r"describe\(pve/web\)")
            t.send("\x1b"); time.sleep(0.3); t.send("\x1b"); time.sleep(0.3)   # the pane, then the filter
            t.send("N"); time.sleep(0.3); t.send(L); t.expect(r"the tree keeps its order")   # Shift+letter: no sort
            t.send("g-"); time.sleep(0.3); t.send(L); t.expect(r"▸ pve")      # -: closes it
            t.send("o"); t.expect(r"guests\(pve\)")                         # o: its own view
            t.send("\x1b"); time.sleep(0.3); t.quit_ui()
            assert t.wait() == 0

        def P_spark():
            sys.path.insert(0, work)
            from homelab_cli import pulse as P
            return P.spark([0, 10, 50, 100], width=5)

        def pulse_view():
            """:pulse (STANDARD.md §5.2 rule 9): a row per host from its debug's
            pulse action (disk from df; this machine has no /proc: -), its guests
            running/all; an unreachable host says so; Enter opens its guests."""
            L = "\x0c"
            # The sampler with pve up (here no address answers): this machine's df, no /proc, its guests.
            code = ("import homelab_cli as HC; from homelab_cli import hosts as H, pulse as P\n"
                    "env = HC._route_env(); hs = H.all_hosts(env.settings()); s = P.Sampler()\n"
                    "for _ in range(2): ts = {t.host.name: t for t in s.sample(env, hs, {'pve': (True, ''), 'mybox': (False, '')})}\n"
                    "p, m = ts['pve'], ts['mybox']\n"
                    "print(p.disk, p.cpu, p.guests, p.error, '|', m.error, m.disk)")
            r = subprocess.run([sys.executable, "-c", code], cwd=work, capture_output=True, text=True)
            cpu = r"\[[\d, ]+\]" if os.path.exists("/proc/stat") else r"\[\]"   # Linux's /proc: CPU samples
            assert r.returncode == 0 and re.fullmatch(rf"\d+ {cpu} 2/3 \| unreachable None", " ".join(r.stdout.split())), \
                r.stdout + r.stderr
            assert P_spark() == " ▁▁▄█", P_spark()
            t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "pulse"], work)
            t.expect(r"pulse\[2\]")
            t.expect(r"mybox\s+linux\s+unreachable")
            t.send(L); t.expect(r"pve\s+proxmox\s+unreachable")
            t.send("/pve\r"); time.sleep(0.3); t.send("\r"); t.expect(r"guests\(pve\)")
            t.send("\x1b"); time.sleep(0.3); t.send("\x1b"); time.sleep(0.3); t.quit_ui()
            assert t.wait() == 0

        def port_forward():
            """^F / port-forward (STANDARD.md §5.2 rule 10): the live view's one own
            ssh, -N -L to 127.0.0.1 through the host's TARGET_*; :pf lists and stops
            them; a refused forward says why; quitting stops them all."""
            sys.path.insert(0, work)
            from homelab_cli import forward as FW
            a = FW.ssh_argv({"TARGET_HOST": "pve-test", "TARGET_USER": "root", "TARGET_PORT": "2222"},
                            8080, "198.51.100.61", 80)
            assert a[-5:] == ["-L", "127.0.0.1:8080:198.51.100.61:80", "-p", "2222", "--", "root@pve-test"][-5:] \
                and "-N" in a and "BatchMode=yes" in a, a
            a = FW.ssh_argv({"TARGET_HOST": "198.51.100.61", "TARGET_USER": "root", "TARGET_JUMP": "root@pve-test"},
                            3000, "127.0.0.1", 3000)
            assert a[a.index("-J") + 1] == "root@pve-test" and a[-1] == "root@198.51.100.61", a
            assert FW.ssh_argv({"TARGET_ALIAS": "nas"}, 9000, "::1", 90)[-4:] == ["-L", "127.0.0.1:9000:[::1]:90", "--", "nas"]
            for bad in ({"TARGET_HOST": "-oProxyCommand=x"}, {"TARGET_ALIAS": "a b"}, {"TARGET_HOST": "h", "TARGET_USER": "-x"},
                        {"TARGET_HOST": "h", "TARGET_JUMP": "a;b"}, {"TARGET_HOST": "h", "TARGET_PORT": "99999"}, {}):
                try:
                    FW.ssh_argv(bad, 8080, "127.0.0.1", 80)
                    raise AssertionError(f"not refused: {bad}")
                except FW.ForwardError:
                    pass
            for to, rp in (("-x", 80), ("127.0.0.1", 0), ("127.0.0.1", "80; reboot")):
                try:
                    FW.ssh_argv({"TARGET_HOST": "h"}, 8080, to, rp)
                    raise AssertionError(f"not refused: {to} {rp}")
                except FW.ForwardError:
                    pass
            assert FW.published("0.0.0.0:8080->80/tcp, [::]:8080->80/tcp, 0.0.0.0:53->53/udp, 9000/tcp") == [8080]
            log = os.path.join(state, "ssh.log")
            before = set(subprocess.run(["pgrep", "-f", "^sleep 600$"], capture_output=True, text=True).stdout.split())
            L = "\x0c"
            t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
            t.expect(r"hosts\[2\]")
            t.send(":pve vm/101 port-forward\r"); t.expect(r"Port-forward to vm/101 web"); t.expect(r"via 198\.51\.100\.61")
            t.send("8080"); t.send("\x1bOB"); t.send("18080"); t.send("\x1bOB\r")
            t.expect(r"forwarding 127\.0\.0\.1:18080 -> vm/101 web:8080")
            tun = [ln for ln in open(log) if " -N " in f" {ln} "]
            assert tun and "-L 127.0.0.1:18080:198.51.100.61:8080 " in tun[-1] and tun[-1].endswith(" -- root@pve-test\n") \
                and " -F " not in tun[-1], tun
            t.send(":pf\r"); time.sleep(0.5); t.send(L)
            t.expect(r"pf\[1\]"); t.expect(r"127\.0\.0\.1:18080\s+pve\s+vm/101 web\s+198\.51\.100\.61\s+8080\s+open")
            t.send("d"); t.expect(r"\$ ssh -N"); t.send("\x1b"); time.sleep(0.3)
            t.send("\x04"); t.expect(r"stopped 127\.0\.0\.1:18080"); time.sleep(0.5); t.send(L); t.expect(r"pf\[0\]")
            t.send(":pve port-forward\r"); t.expect(r"Port-forward to pve")       # refused there: says why
            t.send("9"); t.send("\x1bOB"); t.send("\x1bOB\r")
            t.expect(r"port-forward failed: channel_setup_fwd_listener: cannot listen to port 9")
            t.send(":pve port-forward\r"); t.expect(r"Port-forward to pve")
            t.send("22"); t.send("\x1bOB"); t.send("\x1bOB\r"); t.expect(r"forwarding 127\.0\.0\.1:\d+ -> pve:22")
            alive = [p for p in subprocess.run(["pgrep", "-f", "^sleep 600$"], capture_output=True, text=True).stdout.split()
                     if p not in before]
            assert alive, "the forward isn't running"
            t.quit_ui()
            assert t.wait() == 0
            time.sleep(0.5)
            left = [p for p in subprocess.run(["pgrep", "-f", "^sleep 600$"], capture_output=True, text=True).stdout.split()
                    if p in alive]
            assert not left, f"a forward outlived the live view: {left}"
            t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)                   # SIGTERM: stopped too
            t.expect(r"hosts\[2\]"); t.send(":pve port-forward\r"); t.expect(r"Port-forward to pve")
            t.send("22"); t.send("\x1bOB"); t.send("\x1bOB\r"); t.expect(r"forwarding 127\.0\.0\.1:\d+ -> pve:22")
            alive = [p for p in subprocess.run(["pgrep", "-f", "^sleep 600$"], capture_output=True, text=True).stdout.split()
                     if p not in before]
            assert alive, "the forward isn't running"
            os.kill(t.pid, signal.SIGTERM)
            t.wait()
            time.sleep(0.5)
            left = [p for p in subprocess.run(["pgrep", "-f", "^sleep 600$"], capture_output=True, text=True).stdout.split()
                    if p in alive]
            assert not left, f"a forward outlived a SIGTERM: {left}"
            t = Screen([os.path.join(work, "h9g-dev"), "ui", "--readonly"], work)     # read-only: refused
            t.expect(r"hosts\[2\]"); t.send(":pve port-forward\r"); t.expect(r"port-forward: this is a --readonly session")
            t.quit_ui()
            assert t.wait() == 0

        def switcher():
            """Host tags (<PREFIX>_TAGS): the TAGS column, 1-9 (in the Tag order),
            0 keeps the tag; Ctrl-G switches host in the same kind of view."""
            L = "\x0c"
            local = os.path.join(work, "config", "local.env")
            before = open(local).read()
            with open(local, "a") as fh:
                fh.write("PVE_TAGS=prod\nMYBOX_TAGS=lab,prod\nPVE2_HOST=pve2-test\n")
            try:
                t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
                t.expect(r"hosts\[3\]"); t.send(L); t.expect(r"<1> lab"); t.expect(r"<2> prod"); t.expect(r"lab,prod")
                t.send("2"); time.sleep(0.3); t.send(L); t.expect(r"hosts\(prod\)\[2\]")
                t.send("0"); time.sleep(0.3); t.send(L); t.expect(r"guests\(prod\)")   # every host's guests: prod's
                t.send("\x1b"); time.sleep(0.3); t.send("2"); time.sleep(0.3); t.send(L); t.expect(r"hosts\[3\]")
                t.send(":"); t.send("pve\r"); t.expect(r"guests\(pve\)")
                t.send("\x07"); t.expect(r"Switch host \(guests\)"); t.send("/pve2\r\r")
                time.sleep(0.5); t.send(L); t.expect(r"guests\(pve2\)")       # the same kind of view
                t.send("\x07"); t.expect(r"Switch host"); t.send("/mybox\r\r")
                t.expect(r"mybox has no guests"); time.sleep(0.5); t.send(L); t.expect(r"describe\(mybox\)")
                t.send("\x1b"); time.sleep(0.3); t.quit_ui()
                assert t.wait() == 0
            finally:
                open(local, "w").write(before)

        def table_keys():
            """§5.2 rule 11: c / ^Y copy (OSC 52), marked rows all of them; ^S saves
            the rows in view (CSV, 0600); ^P freezes (FROZEN); a describe pane
            copies and saves its text too."""
            import base64
            L = "\x0c"
            state = os.path.join(os.environ["XDG_STATE_HOME"], "h9g")
            osc = lambda text: b"\x1b]52;c;" + base64.b64encode(text.encode()) + b"\x07"   # noqa: E731
            t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
            t.expect(r"hosts\[2\]")
            t.send("/pve\r"); time.sleep(0.3); t.buf = b""
            def raw(sec=1.0):                       # the pty's bytes as sent (expect strips escapes, OSC too)
                got, end = b"", time.time() + sec
                while time.time() < end:
                    r, _, _ = select.select([t.fd], [], [], 0.1)
                    if r:
                        got += os.read(t.fd, 65536)
                t.buf += got
                return got
            t.send("c"); got = raw()
            assert osc("pve") in got, got[-300:]
            t.send(L); t.expect(r"copied pve")
            t.send("\x19"); t.expect(r"copied the row \(\d+ columns\)")
            t.send("\x13"); t.expect(r"Save hosts \(1 rows\)"); t.send("\r"); t.expect(r"saved 1 row\(s\) to")
            saved = sorted(glob.glob(os.path.join(state, "tables", "hosts-*.csv")))
            assert saved and oct(os.stat(saved[-1]).st_mode & 0o777) == "0o600", saved
            body = open(saved[-1]).read().splitlines()
            assert body[0].startswith("NAME,PLATFORM,STATUS") and body[1].startswith("pve,proxmox,"), body
            t.send("\x10"); time.sleep(0.3); t.send(L); t.expect(r"FROZEN")
            t.send("\x10"); t.expect(r"live again")
            t.send("\r"); t.expect(r"guests\(pve\)"); time.sleep(1); t.send(L); t.expect(r"web")
            t.send("/vm\r"); time.sleep(0.3); t.send("  "); time.sleep(0.3); t.buf = b""
            t.send("c"); t.expect(r"copied 2 marked: vm/101 vm/102")
            t.send("\x00"); time.sleep(0.3)                                # ^Space: clear the marks
            t.send("g"); time.sleep(0.3); t.send("d"); t.expect(r"describe\(pve/web\)"); time.sleep(1)
            t.send("c"); time.sleep(0.5); t.send(L); t.expect(r"copied \d+ line\(s\)")
            t.send("\x13"); time.sleep(0.5); t.send(L); t.expect(r"saved \d+ line\(s\) to")
            assert glob.glob(os.path.join(state, "describe", "pve-web-*.txt")), os.listdir(state)
            t.send("\x1b"); time.sleep(0.3); t.send("\x1b"); time.sleep(0.3); t.quit_ui()
            assert t.wait() == 0

        def mouse():
            """Clicks and the wheel (X10 reports, what xterm sends): a column
            header sorts, the wheel moves, a crumb goes back, a double click opens."""
            L = "\x0c"

            curses.setupterm("xterm")
            sgr = curses.tigetstr("kmous") == b"\x1b[<"         # Linux's terminfo: SGR reports; macOS's: X10

            # Each report is followed by ^L (a repaint), and a click's press and release
            # go in one write: ncurses 6.6 then queues the release behind one KEY_MOUSE.
            def at(x, y, button=0):
                if sgr:                                       # X10's 3 (release) is the button again, ending m
                    return f"\x1b[<{0 if button == 3 else button};{x + 1};{y + 1}{'m' if button == 3 else 'M'}"
                return "\x1b[M" + chr(32 + button) + chr(33 + x) + chr(33 + y)
            t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "pve"], work)
            t.expect(r"guests\(pve\)"); t.expect(r"dns"); time.sleep(0.5)
            t.send("\x05"); time.sleep(0.3)                  # ^E: no header, so the table starts at the top
            t.send(L); t.expect(r"ID\s*NAME")
            t.send(at(7, 1) + at(7, 1, 3) + L); time.sleep(0.3)  # press + release on NAME: sorted by it
            t.send(L); t.expect(r"sorted by name"); t.expect(r"(?s)db.*?dns.*?web")
            t.send(at(7, 3, 65) + L); time.sleep(0.3)        # wheel down: three rows (stops at the last)
            def table():                                      # the pane closed: a click lands on the table
                t.send("\x1b"); time.sleep(0.3); t.buf = b""; t.send(L); t.expect(r"guests\(pve\)\[3\]")
            t.send("d"); t.expect(r"describe\(pve/web\)"); table()
            t.send(at(7, 2) + at(7, 2, 3) + L); time.sleep(0.3)  # a click selects
            t.send("d"); t.expect(r"describe\(pve/db\)"); table()
            t.send(at(2, 29) + at(2, 29, 3) + L); time.sleep(0.3)   # the <hosts> crumb
            t.send(L); t.expect(r"hosts\[2\]")
            t.send(at(3, 3) + at(3, 3, 3) + at(3, 3) + at(3, 3, 3))   # double click on mybox: Enter (no ^L: the second press is in)
            t.expect(r"describe\(mybox\)"); t.send("\x1b"); time.sleep(0.3)
            t.quit_ui(); assert t.wait() == 0

        def shell_pane():
            """s opens the shell in a pane: the live view stays, keys (Ctrl-C
            included) go to the shell, exit closes it, Ctrl-] hangs it up."""
            L = "\x0c"
            t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
            t.expect(r"hosts\[2\]"); time.sleep(0.3)
            t.send("s"); t.expect(r"shell\(pve\) <running>"); t.expect(r"fake\$ ")
            t.send("echo hi-$((40+2))\r"); t.expect(r"hi-42")
            t.send("sleep 30\r"); time.sleep(0.5); t.send("\x03")      # Ctrl-C: the shell's, not h9g's
            t.expect(r"fake\$ "); t.send("echo still-$((1+1))\r"); t.expect(r"still-2")
            t.send("printf '\\033[2J\\033[5;10HXY\\033[1;31mRED\\033[0m\\n'\r")   # what a full-screen program draws
            t.expect(r"XYRED")
            t.send("exit\r"); t.expect(r"shell on pve ended")             # a clean exit closes it
            t.send(L); t.expect(r"hosts\[2\]")
            t.send("s"); t.expect(r"fake\$ "); time.sleep(0.3)
            t.send("\x1d"); time.sleep(0.5); t.send(L); t.expect(r"hosts\[2\]")   # Ctrl-]: closed
            assert os.waitpid(t.pid, os.WNOHANG)[0] == 0, "Ctrl-] left the live view"
            iflag, _, _, lflag, _, _, _ = termios.tcgetattr(t.fd)   # back from raw: ^S ^Z... still its keys
            assert not iflag & termios.IXON and not lflag & termios.IEXTEN, (iflag, lflag)
            t.quit_ui(); assert t.wait() == 0
            assert b"Press Enter to return" not in t.buf, "the shell left the screen"

        def attach_shell_as():
            """Ctrl-T attaches to a guest's console in a pane (qm terminal);
            `shell as` (here from :) asks the shell and user, then s uses them
            for that guest until h9g quits."""
            L = "\x0c"
            reset()
            with open(os.path.join(state, "200"), "w") as fh:
                fh.write("ct running dns\n")
            t = Screen([hl, "ui", "-c", "pve"], work, cols=220)          # wide: every hint shows
            t.expect(r"guests\(pve\)"); t.expect(r"web"); time.sleep(0.5)
            t.send("?"); t.expect(r"attach: its console"); t.send("x"); time.sleep(0.3)   # in `?`, not the header
            t.send("\x14"); t.expect(r"pve/web attach"); t.expect(r"console-101\$ ")   # Ctrl-T: VM 101 (first)
            t.send("\x1d"); time.sleep(0.5); t.send(L); t.expect(r"guests\(pve\)")
            assert "qm terminal 101" in open(os.path.join(state, "log")).read()
            t.send(":"); t.send("pve ct/200 shell as\r")
            t.expect(r"shell as on pve/dns"); t.send("ash\rapp\r\r")   # shell, user, Open
            t.expect(r"as-app\$ "); t.send("\x1d"); time.sleep(0.5)
            t.send(L); t.expect(r"guests\(pve\)")
            t.send("s"); t.expect(r"pve/dns \(ash app\)"); t.expect(r"as-app\$ ")   # s: the same, remembered
            t.send("\x1d"); time.sleep(0.5)
            got = [l for l in open(os.path.join(state, "log")) if l.startswith("pct exec-in 200: su -l")]
            assert len(got) == 2 and all("su -l -s ash app" in l for l in got), got
            t.quit_ui(); assert t.wait() == 0

        def narrow():
            """At 40 columns the guests table scrolls sideways: the first column
            stays, ◂/▸ say there is more."""
            L = "\x0c"
            t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "pve"], work, rows=24, cols=40)
            t.expect(r"guests\(pve\)"); t.expect(r"dns"); time.sleep(0.5)
            t.send(L); t.expect(r"▸"); time.sleep(0.3)
            assert b"INSIDE" not in ANSI.sub(b"", t.buf), "it all fits: make the test narrower"
            t.send("\x1bOC" * 6); time.sleep(0.3); t.buf = b""; t.send(L)
            t.expect(r"◂"); t.expect(r"ID\s*\S*\s*\S*\s*INSIDE|ID.*INSIDE")
            t.send("\x1bOH"); time.sleep(0.3); t.buf = b""; t.send(L); t.expect(r"ID\s*NAME")   # Home: back
            t.send("l"); t.expect(r"logs\(pve/"); time.sleep(0.5)   # a pane: ←/→ too (a VM's: refused)
            t.expect(r"h9g: VMs have no log")
            t.send("\x1bOC"); time.sleep(0.3); t.buf = b""; t.send(L); t.expect(r"(?<!VMs) have no log")   # 8 columns on
            t.send("\x1b[1;2D"); time.sleep(0.3); t.buf = b""; t.send(L); t.expect(r"h9g: VMs have no log")   # Shift-←: back (0-9: a range here)
            t.send("\x1b"); time.sleep(0.3); t.quit_ui(); assert t.wait() == 0

        def header_80():
            """At 80x24 the header keeps h9g's first column (esc a : / ?) so the
            view's own keys show; `?` scrolls when it doesn't fit (STANDARD.md §5.2)."""
            L = "\x0c"
            t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "pve"], work, rows=24, cols=80)
            t.expect(r"guests\(pve\)"); t.expect(r"dns"); time.sleep(0.5); t.buf = b""; t.send(L)
            t.expect(r"<esc> back"); t.expect(r"<enter> open"); t.expect(r"<\?> all keys"); t.expect(r"<s> shell")
            time.sleep(0.3); t.buf = b""; t.send(L); t.expect(r"<\?> all keys")
            t.send("?"); t.expect(r"here: guests\(pve\)"); t.expect(r"scroll .* 1-\d+ of \d+")
            t.send("G"); time.sleep(0.3); t.buf = b""; t.send(L); t.expect(r"MOUSE")   # the end of h9g's keys
            t.send("x"); time.sleep(0.3); t.buf = b""; t.send(L); t.expect(r"guests\(pve\)"); t.expect(r"dns")
            t.send("\x1b"); time.sleep(0.3); t.quit_ui(); assert t.wait() == 0

        def no_ACTIONS():
            """An action asks for its inputs in a popup form, shows its plan,
            and runs in a pane: the live view never leaves the screen for it."""
            ui = os.path.join(work, "h9g-dev")
            L = "\x0c"
            t = Screen([ui, "ui"], work)
            t.expect(r"hosts\[2\]"); t.send("a"); t.expect(r"actions on pve")
            t.send("/greet\r\r"); t.send(L); t.expect(r"greet"); t.expect(r"Who"); t.expect(r"Loud")
            t.send("ops")
            t.send("\x1bOB ")                                  # down to "Loud", tick it
            t.send("\x1bOB\r")                                 # OK
            t.expect(r"The plan"); t.expect(r"echo HELLO OPS")              # its plan phase, before anything runs
            t.send("y")
            t.expect(r"HELLO OPS"); t.send(L); t.expect(r"logs\(pve greet run\)")
            t.send("\x1b"); time.sleep(0.3); t.quit_ui()
            assert t.wait() == 0

        def snapshot_guest():
            """A guest's action menu offers the host's actions that name a guest
            of its kind (snapshots create --guest): the guest is given, the
            rest asked; then the plan; the snapshots table lists it (§7.3)."""
            ui = os.path.join(work, "h9g-dev")
            L = "\x0c"
            t = Screen([ui, "ui", "-c", "pve"], work, cols=170)
            t.expect(r"guests\(pve\)"); t.expect(r"dns"); time.sleep(0.5); t.send("/web\r"); time.sleep(0.5)
            t.send("a"); t.expect(r"actions on pve/web"); t.send("/take a snap"); time.sleep(0.3)
            t.send(L); t.expect(r"take a snapshot\s*changes"); t.send("\r\r")   # its label, as the verbs are; the filter, then run it
            t.expect(r"Description"); t.send(L); t.expect(r"Name")
            assert not re.search(rb"Guest\b", t.buf), "it asked which guest"
            t.send("pre-test\x1bOB\x1bOB\x1bOB\r")              # name, then past the rest to OK
            t.expect(r"The plan"); t.expect(r"qm snapshot 101 pre-test"); t.send("y")
            t.expect(r"has a snapshot pre-test"); t.send("\x1b"); time.sleep(0.3)
            assert "pre-test" in open(os.path.join(state, "snaps.101")).read()
            t.send(":"); t.send("snapshots\r"); t.expect(r"snapshots\(pve\)"); t.send(L); t.expect(r"101@pre-test")
            t.send("\x1b"); time.sleep(0.3); t.quit_ui()
            assert t.wait() == 0

        def safety_undo():
            """A change with "snapshot" on a guest: its plan's confirm ticks
            "Snapshot first" (always), Apply takes it, then runs; :runs shows
            UNDO u, and u plans the rollback and the removal, then does both."""
            ui = os.path.join(work, "h9g-dev")
            L = "\x0c"
            t = Screen([ui, "ui", "-c", "pve"], work, cols=200)
            t.expect(r"guests\(pve\)"); t.expect(r"dns"); time.sleep(0.5); t.send("/web\r"); time.sleep(0.5)
            t.send("a"); t.expect(r"actions on pve/web"); t.send("/tweak"); time.sleep(0.3); t.send("\r\r")
            t.expect(r"\[x\] Snapshot vm/101 first \(h9g-auto-"); t.send(L); t.expect(r"qm snapshot 101 h9g-auto-")
            t.expect(r"tweak 101")
            t.send("y"); t.expect(r"tweaked 101"); t.send("\x1b"); time.sleep(0.3)
            snaps = open(os.path.join(state, "snaps.101")).read().split()
            assert len(snaps) == 1 and snaps[0].startswith("h9g-auto-"), snaps
            log = open(os.path.join(state, "log")).read()
            assert log.index(f"qm snapshot 101 {snaps[0]}") < log.index("tweak 101"), log
            t.send(":"); t.send("runs\r"); t.expect(r"UNDO"); t.send(L); t.expect(r"tweak run\s+0\s+\S+s\s+u")
            t.send("u"); t.expect(r"The undo"); t.send(L); t.expect(f"qm rollback 101 {snaps[0]}")
            t.expect(f"qm delsnapshot 101 {snaps[0]}"); t.send("y"); t.expect(r"removed"); t.send("\x1b"); time.sleep(0.3)
            log = open(os.path.join(state, "log")).read()
            assert f"qm rollback 101 {snaps[0]}" in log and f"qm delsnapshot 101 {snaps[0]}" in log, log
            assert open(os.path.join(state, "snaps.101")).read().split() == [], "the snapshot is still there"
            t.quit_ui()
            assert t.wait() == 0

        def suggest():
            sys.path.insert(0, work)
            from homelab_cli import ui as U, hosts as HH
            hs = HH.all_hosts({"PVE_HOST": "pve-test", "MYBOX_HOST": "192.0.2.5"})
            names = [h.name for h in hs]
            glob = ["hosts", "xray", "pulse", "pf", "events", "packs", "runs", "aliases", "checks", "doctor", "settings", "columns", "add host", "switch host", "help", "quit"]
            words = ["describe", "logs", "shell", "actions", "port-forward", "checks", "events", "doctor", "edit host",
                     "remove host"]
            assert U.suggestions("pv", hs) == ["pve"], U.suggestions("pv", hs)
            assert U.suggestions("", hs) == glob + names, U.suggestions("", hs)
            # Anything the live view can do: a host's views, its keys and menu rows.
            assert U.suggestions("pve ", hs) == ["pve guests"] + [f"pve {w}" for w in words], U.suggestions("pve ", hs)
            assert U.suggestions("mybox ", hs) == [f"mybox {w}" for w in words], U.suggestions("mybox ", hs)
            assert U.suggestions("mybox ed", hs) == ["mybox edit host"], U.suggestions("mybox ed", hs)
            # In pve's context: its views, words and guests first, then the global ones.
            pve, refs = hs[0], ["vm/101", "ct/200"]
            ctx = lambda t: U.suggestions(t, hs, pve, refs)  # noqa: E731
            heads = ["guests", "describe", "logs", "shell", "actions", "port-forward", "checks", "events", "doctor", "edit",
                     "remove"]
            assert ctx("") == heads + refs + [g for g in glob if g not in heads] + names, ctx("")   # :checks: the host's
            assert ctx("vm/1") == ["vm/101"], ctx("vm/1")
            assert ctx("vm/101 re") == ["vm/101 reboot", "vm/101 reset"], ctx("vm/101 re")
            assert ctx("hosts my") == ["hosts mybox"], ctx("hosts my")
            assert ctx("pve vm/101 sh") == ["pve vm/101 shell", "pve vm/101 shutdown", "pve vm/101 shell as"], \
                ctx("pve vm/101 sh")
            rows = {"compose": (["web"], ["describe", "up"])}
            assert U.suggestions("compose web u", hs, pve, refs, rows) == ["compose web up"]
            assert U.suggestions("BOX", hs) == ["mybox"], U.suggestions("BOX", hs)   # substring, any case
            assert U.suggestions("pve x y", hs) == [] and U.suggestions("nope ", hs) == []
            # A host that is a guest of another (<PREFIX>_GUEST_OF): that guest's shell is the host's.
            from homelab_cli import route as RR
            conf = {"PVE_HOST": "pve-test", "MYBOX_HOST": "192.0.2.5", "MYBOX_GUEST_OF": "pve  vm/101"}   # by hand: a space works too
            hs2 = HH.all_hosts(conf)
            pve2, box2 = HH.find(hs2, "pve"), HH.find(hs2, "mybox")
            assert box2.guest_of == "pve:vm/101", box2
            assert HH.guest_host(hs2, pve2, ["vm/web", "vm/101"]) is box2
            assert HH.guest_host(hs2, pve2, ["vm/102"]) is None and HH.guest_host(hs2, box2, ["vm/101"]) is None
            env2 = RR.Env(root=work, settings=lambda: dict(conf), run=None, capture=None, stream=None)
            sid, args, st = RR.shell_call(env2, pve2, "vm/web", ["vm/101"])
            assert sid.endswith("shell") and args == [] and st["TARGET_HOST"] == "192.0.2.5", (sid, args, st)
            sid, args, st = RR.shell_call(env2, pve2, "ct/200")
            assert "--action" in args and st["TARGET_HOST"] == "pve-test", (sid, args)
            assert HH.check_guest_of("pve:vm/101") == "" and HH.check_guest_of("") == ""
            assert HH.check_guest_of("pve 101") and HH.check_guest_of("pve:vm/1;x")
            # Input fields have a cursor (uiform.edit_line): readline's keys.
            from homelab_cli import uiform as UF
            import curses as C
            ed = UF.edit_line
            assert ed("ab", 2, C.KEY_LEFT) == ("ab", 1) and ed("ab", 1, "x") == ("axb", 2)
            assert ed("abc", 1, "\x7f") == ("bc", 0) and ed("abc", 0, "\x7f") == ("abc", 0)
            assert ed("abc", 1, C.KEY_DC) == ("ac", 1) and ed("abc", 1, "\x04") == ("ac", 1)
            assert ed("abc", 2, "\x01") == ("abc", 0) and ed("abc", 0, "\x05") == ("abc", 3)
            assert ed("abc", 2, "\x15") == ("c", 0) and ed("abc", 1, "\x0b") == ("a", 1)
            assert ed("pve vm/101 re", 13, "\x17") == ("pve vm/101 ", 11) and ed("ab", 2, "\t") is None
            assert UF.window(5, 5, 10) == 0 and UF.window(30, 30, 10) == 21 and UF.window(30, 5, 10, 21) == 5
            f = UF.Field("name", "Name", value="web")
            f.key_in(C.KEY_HOME); f.key_in("x"); assert f.value == "xweb" and f.cursor() == 1
            f.value = "db"; assert f.cursor() == 2                  # set from outside: back to the end
            # The settings' default sort: tables with that column start sorted by it; a click wins.
            from homelab_cli import prefs as PF
            assert PF.check_sort("") == "" and PF.check_sort("NAME") == "" and PF.check_sort("name;x")
            sv = U.View("hosts"); sv.rows = list(hs)
            U.DEFAULT_SORT = ("NAME", True)
            assert [h.name for h in sv.visible()] == sorted(names, reverse=True) and sv.sorting() == ("NAME", True)
            U.DEFAULT_SORT = ("SIZE", False)                       # hosts have no SIZE: as listed
            assert [h.name for h in sv.visible()] == names and sv.sorting() == (None, False)
            sv.sort, sv.reverse = "PLATFORM", False                # a header click
            U.DEFAULT_SORT = ("NAME", True)
            assert sv.sorting() == ("PLATFORM", False)
            U.DEFAULT_SORT = ("", False)
            # Header hints: the same keys and labels whichever host is selected (the header never shifts).
            app = U.App.__new__(U.App)
            app.env = types.SimpleNamespace(root=work)
            app.prefs = PF.load()
            hv = U.View("hosts"); hv.rows = hs; app.stack = [hv]
            label = lambda key: next(h[1] for h in app.hints() if h[0] == key)  # noqa: E731
            before = app.hints()
            assert label("enter") == "open", before
            hv.selected = names.index("mybox")
            assert app.hints() == before, (before, app.hints())
            # The header stays short (STANDARD.md §5.2): five keys of h9g's, ten of the view's; `?` has every one.
            assert [k for k, _ in U.H9G_HELP[1][1]][:2] == ["a", ":"] and len(app.h9g_hints()) == 5
            app.hot, gv = {}, U.View("guests", hs[0])
            gv.rows = []; app.stack = [hv, gv]
            app.guest_kinds = lambda h: set()
            assert len(app.hints()) == U.HEADER_KEYS == 10, app.hints()
            for v in ("hosts", "guests", "packs", "xray", "pulse", "runs", "checks", "events", "pf", "doctor"):
                app.stack = [hv, U.View(v, hs[0])]
                there = " ".join(k for k, _ in U.HERE_HELP[v] + [e for _, g in U.H9G_HELP for e in g]).lower()
                gone = [k for k, *_ in app.hints() if k not in there]
                assert not gone and len(app.hints()) <= 10, (v, gone, app.hints())
            app.stack = [hv]
            assert U.hint_key("enter") == 10 and U.hint_key("^R") == 18 and U.hint_key("d") == ord("d") \
                and U.hint_key("j/k") is None
            # The action menu's filter: the start of a name, then anywhere, then descriptions, then letters.
            from homelab_cli import uimenu as M
            es = [M.Entry(n, d, lambda: None) for n, d in (("debug logs", "System log"), ("shell", "a shell"),
                                                            ("reboot", "Reboot inside the guest"), ("inside", "x"))]
            assert [e.id for e in M.matching(es, "insi")] == ["inside", "reboot"]
            assert [e.id for e in M.matching(es, "dlg")] == ["debug logs"]
            assert [e.id for e in M.matching(es, "")] == [e.id for e in es] and M.matching(es, "zz") == []
            # The menu's tabs: one per playbook, the menu's own rows first; one with a single row joins them.
            from homelab_cli import uiform as F
            es = [M.Entry("own0", "", None)] + [M.Entry(f"book a{n}", "", None, section="book") for n in range(5)] \
                + [M.Entry("lone x", "", None, section="lone"), M.Entry("own1", "", None)]
            es = M.arrange(es, "host")
            assert [e.id for e in es[:4]] == ["own0", "lone x", "own1", "book a0"] and es[3].name == "a0" and es[1].name == "lone x"
            m = F.ActionMenu("t", es, M.matching)
            m.rows, seen = 3, []
            assert m.tabs == ["host", "book"] and m.pages() == [(0, 3), (3, 6), (6, 8)], m.pages()
            for _ in range(9):                                 # past a tab's last row: the next tab; past them all: the first
                seen.append((m.picked.id, m.tab())); m.key("j")
            assert seen[2:4] == [("own1", 0), ("book a0", 1)] and seen[7:] == [("book a4", 1), ("own0", 0)], seen
            m.key("g"); m.key("k"); assert m.picked.id == "book a4"
            m.key("g"); m.key("\t"); assert m.picked.id == "book a0"
            m.key(curses.KEY_RIGHT); assert m.picked.id == "own0"
            m.key(curses.KEY_LEFT); assert m.picked.id == "book a0"
            m.key(curses.KEY_NPAGE); assert m.picked.id == "book a3"
            m.key(curses.KEY_NPAGE); assert m.picked.id == "book a4"
            m.key(curses.KEY_PPAGE); assert m.picked.id == "book a0"
            m.click(("tab", 0)); assert m.picked.id == "own0"
            m._type("book"); assert m.pages() == [(0, 3), (3, 5)] and m.span(0) == (0, 5)   # a filter: no tabs
            m._type("zzz"); assert m.picked is None and m.tab() == 0 and m.key("\t") is None
            assert F.ActionMenu("t", [], M.matching).pages() == [(0, 0)]
            # Leaving what the menu opened: the same views and the menu; a cancelled action: at once; done: neither.
            back, was = [], list(app.stack)
            app.flash_bad, app.gave_up = False, False
            assert app.run_from(lambda: app.stack.append(U.TextPane("describe", "x", capture=lambda: "")), lambda: back.append(1)) is False
            app.leave(); app.returning(); assert back == [1] and app.stack == was
            assert app.run_from(lambda: setattr(app, "gave_up", True), None) is True and app.run_from(lambda: None, None) is False
            gone = app.row_gone(hv, hs[0]); assert not gone()
            hv.rows = hs[1:]; hv.loading = True; assert not gone()       # loading: not known yet
            hv.loading = False; assert gone(); hv.rows = hs
            # Columns scroll sideways: the first stays, the last can come fully into view.
            from homelab_cli import uidraw as UD
            assert UD.fit_columns([4, 10, 10, 10], 20, 0) == (0, 1)
            assert UD.fit_columns([4, 10, 10, 10], 20, 9) == (2, 1)       # cut to the furthest that helps
            assert UD.fit_columns([4, 5, 5], 40, 3) == (0, 2)            # everything fits: no scrolling
            # STATUS: an unreachable host says when it last answered (kept in the state folder, 0600).
            from homelab_cli import seen as SN, ui as U
            old = os.environ.get("XDG_STATE_HOME")
            os.environ["XDG_STATE_HOME"] = tempfile.mkdtemp(prefix="homelab-seen-")
            try:
                SN.Seen().note({"a": (True, ""), "b": (False, "")}, now=1000.0)
                assert oct(os.stat(SN.path()).st_mode & 0o777) == "0o600"
                kept = SN.Seen()
                assert kept.last("a") == 1000.0 and kept.last("b") is None, kept.at
                U.SEEN_AT = lambda n: time.time() - 7300 if n == "a" else None
                assert U.host_status("a", False) == "unreachable, seen 2h ago", U.host_status("a", False)
                assert U.host_status("a", True) == "up" and U.host_status("b", False) == "unreachable"
            finally:
                U.SEEN_AT = None
                if old is None:
                    del os.environ["XDG_STATE_HOME"]
                else:
                    os.environ["XDG_STATE_HOME"] = old

        def sanitize():
            sys.path.insert(0, work)
            from homelab_cli.uipane import sanitize as clean
            dirty = "a\x1b[31mred\x1b[0m b\x1b]0;title\x07c\x1b]8;;http://x\x1b\\d\x07\x08e\r\tf\x9bg"
            assert clean(dirty) == "ared bcde       fg", repr(clean(dirty))

        print("[hosts]")
        check("hosts", hosts)
        check("guests", guests)
        check("help", help_text)
        check("groups", groups)
        check("access", access)
        check("grants", grants)
        check("power", power)
        check("command", command)
        check("bare host", bare)
        check("ui", ui)
        check("runs", runs_history)
        check("runs-live", runs_live)
        check("runs-quit", runs_quit)
        check("bulk-detach", bulk_detach)
        check("marked", marked)
        check("xray", xray_tree)
        check("pulse", pulse_view)
        check("port-forward", port_forward)
        check("table-keys", table_keys)
        check("switcher", switcher)
        check("mouse", mouse)            # ncurses 6.6 too (Fedora, Alpine, GitHub's runner): ui.mouse_events
        check("narrow", narrow)
        check("header-80", header_80)
        check("shell-pane", shell_pane)
        check("attach", attach_shell_as)
        check("no-actions", no_ACTIONS)
        check("snapshot-guest", snapshot_guest)
        check("safety-undo", safety_undo)
        check("suggest", suggest)
        check("sanitize", sanitize)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("HOSTS-OK" if ok else "HOSTS-FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
