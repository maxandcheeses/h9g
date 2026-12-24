#!/usr/bin/env python3
"""Tests `h9g hosts import` (the live view's Add host is in hosts_edit.py), on a
scratch copy of the repo with a made-up ssh config (placeholder IPs).

Usage: tests/import_ssh.py
"""

import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from repo_copy import SYSTEM_RUNTIME, copy_repo  # noqa: E402
from interrupts import Term  # noqa: E402  (pty driver)

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
SSH_CONFIG = """Include {d}/conf.d/*
Host haos
  HostName 192.0.2.10
  Port 22222
  User root
Host nas backup-nas
  HostName 198.51.100.7
  User admin
Host *.lab !skip
  User someone
Match host foo
  User matched
Host evil
  HostName "a;rm -rf x"
Host pve-ha
  HostName 203.0.113.20
  Port 8022
  User root
Host 3dprinter
  HostName 198.51.100.30
  User pi
"""
LOCAL_ENV = "# my local values\nHA_HOST=192.0.2.99\n# keep this comment\n"


def main():
    tmp = tempfile.mkdtemp(prefix="homelab-import-")
    ok = True
    try:
        work = os.path.join(tmp, "r")
        copy_repo(work)
        ssh = os.path.join(tmp, "ssh")
        os.makedirs(os.path.join(ssh, "conf.d"))
        with open(os.path.join(ssh, "config"), "w") as fh:
            fh.write(SSH_CONFIG.format(d=ssh))
        with open(os.path.join(ssh, "conf.d", "pve"), "w") as fh:
            fh.write("Host proxmox\n  HostName 203.0.113.5\n  User root\n")
        env_path = os.path.join(work, "config", "local.env")
        for name in ("runtime.local.json", "header.local.toml"):
            if os.path.exists(os.path.join(work, "config", name)):
                os.remove(os.path.join(work, "config", name))
        with open(os.path.join(work, "config", "runtime.local.json"), "w") as fh:
            fh.write(SYSTEM_RUNTIME)
        os.environ["HOMELAB_SSH_CONFIG"] = os.path.join(ssh, "config")
        hl = os.path.join(work, "h9g-dev")

        def reset():
            with open(env_path, "w") as fh:
                fh.write(LOCAL_ENV)

        def local():
            with open(env_path) as fh:
                return fh.read()

        def check(name, fn):
            nonlocal ok
            reset()
            try:
                fn()
                print(f"  ok    {name}")
            except AssertionError as exc:
                ok = False
                print(f"  FAIL  {name}: {exc}")

        # Host list order: Include first -> proxmox, haos, nas, backup-nas, evil, pve-ha, 3dprinter.
        def cli_replace():
            t = Term([hl, "hosts", "import"], work)
            t.expect(r"Import which ssh config Host\?"); t.expect(r"choice \[1\]: ")
            t.send("2\r"); t.expect(r"Store the address of haos in which setting\?")
            t.expect(r"1\) HAOS_HOST\s+new \(from the Host name\)"); t.expect(r"2\) replace an existing setting")
            t.expect(r"choice \[1\]: ")
            t.send("2\r"); t.expect(r"Replace which setting\?"); t.expect(r"1\) HA_HOST\s+now: 192.0.2.99")
            t.expect(r"choice \[1\]: ")
            t.send("1\r"); t.expect(r"What is haos\?"); t.expect(r"choice \[3\]"); t.send("\r")   # HA_HOST: haos
            t.expect(r"Store the port \(22222\) in which setting\?"); t.expect(r"1\) HA_SSH_PORT\s+now: \(unset\)")
            t.expect(r"choice \[1\]: ")
            t.send("\r"); t.expect(r"Store the user \(root\) in which setting\?"); t.expect(r"choice \[1\]: ")
            t.send("\r"); t.expect(r"Store HA_HOST as\?")
            t.expect(r"1\) the alias: haos"); t.expect(r"2\) the address: 192.0.2.10"); t.expect(r"choice \[1\]: ")
            t.send("2\r")
            t.expect(r"HA_HOST: 192.0.2.99 -> 192.0.2.10"); t.expect(r"Write these\? \[y/n\]")
            t.send("\r"); t.expect(r"please answer y or n"); t.expect(r"Write these\? \[y/n\]")
            t.send("maybe\r"); t.expect(r"please answer y or n"); t.expect(r"Write these\? \[y/n\]")
            t.send("y\r"); t.expect(r"Wrote config/local.env")
            assert t.wait() == 0
            text = local()
            assert "HA_HOST=192.0.2.10" in text and "# keep this comment" in text, text
            # The host's own ssh port is HA_SSH_PORT: recovery's HA_OS_SSH_PORT is never offered.
            assert "HA_SSH_PORT=22222" in text and "HA_OS_SSH" not in text, text

        def cli_cancel():
            t = Term([hl, "hosts", "import"], work)
            t.expect(r"choice \[1\]: ")
            t.send("\x03")
            code = t.wait()
            assert code == 130, f"exit {code}"
            assert local() == LOCAL_ENV, "changed local.env"

        def cli_new_settings():
            t = Term([hl, "hosts", "import"], work)
            t.expect(r"choice \[1\]: ")
            t.send("1\r"); t.expect(r"1\) PROXMOX_HOST"); t.expect(r"3\) a new setting")
            t.expect(r"choice \[1\]: ")
            t.send("3\r"); t.expect(r"New setting name \(e.g. PROXMOX_HOST\)")
            t.send("pve_host\r")
            t.expect(r"What is proxmox\?"); t.expect(r"choice \[1\]"); t.send("\r")   # PVE_HOST: proxmox
            # proxmox sets no Port: no port question (22 is only ssh's default).
            t.expect(r"Store the user \(root\) in which setting\?"); t.expect(r"choice \[\d\]: ")
            assert "port" not in t.buf.decode(errors="replace").lower(), "asked about a default port"
            t.send("1\r"); t.expect(r"Store PVE_HOST as\?"); t.expect(r"choice \[1\]: ")
            t.send("1\r")
            # PVE_SSH_USER=root is a default (config/defaults.env), so it's unchanged.
            t.expect(r"PVE_HOST: \(unset\) -> proxmox"); t.expect(r"PVE_SSH_USER=root\s+\(unchanged\)")
            t.expect(r"\[y/n\]")
            t.send("no\r"); t.expect("Not written")
            code = t.wait()
            assert code == 1 and local() == LOCAL_ENV, f"exit {code}"

        def cli_derived():
            t = Term([hl, "hosts", "import"], work)
            t.expect(r"choice \[1\]: ")
            t.send("6\r"); t.expect(r"1\) PVE_HA_HOST\s+new \(from the Host name\)"); t.expect(r"choice \[1\]: ")
            t.send("\r"); t.expect(r"What is pve-ha\?"); t.send("\r")
            t.expect(r"Store the port \(8022\) in which setting\?"); t.expect(r"1\) PVE_HA_SSH_PORT\s+new")
            t.expect(r"choice \[1\]: ")
            t.send("\r"); t.expect(r"1\) PVE_HA_SSH_USER"); t.expect(r"choice \[1\]: ")
            t.send("\r"); t.expect(r"Store PVE_HA_HOST as\?"); t.expect(r"choice \[1\]: ")
            t.send("\r"); t.expect(r"Write these\? \[y/n\]")
            t.send("\r"); t.expect(r"please answer y or n")             # Enter isn't an answer
            t.send("y\r"); t.expect("Wrote")
            assert t.wait() == 0
            text = local()
            for line in ("PVE_HA_HOST=pve-ha", "PVE_HA_SSH_PORT=8022", "PVE_HA_SSH_USER=root"):
                assert line in text, text
            hs = subprocess.run([hl, "hosts"], cwd=work, capture_output=True, text=True)
            assert "pve-ha" in hs.stdout and "203.0.113.20:8022" in hs.stdout, hs.stdout
            assert "unreachable" in hs.stdout, hs.stdout   # checked at the imported port

        def cli_ssh_prefix():
            # 3dprinter -> SSH_3DPRINTER_HOST, and its user SSH_3DPRINTER_USER (no second SSH_)
            t = Term([hl, "hosts", "import", "3dprinter"], work)
            t.expect(r"1\) SSH_3DPRINTER_HOST\s+new"); t.expect(r"choice \[1\]: ")
            t.send("\r"); t.expect(r"What is 3dprinter\?"); t.expect(r"choice \[5\]"); t.send("\r")   # linux
            t.expect(r"Store the user \(pi\) in which setting\?")
            t.expect(r"1\) SSH_3DPRINTER_USER\s+new"); t.expect(r"choice \[1\]: ")
            t.send("\r"); t.expect(r"Store SSH_3DPRINTER_HOST as\?"); t.expect(r"choice \[1\]: ")
            t.send("\r"); t.expect(r"Write these\? \[y/n\]")
            t.send("yes\r"); t.expect("Wrote")
            assert t.wait() == 0
            text = local()
            assert "SSH_3DPRINTER_HOST=3dprinter" in text and "SSH_3DPRINTER_USER=pi" in text, text

        def cli_unattended():
            run = lambda *a: subprocess.run([hl, "hosts", "import", *a], cwd=work, capture_output=True,
                                            text=True, stdin=subprocess.DEVNULL)
            r = run("haos", "--host-key", "HA_HOST")
            assert r.returncode == 1 and "add --yes" in r.stdout and local() == LOCAL_ENV, r.stdout
            r = run("haos", "--host-key", "HA_HOST", "--port-key", "none", "--yes")
            assert r.returncode == 0 and "HA_HOST=haos" in local(), r.stdout + r.stderr   # default: alias
            r = run("haos", "--host-key", "HA_HOST", "--port-key", "none", "--store", "address", "--yes")
            assert r.returncode == 0 and "HA_HOST=192.0.2.10" in local(), r.stdout + r.stderr
            assert oct(os.stat(env_path).st_mode & 0o777) == "0o600", "local.env not mode 600"
            assert run("evil", "--host-key", "EVIL_HOST", "--store", "address", "--yes").returncode != 0, "accepted a;rm"
            assert run("skip", "--host-key", "X_HOST").returncode != 0, "accepted a wildcard negation"
            assert run("nas", "--host-key", "HOMELAB_X").returncode != 0, "accepted HOMELAB_*"
            assert run().returncode != 0, "guessed a host without a terminal"
            r = run("pve-ha", "--host-key", "auto", "--port-key", "none", "--user-key", "none", "--yes")
            assert r.returncode == 0 and "PVE_HA_HOST=pve-ha" in local(), r.stdout + r.stderr
            r = run("3dprinter", "--host-key", "auto", "--store", "address", "--yes")
            assert r.returncode == 0 and "SSH_3DPRINTER_HOST=198.51.100.30" in local(), r.stdout + r.stderr

        def status_via():
            """STATUS through ssh config: a ProxyJump host is checked at its
            first jump; a ProxyCommand one can't be ("via proxy")."""
            import socket
            sys.path.insert(0, work)
            from homelab_cli import hosts as H
            jump = socket.socket()
            jump.bind(("127.0.0.1", 0)); jump.listen(4)
            port = jump.getsockname()[1]
            cfg = os.path.join(tmp, "status-config")
            with open(cfg, "w") as fh:
                fh.write(f"Host jumpbox\n  HostName 127.0.0.1\n  Port {port}\n"
                         "Host inner\n  HostName 192.0.2.77\n  ProxyJump admin@jumpbox\n"
                         "Host gone\n  HostName 192.0.2.79\n  ProxyJump 127.0.0.1:1\n"
                         "Host proxied\n  HostName 192.0.2.78\n  ProxyCommand nc %h %p\n")
            was, os.environ["HOMELAB_SSH_CONFIG"] = os.environ["HOMELAB_SSH_CONFIG"], cfg
            try:
                settings = {"INNER_HOST": "inner", "GONE_HOST": "gone", "PROXIED_HOST": "proxied"}
                hs = {h.name: h for h in H.all_hosts(settings)}
                got = H.status(list(hs.values()), settings)
                assert got["inner"] == (True, "192.0.2.77:22 via jumpbox"), got
                assert got["gone"] == (False, "192.0.2.79:22 via 127.0.0.1"), got
                assert got["proxied"] == (None, "192.0.2.78:22 (ProxyCommand)"), got
                assert H.status_word(None) == "via proxy" and "via proxy" in H.render_hosts(
                    [hs["proxied"]], got, "table")
            finally:
                os.environ["HOMELAB_SSH_CONFIG"] = was
                jump.close()

        print("[import-ssh]")
        check("replace", cli_replace)
        check("cli ^C", cli_cancel)
        check("cli new", cli_new_settings)
        check("derived", cli_derived)
        check("SSH_ name", cli_ssh_prefix)
        check("unattended", cli_unattended)
        check("status via", status_via)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("IMPORT-OK" if ok else "IMPORT-FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
