#!/usr/bin/env python3
"""Tests the plans behind edit actions (docs/STANDARD.md §7.8) on their own:
no host, no docker. It covers what the other tests can't reach without a
real Unraid or libvirt host: the Unraid template path (the docker pack's
lib/dkedit.py) and the libvirt VM path (the unraid pack's lib/vmedit.py),
both built on h9g's lib/edit.py. The packs come from a repo copy at their
committed HEAD; a missing pack's checks are skipped, saying so. Every
script it writes must pass `sh -n`.

Usage: tests/edit.py
"""

import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from repo_copy import copy_repo  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
MODULES = {"container": ("docker", "dkedit.py"), "network": ("docker", "dkedit.py"),   # kind -> its pack's module
           "volume": ("docker", "dkedit.py"), "image": ("docker", "dkedit.py"), "libvirt": ("unraid", "vmedit.py")}

INSPECT = [{
    "Id": "0123456789abcdef", "Name": "/plex", "State": {"Running": True},
    "Config": {"Image": "example/plex:latest", "Cmd": None, "Entrypoint": ["/init"], "Hostname": "0123456789ab",
               "Env": ["TZ=UTC", "MODE=server", "PATH=/usr/bin"], "Labels": {"net.unraid.docker.managed": "dockerman"},
               "ExposedPorts": {"32400/tcp": {}}, "User": ""},
    "HostConfig": {"RestartPolicy": {"Name": "unless-stopped"}, "NetworkMode": "bridge", "Memory": 0,
                   "NanoCpus": 0, "PortBindings": {"32400/tcp": [{"HostIp": "", "HostPort": "32400"}]},
                   "Binds": ["/mnt/user/media:/media:ro"], "LogConfig": {"Type": "json-file", "Config": {}}},
    "NetworkSettings": {"Networks": {"bridge": {"IPAMConfig": None, "Aliases": None}}},
    "Mounts": [{"Type": "bind", "Source": "/mnt/user/media", "Destination": "/media", "RW": False}],
}]
IMAGE = [{"Config": {"Env": ["PATH=/usr/bin"], "Entrypoint": ["/init"], "Cmd": None, "Labels": {}}}]
TEMPLATE = """<?xml version="1.0"?>
<Container version="2">
  <Name>plex</Name>
  <Repository>example/plex:latest</Repository>
  <Network>bridge</Network>
  <Privileged>false</Privileged>
  <ExtraParams></ExtraParams>
  <Config Name="Port" Target="32400" Default="32400" Mode="tcp" Type="Port" Display="always">32400</Config>
  <Config Name="Media" Target="/media" Default="" Mode="ro" Type="Path" Display="always">/mnt/user/media</Config>
  <Config Name="Mode" Target="MODE" Default="" Mode="" Type="Variable" Display="always">server</Config>
</Container>
"""

DOMAIN = """<domain type='kvm'>
  <name>win</name>
  <uuid>5b6e8d3e-0000-4000-8000-000000000001</uuid>
  <memory unit='KiB'>4194304</memory>
  <currentMemory unit='KiB'>4194304</currentMemory>
  <vcpu placement='static'>4</vcpu>
  <cpu mode='host-passthrough'><topology sockets='1' dies='1' cores='2' threads='2'/></cpu>
  <devices>
    <disk type='file' device='disk'><source file='/mnt/user/domains/win/vdisk1.img'/><target dev='hdc' bus='virtio'/></disk>
    <interface type='bridge'><mac address='52:54:00:00:00:01'/><source bridge='br0'/><model type='virtio-net'/></interface>
  </devices>
</domain>
"""
DISKS = f"hdc\t/mnt/user/domains/win/vdisk1.img\t{30 * 1024 ** 3}\n"


class Run:
    def __init__(self, tmp, work):
        self.tmp, self.work = tmp, work

    def module(self, kind):
        pack, name = MODULES[kind]
        path = os.path.join(self.work, "packs", pack, "lib", name)
        return path if os.path.exists(path) else ""

    def file(self, name, text):
        path = os.path.join(self.tmp, name)
        with open(path, "w") as fh:
            fh.write(text)
        return path

    def __call__(self, mode, kind, want=(), **opts):
        lines = [f"{k}\t{v}" for k, v in want]
        args = [sys.executable, self.module(kind), mode, kind, "--want", self.file("want", "\n".join(lines) + "\n"),
                "--script", os.path.join(self.tmp, "script.sh")]
        for k, v in opts.items():
            args += [f"--{k.replace('_', '-')}"] + ([] if v is True else [v])
        open(os.path.join(self.tmp, "script.sh"), "w").close()
        r = subprocess.run(args, capture_output=True, text=True, env=dict(os.environ, HOMELAB_LIB=os.path.join(self.work, "lib")))
        with open(os.path.join(self.tmp, "script.sh")) as fh:
            r.script = fh.read()
        if r.script:
            sh = subprocess.run(["sh", "-n", os.path.join(self.tmp, "script.sh")], capture_output=True, text=True)
            assert sh.returncode == 0, f"the script doesn't parse: {sh.stderr}\n{r.script}"
        return r


