#!/usr/bin/env python3
"""Tests the proxmox pack's v3 playbooks (guests, create, ct-docker) and its
`create docker` recipe (each step run through the runner, {vmid} from step 1)
against a fake Proxmox host: no real host is touched. A stand-in `ssh` runs
the command locally, stand-in `qm` and `pct` keep guest state in files and
log every call, and `pvesh`, `pvesm`, `pveam` and `ip` answer what create lists.

Usage: tests/proxmox_guests.py
"""

import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from repo_copy import SYSTEM_RUNTIME, copy_repo  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))

FAKE_SSH = r"""#!/bin/sh
# Stand-in ssh: `ssh -G host` prints a hostname; anything else runs locally
# (its arguments logged: how a VM was reached, -J through the host).
[ -z "$HOMELAB_FAKE_PVE" ] || echo "$*" >> "$HOMELAB_FAKE_PVE/ssh.log"
if [ "$1" = -G ]; then
  shift; [ "$1" = -F ] && shift 2; [ "$1" = -- ] && shift
  echo "hostname $1"; echo "port 22"; exit 0
fi
case " $* " in            # -N: a port-forward (the live view's ^F); remote port 9 is refused
  *" -N "*:9" "*) echo "channel_setup_fwd_listener: cannot listen to port 9" >&2; exit 255 ;;
  *" -N "*) exec sleep 600 ;;
esac
while [ $# -gt 0 ]; do
  case "$1" in -o|-p|-F|-l|-J) shift 2 ;; --) shift; break ;; -*) shift ;; *) break ;; esac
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
  guest)   # qm guest cmd ID network-get-interfaces: VM 101 has an agent
    [ "$3" = 101 ] || { echo "QEMU guest agent is not running" >&2; exit 255; }
    echo '[{"name":"lo","ip-addresses":[{"ip-address":"127.0.0.1","ip-address-type":"ipv4"}]},'
    echo ' {"name":"eth0","ip-addresses":[{"ip-address" : "198.51.100.61","ip-address-type":"ipv4"}]}]' ;;
  list)
    if [ "$kind" = vm ]; then echo "      VMID NAME                 STATUS     MEM(MiB)"; else echo "VMID       Status     Lock         Name"; fi
    for f in "$d"/[0-9]*; do
      read -r k st nm _ < "$f"; [ "$k" = "$kind" ] || continue
      if [ "$kind" = vm ]; then echo "       $(basename "$f") $nm $st 2048"; else echo "$(basename "$f")        $st                 $nm"; fi
    done ;;
  status) read -r k st nm _ < "$d/$id"; echo "status: $st" ;;
  config)
    [ -f "$d/$id" ] || { echo "Configuration file 'nodes/pve/$id.conf' does not exist" >&2; exit 2; }
    read -r k st nm _ < "$d/$id"
    [ "$k" = "$kind" ] || { echo "Configuration file does not exist" >&2; exit 2; }
    if [ "$kind" = vm ]; then
      echo "name: $nm"; echo "memory: 2048"; echo "cores: 2"; echo "onboot: 1"
      echo "net0: virtio=BC:24:11:00:00:01,bridge=vmbr0"; echo "scsi0: local-lvm:vm-$id-disk-0,size=32G"
      echo "ide2: none,media=cdrom"; echo "tags: web;prod"
      echo "description: Web server%0Aowner%3A ops"
    else
      echo "hostname: $nm"; echo "ostype: alpine"; echo "memory: 512"; echo "swap: 512"; echo "cores: 1"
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
  exec) shift 3   # exec ID --: what a context sends is `sh -c CMD` (STANDARD.md §7.10)
        if [ "$1" = sh ] && [ "$2" = -c ]; then
          case "$3" in "command -v docker"*) echo "pct exec-in $id: probe docker" >> "$d/log"; [ -f "$d/docker.$id" ]; exit ;; esac
          echo "pct exec-in $id: $(printf '%s' "$3" | head -n 1 | cut -c1-60)" >> "$d/log"
          [ ! -f "$d/docker.$id" ] || PATH="$d/inbin:$PATH"; export PATH
          exec sh -c "$3"
        fi
        if [ "$1" = docker ]; then     # a container inside it: docker exec -i NAME sh -c CMD
          echo "pct exec-in $id: $*" >> "$d/log"; PATH="$d/inbin:$PATH" exec "$@"
        fi
        if [ "$1" = su ]; then          # shell as: su -l [-s SHELL] USER, a shell as that user
          echo "pct exec-in $id: $*" >> "$d/log"; eval "who=\${$#}"; exec env PS1="as-$who\$ " sh -i
        fi
        script=$(cat)
        if [ "$1 $2" = "sh -s" ] && [ -f "$d/docker.$id" ]; then
          case "$script" in *"# homelab:"*) ;; *) echo "pct exec-in $id: script" >> "$d/log"
                                                  PATH="$d/inbin:$PATH" exec sh -c "$script" ;; esac
        fi
        case "$script" in
          *"# homelab: probe"*)
            printf 'os\talpine\nversion\t3.22.0\n'
            [ ! -f "$d/docker.$id" ] || printf 'docker\tDocker version 27.3.1\ncompose\t2.29.7\nservice\trunning\n'
            [ ! -f "$d/sshd.$id" ] || printf 'sshd\tyes\n'
            printf 'address\t198.51.100.50\n' ;;
          *"# homelab: install"*) touch "$d/docker.$id"; echo "exec install $id" >> "$d/log" ;;
          *"# homelab: ssh"*) touch "$d/sshd.$id"; printf '%s\n' "$script" > "$d/ssh.$id"; echo "exec ssh $id" >> "$d/log"
                              printf '%s\n' "$script" | sed -n "s/^echo '\\(.*\\)' >> .*/\\1/p" > "$d/keys.$id"
                              printf '%s\n' "$script" | sed -n "s/.* || echo '\\(.*\\)' >> .*/\\1/p" >> "$d/keys.$id" ;;
          *"# homelab: keys"*) cat "$d/keys.$id" 2>/dev/null ;;
          *) echo "2: eth0    inet 198.51.100.50/24 brd 198.51.100.255 scope global eth0" ;;
        esac ;;
  terminal|console) exec env PS1="console-$id\$ " sh -i ;;   # attach: qm terminal, pct console
  listsnapshot)      # its snapshots: $d/snaps.<id>, a NAME per line
    [ ! -f "$d/snaps.$id" ] || while read -r n; do echo "\`-> $n                 2026-12-20 14:05:10     a test"; done < "$d/snaps.$id"
    echo "    \`-> current                                     You are here!" ;;
  snapshot) echo "$3" >> "$d/snaps.$id" ;;
  delsnapshot) grep -vx "$3" "$d/snaps.$id" > "$d/snaps.$id.new"; mv "$d/snaps.$id.new" "$d/snaps.$id" ;;
  rollback) ;;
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


# docker inside a fake container (its state file says Docker is installed):
# one container, web, running; `exec` runs the command here.
FAKE_DOCKER_IN = r"""#!/bin/sh
echo "in-docker $*" >> "$HOMELAB_FAKE_PVE/log"
case "$1" in
  version) echo 27.3.1 ;;
  ps) case "$*" in *--format*) printf 'P\tweb\trunning\tnginx\n' ;; *) echo abc ;; esac ;;
  inspect) case "$*" in *web*|*abc*) ;; *) exit 1 ;; esac
           case "$*" in *State.Status*) echo running ;; *) printf 'I\t/web\t\t0\tnginx\tsha256:1\n' ;; esac ;;
  logs) echo "web: hello from inside" ;;
  compose) case "$2" in version) echo 2.29.7 ;; ls) echo '[]' ;; esac ;;
  exec) shift; while [ "${1#-}" != "$1" ]; do shift; done; shift; exec "$@" ;;
