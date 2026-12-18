#!/usr/bin/env python3
"""Tests the proxmox pack's guests.sh, create.sh and ct-docker.sh, and chains
(the live view's chain.ChainRun, and lib/chain.sh) against a fake Proxmox host: no real host
is touched. A stand-in `ssh` runs the command locally,
stand-in `qm` and `pct` keep guest state in files and log every call, and
`pvesh`, `pvesm`, `pveam` and `ip` answer what create.sh lists.

Usage: tests/proxmox_guests.py
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from repo_copy import SYSTEM_RUNTIME, book_argv, copy_repo, pack_book, run_book  # noqa: E402
from interrupts import Term  # noqa: E402  (pty driver)

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))

FAKE_SSH = r"""#!/bin/sh
# Stand-in ssh: `ssh -G host` prints a hostname; anything else runs locally.
if [ "$1" = -G ]; then
  shift; [ "$1" = -F ] && shift 2; [ "$1" = -- ] && shift
  echo "hostname $1"; echo "port 22"; exit 0
fi
while [ $# -gt 0 ]; do
  case "$1" in -o|-p|-F|-l) shift 2 ;; --) shift; break ;; -*) shift ;; *) break ;; esac
done
shift   # destination
[ $# -gt 0 ] || exec env PS1='fake$ ' sh -i   # no command: a login shell
exec sh -c "$*"
"""

# qm/pct: state in $HOMELAB_FAKE_PVE/<id> = "kind status name [stuck]"
FAKE_TOOL = r"""#!/bin/sh
kind=__KIND__
d=$HOMELAB_FAKE_PVE
echo "$(basename "$0") $*" >> "$d/log"
cmd=$1; id=$2
case "$cmd" in
  list)
    if [ "$kind" = vm ]; then echo "      VMID NAME                 STATUS     MEM(MiB)"; else echo "VMID       Status     Lock         Name"; fi
    for f in "$d"/[0-9]*; do
      read -r k st nm _ < "$f"; [ "$k" = "$kind" ] || continue
      if [ "$kind" = vm ]; then echo "       $(basename "$f") $nm $st 2048"; else echo "$(basename "$f")        $st                 $nm"; fi
    done ;;
  status) read -r k st nm _ < "$d/$id"; echo "status: $st" ;;
  config)
    read -r k st nm _ < "$d/$id"
    if [ "$kind" = vm ]; then
      echo "name: $nm"; echo "memory: 2048"; echo "cores: 2"; echo "onboot: 1"
      echo "net0: virtio=BC:24:11:00:00:01,bridge=vmbr0"; echo "scsi0: local-lvm:vm-$id-disk-0,size=32G"
      echo "ide2: none,media=cdrom"; echo "tags: web;prod"
      echo "description: Web server%0Aowner%3A ops"
    else
      echo "hostname: $nm"; echo "memory: 512"; echo "swap: 512"; echo "cores: 1"
      echo "net0: name=eth0,bridge=vmbr0,ip=dhcp"; echo "rootfs: local-lvm:vm-$id-disk-0,size=8G"
      [ -f "$d/conf.$id" ] && cat "$d/conf.$id" || echo "mp0: /mnt/data,mp=/data"
    fi ;;
  pending) [ ! -f "$d/pending.$id" ] || echo "new memory: 4096" ;;
  set)
    read -r k st nm _ < "$d/$id"
    case " $* " in *" --memory "*) [ "$st" != running ] || touch "$d/pending.$id" ;; esac
    if [ "$3" = --features ]; then
      { grep -v '^features:' "$d/conf.$id" 2>/dev/null; echo "features: $4"; } > "$d/conf.$id.new"
      mv "$d/conf.$id.new" "$d/conf.$id"
    fi ;;
  resize) ;;
  create) shift 2; : > "$d/conf.$id"
          while [ $# -gt 0 ]; do
            case "$1" in
              --hostname) nm=$2 ;;
              --features) echo "features: $2" >> "$d/conf.$id" ;;
              --unprivileged) echo "unprivileged: $2" >> "$d/conf.$id" ;;
            esac; shift
          done
          echo "ct stopped $nm" > "$d/$id" ;;
  exec) script=$(cat)
        case "$script" in
          *"# homelab: probe"*)
            printf 'os\talpine\nversion\t3.22.0\n'
            [ ! -f "$d/docker.$id" ] || printf 'docker\tDocker version 27.3.1\ncompose\t2.29.7\nservice\trunning\n'
            [ ! -f "$d/sshd.$id" ] || printf 'sshd\tyes\n'
            printf 'address\t198.51.100.50\n' ;;
          *"# homelab: install"*) touch "$d/docker.$id"; echo "exec install $id" >> "$d/log" ;;
          *"# homelab: ssh"*) touch "$d/sshd.$id"; printf '%s\n' "$script" > "$d/ssh.$id"; echo "exec ssh $id" >> "$d/log" ;;
          *) echo "2: eth0    inet 198.51.100.50/24 brd 198.51.100.255 scope global eth0" ;;
        esac ;;
  start|stop|reboot|shutdown)
    read -r k st nm stuck < "$d/$id"
    case "$cmd" in
      start) st=running ;;
      stop) st=stopped ;;
      reboot) ;;
      shutdown) if [ "$stuck" = stuck ]; then echo "VM quit/powerdown failed - got timeout" >&2; exit 255; fi; st=stopped ;;
    esac
    echo "$k $st $nm $stuck" > "$d/$id" ;;
