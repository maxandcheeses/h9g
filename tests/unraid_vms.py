#!/usr/bin/env python3
"""The unraid pack's VMs (its v3 `vms` playbook: the guests of kind vm)
against a fake Unraid server: ssh runs locally and a fake virsh keeps each
VM's state and XML in a scratch folder. No real host, no docker.

- the guests table lists them (`guests`, `-o name`), with memory and state;
- the guest verbs: info, start, shutdown, stop, reboot, reset, each only
  where it fits the VM's state, a plan first and nothing without --yes;
- edit: its values, a plan from the pack's lib/vmedit.py, virsh define, nothing to
  change, a refusal (rename while running);
- a VM that isn't there, and a name that isn't a VM name, are refused.
"""

import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from proxmox_guests import FAKE_SSH  # noqa: E402
from repo_copy import SYSTEM_RUNTIME, copy_repo  # noqa: E402

XML = """<domain type='kvm'>
  <name>__NAME__</name>
  <uuid>__UUID__</uuid>
  <memory unit='KiB'>4194304</memory>
  <currentMemory unit='KiB'>4194304</currentMemory>
  <vcpu placement='static'>2</vcpu>
  <cpu mode='host-passthrough'><topology sockets='1' dies='1' cores='2' threads='1'/></cpu>
  <devices>
    <disk type='file' device='disk'><source file='/mnt/user/domains/__NAME__/vdisk1.img'/><target dev='hdc' bus='virtio'/></disk>
    <interface type='bridge'><mac address='52:54:00:00:00:01'/><source bridge='br0'/><model type='virtio-net'/></interface>
  </devices>
</domain>
"""

