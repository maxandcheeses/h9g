#!/usr/bin/env python3
"""Tests the docker page (guests, networks, volumes, images, stack, container,
debug), Unraid's use of it, and the live view's Docker views against the local Docker
engine: a stand-in `ssh` runs the remote commands here. It only touches
resources it creates (named hlt-<pid>-...) and removes them afterwards;
prune and pull run only without --yes (shown, declined). Skipped when docker isn't available.

Usage: tests/docker_cli.py   (DOCKER_ONLY=<check> runs one check)
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from repo_copy import SYSTEM_RUNTIME, copy_repo  # noqa: E402
from hosts_cli import Screen  # noqa: E402
from interrupts import Term  # noqa: E402
from proxmox_guests import FAKE_SSH  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
IMAGE = "alpine:3.20"
P = f"hlt-{os.getpid()}"
NET, NET2, WEB, VOL = f"{P}-net", f"{P}-net2", f"{P}-web", f"{P}-vol"
STACK = f"{P}-stack"
CSTACK = f"{P}-cs"                      # made by docker/compose create
TOKEN = "eyJhIjoiZmFrZS10ZXN0LXRva2VuIn0" + "A" * 40    # a made-up tunnel token
CVOL, NE, NEC, VE, VEC = f"{P}-cvol", f"{P}-ne", f"{P}-ne-c", f"{P}-ve", f"{P}-ve-c"


# A pull Docker Hub refused for its rate limit: the check is skipped, not failed.
RATE_LIMITED = re.compile(r"429 Too Many Requests|toomanyrequests")


def docker(*args, check=True):
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check)


def cleanup(stacks_dir):
    compose = os.path.join(stacks_dir, STACK, "compose.yaml")
    if os.path.exists(compose):
        subprocess.run(["docker", "compose", "-p", STACK, "-f", compose, "down", "--remove-orphans"],
                       capture_output=True)
    cs = os.path.join(stacks_dir, CSTACK)
    if os.path.isdir(cs):
        subprocess.run(["docker", "compose", "-p", CSTACK, "down", "--remove-orphans"], cwd=cs, capture_output=True)
    cts = os.path.join(os.path.dirname(stacks_dir), "ct-stacks", f"{P}-ct")
    if os.path.isdir(cts):
        subprocess.run(["docker", "compose", "-p", f"{P}-ct", "down", "--remove-orphans"], cwd=cts, capture_output=True)
    for name in (WEB, f"{WEB}2", f"{WEB}-homelab-old", f"{WEB}-homelab-new", NEC, VEC, f"{VEC}-homelab-old"):
        docker("rm", "-f", name, check=False)
    for net in (NET, NET2, f"{P}-dry", f"{P}-ui", NE, f"{NE}2", f"{NE}3"):
        docker("network", "rm", net, check=False)
    for vol in (VOL, CVOL, VE, f"{VE}2", f"{VE}-homelab-old"):
        docker("volume", "rm", vol, check=False)
    docker("rmi", f"{P}/img:a", check=False)


def main():
    if shutil.which("docker") is None or docker("version", check=False).returncode != 0:
        print("docker not available: skipped")
        print("DOCKER-OK")
        return
    if docker("image", "inspect", IMAGE, check=False).returncode != 0:
        docker("pull", IMAGE)
    tmp = tempfile.mkdtemp(prefix="homelab-docker-")
    stacks = os.path.join(tmp, "stacks")
    ct_stacks = os.path.join(tmp, "ct-stacks")          # "inside" container 103
    ok = True
    only = os.environ.get("DOCKER_ONLY", "")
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
            # Platform-wide stacks folders: the docker pack can't see per-host ones.
            fh.write(f"DOCKER_LAB_HOST=docker-test\nDOCKER_STACKS_DIR={stacks}\n"
                     "UNRAID_BOX_HOST=unraid-test\n"
                     f"PVE_LAB_HOST=pve-test\nPVE_CT_STACKS_DIR={ct_stacks}\n")
        bin_dir = os.path.join(tmp, "bin")
        os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, "ssh"), "w") as fh:
            fh.write(FAKE_SSH)
        os.chmod(os.path.join(bin_dir, "ssh"), 0o755)
        pct_log = os.path.join(tmp, "pct.log")
        with open(os.path.join(bin_dir, "pct"), "w") as fh:   # container 103 runs; exec runs here
            fh.write(f'#!/bin/sh\necho "$*" >> {pct_log}\ncase "$1" in\n'
                     '  status) case "$2" in 103) echo "status: running" ;; 104) echo "status: stopped" ;;'
                     ' *) echo "Configuration file does not exist" >&2; exit 2 ;; esac ;;\n'
                     '  list) echo "VMID Status Lock Name"; echo "103 running ct103"; echo "104 stopped ct104" ;;\n'
                     '  exec) [ "$2" = 103 ] || exit 1; shift 2; [ "$1" = -- ] && shift; exec "$@" ;;\n'
                     '  *) exit 1 ;;\nesac\n')
        os.chmod(os.path.join(bin_dir, "pct"), 0o755)
        os.environ["PATH"] = bin_dir + os.pathsep + os.environ["PATH"]
        os.environ["H9G_HISTORY"] = ""          # the live view's : history in memory only
        os.makedirs(os.path.join(stacks, STACK))
        compose = os.path.join(stacks, STACK, "compose.yaml")
        with open(compose, "w") as fh:
            fh.write(f"services:\n  app:\n    image: {IMAGE}\n    command: sleep 300\n")
        hl = os.path.join(work, "h9g-dev")

        def run(*args):
            return subprocess.run([hl, *args], cwd=work, capture_output=True, text=True, stdin=subprocess.DEVNULL)

        def check(name, fn):
            nonlocal ok
            if only and name not in only.split(","):
                return
            try:
                fn()
                print(f"  ok    {name}")
            except (AssertionError, subprocess.CalledProcessError) as exc:
                text = f"{exc} {getattr(exc, 'stderr', '') or ''}"
                if RATE_LIMITED.search(text):                  # Docker Hub's pull limit, not h9g
                    print(f"  skip  {name}: Docker Hub rate limit (429)")
                    return
                if isinstance(exc, subprocess.CalledProcessError):
                    raise
                ok = False
                print(f"  FAIL  {name}: {exc}")

        def hosts():
            data = {h["name"]: h for h in json.loads(run("hosts", "-o", "json").stdout)}
            assert data["docker-lab"]["platform"] == "docker", data
            assert data["unraid-box"]["platform"] == "unraid", data
            sys.path.insert(0, work)
            from homelab_cli import hosts as HH
            assert HH.all_hosts({"DOCKER_HOST": "unix:///var/run/docker.sock"}) == [], "DOCKER_HOST is docker's"
            r = run("docker-lab", "help")
            for word in ("networks", "volumes", "images", "compose", "debug", "NAME"):
                assert word in r.stdout, (word, r.stdout)
            r = run("unraid-box", "help")                       # Unraid gets the docker page too
            assert "networks" in r.stdout and "stack" in r.stdout and "Unraid server" in r.stdout, r.stdout
            # A host's own packs (<PREFIX>_PACKS): Unraid without the docker pack; a Linux host with it.
            r = run("hosts", "edit", "unraid-box", "--packs", "unraid", "--yes")
            assert r.returncode == 0 and "UNRAID_BOX_PACKS" in r.stdout, r.stdout + r.stderr
            r = run("unraid-box", "help")
            assert "networks" not in r.stdout and "compose" not in r.stdout and "array" in r.stdout, r.stdout
            r = run("hosts", "edit", "unraid-box", "--packs", "auto", "--yes")   # the platform's again: removed
            assert r.returncode == 0 and "UNRAID_BOX_PACKS" not in open(os.path.join(work, "config", "local.env")).read(), r.stdout + r.stderr
            assert "networks" in run("unraid-box", "help").stdout
            r = run("hosts", "add", "lin", "--platform", "linux", "--address", "192.0.2.9", "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            try:
                assert "compose" not in run("lin", "help").stdout, "docker on a plain Linux host"
                r = run("hosts", "edit", "lin", "--packs", "docker", "--yes")
                assert r.returncode == 0 and "LIN_PACKS: (unset) -> docker" in r.stdout, r.stdout + r.stderr
                r = run("lin", "help")
                assert "compose" in r.stdout and "networks" in r.stdout and "debug" in r.stdout, r.stdout
                r = run("hosts", "edit", "lin", "--packs", "nosuch", "--yes")
                assert r.returncode == 2 and "no usable pack nosuch" in r.stderr, r.stderr
            finally:
                run("hosts", "rm", "lin", "--purge", "--yes")
            pve = next(h for h in HH.all_hosts({"PVE_LAB_HOST": "pve-test", "PVE_LAB_PACKS": "proxmox"})
                       if h.name == "pve-lab")
            from homelab_cli import route as RR
            assert "compose" in RR.guest_playbooks(work, pve, "ct"), "a host's packs took its CTs' docker away"
            pve = next(h for h in HH.all_hosts({"PVE_LAB_HOST": "pve-test", "PVE_LAB_PACKS": "proxmox,docker"})
                       if h.name == "pve-lab")
            assert "compose" in RR.listed_playbooks(work, pve) and "compose" in RR.guest_playbooks(work, pve, "ct")

        def networks():
            r = run("docker-lab", "networks", "create", "--name", NET, "--subnet", "198.51.100.0/24",
                    "--gateway", "198.51.100.1")
            assert r.returncode == 1 and "Nothing changed" in r.stderr, r.stdout + r.stderr   # unattended, no --yes
            assert "docker network create --driver bridge --subnet 198.51.100.0/24" in r.stdout, r.stdout
            assert docker("network", "inspect", NET, check=False).returncode != 0, "created it without --yes"
            r = run("docker-lab", "networks", "create", "--name", NET, "--subnet", "198.51.100.0/24",
                    "--gateway", "198.51.100.1", "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            docker("run", "-d", "--name", WEB, "--network", NET, "--ip", "198.51.100.10", IMAGE, "sleep", "300")
            r = run("docker-lab", "networks")                    # list is the default: rows
            row = next((l for l in r.stdout.splitlines() if l.startswith(f"::h9g row\t{NET}\t")), "")
            assert "198.51.100.0/24" in row and WEB in row, r.stdout
            r = run("docker-lab", "networks", "inspect", NET)   # the row as a word
            assert "198.51.100.10" in r.stdout and "via 198.51.100.1" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", "networks", "inspect", f"network/{NET}")
            assert "198.51.100.10" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", "networks", "rm", NET, "--yes")
            assert r.returncode == 2 and "in use" in r.stderr, r.stdout + r.stderr
            r = run("docker-lab", "networks", "rm", "bridge", "--yes")
            assert r.returncode == 2 and "Docker's own" in r.stderr, r.stderr
            r = run("docker-lab", "networks", "create", "--name", "bad;name", "--yes")
            assert r.returncode == 2 and "--name" in r.stderr, r.stderr
            r = run("docker-lab", "networks", "create", "--name", NET2, "--subnet", "nope", "--yes")
            assert r.returncode == 2 and "--subnet" in r.stderr, r.stderr
            r = run("docker-lab", "networks", "create", "--name", NET2, "--driver", "macvlan", "--yes")
            assert r.returncode == 2 and "--parent" in r.stderr, r.stderr

        def guests():
            r = run("docker-lab", "guests", "-o", "wide")
            line = next((l for l in r.stdout.splitlines() if l.startswith(WEB)), "")
            assert "198.51.100.10" in line and "running" in line and "IP" in r.stdout.splitlines()[0], r.stdout
            assert re.search(r"\s\d+(\.\d+)?%\s+[\d.]+[KMG]/[\d.]+[MGT]\s", line), line    # CPU and MEM from docker stats
            data = json.loads(run("docker-lab", "guests", "-o", "json").stdout)
            web = next(g for g in data if g["id"] == WEB)
            assert web["addresses"] == ["198.51.100.10"] and web["kind"] == "docker", web
            r = run("docker-lab", f"docker/{WEB}", "info")                  # guest verb -> describe
            assert "198.51.100.10/24 via 198.51.100.1" in r.stdout and "Ports:" in r.stdout, r.stdout
            r = run("docker-lab", f"docker/{WEB}", "reboot")                # no --yes: the plan, declined
            assert r.returncode == 1 and f"docker restart -t 120 '{WEB}'" in r.stdout \
                and "Nothing changed" in r.stdout + r.stderr, r.stdout + r.stderr
            r = run("docker-lab", f"docker/{WEB}", "start", "--yes")        # already running: nothing to do
            assert r.returncode == 0 and "already running" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", f"docker/{WEB}", "shutdown", "--yes", "--timeout", "1")
            assert r.returncode == 0 and "is now stopped" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", f"docker/{WEB}", "start", "--yes")
            assert r.returncode == 0 and "is now running" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", WEB, "info")                  # a bare name is a command or nothing
            assert r.returncode == 2 and f"is a guest, not a command: h9g docker-lab docker/{WEB} info" in r.stderr, r.stderr
            r = run("docker-lab", f"vm/{WEB}", "info")
            assert r.returncode == 2 and "no 'vm' guests" in r.stderr, r.stderr
            r = run("unraid-box", f"vm/{WEB}", "info")          # Unraid has VMs; this is a container
            assert r.returncode != 0 and "198.51.100.10" not in r.stdout, r.stdout + r.stderr
            r = run("unraid-box", "guests", "-o", "name")       # Unraid lists the same containers
            assert WEB in r.stdout.split(), r.stdout + r.stderr

        def book(host, name, *words):
            """A host's playbook by its id, as the live view runs it (containers is hidden)."""
            code = ("import sys; from homelab_cli import _route_env, route, hosts as H\n"
                    "env = _route_env(); host = H.find(H.all_hosts(env.settings()), sys.argv[1])\n"
                    "s = route.host_playbooks(env.root, host)[sys.argv[2]]\n"
                    "sys.exit(env.run(s.id, ['--action'] + sys.argv[3:], host.settings(env.settings())))")
            return subprocess.run([sys.executable, "-c", code, host, name, *words], cwd=work, capture_output=True,
                                  text=True, stdin=subprocess.DEVNULL)

        def container():
            g = f"docker/{WEB}"
            r = run("docker-lab", g)                                       # info is the default
            assert "198.51.100.10" in r.stdout, r.stdout
            r = run("docker-lab", g, "edit", "--restart", "unless-stopped", "--memory", "64m", "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            info = docker("inspect", "-f", "{{.HostConfig.RestartPolicy.Name}} {{.HostConfig.Memory}}", WEB).stdout.split()
            assert info == ["unless-stopped", str(64 * 1024 * 1024)], info
            r = run("docker-lab", g, "edit", "--memory", "lots", "--yes")
            assert r.returncode == 2 and "--memory" in r.stderr, r.stderr          # the input's pattern
            r = book("docker-lab", "containers", "values", "--h9g-target", WEB)    # what edit starts from
            assert f"::h9g kv\tname\t{WEB}" in r.stdout and "::h9g kv\trestart\tunless-stopped" in r.stdout \
                and "::h9g kv\tmemory\t64m" in r.stdout and "::h9g kv\tcpus\t" in r.stdout \
                and f"::h9g kv\tnet\t{NET}:198.51.100.10" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", g, "edit", "--name", WEB, "--restart", "unless-stopped",
                    "--memory", "65536k", "--yes")                                 # the same values: no change
            assert r.returncode == 0 and "Nothing to change" in r.stdout + r.stderr, r.stdout
            r = run("docker-lab", g, "edit", "--restart", "unless-stopped", "--cpus", "0.5",
                    "--memory", "64m")                                             # only what differs, in place
            assert r.returncode == 1 and f"docker update --cpus 0.5 {WEB}" in r.stdout and "rename" not in r.stdout \
                and "docker create" not in r.stdout, r.stdout
            r = run("docker-lab", g, "edit", "--memory", "1.5x", "--yes")
            assert r.returncode == 2 and "--memory" in r.stderr, r.stderr
            r = run("docker-lab", g, "edit", "--env", "BAD", "--yes")
            assert r.returncode == 2 and "KEY=VALUE" in r.stderr, r.stderr
            r = run("docker-lab", g, "edit", "--name", f"{WEB}2", "--restart", "always", "--yes")
            assert r.returncode == 0 and "In place" in r.stdout, r.stdout + r.stderr
            info = docker("inspect", "-f", "{{.HostConfig.RestartPolicy.Name}}", f"{WEB}2").stdout.split()
            assert info == ["always"], info
            run("docker-lab", f"docker/{WEB}2", "edit", "--name", WEB, "--restart", "unless-stopped", "--yes")
            assert docker("inspect", WEB, check=False).returncode == 0
            # a re-create: environment, ports, labels, a mount; the rest is carried over
            r = run("docker-lab", g, "edit", "--env", "A=1", "--env", "B=two words; $(no)",
                    "--publish", "127.0.0.1:18555:80", "--label", "hlt=yes", "--mount", f"{CVOL}:/data", "--yes")
            assert r.returncode == 0 and "Re-create" in r.stdout, r.stdout + r.stderr
            got = json.loads(docker("inspect", WEB).stdout)[0]
            assert "A=1" in got["Config"]["Env"] and "B=two words; $(no)" in got["Config"]["Env"], got["Config"]["Env"]
            assert got["HostConfig"]["PortBindings"]["80/tcp"][0]["HostPort"] == "18555"
            assert got["Config"]["Labels"]["hlt"] == "yes" and got["HostConfig"]["RestartPolicy"]["Name"] == "unless-stopped"
            assert got["HostConfig"]["Memory"] == 64 * 1024 * 1024 and got["Config"]["Cmd"] == ["sleep", "300"]
            assert got["NetworkSettings"]["Networks"][NET]["IPAMConfig"]["IPv4Address"] == "198.51.100.10"
            kept = docker("inspect", "-f", "{{.State.Status}} {{.HostConfig.RestartPolicy.Name}}", f"{WEB}-homelab-old").stdout.split()
            assert kept[1] == "no" and kept[0] != "running", kept
            r = run("docker-lab", g, "edit", "--mount", "", "--yes")      # dropping a mount
            assert r.returncode == 2 and "--drop" in r.stderr, r.stderr
            r = run("docker-lab", g, "rollback")                          # no --yes: the plan, declined
            assert r.returncode == 1 and f"docker rename {WEB}-homelab-old {WEB}" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", g, "rollback", "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            got = json.loads(docker("inspect", WEB).stdout)[0]
            assert "A=1" not in got["Config"]["Env"] and not got["HostConfig"]["PortBindings"], got["Config"]["Env"]
            r = run("docker-lab", g, "edit", "--restart", "no")                 # the guest verb, no --yes
            assert r.returncode == 1 and f"docker update --restart no {WEB}" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", g, "edit", "--vcpus", "2", "--yes")           # a VM field on a container
            assert r.returncode == 2 and "--vcpus" in r.stderr, r.stderr         # not one of its inputs
            docker("rm", "-f", f"{WEB}-homelab-old")
            r = run("docker-lab", g, "rollback", "--yes")                        # nothing kept: refused
            assert r.returncode == 2 and "homelab-old" in r.stderr, r.stderr
            run("docker-lab", "networks", "create", "--name", NET2, "--yes")
            r = run("docker-lab", "networks", "connect", NET2, "--container", WEB, "--yes")
            assert r.returncode == 0 and NET2 in docker("inspect", "-f", "{{json .NetworkSettings.Networks}}", WEB).stdout
            r = run("docker-lab", "networks", "disconnect", NET2, "--container", WEB, "--yes")
            assert r.returncode == 0 and NET2 not in docker("inspect", "-f", "{{json .NetworkSettings.Networks}}", WEB).stdout
            r = run("docker-lab", "docker/nosuch", "info")
            assert r.returncode == 2 and "no container 'nosuch'" in r.stderr, r.stdout + r.stderr
            r = run("docker-lab", g, "stop", "--yes")                             # stop is the hard one: kill
            assert r.returncode == 0 and "is now stopped" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", g, "reboot", "--yes")                           # stopped: refused
            assert r.returncode == 2 and "it is stopped" in r.stderr, r.stderr
            r = run("docker-lab", g, "reset", "--yes")                            # kill (it is stopped)... start
            assert r.returncode == 2, r.stdout + r.stderr
            r = run("docker-lab", g, "start", "--yes")
            assert r.returncode == 0 and "is now running" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", g, "reboot", "--force", "--timeout", "1", "--yes")   # a clean stop, then start
            assert r.returncode == 0 and "is now running" in r.stdout and "docker stop -t 1" in r.stdout, r.stdout + r.stderr

        def resources_edit():
            """networks / volumes / images edit: re-created networks keep their
            containers and fixed addresses; volumes keep their data."""
            run("docker-lab", "networks", "create", "--name", NE, "--subnet", "192.0.2.0/24", "--yes")
            docker("run", "-d", "--name", NEC, "--network", NE, "--ip", "192.0.2.5", IMAGE, "sleep", "600")
            r = run("docker-lab", "networks", "values", NE)
            assert "::h9g kv\tsubnet\t192.0.2.0/24" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", "networks", "edit", NE, "--subnet", "192.0.2.128/25", "--yes")
            assert r.returncode == 2 and "--drop" in r.stderr, r.stdout + r.stderr
            r = run("docker-lab", "networks", "edit", NE, "--name", f"{NE}2", "--yes")      # NEC's main network
            assert r.returncode == 2 and "main network" in r.stderr, r.stderr
            r = run("docker-lab", "networks", "edit", NE, "--label", "hlt=1", "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            got = json.loads(docker("network", "inspect", NE).stdout)[0]
            assert got["Labels"] == {"hlt": "1"} and got["IPAM"]["Config"][0]["Subnet"] == "192.0.2.0/24", got
            ip = docker("inspect", "-f", f'{{{{(index .NetworkSettings.Networks "{NE}").IPAddress}}}}', NEC).stdout.strip()
            assert ip == "192.0.2.5", ip
            r = run("docker-lab", "networks", "edit", NE, "--label", "hlt=1", "--yes")
            assert r.returncode == 0 and "Nothing to change" in r.stdout, r.stdout + r.stderr
            run("docker-lab", "networks", "create", "--name", f"{NE}2", "--yes")    # a network that isn't main: renamed
            docker("network", "connect", f"{NE}2", NEC)
            r = run("docker-lab", "networks", "edit", f"{NE}2", "--name", f"{NE}3")
            assert r.returncode == 1 and f"docker network connect {NE}3 {NEC}" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", "networks", "edit", "bridge", "--label", "x=1", "--yes")
            assert r.returncode == 2 and "Docker's own" in r.stderr, r.stderr
            # volumes: same name (a copy kept), then a new name
            run("docker-lab", "volumes", "create", "--name", VE, "--yes")
            docker("run", "-d", "--name", VEC, "-v", f"{VE}:/data", IMAGE, "sh", "-c", "echo hi > /data/f; sleep 600")
            time.sleep(1)
            r = run("docker-lab", "volumes", "edit", VE, "--label", "hlt=1", "--copy-image", IMAGE, "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            assert docker("volume", "inspect", "-f", "{{.Labels}}", VE).stdout.strip() == "map[hlt:1]"
            assert docker("volume", "inspect", f"{VE}-homelab-old", check=False).returncode == 0
            assert docker("exec", VEC, "cat", "/data/f").stdout.strip() == "hi"
            r = run("docker-lab", "volumes", "edit", VE, "--name", f"{VE}2", "--copy-image", IMAGE, "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            mounts = docker("inspect", "-f", "{{range .Mounts}}{{.Name}} {{end}}", VEC).stdout.split()
            assert mounts == [f"{VE}2"] and docker("exec", VEC, "cat", "/data/f").stdout.strip() == "hi", mounts
            # images: tags only, every existing tag kept unless left out
            tags = json.loads(docker("image", "inspect", IMAGE).stdout)[0]["RepoTags"]
            r = run("docker-lab", "images", "values", IMAGE)
            assert all(f"::h9g kv\ttag\t{x}" in r.stdout for x in tags), r.stdout + r.stderr
            args = sum((["--tag", x] for x in tags), [])
            r = run("docker-lab", "images", "edit", IMAGE, *args, "--tag", f"{P}/img:a", "--yes")
            assert r.returncode == 0 and docker("image", "inspect", f"{P}/img:a", check=False).returncode == 0, r.stdout + r.stderr
            r = run("docker-lab", "images", "edit", IMAGE, *args, "--yes")
            assert r.returncode == 0 and docker("image", "inspect", f"{P}/img:a", check=False).returncode != 0, r.stdout + r.stderr
            r = run("docker-lab", "images", "edit", IMAGE, "--tag", "", "--yes")
            assert r.returncode == 2 and "keeps at least one tag" in r.stderr, r.stderr

        def compose_edit():
            """A compose container's edit goes into its compose file."""
            app = f"{STACK}-app-1"
            assert run("docker-lab", "stacks", "up", STACK, "--yes").returncode == 0
            r = book("docker-lab", "containers", "values", "--h9g-target", app)
            assert "::h9g kv\tnet\t" not in r.stdout and "compose project" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", f"docker/{app}", "edit", "--env", "HLT=a$b", "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            text = open(compose).read()
            assert 'HLT: "a$$b"' in text and "sleep 301" in text, text
            env = docker("inspect", "-f", "{{.Config.Env}}", app).stdout
            assert "HLT=a$b" in env, env
            deployed = os.path.join(stacks, STACK, ".homelab", "deployed", "compose.yaml")
            assert os.path.exists(deployed), r.stdout + r.stderr + str(os.listdir(os.path.join(stacks, STACK)))
            r = run("docker-lab", f"docker/{app}", "edit", "--net", "bridge", "--yes")
            assert r.returncode == 2 and "isn't a setting" in r.stderr, r.stderr
            assert run("docker-lab", "stacks", "down", STACK, "--yes").returncode == 0

        def volumes():
            r = run("docker-lab", "volumes", "create", "--name", VOL, "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            r = run("docker-lab", "volumes", "list")
            assert f"::h9g row\t{VOL}\tlocal\t" in r.stdout, r.stdout
            r = run("docker-lab", "volumes", "inspect", VOL)
            assert "Mountpoint:" in r.stdout and "Used by:    -" in r.stdout, r.stdout
            r = run("docker-lab", "volumes", "prune")   # never --yes: other volumes are yours
            assert r.returncode == 1 and "Nothing changed" in r.stderr and VOL in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", "volumes", "rm", VOL, "--yes")
            assert r.returncode == 0 and docker("volume", "inspect", VOL, check=False).returncode != 0, r.stdout

        def images():
            r = run("docker-lab", "images")
            line = next((l for l in r.stdout.splitlines() if l.startswith(f"::h9g row\t{IMAGE}\t")), "")
            assert WEB in line, r.stdout
            created = line.split("\t")[4]                         # a time the live view shows as AGE (§15 age)
            sys.path.insert(0, work)
            from homelab_cli import ui as UI_
            assert UI_.when_of(created) is not None and UI_.when_of(created) <= time.time() + 60, created
            r = run("docker-lab", "images", "rm", IMAGE, "--yes")
            assert r.returncode == 2 and "used by" in r.stderr, r.stdout + r.stderr
            r = run("docker-lab", "images", "pull", "--image", IMAGE)        # never --yes
            assert r.returncode == 1 and f"docker pull '{IMAGE}'" in r.stdout, r.stdout
            r = run("docker-lab", "images", "prune", "--all")
            assert r.returncode in (0, 1) and IMAGE not in r.stdout.split("images:")[-1].split("::h9g plan")[0], r.stdout
            r = run("docker-lab", "images", "inspect", IMAGE)
            assert "Platform:" in r.stdout and WEB in r.stdout, r.stdout

        def stack():
            r = run("docker-lab", "compose")
            line = next((l for l in r.stdout.splitlines() if l.startswith(f"::h9g row\t{STACK}\t")), "")
            assert "\tdown\t" in line, r.stdout                 # in the stacks dir, not up yet
            r = run("docker-lab", "compose", "plan", STACK)
            assert r.returncode == 0 and "compose file is valid" in r.stdout and IMAGE in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", "stacks", "up", STACK)
            assert r.returncode == 1 and "Nothing changed" in r.stderr, r.stdout + r.stderr     # no --yes
            r = run("docker-lab", "stack", "up", STACK, "--yes")                 # its alias
            assert r.returncode == 0 and "is up" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", "compose", "list")
            line = next((l for l in r.stdout.splitlines() if l.startswith(f"::h9g row\t{STACK}\t")), "")
            assert "\trunning\t1\t1\t" in line, r.stdout
            r = run("docker-lab", "stacks", "rollback", STACK, "--yes")
            assert r.returncode == 2 and "nothing to roll back" in r.stderr, r.stderr
            with open(compose, "a") as fh:                       # a new version, deployed
                fh.write("    labels:\n      version: two\n")
            assert run("docker-lab", "stacks", "up", STACK, "--yes").returncode == 0
            r = run("docker-lab", "stacks", "rollback", STACK, "--yes")
            assert r.returncode == 0 and "previous files" in r.stdout, r.stdout + r.stderr
            assert "version: two" not in open(compose).read(), open(compose).read()
            r = run("docker-lab", "stacks", "edit", STACK, "--yes")
            assert r.returncode == 2 and "needs a terminal" in r.stderr, r.stdout + r.stderr
            r = run("docker-lab", "stacks", "status", STACK)
            assert "app" in r.stdout, r.stdout
            r = run("docker-lab", "stacks", "logs", STACK, "--no-follow", "--lines", "5")
            assert r.returncode == 0, r.stdout + r.stderr

        def services():
            """A compose project is a context (§7.2.5): its services table
            inside it (h9g docker-lab project/NAME services), one service's
            status, config, logs, scale (the others left alone), restart and
            re-create; in the live view o on a project opens its services."""
            where = ["docker-lab", f"project/{STACK}", "services"]

            def rows():
                r = run(*where)
                assert r.returncode == 0, r.stdout + r.stderr
                return [l.split("\t")[1:] for l in r.stdout.splitlines() if l.startswith("::h9g row")]
            assert rows() == [["app", IMAGE, "1/1", "-", "running"]], rows()
            r = run(*where, "status", "app")
            assert r.returncode == 0 and f"Service 'app' of '{STACK}'" in r.stdout and " Up " in r.stdout, \
                r.stdout + r.stderr
            r = run(*where, "config", "app")
            assert r.returncode == 0 and "sleep" in r.stdout and "image: " + IMAGE in r.stdout, r.stdout + r.stderr
            r = run(*where, "logs", "app", "--no-follow", "--lines", "5")
            assert r.returncode == 0, r.stdout + r.stderr
            r = run(*where, "scale", "app", "--replicas", "2")              # no --yes: the plan
            assert r.returncode == 1 and f"--scale 'app=2' 'app'" in r.stdout and "Nothing changed" in r.stderr, \
                r.stdout + r.stderr
            r = run(*where, "scale", "app", "--replicas", "2", "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            assert rows() == [["app", IMAGE, "2/2", "-", "running"]], rows()
            r = run(*where, "scale", "app", "--replicas", "bad", "--yes")
            assert r.returncode == 2 and "--replicas" in r.stderr, r.stderr
            assert run(*where, "scale", "app", "--replicas", "1", "--yes").returncode == 0
            before = docker("ps", "-q", "--filter", f"label=com.docker.compose.project={STACK}").stdout.split()
            r = run(*where, "restart", "app", "--yes")
            assert r.returncode == 0 and "'app' restarted" in r.stdout, r.stdout + r.stderr
            r = run(*where, "recreate", "app", "--yes")
            assert r.returncode == 0 and "re-created" in r.stdout, r.stdout + r.stderr
            after = docker("ps", "-q", "--filter", f"label=com.docker.compose.project={STACK}").stdout.split()
            assert len(after) == 1 and after != before, (before, after)
            r = run("docker-lab", "services")                               # only inside a project
            assert r.returncode != 0, r.stdout + r.stderr
            L = "\x0c"
            t = Screen([os.path.join(work, "h9g-dev"), "ui", "-r", "3600", "-c", "docker-lab compose"], work, cols=200)
            t.expect(STACK); t.send(f"/{STACK}\r"); time.sleep(0.5)
            t.send("o")                                                      # o: inside it, its first table
            for _ in range(20):
                t.send(L)
                try:
                    t.expect(rf"services\(docker-lab/project/{STACK}\)\[1\]", timeout=1)
                    break
                except AssertionError:
                    pass
            else:
                raise AssertionError("o on a project didn't open its services")
            t.expect(r"app"); t.expect(r"1/1"); time.sleep(3)                  # its events source has started
            docker("stop", "-t", "1", after[0])                              # outside h9g, timer off: an event reloads it
            for _ in range(30):
                t.send(L)
                try:
                    t.expect(r"0/1[^\n]{0,40}?exited", timeout=1)
                    break
                except AssertionError:
                    pass
            else:
                raise AssertionError("the services table didn't reload on the project's event")
            docker("start", after[0])
            t.send("\x1b"); time.sleep(0.3); t.send("\x1b"); time.sleep(0.3); t.send(L)
            t.expect(r"compose\(docker-lab\)")
            t.quit_ui(); assert t.wait() == 0

        def image_updates():
            """image-updates (§7.2.6) against a local registry: up to date, then
            (its tag moved on in the registry) still up to date from h9g's cache,
            Ctrl-R asks again: update available; marked, u: one plan that pulls
            and re-creates the compose service, and names the plain container,
            which then runs an older image than its tag (pulled, not running)."""
            import socket
            sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
            reg, ref, ref2 = f"{P}-reg", f"localhost:{port}/{P}-iu:1", f"localhost:{port}/{P}-iu:2"
            plain, proj = f"{P}-iu-plain", f"{P}-iu"
            pdir = os.path.join(tmp, "iu-project")
            os.makedirs(pdir, exist_ok=True)
            pfile = os.path.join(pdir, "compose.yaml")
            with open(pfile, "w") as fh:
                fh.write(f"services:\n  app:\n    image: {ref}\n    command: sleep 300\n")
            if docker("image", "inspect", "registry:2", check=False).returncode != 0:
                docker("pull", "-q", "registry:2")
            if docker("image", "inspect", "alpine:3.19", check=False).returncode != 0:
                docker("pull", "-q", "alpine:3.19")

            def status():
                r = run("docker-lab", "image-updates")
                assert r.returncode == 0, r.stdout + r.stderr
                line = next((l for l in r.stdout.splitlines() if l.startswith(f"::h9g row\t{ref}\t")), "")
                assert line, r.stdout + r.stderr
                return line.split("\t")[2:4]
            try:
                docker("run", "-d", "--name", reg, "-p", f"127.0.0.1:{port}:5000", "registry:2")
                for _ in range(40):
                    if docker("tag", IMAGE, ref, check=False).returncode == 0 and \
                            docker("push", "-q", ref, check=False).returncode == 0:
                        break
                    time.sleep(0.25)
                docker("rmi", ref); docker("pull", "-q", ref)          # its digest is the registry's now
                docker("run", "-d", "--name", plain, ref, "sleep", "300")
                subprocess.run(["docker", "compose", "-p", proj, "-f", pfile, "up", "-d"], check=True, capture_output=True)
                who, st = status()
                assert who == f"{proj}-app-1,{plain}" and st == "up to date", (who, st)
                docker("tag", "alpine:3.19", ref2); docker("push", "-q", ref2)
                subprocess.run(["docker", "buildx", "imagetools", "create", "-t", ref, ref2], check=True, capture_output=True)
                assert status()[1] == "up to date", "not from h9g's cache"     # kept 6 hours
                L = "\x0c"
                t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "docker-lab image-updates"], work, cols=220)
                t.expect(r"image-updates\(docker-lab\)"); t.send(f"/{P}-iu\r"); time.sleep(0.5)
                t.send("\x12")                                                 # Ctrl-R: the registry again
                for _ in range(30):
                    t.send(L)
                    try:
                        t.expect(r"update available", timeout=1)
                        break
                    except AssertionError:
                        pass
                else:
                    raise AssertionError("Ctrl-R didn't ask the registry again")
                t.send(" "); time.sleep(0.3); t.send("u")                       # marked, u
                t.expect(r"The plan"); t.expect(rf"docker pull '?{re.escape(ref)}")
                t.expect(rf"docker compose -p '?{proj}'? -f "); t.expect(r"up -d --no-deps '?app")   # (wrapped)
                t.send("y")
                for _ in range(120):
                    if docker("inspect", "-f", "{{.Image}}", f"{proj}-app-1", check=False).stdout.strip() == \
                            docker("image", "inspect", "-f", "{{.Id}}", ref, check=False).stdout.strip():
                        break
                    time.sleep(0.25)
                else:
                    raise AssertionError("the compose service wasn't re-created on the new image")
                time.sleep(1); t.send("\x1b"); time.sleep(0.3); t.quit_ui(); assert t.wait() == 0
                assert status()[1] == "pulled, not running", status()              # update forgot the cache
            finally:
                subprocess.run(["docker", "compose", "-p", proj, "-f", pfile, "down"], capture_output=True)
                docker("rm", "-f", plain, reg, check=False)
                docker("rmi", ref, ref2, check=False)

        def stack_edit():
            editor = os.path.join(tmp, "editor.sh")
            with open(editor, "w") as fh:
                fh.write('#!/bin/sh\nsed "s/sleep 300/sleep 301/" "$1" > "$1.new" && mv "$1.new" "$1"\n')
            os.chmod(editor, 0o755)
            os.environ["EDITOR"] = editor
            try:
                t = Term([hl, "docker-lab", "stacks", "edit", STACK], work)
                t.expect(r"Apply this plan\?"); t.send("y\r")            # the plan: what it opens
                t.expect(r"\+    command: sleep 301"); t.expect(r"Save it on .*\?"); t.send("y\r")
                t.expect(r"saved .*compose.yaml"); t.expect(r"deploy it with up")
                assert t.wait() == 0
            finally:
                del os.environ["EDITOR"]
            assert "sleep 301" in open(compose).read()
            assert os.path.exists(compose + ".homelab-bak")
            r = run("docker-lab", "stacks", "down", STACK, "--yes")
            assert r.returncode == 0 and "is down" in r.stdout, r.stdout + r.stderr

        def compose_create():
            """docker/compose create: a docker-compose.yaml from flags, checked, planned, written."""
            cfile = os.path.join(stacks, CSTACK, "docker-compose.yaml")
            args = ["docker-lab", "compose", "create", "--name", CSTACK, "--service", "web", "--image", IMAGE,
                    "--command", "sleep 300", "--publish", "127.0.0.1:18080:80", "--env", "GREETING=hi $USER",
                    "--mount", "./data:/data", "--mount", f"{P}-cvol2:/cache"]
            r = run(*args)
            assert r.returncode == 1 and "Nothing changed" in r.stderr and "GREETING: \"hi $$USER\"" in r.stdout, \
                r.stdout + r.stderr                                      # the plan, no --yes
            assert not os.path.exists(cfile), "wrote it without --yes"
            r = run(*args, "--yes")
            assert r.returncode == 0 and "wrote" in r.stdout and f"::h9g result\tcompose-file\t{cfile}" in r.stdout, r.stdout + r.stderr
            body = open(cfile).read()
            assert "image: \"alpine:3.20\"" in body and f"{P}-cvol2: {{}}" in body, body
            r = run(*args, "--yes")                                      # it's there now
            assert r.returncode == 2 and "--replace" in r.stderr, r.stdout + r.stderr
            for bad, flag in ((["--image", "x;reboot"], "--image"), (["--publish", "99999:80"], "--publish"),
                              (["--mount", "../etc:/x"], "--mount"), (["--env", "1X=y"], "--env")):
                r = run("docker-lab", "compose", "create", "--name", f"{P}-bad", "--image", IMAGE, *bad, "--yes")
                assert r.returncode == 2 and flag in r.stderr, (bad, r.stdout + r.stderr)
            assert not os.path.exists(os.path.join(stacks, f"{P}-bad"))
            r = run("docker-lab", "compose", "create", "--name", "Upper", "--image", IMAGE, "--yes")
            assert r.returncode == 2 and "--name" in r.stderr, r.stderr
            r = run("docker-lab", "stacks", "show", CSTACK)
            assert r.returncode == 0 and "sleep 300" in r.stdout, r.stdout + r.stderr

        def tunnel():
            """docker/tunnel add: the override beside docker-compose.yaml, the token only in .env."""
            cdir = os.path.join(stacks, CSTACK)
            over = os.path.join(cdir, "docker-compose.override.yaml")
            env = os.path.join(cdir, ".env")
            with open(env, "w") as fh:
                fh.write("OTHER=1\n")
            r = run("docker-lab", "compose", "tunnel-add", CSTACK, "--yes")              # no token anywhere
            assert r.returncode == 2 and "--token" in r.stderr, r.stdout + r.stderr
            r = run("docker-lab", "compose", "tunnel-add", CSTACK, "--token", "short", "--yes")
            assert r.returncode == 2 and "--token" in r.stderr and "short" not in r.stderr, r.stderr
            r = run("docker-lab", "compose", "tunnel-add", CSTACK, "--after", "nope", "--token", TOKEN, "--yes")
            assert r.returncode == 2 and "isn't a service" in r.stderr, r.stderr
            args = ["docker-lab", "compose", "tunnel-add", CSTACK, "--token", TOKEN, "--after", "web", "--image", IMAGE]
            r = run(*args)
            assert r.returncode == 1 and "Nothing changed" in r.stderr and "TUNNEL_TOKEN=••••••" in r.stdout, r.stdout + r.stderr
            assert not os.path.exists(over) and open(env).read() == "OTHER=1\n"
            r = run(*args, "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            assert TOKEN not in r.stdout + r.stderr, "the token was printed"
            assert f"OTHER=1\nTUNNEL_TOKEN={TOKEN}\n" == open(env).read(), open(env).read()
            assert oct(os.stat(env).st_mode & 0o777) == "0o600", oct(os.stat(env).st_mode)
            assert os.path.exists(env + ".homelab-bak") and "TUNNEL_TOKEN" not in open(env + ".homelab-bak").read()
            assert not [f for f in os.listdir(cdir) if "homelab-check" in f], os.listdir(cdir)
            body = open(over).read()
            assert "cloudflared:" in body and "tunnel --no-autoupdate run" in body and "- web" in body \
                and TOKEN not in body, body
            r = run("docker-lab", "stacks", "tunnel", CSTACK)
            assert "runs a tunnel" in r.stdout and "TUNNEL_TOKEN is set" in r.stdout and TOKEN not in r.stdout, r.stdout
            r = run("docker-lab", "stack", "plan", CSTACK)                    # stack deploys the override too
            assert r.returncode == 0 and "docker-compose.override.yaml" in r.stdout \
                and f"{CSTACK}-cloudflared" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", "compose", "tunnel-add", CSTACK, "--image", IMAGE, "--yes")   # keeps the token there
            assert r.returncode == 0 and "keeps its TUNNEL_TOKEN" in r.stdout, r.stdout + r.stderr
            assert os.path.exists(over + ".homelab-bak")
            with open(over, "w") as fh:                                       # someone else's override
                fh.write("services:\n  web:\n    labels:\n      x: y\n")
            r = run("docker-lab", "compose", "tunnel-add", CSTACK, "--image", IMAGE, "--yes")
            assert r.returncode != 0 and "--replace" in r.stderr, r.stdout + r.stderr
            r = run("docker-lab", "stacks", "tunnel-remove", CSTACK, "--yes")
            assert r.returncode != 0 and "wasn't written" in r.stderr, r.stderr
            assert run("docker-lab", "compose", "tunnel-add", CSTACK, "--image", IMAGE, "--replace", "--yes").returncode == 0
            r = run("docker-lab", "stacks", "tunnel-remove", CSTACK, "--yes")
            assert r.returncode == 0 and not os.path.exists(over), r.stdout + r.stderr
            r = run("docker-lab", "stack", "plan", CSTACK)
            assert "cloudflared" not in r.stdout, r.stdout
            # §7.2.2's flow as a recipe's run: write a stack, add its tunnel, plan it,
            # each step taking {project}; every step is the docker pack's, run as one.
            sys.path.insert(0, work)
            import homelab_cli
            from homelab_cli import config as CC, hosts as HH, recipe as RR
            c2 = f"{P}-c2"
            steps = [RR.Step("docker:compose", "compose/create",
                             ["--action", "create", "--name", c2, "--image", IMAGE, "--command", "sleep 300", "--yes"]),
                     RR.Step("docker:compose", "compose/tunnel-add {project} --token ••••••",
                             ["--action", "tunnel-add", "--h9g-target", "{project}", "--after", "{service}",
                              "--image", IMAGE, "--token", TOKEN, "--yes"]),
                     RR.Step("docker:compose", "compose/plan {project}", ["--action", "plan", "--h9g-target", "{project}"])]
            lab = HH.find(HH.all_hosts(CC.settings(work)), "docker-lab")
            run_ = RR.RecipeRun(steps, {"host": "docker-lab"},
                                lab.settings(CC.settings(work)), homelab_cli._route_env().stream)
            end = time.time() + 120
            while run_.running and time.time() < end:
                time.sleep(0.2)
            out = "\n".join(run_.snapshot()[0])
            assert run_.exit_code == 0 and "Recipe finished: 3 step(s)" in out and f"{c2}-cloudflared" in out, out
            assert TOKEN not in out, out                                      # the token is passed, never shown

        def proxmox_ct():
            """compose inside a Proxmox container: ct/103 is a context (STANDARD.md §7.10,
            pct exec), whose docker probe finds the local docker."""
            sys.path.insert(0, work)
            from homelab_cli import hosts as HH, route as RR
            pve = next(h for h in HH.all_hosts({"PVE_LAB_HOST": "pve-test"}) if h.name == "pve-lab")
            assert "compose" in RR.guest_playbooks(work, pve, "ct"), "not offered on a ct"
            assert "networks" not in RR.listed_playbooks(work, pve), "a docker playbook without @guests: ct"
            listed = RR.listed_playbooks(work, pve)                # docker runs in its CTs, not on the host
            assert not any(n in listed for n in ("compose", "docker:compose", "stacks")), list(listed)
            assert not any(n.startswith("docker:") for n in RR.host_playbooks(work, pve)), "one name per playbook"
            assert RR.listed_playbooks(work, pve)["debug"].id == "proxmox:debug", "the docker pack's debug won a clash"
            ct = f"{P}-ct"
            r = run("pve-lab", "ct/103", "compose", "create", "--name", ct, "--image", IMAGE, "--command", "sleep 300",
                    "--yes")
            assert r.returncode == 0 and "on ct/103 on root@pve-test" in r.stdout, r.stdout + r.stderr
            assert os.path.exists(os.path.join(ct_stacks, ct, "docker-compose.yaml")), "not in PVE_CT_STACKS_DIR"
            assert "exec 103 -- sh -c" in open(pct_log).read(), open(pct_log).read()
            r = run("pve-lab", "ct/103", "compose", "tunnel-add", ct, "--token", TOKEN, "--image", IMAGE, "--yes")
            assert r.returncode == 0 and TOKEN not in r.stdout + r.stderr, r.stdout + r.stderr
            env = os.path.join(ct_stacks, ct, ".env")
            assert oct(os.stat(env).st_mode & 0o777) == "0o600" and TOKEN in open(env).read()
            r = run("pve-lab", "ct/103", "compose", "plan", ct)                  # a v3 playbook inside the CT
            assert r.returncode == 0 and f"{ct}-cloudflared" in r.stdout, r.stdout + r.stderr
            r = run("pve-lab", "ct/103", "compose", "list")
            assert f"::h9g row\t{ct}\t" in r.stdout, r.stdout + r.stderr
            for vmid, code, msg in (("104", 2, "can't enter ct/104: status is stopped, not running"),
                                    ("105", 1, "no ct '105'"), ("x", 1, "no ct 'x'")):
                r = run("pve-lab", f"ct/{vmid}", "compose", "list")
                assert r.returncode == code and msg in r.stderr, (vmid, r.stdout + r.stderr)
            r = run("pve-lab", "ct/103", "compose", "list", "--h9g-guest", "104")
            assert r.returncode == 2 and "h9g's own" in r.stderr, r.stdout + r.stderr
            from homelab_cli import uires as UR
            assert "compose" not in UR.host_kinds(work, pve), "a CT's compose projects as a table on the Proxmox host"
            # :xray (STANDARD.md §5.2 rule 8): host › ct/103 (entered, probed) › its compose table › the project.
            import homelab_cli as HC
            from homelab_cli import xray as X
            xenv = HC._route_env()
            top = X.Node("host", pve.name, pve.platform, "up", pve)
            guests = X.children(xenv, top, lambda h, g: g.kind == "ct" and g.status == "running")
            ct103 = next(n for n in guests if n.guest is not None and n.guest.id == "103")
            assert ct103.word == "ct/103" and ct103.can_open, ct103
            assert not next(n for n in guests if n.guest is not None and n.guest.id == "104").can_open, "a stopped CT opened"
            inside = {n.name: n for n in X.children(xenv, ct103, lambda h, g: False)}
            assert "compose" in inside and ct103.ctx is not None and "docker" in ct103.ctx.found, (list(inside), ct103.ctx)
            projects = X.children(xenv, inside["compose"], lambda h, g: False)
            assert ct in [n.name for n in projects], [n.name for n in projects]
            # Stage 3: probe answers decide what a CT's menu offers inside it.
            import threading
            import types
            from homelab_cli import ui as U
            app = U.App.__new__(U.App)
            app.env, app.check_lock = types.SimpleNamespace(root=work), threading.Lock()
            app.probe_known, app.probing, app.entrance_cache = {}, set(), {}
            g = HH.Guest("ct", "103", "running", "ct103", via=pve)
            books = RR.guest_playbooks(work, pve, "ct")
            assert app.guest_entry(pve, g) and app.inside_fits(pve, g, books["compose"]), "unanswered: offered"
            app.probe_known[("pve-lab", "ct/103")] = (time.time(), {"docker": False})
            assert not app.inside_fits(pve, g, books["compose"]) and app.inside_fits(pve, g, books["ct-docker"])
            assert app.entry_cell(g) == U.D.G["ok"], app.entry_cell(g)
            app.probe_known[("pve-lab", "ct/103")] = (time.time(), {"docker": True})
            assert app.inside_fits(pve, g, books["compose"]) and app.entry_cell(g).endswith(" docker")
            assert app.entry_cell(HH.Guest("ct", "104", "stopped", "ct104", via=pve)) == "no"
            # The live view (STANDARD.md §7.10, stage 2): Enter on a running CT opens its
            # overview, Tab its tables (containers first: the entry's `open`), o goes
            # straight there, a stopped one only describes, and : takes the path.
            L = "\x0c"
            t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "pve-lab"], work)
            t.expect(r"ct103"); t.send(L); t.expect(r"guests\(pve-lab\)"); t.expect(r"INSIDE")
            time.sleep(2); t.send(L); t.expect(r"✓ docker")                # its probe, in the background
            t.send("/ct104\r"); time.sleep(0.5); t.send("\r")          # stopped: its describe, as before
            time.sleep(0.5); t.send(L); t.expect(r"describe\(pve-lab/ct104\)"); t.send("\x1b"); time.sleep(0.3)
            t.send("\x1b"); t.send("/ct103\r"); time.sleep(0.5); t.send("\r")
            t.expect(r"overview\(pve-lab/ct/103\)"); t.send(L); t.expect(r"containers"); t.expect(r"compose")
            t.send("\t"); time.sleep(0.5); t.send(L); t.expect(r"containers\(pve-lab/ct/103\)"); t.expect(WEB)
            t.send("\x1b"); time.sleep(0.3); t.send(L); t.expect(r"guests\(pve-lab\)")   # Esc: back to the guests
            t.send("o"); time.sleep(0.5); t.send(L); t.expect(r"containers\(pve-lab/ct/103\)"); t.expect(WEB)
            t.send("/" + WEB + "\r"); time.sleep(0.5); t.send("l")      # a guest verb's key on a row inside it
            t.expect(r"Logs|Follow|Lines"); t.send("\x1b"); time.sleep(0.3)
            t.send(":"); t.send(f"pve-lab ct/103 container/{WEB} describe\r")
            time.sleep(1); t.send(L); t.expect(rf"describe\(pve-lab/ct/103/{WEB}\)")
            t.send("\x1b"); time.sleep(0.3); t.send(L); t.expect(r"containers\(pve-lab/ct/103\)")
            t.quit_ui()
            assert t.wait() == 0

        def debug():
            r = run("docker-lab", "debug", "containers")
            assert WEB in r.stdout and "198.51.100.10" in r.stdout, r.stdout + r.stderr
            r = run("docker-lab", "debug", "networks")
            assert NET in r.stdout, r.stdout
            r = run("docker-lab", "debug")                       # unattended: overview
            assert "Docker engine" in r.stdout and "Containers:" in r.stdout, r.stdout + r.stderr

        def compose_files():
            """A compose container's file: container compose/inspect, stack
            show, container raw (edit it, as stack edit does); in the live
            view Enter on a stack shows its file and an editor runs in a pane."""
            before = open(compose).read()
            r = run("docker-lab", "stack", "up", STACK, "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            name = docker("ps", "-a", "--filter", f"label=com.docker.compose.project={STACK}",
                          "--format", "{{.Names}}").stdout.split()[0]
            r = book("docker-lab", "containers", "compose", "--h9g-target", name)
            assert r.returncode == 0 and "compose.yaml" in r.stdout and "sleep 301" in r.stdout, r.stdout + r.stderr
            r = book("docker-lab", "containers", "inspect", "--h9g-target", name)
            assert r.returncode == 0 and '"Id"' in r.stdout and name in r.stdout, r.stdout + r.stderr
            r = book("docker-lab", "containers", "compose", "--h9g-target", WEB)
            assert r.returncode == 2 and "isn't defined by a compose file" in r.stderr, r.stderr
            r = run("docker-lab", "stack", "show", STACK)
            assert r.returncode == 0 and "sleep 301" in r.stdout, r.stdout + r.stderr
            editor = os.path.join(tmp, "editor2.sh")
            with open(editor, "w") as fh:
                fh.write('#!/bin/sh\nsed "s/sleep 301/sleep 302/" "$1" > "$1.new" && mv "$1.new" "$1"\n')
            os.chmod(editor, 0o755)
            os.environ["EDITOR"] = editor
            try:
                t = Term([hl, "docker-lab", f"docker/{name}", "raw"], work)       # its file, as stack edit
                t.expect(r"Apply this plan\?"); t.send("y\r")
                t.expect(r"\+    command: sleep 302"); t.expect(r"Save it on .*\?"); t.send("y\r")
                t.expect(r"saved .*compose.yaml"); t.expect(rf"compose up {STACK}")
                assert t.wait() == 0
                assert "sleep 302" in open(compose).read()
                # The live view: Enter on a stack shows its file; container raw edits it in a pane.
                with open(editor, "w") as fh:
                    fh.write('#!/bin/sh\nsed "s/sleep 302/sleep 303/" "$1" > "$1.new" && mv "$1.new" "$1"\n')
                L = "\x0c"
                t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "docker-lab"], work)
                t.expect(r"guests\(docker-lab\)"); time.sleep(0.3)
                t.send(":"); t.send("compose\r")
                t.expect(r"SERVICES\s+RUNNING"); t.send(f"/{STACK}\r"); time.sleep(0.5)   # the title keeps its length
                t.send("v"); t.expect(r"compose show"); t.expect(r"sleep 302"); t.send("\x1b"); time.sleep(0.3)
                t.quit_ui(); assert t.wait() == 0
                t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "docker-lab"], work)
                t.expect(r"guests\(docker-lab\)"); time.sleep(0.3)
                t.send(f"/{name}\r"); t.expect(rf"{name}\s+docker\s+running"); t.send(L)   # loaded, then repainted
                t.expect(r"guests\(docker-lab\)\[1\]")
                t.send("a"); t.expect(rf"actions on docker-lab/{name}"); t.send(L)
                t.expect(r"inspect"); t.expect(r"compose file")
                t.send("/Edit its compose\r\r"); t.expect(r"terminal\(docker-lab/")       # a pane, not the terminal
                t.expect(r"Apply this plan\?"); t.send("y\r")
                t.expect(r"Save it on .*\?"); t.send("y\r"); t.expect(r"saved .*compose.yaml")
                t.expect(r"any key closes"); t.send("x"); t.expect(r"actions on docker-lab"); t.send("q")   # the menu it came from
                time.sleep(0.3); t.send(L); t.expect(r"guests\(docker-lab\)")
                assert b"Press Enter to return" not in t.buf, "the editor left the screen"
                t.quit_ui(); assert t.wait() == 0
                assert "sleep 303" in open(compose).read()
            finally:
                del os.environ["EDITOR"]
                with open(compose, "w") as fh:                    # as the next checks expect it
                    fh.write(before)
                run("docker-lab", "stack", "up", STACK, "--yes")

        def ui():
            L = "\x0c"
            t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "docker-lab"], work)
            t.expect(WEB); t.send(L); t.expect(r"guests\(docker-lab\)"); t.expect(r"IP"); t.expect(r"198\.51\.100\.10")
            for _ in range(2):                                   # ^R: more samples of each container's CPU
                time.sleep(1.5); t.send("\x12")
            time.sleep(2); t.send("\x17"); t.expect(r"wide: trend shown")   # ^W: the TREND column
            t.send(L); t.expect(r"MEM\s*TREND\s*UPTIME")
            t.send(f"/{WEB}\r"); time.sleep(0.5)
            t.send("d"); t.expect(rf"describe\(docker-lab/{WEB}\)")
            t.expect(r"CPU\s*\S+\s*\d+\.\d%"); t.expect(r"the last \d+ refresh")   # its samples, first
            t.send("\x1b"); time.sleep(0.3); t.send("\x1b"); time.sleep(0.3)        # the pane, then the filter
            t.send("\x17"); time.sleep(0.3)
            t.send(":"); t.send("networks\r")                    # :networks for the host in view
            t.expect(NET); t.send(L); t.expect(r"networks\(docker-lab\)"); t.expect(r"198\.51\.100\.0/24")
            t.send("/"); t.send(f"{NET}\r"); time.sleep(0.5)
            t.send("\r"); t.expect(r"Containers:"); t.expect(r"198\.51\.100\.10")   # describe pane
            t.send("\x1b"); time.sleep(0.3)
            t.send("y"); t.expect(rf"view\(docker-lab/{NET}\)"); t.expect(r'"Driver":')   # y: docker's own JSON
            t.send("\x1b"); time.sleep(0.3)
            t.send(":"); t.send(f"docker/{WEB}\r")             # in docker-lab's context: a guest
            time.sleep(0.5); t.send(L); t.expect(rf"describe\(docker-lab/{WEB}\)"); t.expect(r"198\.51\.100\.10")
            t.send("\x1b"); time.sleep(0.3)
            t.send(":"); t.send("guests\r"); time.sleep(0.5); t.send(f"/{WEB}\r")
            for _ in range(20):                                   # the table loads first
                time.sleep(0.5); t.buf = b""; t.send(L)
                try:
                    t.expect(r"guests\(docker-lab\)\s*\[1\]", timeout=1)
                    break
                except AssertionError:
                    pass
            t.send("y"); time.sleep(1); t.send(L); t.expect(rf"view\(docker-lab/{WEB}\)"); t.expect(r'"Id":')
            t.send("e"); t.expect(rf"edit on docker-lab/{WEB}")   # e there: the container's edit form
            t.send("\x1b"); time.sleep(0.5)
            t.send(":"); t.send("vol\t\r")                      # completes to volumes
            t.send(L); t.expect(r"volumes\(docker-lab\)")
            t.send(":"); t.send("docker-lab comp\t\r")
            t.expect(STACK); t.send(L); t.expect(r"compose\(docker-lab\)")
            t.quit_ui()
            assert t.wait() == 0

        def events():
            """Events (§7.12): with the timer off (-r 3600), a container made
            outside h9g shows in the guests view at once (docker events reload
            it); :events lists its start and its die (a kill: warn)."""
            L, EV = "\x0c", f"{P}-ev"

            def until(pattern, tries=30):
                for _ in range(tries):
                    t.send(L)
                    try:
                        return t.expect(pattern, timeout=1)
                    except AssertionError:
                        pass
                screen = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", " ", t.buf[-6000:].decode(errors="replace"))
                raise AssertionError(f"never showed {pattern!r}; last output:\n{screen}")
            t = Screen([os.path.join(work, "h9g-dev"), "ui", "-r", "3600", "-c", "docker-lab"], work, cols=200)
            try:
                t.expect(WEB); time.sleep(3)                    # its events source has started
                docker("run", "-d", "--name", EV, IMAGE, "sleep", "300")
                until(rf"{EV}\s+docker\s+running")
                t.send(":"); t.send("events\r")
                C = r"[^\n│]{0,40}?"                             # a cell gap: spaces, maybe colour codes
                until(rf"container{C}{EV}{C}start{C}info")
                docker("rm", "-f", EV)
                until(rf"container{C}{EV}{C}die{C}warn{C}exited 137")
                t.send("\x1b"); time.sleep(0.3)
                until(r"guests\(docker-lab\)")
                gone = rf"(?s)guests\(docker-lab\)\[\d+\](?:(?!{EV}).)*?<guests>"   # a whole table without it
                for _ in range(10):                             # its destroy reloaded it too (timer off)
                    t.send(L)
                    try:
                        t.expect(gone, timeout=2)
                        break
                    except AssertionError:
                        pass
                else:
                    raise AssertionError("the removed container is still listed")
                t.quit_ui(); assert t.wait() == 0
            finally:
                docker("rm", "-f", EV, check=False)

        outer_run = run

        def unraid_update():
            """Unraid containers: U (containers update) pulls the image, and with
            then-restart re-creates it from its Unraid template (none here:
            refused). The list marks a container whose tag moved on."""
            cli = run = outer_run
            book = ["unraid-box", f"docker/{WEB}", "update"]       # the docker pack's containers update
            r = run(*book)                                       # no --yes: the plan, declined
            assert r.returncode == 1 and f"docker pull '{IMAGE}'" in r.stdout and "Nothing changed" in r.stdout + r.stderr, \
                r.stdout + r.stderr
            r = run(*book, "--yes")
            assert r.returncode == 0 and ("already the newest" in r.stdout or "pulled a new" in r.stdout), r.stdout + r.stderr
            r = run(*book, "--then-restart", "--yes")
            assert r.returncode == 2 and "wasn't made from an Unraid template" in r.stderr, r.stdout + r.stderr
            r = run("unraid-box", f"vm/{WEB}", "update", "--yes")      # VMs have no image
            assert r.returncode == 2 and "have no 'update'" in r.stderr, r.stderr
            moved = f"{P}-moved:latest"                          # its tag moved: [new image pulled]
            docker("pull", "-q", "alpine:3.19")
            docker("tag", "alpine:3.19", moved)
            docker("run", "-d", "--name", f"{WEB}2", moved, "sleep", "300")
            docker("tag", IMAGE, moved)
            try:
                r = cli("unraid-box", "guests", "-o", "wide")
                line = next((l for l in r.stdout.splitlines() if l.startswith(f"{WEB}2")), "")
                assert f"{P}-moved:latest [new image pulled]" in line, r.stdout
                L = "\x0c"                                     # a > update in the live view: the form asks, then the plan
                t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "unraid-box"], work)
                t.expect(WEB); t.send("/" + WEB + "2\r"); time.sleep(0.5); t.send(L); t.expect(r"new image pulled")
                t.send("a"); t.send("/update\r\r"); t.expect(r"then-restart|Then restart"); t.send("\x1b"); time.sleep(0.3)
                t.quit_ui()
                assert t.wait() == 0
            finally:
                docker("rm", "-f", f"{WEB}2")
                docker("rmi", moved)

        def play():
            """A v3 playbook in the live view: its table's keys and action menu,
            the form, the plan in a confirm, Apply; an edit's form starts from
            what it has now (values)."""
            L, UI = "\x0c", f"{P}-ui"
            t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "docker-lab"], work)
            t.expect(r"guests\(docker-lab\)")
            t.send(":"); t.send("networks\r"); t.send(L); t.expect(r"networks\(docker-lab\)")
            t.send("a"); t.expect(r"actions on docker-lab"); t.send(L); t.expect(r"create network")
            t.send("/Create network\r\r")                                      # every action is a row of the menu
            t.expect(r"networks create on docker-lab"); t.send(L); t.expect(r"Subnet")
            t.send("bad;x" + "\t" * 5 + "\r")
            t.expect(r"Network name: must be a name")                        # the form checks it before it closes
            time.sleep(0.3); t.send(L); t.expect(r"networks create on docker-lab"); t.expect(r"Subnet")
            t.send("\x15" + UI + "\t\t203.0.113.128/25" + "\t" * 3 + "\r")      # ^U: back on Name, cleared
            t.expect(r"The plan"); t.expect(r"docker network create --driver bridge --subnet 203\.0\.113\.128/25")
            assert docker("network", "inspect", UI, check=False).returncode != 0, "created it before Apply"
            t.send("y"); t.send(L); t.expect(r"docker-lab networks create")
            for _ in range(60):
                if docker("network", "inspect", UI, check=False).returncode == 0:
                    break
                time.sleep(0.25)
            assert docker("network", "inspect", UI, check=False).returncode == 0, "Apply didn't create it"
            t.send("\x1b"); t.expect(r"actions on docker-lab"); t.send("q"); time.sleep(0.3)
            t.send(L); t.expect(r"networks\(docker-lab\)\[\d+\]")
            t.send("/"); time.sleep(0.3); t.send(f"{UI}\r")                 # the row, filtered
            time.sleep(0.5); t.send(L); t.expect(rf"\[1\] </{UI}>")
            t.send("e"); t.expect(r"networks edit on docker-lab"); t.send(L)   # its form, from what it has now
            t.expect(r"Subnet\s*203\.0\.113\.128/25"); t.send("\x1b"); time.sleep(0.3)
            t.expect(r"cancelled")
            t.send("a"); t.expect(rf"actions on docker-lab/{UI}"); t.send("/Remove\r\r")   # on a row: the row
            t.expect(r"The plan"); t.expect(rf"docker network rm '{UI}'"); t.send("n")
            time.sleep(0.3); t.send(L); t.expect(r"cancelled: nothing changed"); t.send("q"); time.sleep(0.3)
            assert docker("network", "inspect", UI, check=False).returncode == 0
            t.send("\x04")                                                    # ^D: the row, no form
            t.expect(r"The plan"); t.expect(rf"docker network rm '{UI}'"); t.send("y")
            for _ in range(60):
                if docker("network", "inspect", UI, check=False).returncode != 0:
                    break
                time.sleep(0.25)
            assert docker("network", "inspect", UI, check=False).returncode != 0, "X didn't remove it"
            t.send("\x1b"); time.sleep(0.2); t.quit_ui()
            assert t.wait() == 0

        def edit():
            """The live view's e on a container: a form with what it has now (a list
            field edited in its popup), Save runs it; then nothing changed is
            shown in its pane."""
            L, BTAB = "\x0c", "\x1b[Z"
            t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "docker-lab"], work)
            t.expect(r"guests\(docker-lab\)")
            t.send(f"/{WEB}\r"); t.expect(r"198\.51\.100\.10"); t.send(L); t.expect(r"guests\(docker-lab\)\[1\]")
            t.send("e"); t.expect(rf"edit on docker-lab/{WEB}"); t.send(L)
            t.expect(r"Memory\s*64m"); t.expect(r"Restart\s*unless-stopped")
            t.send("\t" * 5 + "0.5")                                     # Cpus
            t.send("\t\t\r"); t.send(L); t.expect(r"\+ add")               # Publish: its list
            t.send("n127.0.0.1:18556:80\r\x1b"); t.send(L); t.expect(r"127\.0\.0\.1:18556:80")
            time.sleep(0.5)                                                # Esc alone, before the next key
            for _ in range(10):                                            # focus is on Env: back past Name to Next
                t.send(BTAB); time.sleep(0.05)
            t.send("\r"); t.expect(r"The plan"); t.expect(r"Re-create")     # Save: the plan, then Apply
            t.send("y"); t.expect(r"re-created")
            for _ in range(120):
                if docker("inspect", "-f", "{{.HostConfig.NanoCpus}}", WEB, check=False).stdout.strip() == "500000000":
                    break
                time.sleep(0.25)
            got = json.loads(docker("inspect", WEB).stdout)[0]
            assert got["HostConfig"]["NanoCpus"] == 500000000, got["HostConfig"]["NanoCpus"]
            assert got["HostConfig"]["PortBindings"]["80/tcp"][0]["HostPort"] == "18556"
            for _ in range(60):                                            # the re-create's temporary one is gone
                if docker("inspect", f"{WEB}-homelab-new", check=False).returncode != 0:
                    break
                time.sleep(0.25)
            t.send("\x1b"); time.sleep(0.5)
            t.send("\x12")                                                 # Ctrl-R: a list from after it
            for _ in range(30):                                            # (its rows carry container ids:
                t.send(L)                                                  #  wait for the one after the rename)
                try:
                    t.expect(rf"{WEB}-homelab-old", timeout=1)
                    break
                except AssertionError:
                    pass
            t.send(":"); t.send(f"docker/{WEB}\r"); t.expect(rf"describe\(docker-lab/{WEB}\)")   # :guest: it, selected
            t.send("\x1b"); time.sleep(0.3)
            t.send("e"); t.expect(rf"edit on docker-lab/{WEB}")
            for _ in range(20):                                            # (^L until its values have loaded)
                t.send(L)
                try:
                    t.expect(r"Cpus\s*0\.5", timeout=1)
                    break
                except AssertionError:
                    pass
            else:
                raise AssertionError("the edit form didn't start from Cpus 0.5")
            t.send(BTAB); time.sleep(0.05); t.send(BTAB); time.sleep(0.05)
            t.send("\r"); t.send(L); t.expect(r"Nothing to change")
            t.send("\x1b"); time.sleep(0.3); t.quit_ui()
            assert t.wait() == 0

        print("[docker]")
        check("hosts", hosts)
        check("networks", networks)
        check("guests", guests)
        check("container", container)
        check("resources-edit", resources_edit)
        check("volumes", volumes)
        check("images", images)
        check("stack", stack)
        check("services", services)
        check("image-updates", image_updates)
        check("stack-edit", stack_edit)
        check("compose-files", compose_files)
        check("compose-edit", compose_edit)
        check("compose-create", compose_create)
        check("tunnel", tunnel)
        check("proxmox-ct", proxmox_ct)
        check("debug", debug)
        check("unraid-update", unraid_update)
        check("ui", ui)
        check("events", events)
        check("play", play)
        check("edit", edit)
    finally:
        cleanup(stacks)
        shutil.rmtree(tmp, ignore_errors=True)
    print("DOCKER-OK" if ok else "DOCKER-FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