def main():
    ok = True
    with tempfile.TemporaryDirectory(prefix="homelab-edit-") as tmp:
        copy_repo(os.path.join(tmp, "r"))
        run = Run(tmp, os.path.join(tmp, "r"))
        ct = dict(inspect=run.file("inspect.json", json.dumps(INSPECT)), image=run.file("image.json", json.dumps(IMAGE)),
                  template=run.file("my-plex.xml", TEMPLATE))
        vm = dict(xml=run.file("dom.xml", DOMAIN), disks=run.file("disks", DISKS), autostart="no")

        def check(name, fn):
            nonlocal ok
            try:
                fn()
                print(f"  ok    {name}")
            except AssertionError as exc:
                ok = False
                print(f"  FAIL  {name}: {exc}")

        def template_values():
            r = run("values", "container", **ct)
            rows = [l.split("\t") for l in r.stdout.splitlines()]
            assert r.returncode == 0, r.stderr
            assert ["value", "publish", "32400:32400"] in rows and ["value", "mount", "/mnt/user/media:/media:ro"] in rows \
                and ["value", "env", "MODE=server"] in rows and ["value", "env", "TZ=UTC"] not in rows and ["value", "restart", "unless-stopped"] in rows, r.stdout
            assert any("Unraid web UI" in l for l in r.stdout.splitlines()), r.stdout

        def template_recreate():
            r = run("plan", "container", [("env", "MODE=client"), ("env", "PUID=99"),
                                          ("publish", "32401:32400"), ("mount", "/mnt/user/media:/media:ro")], **ct)
            assert r.returncode == 0, r.stderr
            assert "docker create" in r.script and "my-plex.xml" in r.script, r.script
            assert 'Target="MODE"' in r.script and ">client</Config>" in r.script and ">server<" not in r.script, r.script
            assert 'Target="PUID"' in r.script and ">32401</Config>" in r.script, r.script
            assert "my-plex.xml.homelab-bak" in r.script, r.script

        def template_rename():
            r = run("plan", "container", [("name", "plex2")], **ct)
            assert r.returncode == 0 and "docker rename plex plex2" in r.stdout, r.stdout + r.stderr
            assert "<Name>plex2</Name>" in r.script and "my-plex2.xml" in r.script and "unraid-autostart" in r.script, r.script

        def template_extra():
            r = run("plan", "container", [("cap-add", "NET_ADMIN"), ("memory", "2g")], **ct)
            assert r.returncode == 0, r.stderr
            assert "--cap-add=NET_ADMIN" in r.script and "--memory=2g" in r.script, r.script

        def template_refused():
            r = run("plan", "container", [("mount", "")], **ct)
            assert r.returncode == 2 and "--drop" in r.stderr, r.stderr
            r = run("plan", "container", [("restart", "sometimes")], **ct)
            assert r.returncode == 2 and "--restart" in r.stderr, r.stderr
            r = run("plan", "container", [("ports", "1:1")], **ct)
            assert r.returncode == 2 and "--ports" in r.stderr, r.stderr
            r = run("plan", "container", [("restart", "unless-stopped")], **ct)
            assert r.returncode == 3, r.stdout + r.stderr

        def vm_values():
            r = run("values", "libvirt", **vm)
            rows = [l.split("\t") for l in r.stdout.splitlines()]
            assert ["value", "name", "win"] in rows and ["value", "vcpus", "4"] in rows \
                and ["value", "memory", "4g"] in rows and ["value", "resize", "hdc=30g"] in rows \
                and ["value", "nic", "bridge=br0,mac=52:54:00:00:00:01,model=virtio-net"] in rows \
                and ["option", "then-restart"] in rows, r.stdout + r.stderr

        def vm_running():
            r = run("plan", "libvirt", [("memory", "8g"), ("vcpus", "8")], state="running", **vm)
            assert r.returncode == 0 and "virsh define" in r.stdout, r.stdout + r.stderr
            assert "<memory unit=\"KiB\">8388608</memory>" in r.script and "cores=\"4\"" in r.script, r.script
            assert "echo PENDING" in r.script and "mktemp" in r.script and "/tmp/homelab" not in r.script, r.script
            for want, flag in (([("name", "w2")], "--name"), ([("resize", "hdc=40g")], "--resize"),
                               ([("vcpus", "3")], "--vcpus"), ([("nic", "bridge=br0;reboot")], "--nic")):
                r = run("plan", "libvirt", want, state="running", **vm)
                assert r.returncode == 2 and flag in r.stderr, (want, r.stderr)

        def vm_off():
            r = run("plan", "libvirt", [("name", "win2"), ("resize", "hdc=40g"), ("autostart", "yes"),
                                        ("nic", "bridge=br0,mac=52:54:00:00:00:01,model=virtio-net"),
                                        ("nic", "bridge=br1")], state="shut off", **vm)
            assert r.returncode == 0, r.stderr
            assert "qemu-img resize /mnt/user/domains/win/vdisk1.img 42949672960" in r.script, r.script
            assert "virsh domrename win win2" in r.script and "virsh autostart win" in r.script, r.script
            assert "<source bridge=\"br1\"" in r.script and "PENDING" not in r.script, r.script
            r = run("plan", "libvirt", [("resize", "hdc=20g")], state="shut off", **vm)
            assert r.returncode == 2 and "only grow" in r.stderr, r.stderr
            r = run("plan", "libvirt", [("memory", "4g")], state="shut off", **vm)
            assert r.returncode == 3, r.stdout + r.stderr

        print("[docker pack: dkedit.py, Unraid templates]")
        if run.module("container"):
            check("template-values", template_values)
            check("template-recreate", template_recreate)
            check("template-rename", template_rename)
            check("template-extra", template_extra)
            check("template-refused", template_refused)
        else:
            print("  skip  no docker pack (tests/fetch_packs.py, or H9G_TEST_PACKS)")
        print("[unraid pack: vmedit.py, libvirt VMs]")
        if run.module("libvirt"):
            check("vm-values", vm_values)
            check("vm-running", vm_running)
            check("vm-off", vm_off)
        else:
            print("  skip  no unraid pack (tests/fetch_packs.py, or H9G_TEST_PACKS)")
    print("EDIT-OK" if ok else "EDIT-FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