esac
exit 0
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

# What the debug checks read (only this test's: tests/hosts_cli.py has its own journalctl).
FAKE_SERVICES = {
    "systemctl": "#!/bin/sh\n[ \"$1\" = is-active ] && echo active\n",
    "journalctl": "#!/bin/sh\necho \"journal: $*\"\n",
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
                           *FAKE_CREATE.items(), *FAKE_SERVICES.items()):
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

        def reset():
            shutil.rmtree(state, ignore_errors=True)
            os.makedirs(state)
            os.makedirs(os.path.join(state, "inbin"))
            with open(os.path.join(state, "inbin", "docker"), "w") as fh:
                fh.write(FAKE_DOCKER_IN.replace("$HOMELAB_FAKE_PVE", state))
            os.chmod(os.path.join(state, "inbin", "docker"), 0o755)
            for vmid, line in (("101", "vm running web"), ("102", "vm running stuckvm stuck"),
                               ("200", "ct stopped dns")):
                with open(os.path.join(state, vmid), "w") as fh:
                    fh.write(line + "\n")
            open(os.path.join(state, "log"), "w").close()

        def log():
            with open(os.path.join(state, "log")) as fh:
                return [l.strip() for l in fh if not l.startswith(("qm list", "pct list", "qm status", "pct status",
                                                                     "qm config", "pct config"))]

        def status(vmid):
            with open(os.path.join(state, vmid)) as fh:
                return fh.read().split()[1]

        def run(*args):
            """The engine on the Proxmox host: guest verbs are the proxmox pack's v3 guests."""
            return subprocess.run([hl, "pve", *args], cwd=work, capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=60)

        def values(vmid):
            """The guests playbook's hidden values action, as the live view's edit form runs it."""
            code = ("import sys; from homelab_cli import _route_env, route, hosts as H\n"
                    "env = _route_env(); host = H.find(H.all_hosts(env.settings()), 'pve')\n"
                    "s = route.host_playbooks(env.root, host)['guests']\n"
                    "sys.exit(env.run(s.id, ['--action', 'values', '--h9g-target', sys.argv[1]], host.settings(env.settings())))")
            r = subprocess.run([sys.executable, "-c", code, vmid], cwd=work, capture_output=True, text=True,
                               stdin=subprocess.DEVNULL, timeout=60)
            return r, [l.split("\t")[1:] for l in r.stdout.splitlines() if l.startswith("::h9g kv\t")]

        def check(name, fn):
            nonlocal ok
            reset()
            try:
                fn()
                print(f"  ok    {name}")
            except AssertionError as exc:
                ok = False
                print(f"  FAIL  {name}: {exc}")

        # The guests: 101 web (VM, running), 102 stuckvm (VM, running, never shuts down), 200 dns (container, stopped)
        def listing():
            r = run("guests", "-o", "json")
            import json
            got = {(g["kind"], g["id"]): g for g in json.loads(r.stdout)}
            assert got[("vm", "101")]["status"] == "running" and got[("ct", "200")]["name"] == "dns", r.stdout + r.stderr
            r = run("101", "info")                                        # a bare VMID: its kind from the host
            assert r.returncode == 0 and "VM 101 (web) on" in r.stdout and "name: web" in r.stdout, r.stdout + r.stderr
            r = run("ct/101", "info")                                     # the wrong kind: refused
            assert r.returncode == 2 and "101 is a VM, not a container" in r.stderr, r.stderr

        def power():
            r = run("vm/101", "reboot")                                   # no --yes, no terminal: the plan only
            assert r.returncode == 1 and "qm reboot 101" in r.stdout and log() == [], r.stdout + r.stderr
            r = run("vm/101", "reboot", "--yes")
            assert r.returncode == 0 and log() == ["qm reboot 101"] and "is now running" in r.stdout, r.stdout + r.stderr
            r = run("ct/200", "start", "--yes")
            assert r.returncode == 0 and status("200") == "running", r.stdout + r.stderr
            r = run("ct/200", "start", "--yes")                           # already: nothing to change
            assert r.returncode == 0 and "already running" in r.stdout, r.stdout + r.stderr
            r = run("vm/101", "reset", "--yes")                           # a hard stop, then start
            assert r.returncode == 0 and log()[-2:] == ["qm stop 101", "qm start 101"], log()
            r = run("vm/101", "shutdown", "--yes")
            assert r.returncode == 0 and log()[-1] == "qm shutdown 101 --timeout 180" and status("101") == "stopped", log()
            r = run("vm/101", "reboot", "--yes")                          # stopped: refused
            assert r.returncode == 2 and "it is stopped" in r.stderr, r.stderr

        def stuck_then_force():
            r = run("vm/102", "shutdown", "--timeout", "1", "--yes")      # no --force: no hard stop
            assert r.returncode != 0 and log() == ["qm shutdown 102 --timeout 1"] and status("102") == "running", \
                (r.stdout, r.stderr, log())
            r = run("vm/102", "shutdown", "--timeout", "1", "--force", "--yes")
            assert r.returncode == 0 and log()[-1] == "qm stop 102" and status("102") == "stopped", log()

        def refused():
            for args, code, want in ((("vm/999", "start", "--yes"), 2, "no guest 999"),
                                     (("vm/1;reboot", "start", "--yes"), 2, "not a Proxmox VMID"),
                                     (("vm/101", "start", "--memory", "1"), 2, "unrecognized"),
                                     (("vm/101", "shutdown", "--timeout"), 2, "expected one argument"),
                                     (("vm/101", "shutdown", "--dry-run"), 2, "unrecognized")):
                r = run(*args)
                assert r.returncode == code and want in r.stderr, (args, r.returncode, r.stderr)
            assert log() == [], log()

        def edit():
            """edit (STANDARD.md §7.8): values, only what differs, grow-only
            disks, --drop for a mount point, pending changes and --then-restart."""
            r, rows = values("200")
            assert ["hostname", "dns"] in rows and ["net", "0:name=eth0,bridge=vmbr0,ip=dhcp"] in rows \
                and ["resize", "rootfs=8G"] in rows and ["mp", "0:/mnt/data,mp=/data"] in rows \
                and ["net", ""] in rows, r.stdout + r.stderr
            assert log() == [], log()
            r = run("ct/200", "edit", "--memory", "512", "--hostname", "dns", "--yes")
            assert r.returncode == 0 and "Nothing to change" in r.stdout, r.stdout + r.stderr
            r = run("ct/200", "edit", "--memory", "1024", "--onboot", "yes",
                    "--net", "0:name=eth0,bridge=vmbr1,ip=dhcp", "--resize", "rootfs=16G")   # no --yes: plan only
            assert r.returncode == 1 and "--yes" in r.stderr, r.stdout + r.stderr
            assert "pct set 200 --memory 1024 --onboot 1 --net0 name=eth0,bridge=vmbr1,ip=dhcp" in r.stdout \
                and "pct resize 200 rootfs 16G" in r.stdout, r.stdout
            assert not [l for l in log() if l.startswith(("pct set", "pct resize"))], log()
            r = run("ct/200", "edit", "--resize", "rootfs=4G", "--yes")
            assert r.returncode == 2 and "only grow" in r.stderr, r.stderr
            r = run("ct/200", "edit", "--mp", "", "--yes")
            assert r.returncode == 2 and "--drop" in r.stderr, r.stderr
            r = run("ct/200", "edit", "--mp", "", "--drop", "--yes")
            assert r.returncode == 0 and "pct set 200 --delete mp0" in log(), r.stdout + r.stderr + str(log())
            r = run("ct/200", "edit", "--net", "0:name=eth0;rm -rf /", "--yes")
            assert r.returncode == 2, r.stderr
            r = run("vm/101", "edit", "--memory", "4096", "--yes")        # running: pending
            assert r.returncode == 0 and "next starts" in r.stdout, r.stdout + r.stderr
            assert "qm set 101 --memory 4096" in log() and "qm shutdown 101 --timeout 180" not in log(), log()
            r = run("vm/101", "edit", "--cores", "4", "--memory", "8192", "--then-restart", "--yes")
            assert r.returncode == 0 and "qm shutdown 101 --timeout 180" in log() and "qm start 101" in log(), \
                r.stdout + r.stderr + str(log())
            r = run("vm/101", "edit", "--hostname", "x", "--yes")         # a container field on a VM
            assert r.returncode == 2 and "--hostname isn't a setting" in r.stderr, r.stderr
            # notes (decoded, one line with \n) and tags (a list input)
            r, rows = values("101")
            assert ["notes", "Web server\\nowner: ops"] in rows and ["tag", "web"] in rows \
                and ["tag", "prod"] in rows and "hostname" not in [k for k, *_ in rows], r.stdout + r.stderr
            r = run("vm/101", "edit", "--tag", "prod", "--tag", "web", "--notes", "Web server\\nowner: ops", "--yes")
            assert r.returncode == 0 and "Nothing to change" in r.stdout, r.stdout + r.stderr
            r = run("vm/101", "edit", "--notes", "Web server\\n\\nowner: dev", "--tag", "web", "--tag", "media")
            assert r.returncode == 1 and "--description \"$(printf %b 'Web server\\n\\nowner: dev')\"" in r.stdout \
                and "--tags 'web;media'" in r.stdout, r.stdout + r.stderr
            reset()
            r = run("ct/200", "edit", "--notes", "first\\nsecond", "--tag", "dns", "--yes")
            assert r.returncode == 0 and log()[0:2] == ["pct set 200 --description first", "second --tags dns"], \
                r.stdout + r.stderr + str(log())
            r = run("vm/101", "edit", "--tag", "", "--notes", "", "--yes")
            assert r.returncode == 0 and "qm set 101 --delete description,tags" in log(), r.stdout + r.stderr + str(log())
            r = run("vm/101", "edit", "--tag", "a;b", "--yes")
            assert r.returncode == 2 and "--tag" in r.stderr, r.stderr
            r = run("vm/101", "edit", "--notes", "x" * 9000, "--yes")
            assert r.returncode == 2 and "8192" in r.stderr, r.stderr

        def out(r):
            return r.stdout + r.stderr

        new_alpine = "alpine-3.22-default_20250617_amd64.tar.xz"
        old_alpine = "local:vztmpl/alpine-3.21-default_20241217_amd64.tar.xz"

        def create_lists():
            r = run("create")                                # the read-only default: templates
            assert r.returncode == 0 and "next free id: 103" in r.stdout and new_alpine in r.stdout \
                and "container storages: local local-lvm" in r.stdout and "bridges: vmbr0 vmbr1" in r.stdout, out(r)
            assert "evil" not in r.stdout and "gone" not in r.stdout, r.stdout
            assert log() == [], log()

        def create_plan():
            r = run("create", "ct")                          # no --yes: the plan, nothing run
            assert r.returncode == 1 and "run it again with --yes" in r.stderr, out(r)
            assert f"pveam download local {new_alpine}" in r.stdout, r.stdout
            assert (f"pct create 103 local:vztmpl/{new_alpine} --hostname alpine-103 --cores 1 --memory 512 "
                    "--swap 512 --rootfs local-lvm:4 --net0 name=eth0,bridge=vmbr0,ip=dhcp --unprivileged 1 "
                    "--features nesting=1 --onboot 0") in r.stdout and "pct start 103" in r.stdout, r.stdout
            r = run("create", "ct", "--cores", "2")
            assert r.returncode == 1 and "--cores 2" in r.stdout and log() == [], out(r)

        def create_run():
            r = run("create", "ct", "--yes")
            assert r.returncode == 0 and "running at 198.51.100.50" in r.stdout, out(r)
            assert log()[0] == f"pveam download local {new_alpine}" and log()[1].startswith("pct create 103 ") \
                and log()[2] == "pct start 103", log()
            assert "::h9g result\tguest\tct/103" in r.stdout, r.stdout
            assert status("103") == "running"
            reset()
            r = run("create", "ct", "--template", old_alpine, "--vmid", "150", "--hostname", "web", "--storage", "local",
                    "--disk", "8", "--bridge", "vmbr1", "--vlan", "20", "--ip", "198.51.100.60/24",
                    "--gateway", "198.51.100.1", "--features", "", "--no-unprivileged", "--onboot",
                    "--no-start", "--yes")
            assert r.returncode == 0, out(r)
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
                              (["--features", "nesting=1;reboot x"], "--features"), (["--onboot=maybe"], "--onboot")):
                r = run("create", "ct", *args, "--yes")
                assert r.returncode == 2 and msg in r.stderr, (args, out(r))
            r = run("create", "vm")
            assert r.returncode == 2 and "no action 'vm'" in r.stderr, out(r)
            assert log() == [], log()

        os.makedirs(os.path.join(tmp, ".ssh"), exist_ok=True)
        key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeKeyForTests0000000000000000000000 test@example"
        with open(os.path.join(tmp, ".ssh", "id_ed25519.pub"), "w") as fh:
            fh.write(key + "\n")

        def docker(*args):
            """ct-docker runs for a container (for: guest:ct): h9g pve ct/200 ct-docker ..."""
            return run("ct/200", "ct-docker", *args)

        def changes():
            return [l for l in log() if not l.startswith(("pct config", "pct exec", "in-docker", "qm guest"))]

        def docker_install():
            r = docker()                                     # the read-only default: status
            assert r.returncode == 0 and "status: stopped" in r.stdout and changes() == [], out(r)
            r = docker("install")                            # no --yes: the plan only
            assert r.returncode == 1 and "pct set 200 --features nesting=1" in r.stdout \
                and "pct start 200" in r.stdout and "apk add --no-cache docker docker-cli-compose" in r.stdout \
                and changes() == [], out(r)
            r = docker("install", "--yes")
            assert r.returncode == 0 and "Docker is running" in r.stdout, out(r)
            assert changes() == ["pct set 200 --features nesting=1", "pct start 200", "exec install 200"], changes()
            assert "pct reboot" not in r.stdout, r.stdout
            assert "result\tvmid\t200" in r.stdout and "result\taddress\t198.51.100.50" in r.stdout, r.stdout
            r = docker("install", "--yes")                   # again: nothing to change, still its results
            assert r.returncode == 0 and "Nothing to change" in r.stdout and "result\tvmid\t200" in r.stdout \
                and changes().count("exec install 200") == 1, out(r)
            r = run("vm/101", "ct-docker", "status")         # a VM: not for it
            assert r.returncode == 2, out(r)

        def docker_running_reboot():
            with open(os.path.join(state, "200"), "w") as fh:
                fh.write("ct running dns\n")
            with open(os.path.join(state, "conf.200"), "w") as fh:
                fh.write("unprivileged: 1\nfeatures: nesting=1\n")
            r = docker("install", "--yes")
            assert r.returncode == 0, out(r)
            assert changes() == ["pct set 200 --features nesting=1,keyctl=1", "pct reboot 200", "exec install 200"], changes()

        def docker_ssh():
            bad = os.path.join(tmp, "bad.pub")
            with open(bad, "w") as fh:
                fh.write("ssh-ed25519 AAAA x'; reboot; '\n")
            r = docker("ssh", "--ssh-key", bad, "--yes")
            assert r.returncode == 2 and "isn't a public key" in r.stderr and changes() == [], out(r)
            r = docker("ssh", "--yes")
            assert r.returncode == 0 and "ssh root@198.51.100.50" in r.stdout, out(r)
            assert changes() == ["pct start 200", "exec ssh 200"], changes()
            script = open(os.path.join(state, "ssh.200")).read()
            assert "apk add --no-cache openssh" in script and f"echo '{key}' >> /root/.ssh/authorized_keys" in script, script
            r = docker("ssh", "--yes")                       # again: sshd and the key are there
            assert r.returncode == 0 and "Nothing to change" in r.stdout and changes().count("exec ssh 200") == 1, out(r)

        def recipe_run():
            """create docker: create -> Docker -> sshd -> status, steps 2-4 in {vmid} from step 1,
            every step the proxmox pack's, run through the runner."""
            r = run("create", "docker", "--hostname", "apps")       # no --yes: its steps, nothing run
            assert r.returncode == 1 and "ct-docker/install in {vmid}" in out(r) and changes() == [], out(r)
            r = run("create", "docker", "--hostname", "apps", "--yes")
            assert r.returncode == 0, out(r)
            c = changes()
            assert c[0] == f"pveam download local {new_alpine}" and c[1].startswith("pct create 103 ") \
                and "--hostname apps" in c[1] and "--features nesting=1,keyctl=1" in c[1] \
                and c[2:] == ["pct start 103", "exec install 103", "exec ssh 103"], c
            for want in ("Recipe finished: 4 step(s)", "address: 198.51.100.50", "docker: Docker version 27.3.1"):
                assert want in r.stdout, (want, r.stdout)

        def recipe_stops():
            r = run("create", "docker", "--hostname", "apps", "--ip", "300.1.1.1/24", "--yes")
            assert r.returncode == 2 and "recipe stopped at step 1" in r.stdout and "No step had run" in r.stdout, out(r)
            assert changes() == [], changes()

        def debug():
            """The pack's v3 debug: read-only checks through the engine."""
            r = run("debug", "versions")
            assert r.returncode == 0 and "Proxmox versions" in r.stdout and "pve" in r.stdout, out(r)
            r = run("debug", "services", "--unit", "pveproxy", "--lines", "5")
            assert r.returncode == 0 and "Journal for pveproxy (last 5)" in r.stdout and "pveproxy       active" in r.stdout \
                and "journal: -u pveproxy --no-pager -n 5" in r.stdout, out(r)
            r = run("debug", "services", "--unit", "sshd")             # not a PVE service: h9g refuses it
            assert r.returncode == 2 and "--unit" in r.stderr, out(r)
            r = run("debug", "logs", "--mode", "unit")
            assert r.returncode == 2 and "--unit NAME" in r.stderr, out(r)
            assert changes() == [], changes()

        def contexts():
            """STANDARD.md §7.10: kind/id words enter a container (pct exec), a probe
            finds Docker, playbooks for its capabilities run inside, and a second word
            goes into one of its Docker containers (docker exec)."""
            r = run("ct/200", "debug")                              # stopped: can't be entered
            assert r.returncode != 0 and "can't enter ct/200: status is stopped, not running" in r.stderr, out(r)
            with open(os.path.join(state, "200"), "w") as fh:
                fh.write("ct running dns\n")
            r = run("ct/200", "compose")                            # no Docker in it: the probe says so
            assert r.returncode == 1 and "'compose' needs docker, which pve ct/200 hasn't" in r.stderr, out(r)
            assert "pct exec-in 200: probe docker" in log(), log()
            r = run("ct/200", "debug")                              # the core's, for linux: inside it
            assert r.returncode == 0 and any(l.startswith("pct exec-in 200: ") and "probe" not in l for l in log()), \
                (out(r), log())
            open(os.path.join(state, "docker.200"), "w").close()   # Docker is installed now
            r = run("ct/200", "compose")                            # the probe passes: compose runs inside
            assert r.returncode == 0 and "in-docker compose ls" in " ".join(log()), (out(r), log())
            r = run("ct/200", "container/web", "logs")             # a guest verb on a row inside it
            assert r.returncode == 0 and "web: hello from inside" in r.stdout, (out(r), log())
            r = run("ct/200", "container/nope", "logs")
            assert r.returncode == 2 and "no container 'nope' on ct/200 on " in r.stderr, out(r)
            r = run("ct/200", "container/web", "debug")            # two levels: pct exec, then docker exec
            assert r.returncode == 0 and any(l.startswith("pct exec-in 200: docker exec -i web sh -c") for l in log()), \
                (out(r), log())
            r = run("ct/200", "container/web;reboot", "debug")      # a value no id_pattern allows
            assert r.returncode != 0 and "reboot" not in " ".join(changes()), out(r)
            r = run("ct/200", "nope")
            assert r.returncode == 2 and "no guest verb 'nope'" in r.stderr and "compose" in r.stderr, out(r)
            assert changes() == [], changes()

        def ssh_log():
            p = os.path.join(state, "ssh.log")
            return open(p).read() if os.path.exists(p) else ""

        def env_with(*lines):
            with open(os.path.join(work, "config", "local.env"), "w") as fh:
                fh.write("PVE_HOST=pve-test\n" + "".join(l + "\n" for l in lines))

        def vms():
            """Stage 4: a VM is entered over ssh: a linked ssh config entry, else an
            h9g host with its address, else its address through the host (-J)."""
            r = run("guests", "-o", "json")
            import json as J
            got = {g["id"]: g for g in J.loads(r.stdout)}
            assert got["101"]["addresses"] == ["198.51.100.61"] and got["102"]["addresses"] == [], r.stdout
            try:
                r = run("vm/101", "debug")                             # its address, through the host
                log = ssh_log()
                assert r.returncode == 0 and "-J root@pve-test" in log and "root@198.51.100.61" in log, (out(r), log)
                r = run("vm/102", "debug")                             # no agent: no address, says how
                assert r.returncode == 1 and "has no address" in r.stderr and "PVE_GUEST_VM_102_SSH" in r.stderr, out(r)
                env_with("PVE_GUEST_VM_102_SSH=stuckvm-alias")         # linked: that ssh config Host
                open(os.path.join(state, "ssh.log"), "w").close()
                r = run("vm/102", "debug")
                log = ssh_log()
                assert r.returncode == 0 and "stuckvm-alias" in log and "-J" not in log, (out(r), log)
                env_with("PVE_GUEST_VM_102_SSH=bad;alias")
                r = run("vm/102", "debug")
                assert r.returncode != 0 and "not an ssh config Host" in r.stderr, out(r)
                env_with("WEB_HOST=198.51.100.61", "WEB_SSH_USER=admin")   # an h9g host with its address
                open(os.path.join(state, "ssh.log"), "w").close()
                r = run("vm/101", "debug")
                log = ssh_log()
                assert r.returncode == 0 and "admin@198.51.100.61" in log and "-J" not in log, (out(r), log)
                env_with()
                code = ("import sys; from homelab_cli import hostedit as E\n"
                        "p = E.plan_link(sys.argv[1], 'pve', 'vm', '102', 'stuckvm-alias'); print('\\n'.join(p.lines()))\n"
                        "E.write(p); q = E.plan_link(sys.argv[1], 'pve', 'vm', '102', ''); print('\\n'.join(q.lines()))")
                r = subprocess.run([sys.executable, "-c", code, work], cwd=work, capture_output=True, text=True, timeout=60)
                assert "PVE_GUEST_VM_102_SSH: (unset) -> stuckvm-alias" in r.stdout \
                    and "PVE_GUEST_VM_102_SSH: stuckvm-alias -> (removed)" in r.stdout, out(r)
            finally:
                env_with()
            assert changes() == [], changes()

        print("[contexts (STANDARD.md §7.10)]")
        check("vms over ssh", vms)
        check("enter, probe, nest", contexts)
        print("[proxmox debug (v3)]")
        check("checks", debug)
        print("[proxmox ct-docker (v3, guest:ct)]")
        check("install", docker_install)
        check("install on a running ct", docker_running_reboot)
        check("ssh", docker_ssh)
        print("[proxmox create (v3)]")
        check("templates", create_lists)
        check("plan without --yes", create_plan)
        check("create", create_run)
        check("refusals", create_refusals)
        print("[recipes: create docker]")
        check("steps", recipe_run)
        check("stops", recipe_stops)
        print("[proxmox guests (v3)]")
        check("list", listing)
        check("power", power)
        check("stuck+force", stuck_then_force)
        check("refused", refused)
        check("edit", edit)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("GUESTS-OK" if ok else "GUESTS-FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