esac
"""


FAKE_CREATE = {
    "pvesh": "#!/bin/sh\n[ \"$*\" = 'get /cluster/nextid' ] && echo 103\n",
    "pvesm": r"""#!/bin/sh
echo "Name Type Status Total Used Available %"
case "$*" in
  *rootdir*) echo "local dir active 1 1 1 1%"; echo "local-lvm lvmthin active 1 1 1 1%"; echo "gone dir inactive 0 0 0 0%" ;;
  *vztmpl*) echo "local dir active 1 1 1 1%" ;;
esac
""",
    "pveam": r"""#!/bin/sh
case "$1" in
  available) for t in alpine-3.21-default_20241217_amd64.tar.xz alpine-3.22-default_20250617_amd64.tar.xz \
                      debian-12-standard_12.7-1_amd64.tar.zst 'evil;rm-rf.tar.xz'; do echo "system          $t"; done ;;
  list) echo "NAME                                                    SIZE"
        echo "local:vztmpl/alpine-3.21-default_20241217_amd64.tar.xz  3.08MB" ;;
  download) echo "pveam $*" >> "$HOMELAB_FAKE_PVE/log" ;;
esac
""",
    "ip": "#!/bin/sh\necho '5: vmbr0: <BROADCAST,MULTICAST,UP> mtu 1500'\necho '6: vmbr1@x: <BROADCAST> mtu 1500'\n",
}


def main():
    tmp = tempfile.mkdtemp(prefix="homelab-guests-")
    ok = True
    try:
        work = os.path.join(tmp, "r")
        copy_repo(work)
        for name in ("local.env", "runtime.local.json", "header.local.toml"):
            if os.path.exists(os.path.join(work, "config", name)):
                os.remove(os.path.join(work, "config", name))
        with open(os.path.join(work, "config", "runtime.local.json"), "w") as fh:
            fh.write(SYSTEM_RUNTIME)
        with open(os.path.join(work, "config", "local.env"), "w") as fh:
            fh.write("PVE_HOST=pve-test\n")
        bin_dir = os.path.join(tmp, "bin")
        os.makedirs(bin_dir)
        for name, body in (("ssh", FAKE_SSH), ("qm", FAKE_TOOL.replace("__KIND__", "vm")),
                           ("pct", FAKE_TOOL.replace("__KIND__", "ct")), ("pveversion", "#!/bin/sh\necho pve\n"),
                           *FAKE_CREATE.items()):
            path = os.path.join(bin_dir, name)
            with open(path, "w") as fh:
                # The state folder written in: a pack's playbook doesn't get HOMELAB_FAKE_PVE.
                fh.write(body.replace("$HOMELAB_FAKE_PVE", os.path.join(tmp, "pve")))
            os.chmod(path, 0o755)
        state = os.path.join(tmp, "pve")
        os.environ["PATH"] = bin_dir + os.pathsep + os.environ["PATH"]
        os.environ["HOMELAB_FAKE_PVE"] = state
        os.environ["HOME"] = tmp   # no real ssh config
        hl = os.path.join(work, "h9g-dev")
        # The playbook runs directly (system mode): the settings and HOMELAB_* the runner would pass.
        sys.path.insert(0, work)
        from homelab_cli import config as cfg
        os.environ.update(cfg.settings(work), HOMELAB_LIB=os.path.join(work, "lib"), HOMELAB_ROOT=work)
        book = pack_book(work, "proxmox", "guests")

        def reset():
            shutil.rmtree(state, ignore_errors=True)
            os.makedirs(state)
            for vmid, line in (("101", "vm running web"), ("102", "vm running stuckvm stuck"),
                               ("200", "ct stopped dns")):
                with open(os.path.join(state, vmid), "w") as fh:
                    fh.write(line + "\n")
            open(os.path.join(state, "log"), "w").close()

        def log():
            with open(os.path.join(state, "log")) as fh:
                return [l.strip() for l in fh if not l.startswith(("qm list", "pct list", "qm status", "pct status"))]

        def status(vmid):
            with open(os.path.join(state, vmid)) as fh:
                return fh.read().split()[1]

        def run(*args):
            return run_book(book, *args, cwd=work, capture_output=True,
                                  text=True, stdin=subprocess.DEVNULL)

        def check(name, fn):
            nonlocal ok
            reset()
            try:
                fn()
                print(f"  ok    {name}")
            except AssertionError as exc:
                ok = False
                print(f"  FAIL  {name}: {exc}")

        # Guest list order: 101 web (VM), 102 stuckvm (VM), 200 dns (container)
        def restart():
            t = Term(book_argv(book, ["restart"]), work)
            t.expect(r"Which Proxmox host\?"); t.expect(r"choice \[1\]: "); t.send("\r")
            t.expect(r"Which guest\?"); t.expect(r"1\) 101\s+VM\s+running\s+web")
            t.expect(r"3\) 200\s+container\s+stopped\s+dns"); t.expect(r"choice \[1\]: ")
            t.send("1\r"); t.expect(r"Run 'restart' on VM 101 \(web\)"); t.send("y\r")
            t.expect(r"VM 101 \(web\) restarted"); t.expect(r"is now running")
            assert t.wait() == 0
            assert log() == ["qm reboot 101"], log()

        def decline():
            t = Term(book_argv(book, ["start"]), work)                # the start verb, guest asked
            t.expect(r"choice \[1\]: "); t.send("\r")
            t.expect(r"choice \[1\]: "); t.send("3\r")
            t.expect(r"Run 'start' on container 200 \(dns\)"); t.send("n\r")
            t.expect("Nothing changed")
            assert t.wait() == 1
            assert log() == [] and status("200") == "stopped", log()

        def stuck_then_force():
            t = Term(book_argv(book, ["stop", "--vmid", "102", "--timeout", "1"]), work)
            t.expect(r"choice \[1\]: "); t.send("\r")
            t.expect(r"VM 102 \(stuckvm\) is running")
            t.expect(r"Run 'stop'"); t.send("y\r")
            t.expect(r"didn't shut down within 1s"); t.expect(r"Force-stop it"); t.send("y\r")
            t.expect(r"force-stopped"); t.expect(r"is now stopped")
            assert t.wait() == 0
            assert log() == ["qm shutdown 102 --timeout 1", "qm stop 102"], log()

        def stop_start():
            r = run("--vmid", "101", "--action", "stop-start", "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            assert log() == ["qm shutdown 101 --timeout 180", "qm start 101"], log()
            assert status("101") == "running"

        def unattended_rules():
            r = run("--vmid", "101", "--action", "stop")
            assert r.returncode == 1 and "Nothing changed" in r.stdout and log() == [], r.stdout + r.stderr
            r = run("--action", "stop", "--yes")
            assert r.returncode != 0 and "pass --vmid" in r.stderr, r.stderr
            r = run("--vmid", "200", "--action", "stop", "--yes")
            assert r.returncode != 0 and "can't stop container 200" in r.stderr, r.stderr
            r = run("--vmid", "999", "--action", "start", "--yes")
            assert r.returncode != 0 and "no guest 999" in r.stderr, r.stderr
            r = run("--vmid", "1;reboot", "--action", "start", "--yes")
            assert r.returncode == 2 and "must be a number" in r.stderr, r.stderr
            r = run("--action", "start", "--vmid", "101", "--memory", "1")   # a flag start doesn't take
            assert r.returncode == 2 and "unknown argument: --memory" in r.stderr, r.stderr
            r = run("--vmid")
            assert r.returncode == 2 and "--vmid needs a value" in r.stderr, r.stderr
            r = run("--vmid", "102", "--action", "stop", "--timeout", "1", "--yes")
            assert r.returncode != 0 and log() == ["qm shutdown 102 --timeout 1"], log()   # no --force: no hard stop
            r = run("--vmid", "102", "--action", "stop", "--timeout", "1", "--force", "--yes")
            assert r.returncode == 0 and log()[-1] == "qm stop 102", log()
            assert log().count("qm stop 102") == 1

        def no_dry_run():
            r = run("--vmid", "101", "--action", "stop-start", "--force", "--dry-run")   # gone: a usage error
            assert r.returncode == 2 and log() == [] and status("101") == "running", r.stdout + r.stderr

        def edit():
            """edit (STANDARD.md §7.8): values, only what differs, grow-only
            disks, --drop for a mount point, pending changes and --then-restart."""
            r = run("--vmid", "200", "--action", "edit", "--values")
            rows = [l.split("\t") for l in r.stdout.splitlines()]
            assert ["value", "hostname", "dns"] in rows and ["value", "net", "0:name=eth0,bridge=vmbr0,ip=dhcp"] in rows \
                and ["value", "resize", "rootfs=8G"] in rows and ["value", "mp", "0:/mnt/data,mp=/data"] in rows \
                and ["option", "drop"] in rows and ["field", "net", "list"] in rows, r.stdout + r.stderr
            assert log() == ["pct config 200"], log()
            r = run("--vmid", "200", "--action", "edit", "--memory", "512", "--hostname", "dns", "--yes")
            assert r.returncode == 0 and "Nothing to change" in r.stdout, r.stdout + r.stderr
            r = run("--vmid", "200", "--action", "edit", "--memory", "1024", "--onboot", "yes",
                    "--net", "0:name=eth0,bridge=vmbr1,ip=dhcp", "--resize", "rootfs=16G")   # no --yes: plan only
            assert r.returncode == 1 and "unattended runs need --yes" in r.stdout, r.stdout + r.stderr
            assert "pct set 200 --memory 1024 --onboot 1 --net0 name=eth0,bridge=vmbr1,ip=dhcp" in r.stdout \
                and "pct resize 200 rootfs 16G" in r.stdout, r.stdout
            assert not [l for l in log() if l.startswith(("pct set", "pct resize"))], log()
            r = run("--vmid", "200", "--action", "edit", "--resize", "rootfs=4G", "--yes")
            assert r.returncode == 2 and "only grow" in r.stderr, r.stderr
            r = run("--vmid", "200", "--action", "edit", "--mp", "", "--yes")
            assert r.returncode == 2 and "--drop" in r.stderr, r.stderr
            r = run("--vmid", "200", "--action", "edit", "--mp", "", "--drop", "--yes")
            assert r.returncode == 0 and "pct set 200 --delete mp0" in log(), r.stdout + r.stderr + str(log())
            r = run("--vmid", "200", "--action", "edit", "--net", "0:name=eth0;rm -rf /", "--yes")
            assert r.returncode == 2, r.stderr
            r = run("--vmid", "101", "--action", "edit", "--memory", "4096", "--yes")    # running: pending
            assert r.returncode == 0 and "wait for a restart" in r.stdout and "new memory: 4096" in r.stdout, r.stdout + r.stderr
            assert "qm set 101 --memory 4096" in log() and "qm shutdown 101 --timeout 180" not in log(), log()
            r = run("--vmid", "101", "--action", "edit", "--cores", "4", "--then-restart", "--yes")
            assert r.returncode == 0 and "qm shutdown 101 --timeout 180" in log() and "qm start 101" in log(), log()
            r = run("--vmid", "101", "--action", "edit", "--hostname", "x", "--yes")      # a container field on a VM
            assert r.returncode == 2 and "--hostname isn't a setting" in r.stderr, r.stderr
            # notes (decoded, one line with \n) and tags (a list flag)
            r = run("--vmid", "101", "--action", "edit", "--values")
            rows = [l.split("\t") for l in r.stdout.splitlines()]
            assert ["value", "notes", "Web server\\nowner: ops"] in rows and ["value", "tag", "web"] in rows \
                and ["value", "tag", "prod"] in rows and ["field", "tag", "list"] in rows, r.stdout + r.stderr
            r = run("--vmid", "101", "--action", "edit", "--tag", "prod", "--tag", "web",
                    "--notes", "Web server\\nowner: ops", "--yes")                       # same, other order
            assert r.returncode == 0 and "Nothing to change" in r.stdout, r.stdout + r.stderr
            r = run("--vmid", "101", "--action", "edit", "--notes", "Web server\\n\\nowner: dev", "--tag", "web",
                    "--tag", "media")
            assert r.returncode == 1 and "--description \"$(printf %b 'Web server\\n\\nowner: dev')\"" in r.stdout \
                and "--tags 'web;media'" in r.stdout, r.stdout + r.stderr
            reset()
            r = run("--vmid", "200", "--action", "edit", "--notes", "first\\nsecond", "--tag", "dns", "--yes")
            assert r.returncode == 0 and log()[1:3] == ["pct set 200 --description first", "second --tags dns"], \
                r.stdout + r.stderr + str(log())
            r = run("--vmid", "101", "--action", "edit", "--tag", "", "--notes", "", "--yes")
            assert r.returncode == 0 and "qm set 101 --delete description,tags" in log(), r.stdout + r.stderr + str(log())
            r = run("--vmid", "101", "--action", "edit", "--tag", "a;b", "--yes")
            assert r.returncode == 2 and "--tag" in r.stderr, r.stderr
            r = run("--vmid", "101", "--action", "edit", "--notes", "x" * 9000, "--yes")
            assert r.returncode == 2 and "8192" in r.stderr, r.stderr
            r = subprocess.run([hl, "pve-test", "vm/101", "edit", "--cores", "3"], cwd=work,
                               capture_output=True, text=True, stdin=subprocess.DEVNULL)   # the guest verb
            assert r.returncode == 1 and "qm set 101 --cores 3" in r.stdout, r.stdout + r.stderr

        create_book = pack_book(work, "proxmox", "create")

        def create(*args):
            return run_book(create_book, *args, cwd=work, capture_output=True,
                                  text=True, stdin=subprocess.DEVNULL)

        new_alpine = "alpine-3.22-default_20250617_amd64.tar.xz"
        old_alpine = "local:vztmpl/alpine-3.21-default_20241217_amd64.tar.xz"

        def create_lists():
            r = create()                                     # the read-only default
            assert r.returncode == 0 and "next free id: 103" in r.stdout and new_alpine in r.stdout \
                and "container storages: local local-lvm" in r.stdout and "bridges: vmbr0 vmbr1" in r.stdout, r.stdout + r.stderr
            assert "evil" not in r.stdout and "gone" not in r.stdout, r.stdout
            r = create("--list")
            rows = [l.split("\t") for l in r.stdout.splitlines()]
            assert rows[0][:2] == ["template", "alpine"] and ["template", old_alpine, "downloaded"] in rows \
                and ["template", new_alpine, "download"] in rows, r.stdout + r.stderr
            assert log() == [], log()

        def create_plan():
            r = create("ct")                                 # no --yes: the plan, nothing run
            assert r.returncode == 1 and "unattended runs need --yes" in r.stdout, r.stdout + r.stderr
            assert f"pveam download local {new_alpine}" in r.stdout, r.stdout
            assert (f"pct create 103 local:vztmpl/{new_alpine} --hostname alpine-103 --cores 1 --memory 512 "
                    "--swap 512 --rootfs local-lvm:4 --net0 name=eth0,bridge=vmbr0,ip=dhcp --unprivileged 1 "
                    "--features nesting=1 --onboot 0") in r.stdout and "pct start 103" in r.stdout, r.stdout
            assert log() == [], log()
            r = subprocess.run([hl, "pve-test", "create", "ct", "--cores", "2"], cwd=work,   # as a host command
                               capture_output=True, text=True, stdin=subprocess.DEVNULL)
            assert r.returncode == 1 and "--cores 2" in r.stdout and log() == [], r.stdout + r.stderr

        def create_run():
            r = create("ct", "--yes")
            assert r.returncode == 0 and "running at 198.51.100.50" in r.stdout, r.stdout + r.stderr
            assert log()[0] == f"pveam download local {new_alpine}" and log()[1].startswith("pct create 103 ") \
                and log()[2] == "pct start 103", log()
            assert status("103") == "running"
            reset()
            r = create("ct", "--template", old_alpine, "--vmid", "150", "--hostname", "web", "--storage", "local",
                       "--disk", "8", "--bridge", "vmbr1", "--vlan", "20", "--ip", "198.51.100.60/24",
                       "--gateway", "198.51.100.1", "--features", "", "--unprivileged", "no", "--onboot", "yes",
                       "--start", "no", "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            assert log() == [f"pct create 150 {old_alpine} --hostname web --cores 1 --memory 512 --swap 512 "
                             "--rootfs local:8 --net0 name=eth0,bridge=vmbr1,tag=20,ip=198.51.100.60/24,gw=198.51.100.1 "
                             "--unprivileged 0 --onboot 1"], log()
            assert status("150") == "stopped"

        def create_refusals():
            for args, msg in ((["--vmid", "101"], "in use"), (["--hostname", "a;b"], "--hostname"),
                              (["--storage", "nope"], "isn't a container storage"), (["--storage", "gone"], "isn't a container storage"),
                              (["--template", "nope.tar.xz"], "isn't on"), (["--template", "x;reboot"], "--template"),
                              (["--bridge", "vmbr9"], "isn't a bridge"), (["--vlan", "5000"], "--vlan"),
                              (["--ip", "300.1.1.1/24"], "--ip"), (["--gateway", "198.51.100.1"], "static --ip"),
                              (["--features", "nesting=1;reboot x"], "--features"), (["--onboot", "maybe"], "--onboot")):
                r = create("ct", *args, "--yes")
                assert r.returncode == 2 and msg in r.stderr, (args, r.stdout + r.stderr)
            r = create("vm")
            assert r.returncode == 2 and "isn't built yet" in r.stderr, r.stderr
            r = create("explode")
            assert r.returncode == 2 and "unexpected word: explode" in r.stderr, r.stderr
            assert log() == [], log()

        def create_asks():
            t = Term(book_argv(create_book, ["ct"]), work)
            t.expect(r"Which Proxmox host\?"); t.expect(r"choice \[1\]: "); t.send("\r")
            t.expect(r"Which template\?"); t.expect(r"1\) alpine"); t.expect(r"choice \[1\]: "); t.send("debian\r")
            t.expect(r"Container id \[103\]: "); t.send("101\r")    # in use
            t.expect(r"in use"); assert t.wait() == 2

            t = Term(book_argv(create_book, ["ct", "--template", "debian-12-standard_12.7-1_amd64.tar.zst"]), work)
            t.expect(r"choice \[1\]: "); t.send("\r")
            t.expect(r"Container id \[103\]: "); t.send("\r")
            t.expect(r"Hostname \[ct-103\]: "); t.send("bad name\r")
            t.expect(r"isn't letters"); t.expect(r"Hostname \[ct-103\]: "); t.send("db\r")
            for q in ("Root disk storage", "Root disk size", "CPU cores", "Memory", "Swap", "Network bridge",
                      "VLAN tag", "IPv4 address", "Unprivileged", "Features", "onboot", "Start it once",
                      "Download the template to which storage"):
                t.expect(q); t.expect(r"(choice \[1\]|\]|none\)): "); t.send("\r")
            t.expect(r"pveam download local debian-12"); t.expect(r"--hostname db ")
            t.expect(r"Create container 103 \(db\)"); t.send("n\r")
            t.expect("Nothing changed"); assert t.wait() == 1
            assert log() == [], log()

        docker_book = pack_book(work, "proxmox", "ct-docker")
        os.makedirs(os.path.join(tmp, ".ssh"), exist_ok=True)
        key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeKeyForTests0000000000000000000000 test@example"
        with open(os.path.join(tmp, ".ssh", "id_ed25519.pub"), "w") as fh:
            fh.write(key + "\n")

        def book_run(path, *args):
            return run_book(path, *args, cwd=work, capture_output=True, text=True, stdin=subprocess.DEVNULL)

        def changes():
            return [l for l in log() if not l.startswith(("pct config", "pct exec"))]

        def docker_install():
            r = book_run(docker_book, "--vmid", "200")              # the read-only default
            assert r.returncode == 0 and "status: stopped" in r.stdout and changes() == [], r.stdout + r.stderr
            r = book_run(docker_book, "install")
            assert r.returncode == 2 and "--vmid" in r.stderr, r.stderr
            r = book_run(docker_book, "install", "--vmid", "200")   # no --yes: the start's plan only
            assert r.returncode == 1 and "pct set 200 --features nesting=1" in r.stdout and changes() == [], r.stdout + r.stderr
            r = book_run(docker_book, "install", "--vmid", "200", "--yes")
            assert r.returncode == 0 and "Docker is running" in r.stdout, r.stdout + r.stderr
            assert changes() == ["pct set 200 --features nesting=1", "pct start 200", "exec install 200"], changes()
            assert "apk add --no-cache docker docker-cli-compose" in r.stdout and "pct reboot" not in r.stdout, r.stdout
            assert "result\tvmid\t200" in r.stdout and "result\taddress\t198.51.100.50" in r.stdout, r.stdout
            r = book_run(docker_book, "install", "--vmid", "200", "--yes")   # again: nothing to change
            assert r.returncode == 0 and "nothing to change" in r.stdout and changes().count("exec install 200") == 1, r.stdout

        def docker_running_reboot():
            with open(os.path.join(state, "200"), "w") as fh:
                fh.write("ct running dns\n")
            with open(os.path.join(state, "conf.200"), "w") as fh:
                fh.write("unprivileged: 1\nfeatures: nesting=1\n")
            r = book_run(docker_book, "install", "--vmid", "200", "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            assert changes() == ["pct set 200 --features nesting=1,keyctl=1", "pct reboot 200", "exec install 200"], changes()

        def docker_ssh():
            bad = os.path.join(tmp, "bad.pub")
            with open(bad, "w") as fh:
                fh.write("ssh-ed25519 AAAA x'; reboot; '\n")
            r = book_run(docker_book, "ssh", "--vmid", "200", "--ssh-key", bad, "--yes")
            assert r.returncode == 2 and "isn't a public key" in r.stderr and log() == [], r.stdout + r.stderr
            r = book_run(docker_book, "ssh", "--vmid", "200", "--yes")
            assert r.returncode == 0 and "ssh root@198.51.100.50" in r.stdout, r.stdout + r.stderr
            assert "exec ssh 200" in changes(), changes()
            script = open(os.path.join(state, "ssh.200")).read()
            assert "apk add --no-cache openssh" in script and f"echo '{key}' >> /root/.ssh/authorized_keys" in script, script

        import homelab_cli
        from homelab_cli import chain as C, hosts as H
        env = homelab_cli._route_env()
        pve = H.find(H.all_hosts(cfg.settings(work)), "pve")
        CREATE, DOCKER = "proxmox:proxmox/create", "proxmox:proxmox/ct-docker"

        def chain(*specs, seeds=None):
            """The live view's chain: each spec is "playbook-id word word ...". Returns
            (exit code, everything it showed, its results)."""
            steps = [C.ChainStep(spec.split()[0], spec.split()[0].split("/")[-1] + " " + " ".join(spec.split()[1:]),
                                 spec.split()[1:]) for spec in specs]
            run = C.ChainRun(steps, seeds or {"host": "pve"}, pve.settings(cfg.settings(work)), env.stream, "pve")
            end = time.time() + 60
            while run.running and time.time() < end:
                time.sleep(0.1)
            assert not run.running, "the chain didn't finish"
            return run.exit_code, "\n".join(run.snapshot()[0]), run.results

        def chain_run():
            """create -> Docker -> sshd -> status, each step using {vmid} from step 1,
            every step a pack playbook run as one (proxmox pack, its settings only)."""
            rc, out, res = chain(f"{CREATE} ct --hostname apps --features nesting=1,keyctl=1",
                                 f"{DOCKER} install --vmid {{vmid}}", f"{DOCKER} ssh --vmid {{vmid}}",
                                 f"{DOCKER} status --vmid {{vmid}}")
            assert rc == 0, out
            c = changes()
            assert c[0] == f"pveam download local {new_alpine}" and c[1].startswith("pct create 103 ") \
                and "--hostname apps" in c[1] and "--features nesting=1,keyctl=1" in c[1] \
                and c[2:] == ["pct start 103", "exec install 103", "exec ssh 103"], c
            for want in ("Step 2: ct-docker install --vmid {vmid}", "Recipe finished: 4 step(s)",
                         "address: 198.51.100.50", "docker: Docker version 27.3.1"):
                assert want in out, (want, out)
            assert "result\t" not in out and res["guest"] == "ct/103" and res["vmid"] == "103", (out, res)

        def chain_stops():
            rc, out, _ = chain(f"{DOCKER} install")                          # no --vmid: a usage error
            assert rc == 2 and "recipe stopped at step 1" in out and "No step had run" in out, out
            assert changes() == [], changes()
            rc, out, _ = chain(f"{CREATE} ct", f"{DOCKER} install --vmid {{vmid}}", f"{DOCKER} status --vmid {{nokey}}")
            assert rc == 2 and "recipe stopped at step 3" in out and "no earlier step reported {nokey}" in out, out
            assert "✓ ct-docker install --vmid {vmid}" in out and "Steps after 3 didn't run" in out, out
            reset()
            rc, out, _ = chain("nope:nope/x")
            assert rc == 126 and "missing" in out and log() == [], out

        def chain_context():
            """The context is a {key} too, and a word stays one word."""
            rc, out, _ = chain(f"{DOCKER} install --vmid {{vmid}}", f"{CREATE} ct --hostname {{who}}",
                               seeds={"vmid": "200", "who": "a b"})
            assert rc == 2 and "recipe stopped at step 2" in out and "'a b' isn't" in out, out
            assert "exec install 200" in changes(), changes()

        def chain_lib():
            """lib/chain.sh: a chain playbook runs steps from its own playbooks folder."""
            linux = os.path.join(work, "playbooks", "linux")
            os.makedirs(linux, exist_ok=True)
            for name, body in (
                ("mk.sh", 'source "$HOMELAB_LIB/common.sh"\nresult k "v-$1"\n'),
                ("say.sh", 'source "$HOMELAB_LIB/common.sh"\necho "said $*"\n'),
                ("two.sh", 'source "$HOMELAB_LIB/common.sh"\nsource "$HOMELAB_LIB/chain.sh"\nTHEN=()\n'
                           'while [ $# -gt 0 ]; do case "$1" in --then) shift; chain_check_then "$1"; THEN+=("$1") ;; esac; shift; done\n'
                           'SSH_DEST=pve-test SSH_PORT=\nchain_init\nchain_step mk one\nchain_step linux/say got {k}\n'
                           'for s in ${THEN[@]+"${THEN[@]}"}; do chain_then "$s"; done\nchain_done\n')):
                with open(os.path.join(linux, name), "w") as fh:
                    fh.write("#!/usr/bin/env bash\nset -euo pipefail\n" + body)
                os.chmod(os.path.join(linux, name), 0o755)
            two = os.path.join(linux, "two.sh")
            r = book_run(two, "--then", "say again {k}")
            assert r.returncode == 0 and "said got v-one --ssh-alias pve-test" in r.stdout, r.stdout + r.stderr
            assert "said again v-one" in r.stdout and "Recipe finished: 3 step(s)" in r.stdout, r.stdout
            r = book_run(two, "--then", "nope/x")
            assert r.returncode == 2 and "no playbook" in r.stderr, r.stdout + r.stderr
            # A group step: its first word picks the action, as on the command line.
            grp = os.path.join(linux, "grp")
            os.makedirs(grp)
            with open(os.path.join(grp, "_group"), "w") as fh:
                fh.write("# @name: G\n# @description: d\n# @kind: actions\n# @default: hi\n")
            for name in ("hi", "bye"):
                with open(os.path.join(grp, name + ".sh"), "w") as fh:
                    fh.write(f'#!/usr/bin/env bash\necho "{name} $*"\n')
                os.chmod(os.path.join(grp, name + ".sh"), 0o755)
            r = book_run(two, "--then", "grp bye x", "--then", "grp y")
            assert r.returncode == 0 and "bye x" in r.stdout and "hi y" in r.stdout, r.stdout + r.stderr
            # Steps config/access.local.json denies (the runner exports HOMELAB_DENIED) never run.
            env = dict(os.environ, HOMELAB_DENIED="linux/grp/bye linux/zzz")
            r = run_book(two, "--then", "grp bye x", cwd=work, env=env, capture_output=True, text=True,
                         stdin=subprocess.DEVNULL)
            assert r.returncode != 0 and "denied by config/access.local.json" in r.stdout + r.stderr, \
                r.stdout + r.stderr
            assert "bye x" not in r.stdout, r.stdout

        print("[proxmox/ct-docker]")
        check("install", docker_install)
        check("install on a running ct", docker_running_reboot)
        check("ssh", docker_ssh)
        print("[chains]")
        check("chain", chain_run)
        check("stops", chain_stops)
        check("context", chain_context)
        check("lib/chain.sh", chain_lib)
        print("[proxmox/create]")
        check("templates and --list", create_lists)
        check("plan without --yes", create_plan)
        check("create", create_run)
        check("refusals", create_refusals)
        check("asks", create_asks)
        print("[proxmox/guests]")
        check("restart", restart)
        check("decline", decline)
        check("stuck+force", stuck_then_force)
        check("stop-start", stop_start)
        check("unattended", unattended_rules)
        check("no dry-run", no_dry_run)
        check("edit", edit)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("GUESTS-OK" if ok else "GUESTS-FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