# virsh: $D/<name>.state ("running" or "shut off"), $D/<name>.xml, $D/<name>.auto, $D/log.
FAKE_VIRSH = r"""#!/bin/sh
D=__STATE__
echo "virsh $*" >> "$D/log"
cmd=$1; shift
[ "$1" != --inactive ] || shift
[ "$1" != --details ] || shift
n=$1
has() { [ -f "$D/$n.state" ] || { echo "error: failed to get domain '$n'" >&2; exit 1; }; }
case "$cmd" in
  list) for f in "$D"/*.state; do [ -f "$f" ] && basename "$f" .state; done; echo ;;
  domstate) has; cat "$D/$n.state" ;;
  dominfo) has; st=$(cat "$D/$n.state")
    echo "Name:           $n"; echo "State:          $st"; echo "Max memory:     4194304 KiB"
    if [ "$st" = running ]; then echo "Used memory:    2097152 KiB"; else echo "Used memory:    0 KiB"; fi
    echo "Autostart:      $(cat "$D/$n.auto" 2>/dev/null || echo disable)" ;;
  domifaddr) has; echo " vnet0  52:54:00:00:00:01  ipv4  198.51.100.70/24" ;;
  start) has; [ "$(cat "$D/$n.state")" = "shut off" ] || { echo "error: already active" >&2; exit 1; }; echo running > "$D/$n.state" ;;
  shutdown|destroy) has; echo "shut off" > "$D/$n.state" ;;
  reboot|reset) has ;;
  dumpxml) has; cat "$D/$n.xml" ;;
  domblklist) has; echo " Type   Device   Target   Source"; echo "------------------------------------"
    echo " file   disk     hdc      /mnt/user/domains/$n/vdisk1.img" ;;
  domblkinfo) has; echo "Capacity:       34359738368"; echo "Allocation:     1000" ;;
  define) nm=$(sed -n 's:.*<name>\(.*\)</name>.*:\1:p' "$1" | head -n 1); cp "$1" "$D/$nm.xml" ;;
  autostart) if [ "$1" = --disable ]; then echo disable > "$D/$2.auto"; else echo enable > "$D/$1.auto"; fi ;;
  domrename) has; mv "$D/$n.state" "$D/$2.state"; mv "$D/$n.xml" "$D/$2.xml" ;;
  *) echo "virsh: $cmd: not faked" >&2; exit 1 ;;
esac
"""


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="homelab-unraid-")
    ok = True
    try:
        work = os.path.join(tmp, "r")
        copy_repo(work)
        for name in ("local.env", "runtime.local.json", "header.local.toml", "access.local.json"):
            if os.path.exists(os.path.join(work, "config", name)):
                os.remove(os.path.join(work, "config", name))
        with open(os.path.join(work, "config", "runtime.local.json"), "w") as fh:
            fh.write(SYSTEM_RUNTIME)
        with open(os.path.join(work, "config", "local.env"), "w") as fh:
            fh.write("UNRAID_HOST=unraid-test\nUNRAID_STOP_TIMEOUT=6\n")
        state = os.path.join(tmp, "virsh")
        bin_dir = os.path.join(tmp, "bin")
        os.makedirs(bin_dir)
        for name, body in (("ssh", FAKE_SSH), ("virsh", FAKE_VIRSH.replace("__STATE__", state))):
            with open(os.path.join(bin_dir, name), "w") as fh:
                fh.write(body)
            os.chmod(os.path.join(bin_dir, name), 0o755)
        os.environ["PATH"] = bin_dir + os.pathsep + os.environ["PATH"]
        os.environ["HOME"] = tmp
        h9g = os.path.join(work, "h9g-dev")

        def reset():
            shutil.rmtree(state, ignore_errors=True)
            os.makedirs(state)
            for name, st, uuid in (("win", "running", "11111111-2222-3333-4444-555555555555"),
                                   ("deb", "shut off", "66666666-2222-3333-4444-555555555555")):
                with open(os.path.join(state, f"{name}.state"), "w") as fh:
                    fh.write(st + "\n")
                with open(os.path.join(state, f"{name}.xml"), "w") as fh:
                    fh.write(XML.replace("__NAME__", name).replace("__UUID__", uuid))
            open(os.path.join(state, "log"), "w").close()

        def changes():
            with open(os.path.join(state, "log")) as fh:
                return [l.strip() for l in fh if l.split()[1] in
                        ("start", "shutdown", "destroy", "reboot", "reset", "define", "autostart", "domrename")]

        def st(name):
            with open(os.path.join(state, f"{name}.state")) as fh:
                return fh.read().strip()

        def run(*args):
            return subprocess.run([h9g, "unraid", *args], cwd=work, capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=60)

        def book(*words):
            """The vms playbook by id, as the live view runs a hidden action."""
            code = ("import sys; from homelab_cli import _route_env, route, hosts as H\n"
                    "env = _route_env(); host = H.find(H.all_hosts(env.settings()), 'unraid')\n"
                    "s = route.host_playbooks(env.root, host)['vms']\n"
                    "sys.exit(env.run(s.id, ['--action'] + sys.argv[1:], host.settings(env.settings())))")
            return subprocess.run([sys.executable, "-c", code, *words], cwd=work, capture_output=True,
                                  text=True, stdin=subprocess.DEVNULL, timeout=60)

        def check(name, fn):
            nonlocal ok
            reset()
            try:
                fn()
                print(f"  ok    {name}")
            except AssertionError as exc:
                ok = False
                print(f"  FAIL  {name}: {exc}")

        def listing():
            r = run("guests", "-o", "name")
            assert r.returncode == 0 and {"win", "deb"} <= set(r.stdout.split()), r.stdout + r.stderr
            r = run("guests", "-o", "json")
            import json
            rows = {(g["kind"], g["id"]): g for g in json.loads(r.stdout)}
            assert rows[("vm", "win")]["status"] == "running" and rows[("vm", "deb")]["status"] == "stopped", rows
            assert rows[("vm", "win")]["addresses"] == ["198.51.100.70"] and rows[("vm", "deb")]["addresses"] == [], rows
            r = run("vm/win", "debug")                     # entered over ssh: its address, through the server
            assert r.returncode == 0, r.stdout + r.stderr
            r = run("vm/deb", "debug")                     # stopped: can't be entered
            assert r.returncode != 0 and "status is stopped, not running" in r.stderr, r.stdout + r.stderr
            r = run("vm/win", "info")
            assert r.returncode == 0 and "VM 'win'" in r.stdout and "is running" in r.stdout \
                and "198.51.100.70" in r.stdout, r.stdout + r.stderr

        def power():
            r = run("vm/win", "shutdown")                     # no --yes, no terminal: the plan only
            assert r.returncode == 1 and "virsh shutdown 'win'" in r.stdout and changes() == [], (r.stdout, changes())
            r = run("vm/win", "shutdown", "--yes")
            assert r.returncode == 0 and "is now stopped" in r.stdout and st("win") == "shut off", r.stdout + r.stderr
            r = run("vm/win", "shutdown", "--yes")            # already: nothing to change
            assert r.returncode == 0 and "already stopped" in r.stdout, r.stdout + r.stderr
            r = run("vm/win", "reboot", "--yes")              # stopped: refused
            assert r.returncode == 2 and "it is stopped" in r.stderr, r.stderr
            r = run("vm/win", "start", "--yes")
            assert r.returncode == 0 and "is now running" in r.stdout and st("win") == "running", r.stdout + r.stderr
            for verb, cmd in (("reboot", "virsh reboot win"), ("reset", "virsh reset win"),
                              ("stop", "virsh destroy win")):
                r = run("vm/win", verb, "--yes")
                assert r.returncode == 0 and changes()[-1] == cmd, (verb, r.stdout, r.stderr, changes())
            assert st("win") == "shut off"

        def edit():
            r = book("values", "--h9g-target", "win")                   # the hidden action edit's form starts from
            assert r.returncode == 0, r.stdout + r.stderr
            for row in ("value\tvcpus\t2", "value\tmemory\t4g", "value\tautostart\tno",
                        "value\tnic\tbridge=br0,mac=52:54:00:00:00:01,model=virtio-net", "value\tresize\thdc=32g"):
                assert row in r.stdout.replace("::h9g kv\t", "value\t"), (row, r.stdout)
            r = run("vm/win", "edit", "--vcpus", "4", "--autostart", "yes")
            assert r.returncode == 1 and "virsh define" in r.stdout and "virsh autostart" in r.stdout \
                and changes() == [], (r.stdout, changes())
            r = run("vm/win", "edit", "--vcpus", "4", "--autostart", "yes", "--yes")
            assert r.returncode == 0 and "edited" in r.stdout, r.stdout + r.stderr
            assert any(c.startswith("virsh define") for c in changes()), changes()
            assert "virsh autostart win" in changes(), changes()
            with open(os.path.join(state, "win.xml")) as fh:
                xml = fh.read()
            assert ">4</vcpu>" in xml and "cores='4'" in xml.replace('"', "'"), xml     # its topology follows
            assert "next starts" in r.stdout or "then-restart" in r.stdout, r.stdout    # running: waits for a start
            r = run("vm/win", "edit", "--vcpus", "4", "--yes")
            assert r.returncode == 0 and "Nothing to change" in r.stdout, r.stdout + r.stderr
            r = run("vm/win", "edit", "--name", "win2", "--yes")          # running: can't be renamed
            assert r.returncode == 2 and "shut it down first" in r.stderr, r.stderr
            r = run("vm/deb", "edit", "--name", "deb2", "--yes")
            assert r.returncode == 0 and "virsh domrename deb deb2" in changes(), r.stdout + r.stderr + str(changes())

        def refused():
            r = run("vm/nope", "info")
            assert r.returncode != 0 and "no VM named 'nope'" in r.stderr, r.stdout + r.stderr
            r = run("vm/win", "update", "--yes")                         # VMs have no image
            assert r.returncode == 2 and "have no 'update'" in r.stderr, r.stderr
            r = run("vm/win", "logs")
            assert r.returncode == 2, r.stdout + r.stderr
            assert changes() == [], changes()

        check("list", listing)
        check("power", power)
        check("edit", edit)
        check("refused", refused)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("UNRAID-OK" if ok else "UNRAID-FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
