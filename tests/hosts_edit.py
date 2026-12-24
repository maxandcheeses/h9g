#!/usr/bin/env python3
"""Tests `h9g hosts add|edit|rm|import` (homelab_cli/hostedit.py), the
settings page's host entries and the live view's n/e/X/I keys. Works on a scratch copy
of the repo with a fake ssh config: never this checkout's config/ or your
~/.ssh/config.

Usage: tests/hosts_edit.py   (EDIT_ONLY=<check> runs one check)
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from repo_copy import SYSTEM_RUNTIME, copy_repo  # noqa: E402
from hosts_cli import Screen  # noqa: E402
from interrupts import Term  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
START = ("PVE_HOST=192.0.2.20\nPVE_HA_HOST=192.0.2.21\nPVE_SSH_PORT=2222\nPVE_SHUTDOWN_TIMEOUT=90\nPVE_NOTES=rack 2\n"
         "PVE_HA_SHUTDOWN_TIMEOUT=60\nUNRAID_HOST=192.0.2.30\nUNRAID_STACKS_DIR=/mnt/stacks\n")


def main():
    tmp = tempfile.mkdtemp(prefix="homelab-hostedit-")
    ok = True
    only = os.environ.get("EDIT_ONLY", "")
    try:
        work = os.path.join(tmp, "r")
        copy_repo(work)
        for name in ("local.env", "runtime.local.json", "header.local.toml"):
            path = os.path.join(work, "config", name)
            if os.path.exists(path):
                os.remove(path)
        with open(os.path.join(work, "config", "runtime.local.json"), "w") as fh:
            fh.write(SYSTEM_RUNTIME)
        ssh_config = os.path.join(tmp, "ssh_config")
        with open(ssh_config, "w") as fh:
            fh.write("Host lab\n  HostName 192.0.2.50\n  Port 2200\n  User admin\n")
        os.environ["HOMELAB_SSH_CONFIG"] = ssh_config
        os.environ["H9G_HISTORY"] = ""
        local = os.path.join(work, "config", "local.env")
        defaults = open(os.path.join(work, "config", "defaults.env")).read()
        hl = os.path.join(work, "h9g-dev")

        def reset():
            with open(local, "w") as fh:
                fh.write(START)

        def env():
            out = {}
            for line in open(local):
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.strip().split("=", 1)
                    out[k] = v
            return out

        def run(*args):
            return subprocess.run([hl, *args], cwd=work, capture_output=True, text=True, stdin=subprocess.DEVNULL)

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
                print(f"  FAIL  {name}: {exc}")

        def add():
            r = run("hosts", "add", "nas", "--platform", "unraid", "--address", "192.0.2.40", "--port", "2022",
                    "--user", "root")                              # no terminal, no --yes: shown, not written
            assert r.returncode == 1 and "Not written" in r.stdout and "NAS_SSH_PORT" in r.stdout, r.stdout
            assert "NAS_HOST" not in env(), env()
            r = run("hosts", "add", "nas", "--platform", "unraid", "--address", "192.0.2.40")
            assert r.returncode == 1 and "add --yes" in r.stdout and "NAS_HOST" not in env(), r.stdout
            r = run("hosts", "add", "nas", "--platform", "unraid", "--address", "192.0.2.40", "--port", "2022",
                    "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            e = env()
            assert e["NAS_HOST"] == "192.0.2.40" and e["NAS_PLATFORM"] == "unraid" and e["NAS_SSH_PORT"] == "2022", e
            assert stat.S_IMODE(os.stat(local).st_mode) == 0o600
            assert "nas" in run("hosts", "unraid", "-o", "name").stdout.split()
            assert "networks" in run("nas", "help").stdout          # an Unraid host: the docker page too
            r = run("hosts", "add", "docker-apps", "--address", "192.0.2.60", "--yes")   # the name says docker
            assert r.returncode == 0 and "DOCKER_APPS_PLATFORM" not in env(), r.stdout + r.stderr
            assert run("hosts", "docker", "-o", "name").stdout.split() == ["docker-apps"]
            assert open(os.path.join(work, "config", "defaults.env")).read() == defaults

        def add_refused():
            for args, text in ((["nas", "--address", "192.0.2.40", "--yes"], "which platform?"),
                               (["--platform", "linux", "--address", "192.0.2.4", "--yes"], "which name?"),
                               (["box", "--platform", "linux", "--yes"], "which address?"),
                               (["pve", "--platform", "linux", "--address", "x", "--yes"], "already is a host"),
                               (["ui", "--platform", "linux", "--address", "x", "--yes"], "h9g word"),
                               (["Bad_Name", "--platform", "linux", "--address", "x", "--yes"], "lowercase"),
                               (["box", "--platform", "linux", "--address", "a;reboot", "--yes"], "--address"),
                               (["box", "--platform", "linux", "--address", "x", "--port", "99999", "--yes"], "--port"),
                               (["box", "--platform", "linux", "--address", "x", "--user", "a b", "--yes"], "--user")):
                r = run("hosts", "add", *args)
                assert r.returncode == 2 and text in r.stderr, (args, r.stdout, r.stderr)
            r = run("hosts", "add", "box", "--platform", "nope")
            assert r.returncode == 2, r.stderr
            assert open(local).read() == START, open(local).read()
            r = run("hosts", "add", "--help")
            assert r.returncode == 0 and "--platform" in r.stdout

        def edit():
            r = run("hosts", "edit", "unraid")
            assert r.returncode == 2 and "what to change?" in r.stderr, r.stderr
            r = run("hosts", "edit", "unraid", "--address", "192.0.2.31", "--user", "admin", "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            e = env()
            assert e["UNRAID_HOST"] == "192.0.2.31" and e["UNRAID_SSH_USER"] == "admin", e
            lines = [l.split("=")[0] for l in open(local) if "=" in l]
            assert lines.index("UNRAID_SSH_USER") == lines.index("UNRAID_STACKS_DIR") + 1, lines   # next to its host
            r = run("hosts", "edit", "unraid", "--user", "-", "--yes")
            assert r.returncode == 0 and "UNRAID_SSH_USER" not in env(), env()
            r = run("hosts", "edit", "unraid", "--platform", "docker", "--yes")
            assert env()["UNRAID_PLATFORM"] == "docker" and run("hosts", "docker", "-o", "name").stdout.split() == ["unraid"]
            r = run("hosts", "edit", "unraid", "--platform", "unraid", "--yes")   # the name says it again
            assert r.returncode == 0 and "UNRAID_PLATFORM" not in env(), env()
            r = run("hosts", "edit", "pve", "--port", "2200")
            assert "also the default for pve-ha" in r.stdout and env()["PVE_SSH_PORT"] == "2222", r.stdout
            r = run("hosts", "edit", "unraid", "--port", "-", "--yes")           # a default: not touched
            assert "is a default" in r.stdout and "Nothing to change." in r.stdout, r.stdout
            # Guest of: written as HOST:KIND/ID (the writer takes that shape for it alone), a space typed works.
            r = run("hosts", "edit", "unraid", "--guest-of", "pve vm/200", "--yes")
            assert r.returncode == 0 and env()["UNRAID_GUEST_OF"] == "pve:vm/200", r.stdout + r.stderr
            r = run("hosts", "edit", "unraid", "--guest-of", "pve:vm/2;x", "--yes")
            assert r.returncode == 2 and "--guest-of" in r.stderr, r.stdout + r.stderr
            r = run("hosts", "edit", "unraid", "--guest-of", "-", "--yes")
            assert r.returncode == 0 and "UNRAID_GUEST_OF" not in env(), env()
            # Tags: a comma list, lowercased, once each; never a host's name; they move with a rename.
            r = run("hosts", "edit", "unraid", "--tags", "NAS lab,nas", "--yes")
            assert r.returncode == 0 and env()["UNRAID_TAGS"] == "nas,lab", r.stdout + r.stderr
            r = run("hosts", "edit", "unraid", "--tags", "pve", "--yes")
            assert r.returncode == 2 and "is a host's name" in r.stderr, r.stdout + r.stderr
            r = run("hosts", "edit", "unraid", "--tags", "a;b", "--yes")
            assert r.returncode == 2 and "tags are a-z" in r.stderr, r.stdout + r.stderr
            r = run("hosts", "edit", "unraid", "--name", "tower", "--user", "admin", "--yes")   # rename + edit
            assert r.returncode == 0, r.stdout + r.stderr
            e = env()
            assert e["TOWER_HOST"] == "192.0.2.31" and e["TOWER_PLATFORM"] == "unraid" and e["TOWER_SSH_USER"] == "admin", e
            assert e["TOWER_TAGS"] == "nas,lab" and "UNRAID_TAGS" not in e, e
            r = run("hosts", "edit", "tower", "--tags", "-", "--yes")
            assert r.returncode == 0 and "TOWER_TAGS" not in env(), env()
            # Its API connection (STANDARD.md §16): settings only, checked together; the URL emptied takes them all.
            tok = os.path.join(work + "-home", "tower.token")
            with open(os.open(tok, os.O_WRONLY | os.O_CREAT, 0o644), "w") as fh:
                fh.write("t\n")
            r = run("hosts", "edit", "tower", "--api-url", "https://192.0.2.31", "--api-token-file", tok, "--yes")
            assert r.returncode == 2 and "chmod 600" in r.stderr, r.stdout + r.stderr
            os.chmod(tok, 0o600)
            r = run("hosts", "edit", "tower", "--api-url", "https://192.0.2.31", "--api-token-file", tok, "--yes")
            assert r.returncode == 0 and "TOWER_API_PIN or TOWER_API_CA is needed" in r.stdout, r.stdout + r.stderr
            assert env()["TOWER_API_URL"] == "https://192.0.2.31" and env()["TOWER_API_TOKEN_FILE"] == tok, env()
            for bad, why in ((("--api-pin", "x"), "API pin"), (("--api-url", "ftp://x"), "API URL"),
                             (("--api-token-env", "a b"), "API token variable"),
                             (("--api-ca", "system", "--api-pin", "sha256//" + "A" * 43 + "="), "not both"),
                             (("--api-url", "http://192.0.2.31"), "plain http:// is refused")):
                r = run("hosts", "edit", "tower", *bad, "--yes")
                assert r.returncode == 2 and why in r.stderr, (bad, r.stdout + r.stderr)
            r = run("hosts", "edit", "tower", "--api-ca", "system", "--yes")
            assert r.returncode == 0 and env()["TOWER_API_CA"] == "system", r.stdout + r.stderr
            r = run("hosts", "edit", "tower", "--api-url", "", "--yes")
            assert r.returncode == 0 and "its API settings go too" in r.stdout, r.stdout + r.stderr
            assert not [k for k in env() if "_API_" in k], env()
            # UNRAID_STACKS_DIR is every Unraid host's (the docker pack's lib/docker.sh reads it by name): it stays.
            assert e["UNRAID_STACKS_DIR"] == "/mnt/stacks" and "TOWER_STACKS_DIR" not in e, e
            assert [k for k in e if k.startswith("UNRAID_")] == ["UNRAID_STACKS_DIR"], e
            assert run("tower", "help").returncode == 0 and "networks" in run("tower", "help").stdout
            r = run("hosts", "edit", "tower", "--name", "unraid", "--yes")     # a platform word
            assert r.returncode == 2 and "h9g word" in r.stderr, r.stderr
            r = run("hosts", "edit", "tower", "--name", "unraid2", "--yes")    # the name says it again
            assert "UNRAID2_PLATFORM" not in env() and env()["UNRAID2_HOST"] == "192.0.2.31", env()
            r = run("hosts", "edit", "pve", "--name", "main", "--yes")         # shared PVE_SSH_PORT stays
            e = env()
            assert e["MAIN_HOST"] == "192.0.2.20" and e["MAIN_PLATFORM"] == "proxmox" and e["PVE_SSH_PORT"] == "2222", e
            assert e["PVE_SHUTDOWN_TIMEOUT"] == "90" and e["MAIN_NOTES"] == "rack 2", e   # read by name: stays
            assert "playbooks read it by name" in r.stdout, r.stdout
            r = run("hosts", "edit", "main", "--name", "pve-ha", "--yes")
            assert r.returncode == 2 and "already is a host" in r.stderr, r.stderr
            r = run("hosts", "edit", "nope", "--port", "22", "--yes")
            assert r.returncode == 2 and "no host 'nope'" in r.stderr, r.stderr
            assert open(os.path.join(work, "config", "defaults.env")).read() == defaults

        def remove():
            sys.path.insert(0, work)                              # several at once (one plan; the live view removes one at a time):
            from homelab_cli import hostedit as HE2               # a default only they share goes with them
            both = HE2.plan_remove_many(work, ["pve", "pve-ha"])
            assert "PVE_SSH_PORT" in both.removes and {"PVE_HOST", "PVE_HA_HOST"} <= set(both.removes), both
            assert not any("default for" in n for n in both.notes), both.notes
            assert both.title.startswith("Remove 2 hosts: pve (proxmox), pve-ha (proxmox)"), both.title
            one = HE2.plan_remove_many(work, ["pve"])
            assert "PVE_SSH_PORT" not in one.removes and one.title.startswith("Remove host pve"), one
            r = run("hosts", "rm", "pve", "--yes")                # its keys, not pve-ha's or the shared port
            assert r.returncode == 0, r.stdout + r.stderr
            e = env()
            assert "PVE_HOST" not in e and e["PVE_SSH_PORT"] == "2222" and e["PVE_HA_HOST"], e
            assert "keeping PVE_SSH_PORT: the default for pve-ha" in r.stdout, r.stdout
            assert e["PVE_SHUTDOWN_TIMEOUT"] == "90" and e["PVE_NOTES"] and "--purge removes them" in r.stdout, r.stdout
            reset()
            r = run("hosts", "rm", "pve", "--purge", "--yes")
            e = env()
            assert "PVE_NOTES" not in e and e["PVE_HA_SHUTDOWN_TIMEOUT"] == "60", e   # pve-ha's stays
            assert e["PVE_SHUTDOWN_TIMEOUT"] == "90", e      # the proxmox pack reads it: not this host's
            r = run("hosts", "rm", "unraid", "--purge")
            assert r.returncode == 1 and "UNRAID_STACKS_DIR" in r.stdout and "is a default" in r.stdout, r.stdout
            assert "UNRAID_HOST" in env()
            r = run("hosts", "rm", "unraid", "--keep")
            assert r.returncode == 1 and "UNRAID_HOST" in env(), r.stdout
            r = run("hosts", "rm", "unraid", "--keep", "--yes")
            e = env()
            assert "UNRAID_HOST" not in e and e["UNRAID_STACKS_DIR"], e
            assert open(os.path.join(work, "config", "defaults.env")).read() == defaults
            assert run("hosts", "-o", "name").stdout.split() == ["pve-ha"]

        def imported():
            r = run("hosts", "import", "lab", "--host-key", "auto", "--platform", "proxmox", "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            e = env()
            assert e["LAB_HOST"] == "lab" and e["LAB_PLATFORM"] == "proxmox", e
            assert run("hosts", "proxmox", "-o", "name").stdout.split() == ["pve", "pve-ha", "lab"]
            r = run("hosts", "import", "lab", "--host-key", "auto", "--platform", "linux", "--yes")
            assert r.returncode == 0 and env()["LAB_PLATFORM"] == "linux", r.stdout + r.stderr
            r = run("hosts", "import", "nope", "--host-key", "auto", "--yes")
            assert r.returncode == 2 and "no Host 'nope'" in r.stderr, r.stderr

        def interactive():
            t = Term([hl, "hosts", "add"], work)
            t.expect(r"Name of the new host"); t.send("pve\r")              # taken: asks again
            t.expect(r"already is a host"); t.send("garage\r")
            t.expect(r"What is garage\?"); t.expect(r"choice \[5\]"); t.send("dockr\r")
            t.expect(r"enter 1-5 or a name"); t.send("docker\r")            # a number or a name
            t.expect(r"Address of garage"); t.send("not valid!\r")
            t.expect(r"a hostname, IP address"); t.send("192.0.2.70\r")
            t.expect(r"ssh port \(Enter: ssh's default\)"); t.send("\r")
            t.expect(r"ssh user"); t.send("root\r")
            t.expect(r"GARAGE_PLATFORM: \(unset\) -> docker"); t.expect(r"Write these\?"); t.send("y\r")
            t.expect(r"Wrote config/local.env")
            assert t.wait() == 0
            e = env()
            assert e["GARAGE_HOST"] == "192.0.2.70" and e["GARAGE_SSH_USER"] == "root" and "GARAGE_SSH_PORT" not in e, e
            t = Term([hl, "hosts", "edit", "garage"], work)                  # Enter keeps each value
            t.expect(r"Enter keeps a value"); t.expect(r"Name \[garage\]"); t.send("\r")
            t.expect(r"choice \[4\]"); t.send("\r")
            t.expect(r"Address .*\[192\.0\.2\.70\]"); t.send("\r")
            t.expect(r"ssh port"); t.send("2200\r")
            t.expect(r"ssh user .*\[root\]"); t.send("-\r")
            t.expect(r"Write these\?"); t.send("n\r"); t.expect(r"Not written")
            assert t.wait() == 1 and "GARAGE_SSH_PORT" not in env()
            t = Term([hl, "hosts", "import"], work)                          # asks which Host, then the rest
            t.expect(r"Import which ssh config Host\?"); t.send("1\r")
            t.expect(r"lab: admin@192\.0\.2\.50 port 2200")
            t.send("\x03")
            assert t.wait() in (1, 2, 130)
            assert "LAB_HOST" not in env()

        def until(t, pattern, tries=20):
            """Repaint (^L) until pattern shows: the table reloads in the background."""
            for _ in range(tries):
                t.send("\x0c")
                try:
                    return t.expect(pattern, timeout=1.5)
                except AssertionError:
                    pass
            t.expect(pattern, timeout=1)

        def wait_json(t, path, want):
            """Read the screen until the file holds `want` (5s)."""
            end = time.time() + 5
            while time.time() < end:
                try:
                    if json.load(open(path)) == want:
                        return
                except (OSError, ValueError):
                    pass
                try:
                    t.expect(r"(?!x)x", timeout=0.2)
                except AssertionError:
                    pass
            raise AssertionError(f"{path}: {open(path).read()} (wanted {want})")

        def ui_settings():
            """, (or :settings): the live view's own settings (~/.config/h9g/config.json)
            in a popup, then the change, then Write; its Packs and Playbook order rows."""
            reset()
            prefs = os.path.join(os.environ["XDG_CONFIG_HOME"], "h9g", "config.json")
            state = os.path.join(os.environ["XDG_STATE_HOME"], "h9g")
            for f in (prefs, os.path.join(state, "refresh-asked")):
                if os.path.exists(f):
                    os.remove(f)
            local_before = open(local).read()
            t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
            until(t, r"Refresh:\s*every 5s")      # the default
            t.send(","); until(t, r"Settings"); t.expect(r"Refresh \(seconds\)")
            t.expect(r"Packs\s*4 trusted"); t.expect(r"Playbook order\s*default")
            t.send("\x150" + "\t" * 13 + "\r"); until(t, r"whole seconds, 1-3600")   # stays in the form
            t.send("\x1b"); until(t, r"cancelled: nothing written")
            assert not os.path.exists(prefs)
            t.send(":"); t.send("settings\r"); until(t, r"Settings")
            t.send("\x1512" + "\t" * 13 + "\r"); until(t, r"refresh: \(default\) -> 12"); t.send("y")
            until(t, r"settings: wrote"); until(t, r"Refresh:\s*every 12s")
            assert json.load(open(prefs)) == {"refresh": 12}, open(prefs).read()
            assert oct(os.stat(prefs).st_mode & 0o777) == "0o600"
            assert open(local).read() == local_before and open(os.path.join(work, "config", "defaults.env")).read() == defaults
            # Sort by: a list of columns (/ filters it), then reversed; the tables start sorted that way.
            t.send(","); until(t, r"Settings"); t.expect(r"Sort by\s*as listed")
            t.send("\t" * 5 + "\r"); until(t, r"as listed"); t.send("/name\r\r")
            t.send(" " + "\t" * 7 + "\r"); until(t, r"sort: \(default\) -> NAME"); until(t, r"sort_reverse: \(default\) -> on")
            t.send("y"); wait_json(t, prefs, {"refresh": 12, "sort": "NAME", "sort_reverse": True})
            t.send(","); until(t, r"Settings"); t.send("\t" * 5 + "\r/as\r\r " + "\t" * 7 + "\r")   # back to as listed
            until(t, r"sort: NAME -> \(default\)"); t.send("y"); wait_json(t, prefs, {"refresh": 12})
            # Skin: a list (a letter jumps), saved as "skin"; its default goes out of the file again.
            t.send(","); until(t, r"Settings"); t.expect(r"Skin\s*dark")
            t.send("\t" * 9 + "\r"); until(t, r"solarized"); t.send("l\r\t\t\t\r")
            until(t, r"skin: \(default\) -> light"); t.send("y"); wait_json(t, prefs, {"refresh": 12, "skin": "light"})
            t.send(","); until(t, r"Skin\s*light"); t.send("\t" * 9 + "\r"); until(t, r"solarized"); t.send("d\r\t\t\t\r")
            until(t, r"skin: light -> \(default\)"); t.send("y"); wait_json(t, prefs, {"refresh": 12})
            # Columns: pick a table, then order its columns and make them shown, wide or hidden.
            t.send(","); until(t, r"Columns\s*default"); t.send("\t" * 10 + "\r"); until(t, r"Columns of which table")
            t.send("/networks\r\r"); until(t, r"Columns: networks \(docker:networks\)"); t.expect(r"names the rows")
            t.send("j "); time.sleep(0.2); t.send("\r")                 # ID: wide -> hidden
            until(t, r"docker:networks/network: NAME, ID:hidden"); t.send("y")
            wait_json(t, prefs, {"refresh": 12, "columns": {"docker:networks/network": ["NAME", "ID:hidden"]}})
            t.send(","); until(t, r"Columns\s*1 table\(s\) custom"); t.send("\t" * 10 + "\r")
            until(t, r"networks \(docker:networks\) · custom"); t.send("/networks\r\r"); until(t, r"\[hidden\]")
            t.send("r\r"); until(t, r"docker:networks/network: \(the playbook's own\)"); t.send("y")
            wait_json(t, prefs, {"refresh": 12})
            # Tag order: none to order until a host has tags.
            t.send(","); until(t, r"Tag order\s*no tags"); t.send("\t" * 11 + "\r"); until(t, r"no tags yet")
            # Packs: Enter on the row opens :packs; an unsaved change above it is offered first.
            t.send(","); until(t, r"Settings"); t.send("\x157" + "\t" * 3 + "\r")
            until(t, r"refresh: 12 -> 7"); t.send("n"); until(t, r"cancelled: nothing written")
            t.send(","); until(t, r"Settings"); t.send("\t" * 3 + "\r"); until(t, r"packs\[4\]")
            assert json.load(open(prefs)) == {"refresh": 12}
            t.send("\x1b"); until(t, r"hosts\[")
            # Playbook order: J moves debug below the next one; Save shows it, Write writes it.
            t.send(","); until(t, r"Settings"); t.send("\t" * 4 + "\r"); until(t, r"r default order")
            t.send("/any Linux host\r"); until(t, r"/any Linux host"); t.send("\x1b")    # Esc clears the filter
            t.send("J"); time.sleep(0.2); t.send("\r")
            until(t, r"playbook_order: \(default\) -> "); t.send("y"); until(t, r"playbook order: wrote")
            order = json.load(open(prefs))["playbook_order"]
            assert order and "debug" not in order, order   # what went above it is saved, not debug itself
            r = run("pve", "help")                    # help shows it: debug after what moved above it
            lines = [l.split()[0] for l in r.stdout.splitlines()[2:] if l.startswith("  ") and l.split()]
            shown = [i.rsplit("/", 1)[-1].split(":")[-1] for i in order]
            first = next(n for n in reversed(shown) if n in lines)       # the last moved up that pve lists
            assert lines.index(first) < lines.index("debug"), (order, r.stdout)
            t.buf = b""; t.send(","); until(t, r"Playbook order\s*custom: \d+ moved"); t.send("\t" * 4 + "\r")
            time.sleep(0.3); t.buf = b""; until(t, r"r default order"); t.send("r\r"); until(t, r"playbook_order: .* -> \(default\)"); t.send("y")
            for _ in range(50):
                if "playbook_order" not in json.load(open(prefs)):
                    break
                try:
                    t.expect(r"\x00", timeout=0.2)       # keep reading: a full pty would stall the app
                except AssertionError:
                    pass
            else:
                raise AssertionError(f"r + Save + Write kept the order: {open(prefs).read()}")
            t.quit_ui(); assert t.wait() == 0
            t = Screen([os.path.join(work, "h9g-dev"), "ui", "--refresh", "3"], work)   # --refresh: this run only
            until(t, r"Refresh:\s*every 3s"); t.quit_ui(); assert t.wait() == 0
            t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)                       # the saved one next time
            until(t, r"Refresh:\s*every 12s"); t.quit_ui(); assert t.wait() == 0
            # An old H9G_REFRESH in config/local.env: read until moved, offered once, local.env untouched.
            os.remove(prefs)
            with open(local, "a") as fh:
                fh.write("H9G_REFRESH=9\n")
            before = open(local).read()
            t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
            until(t, r"Move the refresh rate"); t.expect(r"refresh: \(default\) -> 9"); t.send("n")
            until(t, r"Refresh:\s*every 9s"); t.quit_ui(); assert t.wait() == 0
            assert not os.path.exists(prefs) and open(local).read() == before
            os.remove(os.path.join(state, "refresh-asked"))
            t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
            until(t, r"Move the refresh rate"); t.send("y"); until(t, r"refresh rate: wrote")
            t.quit_ui(); assert t.wait() == 0
            assert json.load(open(prefs)) == {"refresh": 9} and open(local).read() == before
            t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)                       # asked once only
            until(t, r"Refresh:\s*every 9s"); t.quit_ui(); assert t.wait() == 0
            assert b"Move the refresh" not in t.buf
            with open(prefs, "w") as fh:                                               # broken: said, not fatal
                fh.write("{nope")
            t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
            until(t, r"config\.json: Expect"); t.quit_ui(); assert t.wait() == 0
            os.remove(prefs)
            reset()

        def ui():
            # Every host change happens in popups over the table: the live view never leaves the screen.
            L, DOWN, UP, TAB = "\x0c", "\x1bOB", "\x1bOA", "\t"
            sys.path.insert(0, work)
            from homelab_cli import hostedit as HE
            # Both forms: Name, Address, ssh port, ssh user, Tags, Platform, a Pack toggle each, Refresh, Guest of
            PACKS = HE.pack_names(work)
            NP = len(PACKS) + 2                              # a toggle per pack, then "Refresh", "Guest of"
            NA = len(HE.API_FIELDS) if HE.api_packs(work) else 0        # edit's API fields (a pack that uses one)
            NE = NP + NA + 1                                 # edit's form: then the API's, then Remove host
            assert PACKS, "the test copy has no usable pack"
            t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
            until(t, r"hosts\[3\]"); until(t, r"<n> add host")
            t.send("n"); until(t, r"Add host"); t.expect(r"From ssh config"); t.expect(r"Name")
            t.send("\t\t")                                                # past the file and "From ssh config": type it
            t.send("pve\r192.0.2.80\r\r\r\r\r"); until(t, r"Enter pick")   # name, address, port, user, tags; Enter on Platform: its list
            t.send("\x1b"); t.send("\r"); until(t, r"Enter pick")         # Esc closes only the list
            t.send("\r" + "\r" * NP)                                       # Enter picks; packs, refresh, guest of, on to OK
            t.send("\r"); until(t, r"Name: there already is a host 'pve'")   # OK checks every field
            t.send("\x15pve2"); until(t, r"proxmox  Proxmox VE")          # the name picks the platform
            t.send("\x15shed\t"); until(t, r"linux  any other machine")  # ...until you pick one
            t.send("\t\t\t\t\t" + TAB * NP + "\r")                              # address -> port, user, tags, platform, packs, refresh, guest of, OK
            until(t, r"Add host shed \(linux\)"); t.expect(r"SHED_HOST: \(unset\) -> 192\.0\.2\.80")
            t.expect(r"Write"); t.expect(r"Cancel")
            t.send("\r"); until(t, r"cancelled: nothing written")         # Enter = Cancel, the default
            assert "SHED_HOST" not in env()
            t.send("n"); until(t, r"Add host")
            t.send("\t\tshed\r192.0.2.80\r\r\r\r\r/unraid\r\r")              # platform list: / filters, Enter picks
            t.send("\r" * (NP + 1))
            until(t, r"SHED_HOST: \(unset\) -> 192\.0\.2\.80"); t.expect(r"SHED_PLATFORM: \(unset\) -> unraid"); t.send("y")
            until(t, r"wrote config/local\.env"); until(t, r"hosts\[4\]"); t.expect(r"shed")
            e = env()
            assert e["SHED_HOST"] == "192.0.2.80", e
            t.send("G"); time.sleep(0.3)                                # last row: shed -> rename it
            t.buf = b""; t.send(":"); t.send("shed edit host\r"); until(t, r"Edit host shed"); until(t, r"Guest of"); t.send("\x15pve-ha" + TAB * (6 + NE) + "\r")
            until(t, r"Name: there already is a host 'pve-ha'")
            t.send("\x15barn" + TAB * (6 + NE) + "\r")
            until(t, r"Rename host shed to barn"); t.expect(r"SHED_HOST -> BARN_HOST \(renamed, 192\.0\.2\.80\)")
            t.send("y"); until(t, r"Rename host shed to barn: wrote config/local\.env")
            assert env()["BARN_HOST"] == "192.0.2.80" and "SHED_HOST" not in env(), env()
            t.send("g"); time.sleep(0.3)                                # first row: pve
            t.buf = b""; t.send(":"); t.send("pve edit host\r"); until(t, r"Edit host pve"); until(t, r"Guest of"); t.expect(r"PVE_HOST=192\.0\.2\.20")
            t.send(DOWN * 2 + "\x152200" + TAB * (4 + NE) + "\r")              # port -> 2200, then OK
            until(t, r"PVE_SSH_PORT: 2222 -> 2200"); t.expect(r"also the default for pve-ha")
            t.send("n"); until(t, r"cancelled: nothing written")
            assert env()["PVE_SSH_PORT"] == "2222"
            t.buf = b""; t.send(":"); t.send("pve edit host\r"); until(t, r"Edit host pve"); until(t, r"Guest of"); t.send(DOWN * 2 + "\x15x\t\t\t\t" + TAB * NE + "\r")
            until(t, r"ssh port: a port number"); t.send("\x1b")          # bad value: stays in the form
            until(t, r"cancelled: nothing written")
            t.send("I"); time.sleep(0.3)                                # I is gone: import is in Add
            t.send(L); assert t.expect(r"hosts\[4\]")
            t.send("n"); until(t, r"Add host"); t.expect(r"pick a Host from an ssh config file")
            t.send("\t\r"); until(t, r"lab  admin@192\.0\.2\.50 port 2200")   # Enter lists the ssh config Hosts
            t.send("/lab\r\r"); until(t, r"Name\s*lab")                    # picked: name and address filled in
            until(t, r"Address\s*lab")
            t.send("\r" * 5 + "/proxmox\r\r")                            # address, port, user, tags; platform: proxmox
            t.send(TAB * NP + "\r")                                       # packs, refresh, guest of -> Next
            until(t, r"LAB_HOST: \(unset\) -> lab"); t.expect(r"LAB_PLATFORM: \(unset\) -> proxmox")
            t.expect(r"ssh takes its port and user from there"); t.send("y")
            until(t, r"hosts\[5\]")
            assert env()["LAB_HOST"] == "lab" and env()["LAB_PLATFORM"] == "proxmox", env()
            t.send("G"); time.sleep(0.3)                                # last row: lab
            t.send("\x04"); time.sleep(0.3); t.send(L); t.expect(r"hosts\[5\]")   # ^D: no longer removes a host
            t.buf = b""; t.send(":"); t.send("lab edit host\r"); until(t, r"Edit host lab"); until(t, r"Guest of"); until(t, r"Remove host")
            t.send(UP * 3 + "\r"); until(t, r"Remove host lab"); t.send("y")   # up from the name: Cancel, Save, the link
            until(t, r"hosts\[4\]")
            other = os.path.join(tmp, "other_ssh_config")              # another file: typed in, its Hosts offered
            with open(other, "w") as fh:
                fh.write("Host far\n  HostName 198.51.100.7\n  Port 2201\n  User ops\n")
            t.send("n"); until(t, r"Add host"); t.expect(r"ssh config file")
            t.send("\x15" + other + "\t\r"); until(t, r"far  ops@198\.51\.100\.7 port 2201")
            t.send("/far\r\r"); until(t, r"Address\s*198\.51\.100\.7")     # ssh won't read it: the address itself
            t.send(TAB * (4 + NP) + "30" + TAB * 2 + "\r")                # name -> ... refresh 30, guest of, Next
            until(t, r"FAR_HOST: \(unset\) -> 198\.51\.100\.7"); t.expect(r"FAR_REFRESH: \(unset\) -> 30")
            t.send("y"); until(t, r"hosts\[5\]")
            e = env()
            assert (e["FAR_HOST"], e.get("FAR_SSH_PORT"), e.get("FAR_SSH_USER"), e.get("FAR_REFRESH")) \
                == ("198.51.100.7", "2201", "ops", "30"), e
            t.send("G"); time.sleep(0.3); t.buf = b""; t.send(":"); t.send("far edit host\r"); until(t, r"Edit host far"); until(t, r"Guest of"); t.expect(r"Refresh \(seconds\)")
            t.send(DOWN * (4 + NP) + "\x15" + TAB * (3 + NA) + "\r")        # refresh emptied: the live view's again
            until(t, r"FAR_REFRESH: 30 -> \(removed\)|FAR_REFRESH.*removed"); t.send("y")
            until(t, r"wrote config/local\.env")
            assert "FAR_REFRESH" not in env(), env()
            first = PACKS[0]                                          # a pack toggled on: <PREFIX>_PACKS
            t.buf = b""; t.send(":"); t.send("far edit host\r"); until(t, r"Edit host far"); until(t, r"Guest of"); t.send(DOWN * 6 + " " + TAB * NE + "\r")
            until(t, rf"FAR_PACKS: \(unset\) -> {first}"); t.send("y")
            def drain(cond):                                            # read the screen while waiting:
                for _ in range(40):                                     # the live view blocks on a full pty
                    if cond():
                        return
                    try:
                        t.expect(r"(?!x)x", timeout=0.25)
                    except AssertionError:
                        pass
            drain(lambda: env().get("FAR_PACKS"))
            assert env().get("FAR_PACKS") == first, env()
            t.buf = b""; t.send(":"); t.send("far edit host\r"); until(t, r"Edit host far"); until(t, r"Guest of"); t.send(DOWN * 6 + " " + TAB * NE + "\r")   # off: the platform's
            until(t, r"FAR_PACKS: .*removed"); t.send("y")
            drain(lambda: "FAR_PACKS" not in env())
            assert "FAR_PACKS" not in env(), env()
            # Tags: <PREFIX>_TAGS, never a host's name; 1-9 and :hosts TAG show only those hosts.
            t.buf = b""; t.send(":"); t.send("far edit host\r"); until(t, r"Edit host far"); until(t, r"Guest of"); t.send(DOWN * 4 + "prod pve" + TAB * (NE + 2) + "\r")
            until(t, r"Tags: pve is a host's name"); t.send("\x15prod, Lab" + TAB * (NE + 2) + "\r")
            until(t, r"FAR_TAGS: \(unset\) -> prod,lab"); t.send("y")
            drain(lambda: env().get("FAR_TAGS"))
            assert env().get("FAR_TAGS") == "prod,lab", env()
            until(t, r"<1> lab"); until(t, r"<2> prod")                 # alphabetical until ordered
            t.send("2"); until(t, r"hosts\(prod\)\[1\]")
            t.send("2"); until(t, r"hosts\[5\]")                        # again: every host
            t.send(":"); t.send("hosts lab\r"); until(t, r"hosts\(lab\)\[1\]")
            t.send(":"); t.send("hosts\r"); until(t, r"hosts\[5\]")
            t.send("/tag=prod\r"); until(t, r"hosts\[1\] </tag=prod>"); t.send("\x1b")
            t.send("\x07"); until(t, r"Switch host"); t.send("/prod\r\r"); until(t, r"describe\(far\)|far")
            t.send("\x1b"); time.sleep(0.3)
            # Its API (STANDARD.md §16 rule 6): settings only, a missing pin a note; the URL emptied takes them all.
            if NA:
                tok = os.path.join(work + "-home", "far.token")
                with open(os.open(tok, os.O_WRONLY | os.O_CREAT, 0o600), "w") as fh:
                    fh.write("u@pve!h9g=x\n")
                t.send(":"); t.send("hosts\r"); until(t, r"hosts\[5\]")
                t.send("/far\r"); until(t, r"hosts\[1\]")
                t.buf = b""; t.send(":"); t.send("far edit host\r"); until(t, r"Edit host far"); until(t, r"Guest of"); until(t, r"API URL")
                t.send(DOWN * (8 + len(PACKS)) + "https://198.51.100.7:8006" + DOWN + tok + TAB * 6 + "\r")
                until(t, r"PVE_API_PIN or|FAR_API_PIN or"); until(t, r"FAR_API_URL: \(unset\) -> https://198\.51\.100\.7:8006")
                t.send("y"); drain(lambda: env().get("FAR_API_TOKEN_FILE"))
                assert env().get("FAR_API_URL") == "https://198.51.100.7:8006" and env()["FAR_API_TOKEN_FILE"] == tok, env()
                t.buf = b""; t.send(":"); t.send("far edit host\r"); until(t, r"Edit host far"); until(t, r"Guest of"); t.send(DOWN * (8 + len(PACKS)) + "\x15" + TAB * 7 + "\r")
                until(t, r"its API settings go too"); until(t, r"FAR_API_URL: https\S* -> \(removed\)"); t.send("y")
                drain(lambda: "FAR_API_URL" not in env())
                assert not [k for k in env() if k.startswith("FAR_API_")], env()
                t.send("\x1b"); time.sleep(0.3)
            # The hosts table has no e and no marks: edit host is in a host's actions (a, :<host> edit host).
            t.send(":"); t.send("hosts\r"); until(t, r"hosts\[5\]")
            t.send("G"); time.sleep(0.3); t.buf = b""; t.send(" e"); time.sleep(0.5); t.send(L); until(t, r"hosts\[5\]")
            assert b"marked" not in t.buf and b"Edit host" not in t.buf, t.buf[-400:]
            t.send(":"); t.send("far remove host\r"); until(t, r"Remove host far"); t.send("\r\r")   # its other settings: kept
            until(t, r"FAR_HOST: 198\.51\.100\.7 -> \(removed\)")
            t.send("y"); until(t, r"hosts\[4\]")
            drain(lambda: "FAR_HOST" not in env())
            assert "FAR_HOST" not in env() and "FAR_TAGS" in env(), env()   # Also remove was off
            t.quit_ui()
            assert t.wait() == 0
            assert "LAB_HOST" not in env() and b"Press Enter to return" not in t.buf
            assert open(os.path.join(work, "config", "defaults.env")).read() == defaults

        print("[hosts edit]")
        check("add", add)
        check("add-refused", add_refused)
        check("edit", edit)
        check("remove", remove)
        check("import", imported)
        check("interactive", interactive)
        check("ui", ui)
        check("settings", ui_settings)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("EDIT-OK" if ok else "EDIT-FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
