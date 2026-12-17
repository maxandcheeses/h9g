#!/usr/bin/env python3
"""Edit plans for h9g playbooks (docs/STANDARD.md §7.8).

A playbook fetches what something is now (docker inspect, a compose file, an
Unraid template, a Proxmox config, a libvirt domain) into local files and asks
this helper, which only reads those files and writes a plan:

  edit.py values KIND [inputs]                  -> field and value rows (§9)
  edit.py plan KIND --want F --script S [inputs] -> the plan on stdout, the
                                                   remote sh script in S

`--want` holds the requested fields, one `flag<TAB>value` line each; a list
flag has one line per item and a lone empty item means an empty list. Fields
that aren't given keep what they are, and given fields equal to what is there
change nothing. Exit 0: a plan; 3: nothing to change (the reason on stdout);
2: refused or a bad value (the reason on stderr, naming the --flag).

Everything that reaches the remote script is shell-quoted here; free-form
values (commands, environment values, labels) are never pasted unquoted.
Python 3.9+, standard library only: it runs wherever the playbooks run.
"""

import argparse
import difflib
import json
import re
import shlex
import sys
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Tuple
from urllib.parse import unquote

NOTHING = 3
CTRL = re.compile(r"[\x00-\x1f\x7f]")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]*$")


class Refused(Exception):
    """A value or a change this can't do: exit 2 with the message."""


def q(s) -> str:
    return shlex.quote(str(s))


# ------------------------------------------------------------------ input


def read_want(path: Optional[str]) -> Dict[str, List[str]]:
    want: Dict[str, List[str]] = {}
    if not path:
        return want
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line:
                continue
            flag, _, value = line.partition("\t")
            if CTRL.search(value):
                raise Refused(f"--{flag}: control characters aren't allowed")
            want.setdefault(flag, []).append(value)
    return want


def read(path: Optional[str], default: str = "") -> str:
    if not path:
        return default
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def read_json(path: Optional[str], default=None):
    text = read(path).strip()
    if not text:
        return default
    data = json.loads(text)
    return data


UNITS = {"": 1, "b": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3, "t": 1024 ** 4}


def parse_size(s: str, flag: str) -> int:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([kmgt]?)(?:i?b)?", s.strip().lower())
    if not m:
        raise Refused(f"--{flag} must be a size like 512m or 2g: {s}")
    return int(float(m.group(1)) * UNITS[m.group(2)])


def fmt_size(n: int) -> str:
    if n <= 0:
        return ""
    for unit, size in (("t", 1024 ** 4), ("g", 1024 ** 3), ("m", 1024 ** 2), ("k", 1024)):
        if n % size == 0:
            return f"{n // size}{unit}"
    return str(n)


def fmt_num(x: float) -> str:
    return ("%g" % x) if x else ""


def yesno(v) -> str:
    return "yes" if v else "no"


def parse_yesno(s: str, flag: str) -> bool:
    if s in ("yes", "true", "1", "on"):
        return True
    if s in ("no", "false", "0", "off"):
        return False
    raise Refused(f"--{flag} must be yes or no: {s}")


# ------------------------------------------------------------------ fields

class Spec:
    """An object's editable fields: (flag, "one"|"list") in form order, and
    each field's current value (a string, or a list of strings)."""

    def __init__(self, fields: List[Tuple[str, str]], now: Dict[str, object], notes: List[str] = (),
                 options: List[str] = ()):
        self.fields, self.now, self.notes, self.options = fields, now, list(notes), list(options)

    def kind(self, flag: str) -> str:
        return dict(self.fields).get(flag, "")

    def values(self) -> str:
        out = [f"field\t{f}\t{k}" for f, k in self.fields] + [f"option\t{o}" for o in self.options]
        for f, k in self.fields:
            v = self.now.get(f, [] if k == "list" else "")
            for item in (v if k == "list" else [v]):
                out.append(f"value\t{f}\t{item}")
        out += [f"note\t{n}" for n in self.notes]
        return "\n".join(out)

    def wanted(self, want: Dict[str, List[str]], same=None) -> Dict[str, object]:
        """The fields asked for that differ from now. `same(flag, a, b)`
        compares scalars (sizes, numbers) when plain equality isn't enough."""
        unknown = [f for f in want if f not in dict(self.fields)]
        if unknown:
            raise Refused(f"--{unknown[0]} isn't a setting this has ({', '.join('--' + f for f, _ in self.fields)})")
        out: Dict[str, object] = {}
        for f, k in self.fields:
            if f not in want:
                continue
            if k == "list":
                new = [v.strip() for v in want[f] if v.strip()]
                if sorted(new) != sorted(self.now.get(f, [])):
                    out[f] = new
            else:
                new = want[f][-1].strip()
                old = str(self.now.get(f, ""))
                if new != old and not (same and new and old and same(f, new, old)):
                    out[f] = new
        return out


def describe_change(flag: str, old, new) -> str:
    if isinstance(new, list):
        old = old or []
        add = [x for x in new if x not in old]
        rm = [x for x in old if x not in new]
        parts = [f"+ {x}" for x in add] + [f"- {x}" for x in rm]
        return f"{flag}: " + (", ".join(parts) if parts else "(order)")
    return f"{flag}: {old or '(none)'} -> {new or '(none)'}"


class Plan:
    """What an edit will do: the changes, notes, file diffs and the commands
    shown, and the remote script that does it."""

    HEAD = ("say() { printf '    %s\\n' \"$*\"; }\n"
            "fail() { printf '    ! %s\\n' \"$*\" >&2; exit 1; }\n")

    def __init__(self):
        self.changes: List[str] = []
        self.notes: List[str] = []
        self.files: List[Tuple[str, str, str]] = []
        self.shown: List[str] = []
        self.script: List[str] = []
        self.how = ""

    def change(self, flag, old, new) -> None:
        self.changes.append(describe_change(flag, old, new))

    def run(self, cmd: str, on_fail: str = "", show: bool = True) -> None:
        """A step: shown in the plan, and in the script; a failing step runs
        on_fail (sh code that ends with fail ...)."""
        if show:
            self.shown.append(re.sub(r" >/dev/null( 2>&1)?", "", cmd))
        self.script.append(f"{cmd} || {{ {on_fail or 'fail ' + q('failed: ' + cmd[:60])}; }}")

    def raw(self, code: str) -> None:
        self.script.append(code)

    def write_file(self, path: str, old: str, new: str, validate: str = "", what: str = "") -> None:
        """Replace a remote file: write it next to the old one, validate it,
        keep the old one as .homelab-bak, then move it in place."""
        self.files.append((path, old, new))
        tmp = path + ".homelab-new"
        mark = "HOMELAB_EOF_7f3a"
        while mark in new:
            mark += "x"
        self.script.append(f"cat > {q(tmp)} <<'{mark}'\n{new}{'' if new.endswith(chr(10)) else chr(10)}{mark}")
        if validate:
            self.script.append(f"{validate.replace('{}', q(tmp))} || {{ rm -f {q(tmp)}; fail {q((what or path) + ' was rejected (above): nothing changed')}; }}")
        self.script.append(f"{{ [ ! -f {q(path)} ] || cp -p {q(path)} {q(path + '.homelab-bak')}; }} && mv {q(tmp)} {q(path)} "
                           f"|| fail {q('could not write ' + path)}")
        self.shown.append(f"write {path} (the old one kept as {path}.homelab-bak)")

    def emit(self, script_path: str, title: str = "") -> None:
        out = []
        out.append("Changes:")
        out += [f"  {c}" for c in self.changes]
        if self.how:
            out.append(self.how)
        out += [f"  ! {n}" for n in self.notes]
        for path, old, new in self.files:
            out.append(f"Changes to {path}:")
            diff = list(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=1))[2:]
            out += [f"  {d}" for d in diff] or ["  (only whitespace)"]
        out.append("Commands:")
        out += [f"  {c}" for c in self.shown]
        print("\n".join(out))
        with open(script_path, "w", encoding="utf-8") as fh:
            fh.write(self.HEAD + "\n".join(self.script) + "\nexit 0\n")


# ------------------------------------------------------------------ docker containers

CT_FIELDS = [("name", "one"), ("image", "one"), ("command", "one"), ("entrypoint", "one"),
             ("restart", "one"), ("cpus", "one"), ("memory", "one"), ("publish", "list"),
             ("env", "list"), ("mount", "list"), ("net", "list"), ("label", "list"),
             ("hostname", "one"), ("run-as", "one"), ("device", "list"), ("cap-add", "list"),
             ("cap-drop", "list"), ("privileged", "one"), ("log-driver", "one"), ("log-opt", "list"),
             ("health-cmd", "one")]
IN_PLACE = {"name", "restart", "cpus", "memory", "net"}
COMPOSE_FIELDS = {f for f, _ in CT_FIELDS} - {"net"}
TEMPLATE_DIR = "/boot/config/plugins/dockerMan/templates-user"
UNRAID_ENV = {"TZ", "HOST_OS", "HOST_HOSTNAME", "HOST_CONTAINERNAME"}
RESTARTS = ("no", "always", "unless-stopped", "on-failure")
MOUNT_OPTS = {"ro", "rw", "z", "Z", "shared", "rshared", "slave", "rslave", "private", "rprivate", "nocopy"}

# HostConfig keys a re-create carries over (or that only hold defaults).
HC_KNOWN = {
    "Binds", "Mounts", "PortBindings", "RestartPolicy", "NetworkMode", "NanoCpus", "Memory", "MemorySwap",
    "Privileged", "CapAdd", "CapDrop", "Devices", "LogConfig", "CpuShares", "CpusetCpus", "CpusetMems",
    "CpuQuota", "CpuPeriod", "MemoryReservation", "MemorySwappiness", "OomKillDisable", "OomScoreAdj",
    "PidsLimit", "Dns", "DnsSearch", "DnsOptions", "ExtraHosts", "SecurityOpt", "Sysctls", "Ulimits",
    "ShmSize", "Tmpfs", "Init", "ReadonlyRootfs", "PidMode", "IpcMode", "UTSMode", "UsernsMode", "GroupAdd",
    "PublishAllPorts", "Runtime", "CgroupnsMode", "CgroupParent", "VolumesFrom", "AutoRemove",
    "DeviceRequests", "DeviceCgroupRules", "BlkioWeight",
    # defaults / not settings
    "ConsoleSize", "ContainerIDFile", "MaskedPaths", "ReadonlyPaths", "Isolation", "VolumeDriver",
    "Annotations",
}
CFG_KNOWN = {"Hostname", "Domainname", "User", "Env", "Cmd", "Entrypoint", "Image", "WorkingDir", "Labels",
             "Tty", "OpenStdin", "StopSignal", "StopTimeout", "ExposedPorts", "Healthcheck", "MacAddress",
             "Volumes", "AttachStdin", "AttachStdout", "AttachStderr", "StdinOnce", "ArgsEscaped", "OnBuild",
             "Shell"}


def _truthy(v) -> bool:
    return v not in (None, 0, "", [], {}, False)


class Container:
    """A container from `docker inspect` and its image's `docker image inspect`."""

    def __init__(self, c: dict, img: dict, owner: str = ""):
        self.c, self.img, self.owner = c, img or {}, owner
        self.cfg, self.hc = c.get("Config") or {}, c.get("HostConfig") or {}
        self.icfg = (self.img.get("Config") or {})
        self.name = (c.get("Name") or "").lstrip("/")
        self.running = bool((c.get("State") or {}).get("Running"))
        labels = self.cfg.get("Labels") or {}
        self.project = labels.get("com.docker.compose.project", "")
        self.service = labels.get("com.docker.compose.service", "")

    # -- what a re-create can't carry
    def unsupported(self) -> List[str]:
        out = [f"HostConfig.{k}" for k, v in self.hc.items() if k not in HC_KNOWN and _truthy(v)]
        out += [f"Config.{k}" for k, v in self.cfg.items() if k not in CFG_KNOWN and _truthy(v)]
        if self.hc.get("VolumeDriver"):
            out.append("HostConfig.VolumeDriver")
        for m in self.hc.get("Mounts") or []:
            vo = m.get("VolumeOptions") or {}
            if vo.get("DriverConfig") or vo.get("Labels") or vo.get("Subpath"):
                out.append(f"volume options on {m.get('Target')}")
        for r in self.hc.get("DeviceRequests") or []:
            if not (r.get("Count") == -1 and (r.get("Capabilities") or [["gpu"]]) == [["gpu"]]):
                out.append("HostConfig.DeviceRequests (other than --gpus all)")
        if self.hc.get("Links"):
            out.append("HostConfig.Links")
        return out

    # -- the form's values
    def hidden_label(self, k: str) -> bool:
        return (self.owner == "compose" and k.startswith("com.docker.compose.")) or \
            (self.owner == "template" and k.startswith("net.unraid.docker."))

    def now(self) -> Dict[str, object]:
        cfg, hc, icfg = self.cfg, self.hc, self.icfg
        ep, iep = cfg.get("Entrypoint") or [], icfg.get("Entrypoint") or []
        cmd, icmd = cfg.get("Cmd") or [], icfg.get("Cmd") or []
        rp = hc.get("RestartPolicy") or {}
        ienv = set(icfg.get("Env") or [])
        env = [e for e in cfg.get("Env") or [] if e not in ienv
               and not (self.owner == "template" and e.split("=", 1)[0] in UNRAID_ENV)]
        ilabels = icfg.get("Labels") or {}
        labels = [f"{k}={v}" for k, v in sorted((cfg.get("Labels") or {}).items())
                  if ilabels.get(k) != v and not self.hidden_label(k)]
        hostname = cfg.get("Hostname", "")
        if hostname == (self.c.get("Id") or "")[:12] or hc.get("NetworkMode") == "host":
            hostname = ""
        user = cfg.get("User", "") if cfg.get("User", "") != icfg.get("User", "") else ""
        hc_test = (cfg.get("Healthcheck") or {}).get("Test") or []
        health = ""
        if cfg.get("Healthcheck") and cfg.get("Healthcheck") != icfg.get("Healthcheck"):
            if hc_test[:1] == ["CMD-SHELL"]:
                health = " ".join(hc_test[1:])
            elif hc_test[:1] == ["NONE"]:
                health = "none"
            elif hc_test[:1] == ["CMD"]:
                health = shlex.join(hc_test[1:])
        log = hc.get("LogConfig") or {}
        return {
            "name": self.name,
            "image": cfg.get("Image", ""),
            "command": shlex.join(cmd) if (cmd != icmd or ep != iep) else "",
            "entrypoint": shlex.join(ep) if ep != iep else "",
            "restart": rp.get("Name") or "no",
            "cpus": fmt_num((hc.get("NanoCpus") or 0) / 1e9),
            "memory": fmt_size(hc.get("Memory") or 0),
            "publish": self.ports(),
            "env": env,
            "mount": self.mounts(),
            "net": self.nets(),
            "label": labels,
            "hostname": hostname,
            "run-as": user,
            "device": [d["PathOnHost"] + ":" + d["PathInContainer"]
                       + ("" if d.get("CgroupPermissions", "rwm") in ("rwm", "") else ":" + d["CgroupPermissions"])
                       for d in hc.get("Devices") or []],
            "cap-add": list(hc.get("CapAdd") or []),
            "cap-drop": list(hc.get("CapDrop") or []),
            "privileged": yesno(hc.get("Privileged")),
            "log-driver": log.get("Type", ""),
            "log-opt": [f"{k}={v}" for k, v in sorted((log.get("Config") or {}).items())],
            "health-cmd": health,
        }

    def ports(self) -> List[str]:
        out = []
        for key, binds in sorted((self.hc.get("PortBindings") or {}).items()):
            port, _, proto = key.partition("/")
            suffix = "" if proto in ("", "tcp") else "/" + proto
            for b in binds or [{}]:
                hip, hp = b.get("HostIp", ""), b.get("HostPort", "")
                if hip:
                    hip = f"[{hip}]" if ":" in hip else hip
                    out.append(f"{hip}:{hp}:{port}{suffix}")
                else:
                    out.append(f"{hp}:{port}{suffix}" if hp else f"{port}{suffix}")
        return out

    def mounts(self) -> List[str]:
        out = []
        for m in self.c.get("Mounts") or []:
            t = m.get("Type")
            if t not in ("bind", "volume"):
                continue
            src = m.get("Source") if t == "bind" else m.get("Name")
            opts = [] if m.get("RW", True) else ["ro"]
            prop = m.get("Propagation") or ""
            if prop and prop != "rprivate":
                opts.append(prop)
            keep = ("z", "Z", "nocopy") if t == "bind" else ("nocopy",)   # volumes always report z
            opts += [z for z in (m.get("Mode") or "").split(",") if z in keep]
            out.append(f"{src}:{m.get('Destination')}" + (":" + ",".join(opts) if opts else ""))
        return out

    def nets(self) -> List[str]:
        mode = self.hc.get("NetworkMode") or ""
        if mode in ("host", "none") or mode.startswith("container:"):
            return [mode]
        nets = (self.c.get("NetworkSettings") or {}).get("Networks") or {}
        first = "bridge" if mode == "default" else mode
        names = sorted(nets, key=lambda n: (n != first, n))
        out = []
        for n in names:
            fixed = ((nets[n] or {}).get("IPAMConfig") or {}).get("IPv4Address", "")
            out.append(f"{n}:{fixed}" if fixed else n)
        return out

    def aliases(self, net: str) -> List[str]:
        nets = (self.c.get("NetworkSettings") or {}).get("Networks") or {}
        skip = {(self.c.get("Id") or "")[:12], self.name}
        return [a for a in ((nets.get(net) or {}).get("Aliases") or []) if a not in skip]

    # -- docker create arguments for these values (all fields, plus what isn't in the form)
    def create_args(self, v: Dict[str, object], name: str) -> List[str]:
        cfg, hc, icfg = self.cfg, self.hc, self.icfg
        a = ["--name", name]
        # form fields
        if v["hostname"]:
            a += ["--hostname", v["hostname"]]
        if v["run-as"]:
            a += ["--user", v["run-as"]]
        restart = v["restart"]
        rp = hc.get("RestartPolicy") or {}
        if restart == "on-failure" and rp.get("Name") == "on-failure" and rp.get("MaximumRetryCount"):
            restart = f"on-failure:{rp['MaximumRetryCount']}"
        if restart and restart != "no":
            a += ["--restart", restart]
        if v["cpus"]:
            a += ["--cpus", v["cpus"]]
        if v["memory"]:
            mem = parse_size(v["memory"], "memory")
            a += ["--memory", str(mem)]
            swap = hc.get("MemorySwap") or 0
            old = hc.get("Memory") or 0
            if swap == -1:
                a += ["--memory-swap", "-1"]
            elif swap == old:                       # no swap beyond the limit
                a += ["--memory-swap", str(mem)]
            elif swap and swap != 2 * old:          # 2x is Docker's own default
                a += ["--memory-swap", str(max(swap, mem))]
        for p in v["publish"]:
            a += ["--publish", p]
        for e in v["env"]:
            a += ["--env", e]
        if self.owner == "template":
            a += [f"--env={e}" for e in cfg.get("Env") or [] if e.split("=", 1)[0] in UNRAID_ENV
                  and not any(x.split("=", 1)[0] == e.split("=", 1)[0] for x in v["env"])]
        for m in v["mount"]:
            a += ["--volume", m]
        for l in v["label"]:
            a += ["--label", l]
        a += [f"--label={k}={val}" for k, val in sorted((cfg.get("Labels") or {}).items()) if self.hidden_label(k)]
        for d in v["device"]:
            a += ["--device", d]
        for c in v["cap-add"]:
            a += ["--cap-add", c]
        for c in v["cap-drop"]:
            a += ["--cap-drop", c]
        if v["privileged"] == "yes":
            a.append("--privileged")
        if v["log-driver"]:
            a += ["--log-driver", v["log-driver"]]
        for o in v["log-opt"]:
            a += ["--log-opt", o]
        if v["health-cmd"] == "none":
            a.append("--no-healthcheck")
        elif v["health-cmd"]:
            a += ["--health-cmd", v["health-cmd"]]
        if v["health-cmd"] and v["health-cmd"] != "none":
            h = cfg.get("Healthcheck") or {}
            for key, flag in (("Interval", "--health-interval"), ("Timeout", "--health-timeout"),
                              ("StartPeriod", "--health-start-period")):
                if h.get(key):
                    a += [flag, f"{h[key] // 1000000}ms"]
            if h.get("Retries"):
                a += ["--health-retries", str(h["Retries"])]
        nets = v["net"]
        if nets:
            first, _, ip = nets[0].partition(":") if not nets[0].startswith("container:") else (nets[0], "", "")
            a += ["--network", first]
            if ip:
                a += ["--ip", ip]
            for al in self.aliases(first):
                a += ["--network-alias", al]
        # carried, not in the form
        if cfg.get("Domainname"):
            a += ["--domainname", cfg["Domainname"]]
        if cfg.get("WorkingDir") and cfg.get("WorkingDir") != icfg.get("WorkingDir"):
            a += ["--workdir", cfg["WorkingDir"]]
        if cfg.get("Tty"):
            a.append("--tty")
        if cfg.get("OpenStdin"):
            a.append("--interactive")
        if cfg.get("StopSignal") and cfg.get("StopSignal") != icfg.get("StopSignal"):
            a += ["--stop-signal", cfg["StopSignal"]]
        if cfg.get("StopTimeout") is not None:
            a += ["--stop-timeout", str(cfg["StopTimeout"])]
        if cfg.get("MacAddress"):
            a += ["--mac-address", cfg["MacAddress"]]
        published = {p.split("/")[0].split(":")[-1] for p in v["publish"]}
        for port in sorted(cfg.get("ExposedPorts") or {}):
            if port not in (icfg.get("ExposedPorts") or {}) and port.split("/")[0] not in published:
                a += ["--expose", port]
        for key, flag in (("CpuShares", "--cpu-shares"), ("CpusetCpus", "--cpuset-cpus"),
                          ("CpusetMems", "--cpuset-mems"), ("CpuQuota", "--cpu-quota"),
                          ("CpuPeriod", "--cpu-period"), ("MemoryReservation", "--memory-reservation"),
                          ("OomScoreAdj", "--oom-score-adj"), ("BlkioWeight", "--blkio-weight"),
                          ("CgroupParent", "--cgroup-parent"), ("PidMode", "--pid"), ("UTSMode", "--uts"),
                          ("UsernsMode", "--userns")):
            if _truthy(hc.get(key)):
                a += [flag, str(hc[key])]
        if hc.get("MemorySwappiness") not in (None, -1):
            a += ["--memory-swappiness", str(hc["MemorySwappiness"])]
        if hc.get("PidsLimit") and hc["PidsLimit"] > 0:
            a += ["--pids-limit", str(hc["PidsLimit"])]
        if hc.get("OomKillDisable"):
            a.append("--oom-kill-disable")
        for key, flag in (("Dns", "--dns"), ("DnsSearch", "--dns-search"), ("DnsOptions", "--dns-option"),
                          ("ExtraHosts", "--add-host"), ("SecurityOpt", "--security-opt"),
                          ("GroupAdd", "--group-add"), ("VolumesFrom", "--volumes-from"),
                          ("DeviceCgroupRules", "--device-cgroup-rule")):
            for x in hc.get(key) or []:
                a += [flag, x]
        for k, val in sorted((hc.get("Sysctls") or {}).items()):
            a += ["--sysctl", f"{k}={val}"]
        for u in hc.get("Ulimits") or []:
            a += ["--ulimit", f"{u['Name']}={u['Soft']}:{u['Hard']}"]
        if hc.get("ShmSize") and hc["ShmSize"] != 67108864:
            a += ["--shm-size", str(hc["ShmSize"])]
        for dst, opts in sorted((hc.get("Tmpfs") or {}).items()):
            a += ["--tmpfs", f"{dst}:{opts}" if opts else dst]
        for m in hc.get("Mounts") or []:
            if m.get("Type") == "tmpfs":
                spec = f"type=tmpfs,destination={m['Target']}"
                size = (m.get("TmpfsOptions") or {}).get("SizeBytes")
                if size:
                    spec += f",tmpfs-size={size}"
                a += ["--mount", spec]
        if hc.get("Init"):
            a.append("--init")
        if hc.get("ReadonlyRootfs"):
            a.append("--read-only")
        if hc.get("IpcMode") not in (None, "", "private", "shareable"):
            a += ["--ipc", hc["IpcMode"]]
        if hc.get("Runtime") not in (None, "", "runc"):
            a += ["--runtime", hc["Runtime"]]
        if hc.get("CgroupnsMode") not in (None, "", "private"):
            a += ["--cgroupns", hc["CgroupnsMode"]]
        if hc.get("PublishAllPorts"):
            a.append("--publish-all")
        if hc.get("AutoRemove"):
            a.append("--rm")
        if hc.get("DeviceRequests"):
            a += ["--gpus", "all"]
        # the image, its entrypoint and command
        ep = shlex.split(v["entrypoint"]) if v["entrypoint"] else []
        cmd = shlex.split(v["command"]) if v["command"] else []
        if ep:
            a += ["--entrypoint", ep[0]]
            cmd = ep[1:] + cmd
        a.append(v["image"])
        return a + cmd


def check_container(flag: str, value, owner: str) -> None:
    """Strict checks for values that docker parses itself."""
    items = value if isinstance(value, list) else [value]
    for x in items:
        if flag == "name" and not NAME_RE.match(x):
            raise Refused(f"--name must be letters, digits, _ . - : {x}")
        if flag == "image" and not IMAGE_RE.match(x):
            raise Refused(f"--image must be an image reference like nginx:1.27: {x}")
        if flag == "restart" and x not in RESTARTS:
            raise Refused(f"--restart must be one of {', '.join(RESTARTS)}: {x}")
        if flag == "cpus" and x and not re.fullmatch(r"\d+(\.\d+)?", x):
            raise Refused(f"--cpus must be a number like 1.5: {x}")
        if flag == "memory" and x:
            parse_size(x, "memory")
        if flag == "publish" and not re.fullmatch(
                r"(?:(?:\[[0-9A-Fa-f:]+\]|[0-9.]+):)?(?:\d{0,5}(?:-\d+)?:)?\d+(?:-\d+)?(?:/(?:tcp|udp|sctp))?", x):
            raise Refused(f"--publish must look like 8080:80, 127.0.0.1:8080:80 or 53:53/udp: {x}")
        if flag == "env" and not re.match(r"^[A-Za-z_][A-Za-z0-9_.-]*=", x):
            raise Refused(f"--env must be KEY=VALUE: {x}")
        if flag == "label" and not re.match(r"^[A-Za-z0-9][A-Za-z0-9_./-]*=", x):
            raise Refused(f"--label must be key=value: {x}")
        if flag in ("log-opt",) and not re.match(r"^[A-Za-z0-9_.-]+=", x):
            raise Refused(f"--{flag} must be key=value: {x}")
        if flag == "mount":
            parts = x.split(":")
            if len(parts) not in (2, 3) or not parts[1].startswith("/") or \
                    not (parts[0].startswith("/") or NAME_RE.match(parts[0])) or \
                    (len(parts) == 3 and not set(parts[2].split(",")) <= MOUNT_OPTS):
                raise Refused(f"--mount must be SOURCE:/path[:ro] (SOURCE a volume name or an absolute path): {x}")
        if flag == "net" and not (x in ("host", "none") or x.startswith("container:")
                                  or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*(:[0-9A-Fa-f.:]+)?", x)):
            raise Refused(f"--net must be NETWORK or NETWORK:IP: {x}")
        if flag == "device" and not re.fullmatch(r"/[^:]+(:/[^:]+)?(:[rwm]+)?", x):
            raise Refused(f"--device must be /dev/HOST[:/dev/CONTAINER][:rwm]: {x}")
        if flag in ("cap-add", "cap-drop") and not re.fullmatch(r"[A-Z_]+", x):
            raise Refused(f"--{flag} must be a capability like NET_ADMIN: {x}")
        if flag == "privileged" and x not in ("yes", "no"):
            raise Refused(f"--privileged must be yes or no: {x}")
        if flag == "log-driver" and x and not NAME_RE.match(x):
            raise Refused(f"--log-driver must be a driver name like json-file: {x}")
        if flag == "hostname" and x and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", x):
            raise Refused(f"--hostname must be a host name: {x}")
        if flag == "run-as" and x and not re.fullmatch(r"[A-Za-z0-9_.-]+(:[A-Za-z0-9_.-]+)?", x):
            raise Refused(f"--run-as must be USER or UID[:GID]: {x}")
        if flag in ("command", "entrypoint", "health-cmd") and x:
            try:
                shlex.split(x)
            except ValueError as exc:
                raise Refused(f"--{flag}: {exc}")
    if flag == "net" and isinstance(value, list) and len(value) > 1 and \
            any(x in ("host", "none") or x.startswith("container:") for x in value):
        raise Refused("--net host, none or container: can't be combined with other networks")


def same_ct(flag: str, a: str, b: str) -> bool:
    try:
        if flag == "memory":
            return parse_size(a, flag) == parse_size(b, flag)
        if flag == "cpus":
            return float(a) == float(b)
    except (Refused, ValueError):
        return False
    return False


def container_owner(args) -> str:
    if args.template:
        return "template"
    if args.compose_file:
        return "compose"
    return ""


def container_spec(ct: Container) -> Spec:
    fields = CT_FIELDS if ct.owner != "compose" else [f for f in CT_FIELDS if f[0] in COMPOSE_FIELDS]
    notes = []
    if ct.owner == "compose":
        notes.append(f"compose project {ct.project}, service {ct.service}: changes go into its compose file "
                     "and `docker compose up` re-creates it; its networks are edited in the file (stack edit)")
    if ct.owner == "template":
        notes.append("the Unraid web UI manages it: changes go into its template too, so the web UI agrees")
    bad = ct.unsupported()
    if bad:
        notes.append("a re-create can't carry " + ", ".join(bad) + ": only in-place changes (name, restart, "
                     "cpus, memory, networks) are possible")
    return Spec(fields, ct.now(), notes, ["drop"])


def plan_container(args, want) -> int:
    c = (read_json(args.inspect, []) or [{}])[0]
    img = (read_json(args.image, []) or [{}])[0]
    ct = Container(c, img, container_owner(args))
    spec = container_spec(ct)
    if args.mode == "values":
        print(spec.values())
        return 0
    ch = spec.wanted(want, same_ct)
    for f, v in ch.items():
        check_container(f, v, ct.owner)
    if not ch:
        print(f"'{ct.name}' already has these settings.")
        return NOTHING
    now = spec.now
    new = dict(now)
    new.update(ch)
    plan = Plan()
    for f, v in ch.items():
        plan.change(f, now.get(f), v)
    drop = [m for m in now["mount"] if m not in new["mount"]
            and m.split(":")[1] not in {x.split(":")[1] for x in new["mount"]}]
    if drop and not args.drop:
        raise Refused(f"--mount: this removes {', '.join(drop)} from the container: pass --drop if that is meant")
    if ct.owner == "compose":
        return compose_plan(args, ct, ch, now, plan)
    template = None
    if ct.owner == "template":
        template = template_apply(read(args.template), ch, now, ct)
    if set(ch) <= IN_PLACE and not ("cpus" in ch and not ch["cpus"]) and not ("memory" in ch and not ch["memory"]) \
            and not any(x in ("host", "none") or x.startswith("container:") for x in now["net"] + new["net"]):
        in_place(plan, ct, ch, now, new)
    else:
        bad = ct.unsupported()
        if bad:
            raise Refused(f"--{next(iter(ch))}: this needs a re-create, which can't carry {', '.join(bad)}")
        recreate(plan, ct, new, args)
    if template is not None:
        tpath = f"{TEMPLATE_DIR}/my-{ct.name}.xml"
        newpath = f"{TEMPLATE_DIR}/my-{new['name']}.xml"
        plan.write_file(newpath if newpath == tpath else tpath, read(args.template), template, what="the template")
        if newpath != tpath:
            plan.run(f"mv {q(tpath)} {q(newpath)}")
            auto = "/var/lib/docker/unraid-autostart"
            plan.run(f"[ ! -f {auto} ] || {{ awk -v o={q(ct.name)} -v n={q(new['name'])} "
                     f"'$1 == o {{ $1 = n }} 1' {auto} > {auto}.homelab-new && mv {auto}.homelab-new {auto}; }}")
    plan.emit(args.script, f"Edit container '{ct.name}':")
    return 0


def in_place(plan: Plan, ct: Container, ch, now, new) -> None:
    plan.how = "In place (no re-create):"
    name = ct.name
    upd = []
    if "restart" in ch:
        upd += ["--restart", ch["restart"]]
    if "cpus" in ch:
        upd += ["--cpus", ch["cpus"]]
    if "memory" in ch:
        mem = str(parse_size(ch["memory"], "memory"))
        upd += ["--memory", mem, "--memory-swap", mem if (ct.hc.get("MemorySwap") or 0) != -1 else "-1"]
    if upd:
        plan.run("docker update " + " ".join(q(x) for x in upd) + f" {q(name)} >/dev/null")
    if "net" in ch:
        old = {n.split(":", 1)[0]: n for n in now["net"]}
        want = {n.split(":", 1)[0]: n for n in new["net"]}
        for n, item in old.items():
            if n not in want or want[n] != item:
                plan.run(f"docker network disconnect {q(n)} {q(name)}")
        for n, item in want.items():
            if n not in old or old[n] != item:
                ip = item.split(":", 1)[1] if ":" in item else ""
                al = "".join(f" --alias {q(a)}" for a in ct.aliases(n))
                plan.run(f"docker network connect{' --ip ' + q(ip) if ip else ''}{al} {q(n)} {q(name)}")
        lost = [n for n in old if n in want and ":" not in old[n] and old[n] != want[n]]
        if lost:
            plan.notes.append(f"the address on {', '.join(lost)} changes")
    if "name" in ch:
        plan.run(f"docker rename {q(name)} {q(ch['name'])}")


def recreate(plan: Plan, ct: Container, new, args) -> None:
    old, name = ct.name, new["name"]
    tmp, keep = f"{old}-homelab-new", f"{old}-homelab-old"
    rp = (ct.hc.get("RestartPolicy") or {}).get("Name") or "no"
    plan.how = "Re-create (Docker can't change these in place):"
    lost = []
    if any(":" not in n for n in new["net"] if n not in ("host", "none")):
        lost.append("addresses that aren't fixed (net NAME:IP) may change")
    lost.append(f"it is stopped for the swap; the old one stays as '{keep}' (stopped) until the next edit"
                f" (container rollback {name} puts it back)")
    plan.notes += lost
    create = "docker create " + " ".join(q(x) for x in ct.create_args(new, tmp))
    if name != old:
        plan.run(f"! docker inspect -f . {q(name)} >/dev/null 2>&1", f"fail {q(f'a container named {name} exists')}",
                 show=False)
    plan.run(f"docker rm -f {q(tmp)} >/dev/null 2>&1; {create} >/dev/null", f"fail {q('docker create failed (above): nothing changed')}")
    plan.shown[-1] = create.replace(q(tmp), q(name), 1)
    undo_new = f"docker rm -f {q(tmp)} >/dev/null 2>&1; fail {q('could not attach its networks: nothing changed')}"
    for n in new["net"][1:]:
        net, _, ip = n.partition(":")
        al = "".join(f" --alias {q(a)}" for a in ct.aliases(net))
        plan.run(f"docker network connect{' --ip ' + q(ip) if ip else ''}{al} {q(net)} {q(tmp)}", undo_new)
    back = (f"docker rm -f {q(tmp)} {q(name)} >/dev/null 2>&1; docker rename {q(keep)} {q(old)} 2>/dev/null; "
            f"docker update --restart {q(rp)} {q(old)} >/dev/null; "
            + (f"docker start {q(old)} >/dev/null; " if ct.running else "")
            + f"fail {q('the new container did not start: the old one is back')}")
    plan.raw(f"if docker inspect -f . {q(keep)} >/dev/null 2>&1; then docker rm -f {q(keep)} >/dev/null || fail {q('could not remove the last kept ' + keep)}; fi")
    plan.shown.append(f"docker rm {q(keep)}   (if an earlier edit kept one)")
    if ct.running:
        plan.run(f"docker stop {q(old)} >/dev/null", f"docker rm -f {q(tmp)} >/dev/null 2>&1; fail {q('could not stop it: nothing changed')}")
    plan.run(f"docker update --restart no {q(old)} >/dev/null && docker rename {q(old)} {q(keep)}", back)
    plan.run(f"docker rename {q(tmp)} {q(name)}", back)
    if ct.running:
        plan.run(f"docker start {q(name)} >/dev/null", back)
    plan.raw(f"say {q(f're-created {name}; the old one is {keep}')}")


def rollback_container(args) -> int:
    """Swap a container and its kept -homelab-old (a re-create's way back)."""
    c = (read_json(args.inspect, []) or [{}])[0]
    kept = (read_json(args.kept, []) or [None])[0]
    ct = Container(c, {})
    if not kept:
        raise Refused(f"no '{ct.name}-homelab-old' to go back to")
    plan = Plan()
    name, keep, tmp = ct.name, f"{ct.name}-homelab-old", f"{ct.name}-homelab-swap"
    rp = (ct.hc.get("RestartPolicy") or {}).get("Name") or "no"
    plan.changes.append(f"'{keep}' becomes '{name}' again; the current one becomes '{keep}' (stopped)")
    plan.notes.append(f"restart policy of the restored one: {rp} (the current one's)")
    if ct.running:
        plan.run(f"docker stop {q(name)} >/dev/null")
    plan.run(f"docker update --restart no {q(name)} >/dev/null && docker rename {q(name)} {q(tmp)}")
    plan.run(f"docker rename {q(keep)} {q(name)} && docker update --restart {q(rp)} {q(name)} >/dev/null")
    plan.run(f"docker rename {q(tmp)} {q(keep)}")
    if ct.running:
        plan.run(f"docker start {q(name)} >/dev/null")
    plan.emit(args.script, f"Roll back container '{name}':")
    return 0


# ------------------------------------------------------------------ compose files

def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _skip(line: str) -> bool:
    s = line.strip()
    return not s or s.startswith("#")


def service_body(lines: List[str], svc: str) -> Tuple[int, int, int]:
    """(first, end, indent) of a service's lines in a block-style compose file."""
    top = next((i for i, l in enumerate(lines) if re.match(r"^services\s*:\s*(#.*)?$", l.rstrip("\n"))), None)
    if top is None:
        raise Refused("the compose file has no block-style `services:`: edit it with stack edit")
    sind = None
    i = top + 1
    while i < len(lines):
        l = lines[i]
        if _skip(l):
            i += 1
            continue
        ind = _indent(l)
        if ind == 0:
            break
        sind = sind if sind is not None else ind
        if ind == sind:
            m = re.match(r"^\s*(['\"]?)([^'\":#]+)\1\s*:\s*(#.*)?$", l.rstrip("\n"))
            if m and m.group(2).strip() == svc:
                j = i + 1
                while j < len(lines) and (_skip(lines[j]) or _indent(lines[j]) > sind):
                    j += 1
                while j > i + 1 and _skip(lines[j - 1]):
                    j -= 1
                body = [x for x in lines[i + 1:j] if not _skip(x)]
                if not body:
                    raise Refused(f"service '{svc}' is empty in the compose file")
                return i + 1, j, _indent(body[0])
        i += 1
    raise Refused(f"service '{svc}' isn't written out in the compose file (anchors, extends or another file?): "
                  "edit it with stack edit")


def key_block(lines: List[str], first: int, end: int, kind: int, key: str) -> Optional[Tuple[int, int]]:
    for i in range(first, end):
        l = lines[i]
        if _skip(l) or _indent(l) != kind:
            continue
        if re.match(rf"^\s*['\"]?{re.escape(key)}['\"]?\s*:", l):
            j = i + 1
            while j < end and (_skip(lines[j]) or _indent(lines[j]) > kind
                               or (_indent(lines[j]) == kind and lines[j].lstrip().startswith("- "))):
                j += 1
            while j > i + 1 and _skip(lines[j - 1]):
                j -= 1
            return i, j
    return None


def _scalar(raw: str) -> str:
    raw = re.sub(r"\s+#.*$", "", raw.strip()) if not raw.strip().startswith(("'", '"')) else raw.strip()
    if raw.startswith('"'):
        try:
            return json.loads(raw)
        except ValueError:
            return raw.strip('"')
    if raw.startswith("'"):
        return raw[1:-1].replace("''", "'") if raw.endswith("'") else raw[1:]
    return raw


def parse_pairs(lines: List[str], start: int, end: int, sep_list: str = "=") -> Tuple[str, List[Tuple[str, str, str]]]:
    """A block map (`K: v`) or list (`- K=v`) -> (form, [(key, value, raw line)])."""
    head = lines[start]
    if re.match(r"^\s*['\"]?[^:]+['\"]?\s*:\s*\S", head) and not re.match(r"^\s*[^:]+:\s*(#.*)?$", head):
        raise Refused("written inline in the compose file: edit it with stack edit")
    out, form = [], ""
    for l in lines[start + 1:end]:
        if _skip(l):
            continue
        s = l.strip()
        if s.startswith("- "):
            form = form or "list"
            item = _scalar(s[2:])
            k, _, v = item.partition(sep_list)
            out.append((k, v, l))
        else:
            m = re.match(r"^(['\"]?)([^'\":]+)\1\s*:\s*(.*)$", s)
            if not m:
                raise Refused("a line the edit can't read in the compose file: edit it with stack edit")
            form = form or "map"
            out.append((m.group(2), "" if m.group(3) in ("", "null", "~") else _scalar(m.group(3)), l))
    return form or "map", out


def yaml_str(s: str, escape: bool = True) -> str:
    return json.dumps(s.replace("$", "$$") if escape else s)


def yaml_key(k: str) -> str:
    return k if re.fullmatch(r"[A-Za-z0-9_./-]+", k) else json.dumps(k)


def render(key: str, value, ind: int) -> List[str]:
    pad, sub = " " * ind, " " * (ind + 2)
    if isinstance(value, bool):
        return [f"{pad}{key}: {'true' if value else 'false'}\n"]
    if isinstance(value, list):
        if not value:
            return [f"{pad}{key}: []\n"]
        return [f"{pad}{key}:\n"] + [f"{sub}- {x if isinstance(x, str) and x.startswith(chr(34)) else yaml_str(str(x))}\n"
                                     for x in value]
    if isinstance(value, dict):
        out = [f"{pad}{key}:\n"]
        for k, v in value.items():
            out += render(yaml_key(k), v, ind + 2) if isinstance(v, (dict, list, bool)) else \
                [f"{sub}{yaml_key(k)}: {v if isinstance(v, str) and v.startswith(chr(34)) else yaml_str(str(v))}\n"]
        return out
    return [f"{pad}{key}: {value if isinstance(value, str) and value.startswith(chr(34)) else yaml_str(str(value))}\n"]


def set_key(lines: List[str], svc: str, key: str, value) -> List[str]:
    """Replace (or add, or with None remove) one key of a service."""
    first, end, kind = service_body(lines, svc)
    blk = key_block(lines, first, end, kind, key)
    new = [] if value is None else render(key, value, kind)
    if blk:
        return lines[:blk[0]] + new + lines[blk[1]:]
    return lines[:end] + new + lines[end:]


def merge_pairs(lines, svc, key, now_items: List[str], want_items: List[str], what: str):
    """environment / labels: apply only the keys that changed to the file's
    own block, keeping the others as written (${VAR} included)."""
    first, end, kind = service_body(lines, svc)
    blk = key_block(lines, first, end, kind, key)
    form, pairs = parse_pairs(lines, *blk) if blk else ("map", [])
    nowd = dict(x.split("=", 1) for x in now_items)
    wantd = dict(x.split("=", 1) for x in want_items)
    filed = {k for k, _, _ in pairs}
    for k in nowd:
        if k not in wantd and k not in filed:
            raise Refused(f"--{what}: {k} doesn't come from the service's {key} (env_file or .env?): "
                          "edit it with stack edit")
    entries = []
    for k, v, raw in pairs:
        if k not in wantd:
            continue                      # removed
        if wantd[k] != nowd.get(k):
            entries.append((k, wantd[k], None))
        else:
            entries.append((k, v, raw))
    for k, v in wantd.items():
        if k not in filed:
            entries.append((k, v, None))
    pad = " " * (kind + 2)
    body = [f"{' ' * kind}{key}:\n"] if entries else [f"{' ' * kind}{key}: {{}}\n" if form == "map" else f"{' ' * kind}{key}: []\n"]
    for k, v, raw in entries:
        if raw is not None:
            body.append(raw if raw.endswith("\n") else raw + "\n")
        elif form == "list":
            body.append(f"{pad}- {yaml_str(f'{k}={v}')}\n")
        else:
            body.append(f"{pad}{yaml_key(k)}: {yaml_str(v)}\n")
    if blk:
        return lines[:blk[0]] + body + lines[blk[1]:]
    return lines[:end] + body + lines[end:]


def compose_plan(args, ct: Container, ch, now, plan: Plan) -> int:
    files = [f for f in (args.compose_files or "").split(",") if f]
    if len(files) > 1:
        raise Refused(f"'{ct.name}' comes from several compose files ({', '.join(files)}): edit them with stack edit")
    text = read(args.compose_file)
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    svc = ct.service
    for f, v in ch.items():
        if f == "name":
            lines = set_key(lines, svc, "container_name", v)
        elif f in ("image", "hostname", "restart"):
            lines = set_key(lines, svc, f, v or None)
        elif f == "run-as":
            lines = set_key(lines, svc, "user", v or None)
        elif f == "cpus":
            lines = set_key(lines, svc, "cpus", v or None)
        elif f == "memory":
            lines = set_key(lines, svc, "mem_limit", v or None)
        elif f in ("command", "entrypoint"):
            lines = set_key(lines, svc, f, [yaml_str(x) for x in shlex.split(v)] if v else None)
        elif f == "publish":
            lines = set_key(lines, svc, "ports", v if v else None)
        elif f == "mount":
            pre = ct.project + "_"
            lines = set_key(lines, svc, "volumes", [m[len(pre):] if m.startswith(pre) else m for m in v] or None)
        elif f == "device":
            lines = set_key(lines, svc, "devices", v or None)
        elif f == "cap-add":
            lines = set_key(lines, svc, "cap_add", v or None)
        elif f == "cap-drop":
            lines = set_key(lines, svc, "cap_drop", v or None)
        elif f == "privileged":
            lines = set_key(lines, svc, "privileged", True if v == "yes" else None)
        elif f in ("log-driver", "log-opt"):
            drv = ch.get("log-driver", now["log-driver"])
            opts = dict(x.split("=", 1) for x in ch.get("log-opt", now["log-opt"]))
            lines = set_key(lines, svc, "logging", {"driver": drv, **({"options": opts} if opts else {})})
        elif f == "health-cmd":
            if not v:
                lines = set_key(lines, svc, "healthcheck", None)
            elif v == "none":
                lines = set_key(lines, svc, "healthcheck", {"disable": True})
            else:
                h = ct.cfg.get("Healthcheck") or {}
                hc = {"test": ["CMD-SHELL", v]}
                for k, name in (("Interval", "interval"), ("Timeout", "timeout"), ("StartPeriod", "start_period")):
                    if h.get(k):
                        hc[name] = f"{h[k] // 1000000}ms"
                if h.get("Retries"):
                    hc["retries"] = str(h["Retries"])
                lines = set_key(lines, svc, "healthcheck", hc)
        elif f == "env":
            lines = merge_pairs(lines, svc, "environment", now["env"], v, "env")
        elif f == "label":
            lines = merge_pairs(lines, svc, "labels", now["label"], v, "label")
    new = "".join(lines)
    path = args.compose_path
    wd = args.compose_dir
    base = f"cd {q(wd)} && docker compose -p {q(ct.project)}"
    plan.how = f"Through its compose file ({path}); compose re-creates service '{svc}':"
    plan.write_file(path, text, new, validate=f"{base} -f {{}} config --quiet", what="the new compose file")
    plan.run(f"{base} -f {q(path)} up -d --no-deps {q(svc)}",
             f"cp -p {q(path + '.homelab-bak')} {q(path)}; {base} -f {q(path)} up -d --no-deps {q(svc)}; "
             f"fail {q('up failed (above): the old file is back')}")
    # as stack up: what was deployed is kept, so stack rollback goes back to before this edit
    plan.run(f"cd {q(wd)} && mkdir -p .homelab && rm -rf .homelab/previous && {{ [ ! -d .homelab/deployed ] || "
             f"mv .homelab/deployed .homelab/previous; }} && mkdir .homelab/deployed && cp {q(path)} .homelab/deployed/ "
             "&& { [ ! -f .env ] || cp .env .homelab/deployed/; }", "say 'could not record the deployed files'", show=False)
    plan.emit(args.script, f"Edit container '{ct.name}':")
    return 0


# ------------------------------------------------------------------ Unraid templates

EXTRA_FLAGS = {"entrypoint": ["--entrypoint"], "hostname": ["--hostname", "-h"], "run-as": ["--user", "-u"],
               "restart": ["--restart"], "cpus": ["--cpus"], "memory": ["--memory", "-m", "--memory-swap"],
               "cap-add": ["--cap-add"], "cap-drop": ["--cap-drop"], "log-driver": ["--log-driver"],
               "log-opt": ["--log-opt"], "health-cmd": ["--health-cmd", "--no-healthcheck"]}
NO_VALUE = {"--no-healthcheck"}


def extra_params(text: str, field: str, value) -> str:
    try:
        toks = shlex.split(text or "")
    except ValueError:
        raise Refused(f"--{field}: the template's ExtraParams can't be read: edit it in the Unraid web UI")
    names = EXTRA_FLAGS[field]
    out, i = [], 0
    while i < len(toks):
        t = toks[i]
        name = t.split("=", 1)[0]
        if name in names:
            i += 1 if ("=" in t or name in NO_VALUE) else 2
            continue
        out.append(t)
        i += 1
    vals = value if isinstance(value, list) else ([value] if value else [])
    for v in vals:
        if field == "health-cmd" and v == "none":
            out.append("--no-healthcheck")
        elif field == "restart" and v == "no":
            continue
        elif field == "memory":
            out += [f"--memory={v}", f"--memory-swap={v}"]
        else:
            out.append(f"{names[0]}={v}")
    return shlex.join(out)


def _config(root, kind: str) -> List[ET.Element]:
    return [c for c in root.findall("Config") if c.get("Type") == kind]


def _new_config(root, kind: str, name: str, target: str, value: str, mode: str = "") -> None:
    el = ET.SubElement(root, "Config", {"Name": name, "Target": target, "Default": "", "Mode": mode,
                                        "Description": "", "Type": kind, "Display": "always",
                                        "Required": "false", "Mask": "false"})
    el.text = value
    el.tail = "\n  "


def _set_text(root, tag: str, value: str) -> None:
    el = root.find(tag)
    if el is None:
        el = ET.SubElement(root, tag)
        el.tail = "\n  "
    el.text = value


def template_apply(text: str, ch, now, ct: Container) -> str:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise Refused(f"the Unraid template can't be read ({exc}): edit it in the Unraid web UI")
    for f, v in ch.items():
        if f == "name":
            _set_text(root, "Name", v)
        elif f == "image":
            _set_text(root, "Repository", v)
        elif f == "command":
            _set_text(root, "PostArgs", v)
        elif f == "privileged":
            _set_text(root, "Privileged", "true" if v == "yes" else "false")
        elif f in EXTRA_FLAGS:
            el = root.find("ExtraParams")
            _set_text(root, "ExtraParams", extra_params(el.text if el is not None else "", f, v))
        elif f == "net":
            if len(v) > 1:
                raise Refused("--net: an Unraid template has one network: add more in the web UI (Post Arguments)")
            net, _, ip = (v[0] if v else "none").partition(":")
            _set_text(root, "Network", net)
            _set_text(root, "MyIP", ip)
        elif f == "publish":
            want = {}
            for p in v:
                m = re.fullmatch(r"(?:(\d+):)?(\d+)(?:/(tcp|udp))?", p)
                if not m:
                    raise Refused(f"--publish: a template port is HOST:CONTAINER[/udp]: {p}")
                want[(m.group(2), m.group(3) or "tcp")] = m.group(1) or m.group(2)
            for el in _config(root, "Port"):
                key = (el.get("Target"), el.get("Mode") or "tcp")
                if key in want:
                    el.text = want.pop(key)
                else:
                    root.remove(el)
            for (port, proto), host in want.items():
                _new_config(root, "Port", f"Port {port}", port, host, proto)
        elif f in ("env", "label"):
            kind = "Variable" if f == "env" else "Label"
            nowd = dict(x.split("=", 1) for x in now[f])
            wantd = dict(x.split("=", 1) for x in v)
            els = {el.get("Target"): el for el in _config(root, kind)}
            for k in nowd:
                if k not in wantd and k in els:
                    root.remove(els[k])
            for k, val in wantd.items():
                if nowd.get(k) == val:
                    continue
                if k in els:
                    els[k].text = val
                else:
                    _new_config(root, kind, k, k, val)
        elif f == "mount":
            want = {}
            for m in v:
                src, dst, *opt = m.split(":")
                want[dst] = (src, (opt[0] if opt else "rw"))
            for el in _config(root, "Path"):
                t = el.get("Target")
                if t in want:
                    el.text, mode = want.pop(t)
                    el.set("Mode", mode)
                else:
                    root.remove(el)
            for dst, (src, mode) in want.items():
                _new_config(root, "Path", dst, dst, src, mode)
        elif f == "device":
            for el in _config(root, "Device"):
                root.remove(el)
            for d in v:
                parts = d.split(":")
                if len(parts) > 1 and parts[1] != parts[0] or len(parts) > 2:
                    raise Refused(f"--device: a template device keeps its path: {d}")
                _new_config(root, "Device", parts[0], "", parts[0])
    body = ET.tostring(root, encoding="unicode")
    return '<?xml version="1.0"?>\n' + body + "\n"


# ------------------------------------------------------------------ networks

NET_FIELDS = [("name", "one"), ("driver", "one"), ("subnet", "one"), ("gateway", "one"), ("ip-range", "one"),
              ("parent", "one"), ("internal", "one"), ("attachable", "one"), ("label", "list"), ("opt", "list")]


def net_now(n: dict) -> Dict[str, object]:
    ipam = ((n.get("IPAM") or {}).get("Config") or [{}])
    first = ipam[0] if ipam else {}
    opts = dict(n.get("Options") or {})
    parent = opts.pop("parent", "")
    return {"name": n.get("Name", ""), "driver": n.get("Driver", ""), "subnet": first.get("Subnet", ""),
            "gateway": first.get("Gateway", ""), "ip-range": first.get("IPRange", ""), "parent": parent,
            "internal": yesno(n.get("Internal")), "attachable": yesno(n.get("Attachable")),
            "label": [f"{k}={v}" for k, v in sorted((n.get("Labels") or {}).items())],
            "opt": [f"{k}={v}" for k, v in sorted(opts.items())]}


def net_create(v) -> List[str]:
    a = ["docker", "network", "create", "--driver", v["driver"] or "bridge"]
    for k in ("subnet", "gateway", "ip-range"):
        if v[k]:
            a += [f"--{k}", v[k]]
    if v["parent"]:
        a += ["--opt", f"parent={v['parent']}"]
    if v["internal"] == "yes":
        a.append("--internal")
    if v["attachable"] == "yes":
        a.append("--attachable")
    for l in v["label"]:
        a += ["--label", l]
    for o in v["opt"]:
        a += ["--opt", o]
    return a + [v["name"]]


def _in_subnet(ip: str, subnet: str) -> bool:
    import ipaddress
    try:
        return ipaddress.ip_address(ip) in ipaddress.ip_network(subnet, strict=False)
    except ValueError:
        return False


def plan_network(args, want) -> int:
    n = (read_json(args.inspect, []) or [{}])[0]
    users = read_json(args.users, []) or []
    now = net_now(n)
    notes = []
    labels = n.get("Labels") or {}
    if "com.docker.compose.network" in labels:
        notes.append(f"compose project {labels.get('com.docker.compose.project')} owns it: edit its compose file (stack edit)")
    spec = Spec(NET_FIELDS, now, notes, ["drop"])
    if args.mode == "values":
        print(spec.values())
        return 0
    if now["name"] in ("bridge", "host", "none"):
        raise Refused(f"'{now['name']}' is one of Docker's own networks: it can't be changed")
    if "com.docker.compose.network" in labels:
        raise Refused(f"'{now['name']}' belongs to compose project {labels.get('com.docker.compose.project')}: "
                      "edit its compose file (stack edit)")
    ch = spec.wanted(want)
    if not ch:
        print(f"'{now['name']}' already has these settings.")
        return NOTHING
    for f, v in ch.items():
        for x in (v if isinstance(v, list) else [v]):
            if f in ("name", "parent") and x and not NAME_RE.match(x):
                raise Refused(f"--{f} must be letters, digits, _ . - : {x}")
            if f == "driver" and x not in ("bridge", "macvlan", "ipvlan", "overlay"):
                raise Refused(f"--driver must be bridge, macvlan, ipvlan or overlay: {x}")
            if f in ("subnet", "ip-range") and x and not re.fullmatch(r"[0-9A-Fa-f.:]+/\d+", x):
                raise Refused(f"--{f} must be a CIDR like 192.0.2.0/24: {x}")
            if f == "gateway" and x and not re.fullmatch(r"[0-9A-Fa-f.:]+", x):
                raise Refused(f"--gateway must be an IP address: {x}")
            if f in ("internal", "attachable"):
                parse_yesno(x, f)
            if f in ("label", "opt") and not re.match(r"^[A-Za-z0-9][A-Za-z0-9_./-]*=", x):
                raise Refused(f"--{f} must be key=value: {x}")
    new = dict(now)
    new.update(ch)
    plan = Plan()
    for f, v in ch.items():
        plan.change(f, now.get(f), v)
    name, old = new["name"], now["name"]
    plan.how = "Re-create (Docker can't change a network in place):"
    conns = []
    for c in users:
        cname = (c.get("Name") or "").lstrip("/")
        ep = ((c.get("NetworkSettings") or {}).get("Networks") or {}).get(old) or {}
        fixed = (ep.get("IPAMConfig") or {}).get("IPv4Address", "")
        aliases = [a for a in ep.get("Aliases") or [] if a not in (cname, (c.get("Id") or "")[:12])]
        if fixed and new["subnet"] and not _in_subnet(fixed, new["subnet"]):
            if not args.drop:
                raise Refused(f"--subnet: {cname}'s fixed address {fixed} isn't in {new['subnet']}: pass --drop to "
                              "reconnect it without a fixed address")
            plan.notes.append(f"{cname} loses its fixed address {fixed}")
            fixed = ""
        mode = (c.get("HostConfig") or {}).get("NetworkMode")
        if name != old and mode in (old, n.get("Id")):
            raise Refused(f"--name: it is {cname}'s main network, which Docker only changes by re-creating {cname}: "
                          f"give {cname} another first network (container edit {cname} --net ...) first")
        conns.append((cname, fixed, aliases))
    if conns:
        plan.notes.append("these lose the network for a moment and are reconnected: " + ", ".join(c[0] for c in conns))
    plan.notes.append("if a step fails, the old network is created again and they are reconnected")
    back = " ".join(q(x) for x in net_create(now))
    reconnect = lambda net: "; ".join(
        f"docker network connect{' --ip ' + q(ip) if ip else ''}{''.join(' --alias ' + q(a) for a in al)} {q(net)} {q(c)} >/dev/null 2>&1"
        for c, ip, al in conns) or ":"
    for c, _, _ in conns:
        plan.run(f"docker network disconnect -f {q(old)} {q(c)}")
    plan.run(f"docker network rm {q(old)} >/dev/null", f"{reconnect(old)}; fail {q('could not remove it: nothing changed')}")
    plan.run(" ".join(q(x) for x in net_create(new)) + " >/dev/null",
             f"{back} >/dev/null; {reconnect(old)}; fail {q('docker network create failed (above): the old network is back')}")
    plan.raw("failed=''")
    for c, ip, al in conns:
        plan.run(f"docker network connect{' --ip ' + q(ip) if ip else ''}{''.join(' --alias ' + q(a) for a in al)} "
                 f"{q(name)} {q(c)}", f"failed=\"$failed {c}\"")
    plan.raw("[ -z \"$failed\" ] || fail \"the network is changed, but these are not on it again:$failed\"")
    plan.emit(args.script, f"Edit network '{old}':")
    return 0


# ------------------------------------------------------------------ volumes

VOL_FIELDS = [("name", "one"), ("driver", "one"), ("label", "list"), ("opt", "list")]


def plan_volume(args, want) -> int:
    vol = (read_json(args.inspect, []) or [{}])[0]
    users = read_json(args.users, []) or []
    images = {i.get("Id"): i for i in (read_json(args.images, []) or [])}
    now = {"name": vol.get("Name", ""), "driver": vol.get("Driver", "local"),
           "label": [f"{k}={v}" for k, v in sorted((vol.get("Labels") or {}).items())],
           "opt": [f"{k}={v}" for k, v in sorted((vol.get("Options") or {}).items())]}
    notes = []
    if (vol.get("Labels") or {}).get("com.docker.compose.project"):
        notes.append("a compose project owns it: edit its compose file (stack edit)")
    spec = Spec(VOL_FIELDS, now, notes)
    if args.mode == "values":
        print(spec.values())
        return 0
    if (vol.get("Labels") or {}).get("com.docker.compose.project"):
        raise Refused(f"'{now['name']}' belongs to compose project {vol['Labels']['com.docker.compose.project']}: "
                      "edit its compose file (stack edit)")
    ch = spec.wanted(want)
    if not ch:
        print(f"'{now['name']}' already has these settings.")
        return NOTHING
    for f, v in ch.items():
        for x in (v if isinstance(v, list) else [v]):
            if f in ("name", "driver") and not NAME_RE.match(x):
                raise Refused(f"--{f} must be letters, digits, _ . - : {x}")
            if f in ("label", "opt") and not re.match(r"^[A-Za-z0-9][A-Za-z0-9_./-]*=", x):
                raise Refused(f"--{f} must be key=value: {x}")
    if not IMAGE_RE.match(args.copy_image or ""):
        raise Refused(f"--copy-image must be an image reference: {args.copy_image}")
    new = dict(now)
    new.update(ch)
    old, name = now["name"], new["name"]
    plan = Plan()
    for f, v in ch.items():
        plan.change(f, now.get(f), v)
    plan.how = "Re-create (Docker can't change a volume): its data is copied"
    keep = f"{old}-homelab-old"
    cts = []
    for c in users:
        owner = "compose" if ((c.get("Config") or {}).get("Labels") or {}).get("com.docker.compose.project") else ""
        ct = Container(c, images.get(c.get("Image")) or {}, owner)
        if owner:
            raise Refused(f"'{ct.name}' (compose project {ct.project}) uses it: edit the compose file (stack edit)")
        bad = ct.unsupported()
        if bad:
            raise Refused(f"'{ct.name}' uses it and can't be re-created here ({', '.join(bad)})")
        cts.append(ct)
    create = lambda v: " ".join(q(x) for x in ["docker", "volume", "create", "--driver", v["driver"]]
                                + sum((["--label", l] for l in v["label"]), [])
                                + sum((["--opt", o] for o in v["opt"]), []) + [v["name"]])
    copy = lambda a, b: (f"docker run --rm -v {q(a + ':/from:ro')} -v {q(b + ':/to')} {q(args.copy_image)} "
                         "sh -c 'cp -a /from/. /to/'")
    running = [ct for ct in cts if ct.running]
    if cts:
        plan.notes.append("these use it and are stopped, removed and created again unchanged (but for the volume): "
                          + ", ".join(ct.name for ct in cts))
    if name == old:
        plan.notes.append(f"its data is copied to '{keep}' first, kept as the way back")
    else:
        plan.notes.append(f"the old volume '{old}' is kept until you remove it")
    plan.notes.append("if a step fails, the containers are created again as they were, on the old volume")

    def made(ct, vol):
        v = dict(ct.now())
        v["mount"] = [(vol + m[len(old):]) if m.split(":")[0] == old else m for m in v["mount"]]
        out = ["docker create " + " ".join(q(x) for x in ct.create_args(v, ct.name)) + " >/dev/null"]
        for n in v["net"][1:]:
            net, _, ip = n.partition(":")
            out.append(f"docker network connect{' --ip ' + q(ip) if ip else ''} {q(net)} {q(ct.name)}")
        if ct.running:
            out.append(f"docker start {q(ct.name)} >/dev/null")
        return out

    # restore: the containers as they were, on the old volume (its data back from the copy if it went).
    names = " ".join(q(ct.name) for ct in cts)
    restore = ["restore() {"]
    if cts:
        restore.append(f"  docker rm -f {names} >/dev/null 2>&1")
    if name == old:
        restore.append(f"  docker volume inspect {q(old)} >/dev/null 2>&1 || {{ {create(now)} >/dev/null && {copy(keep, old)}; }}")
    for ct in cts:
        restore += [f"  {c} 2>/dev/null" for c in made(ct, old)]
    restore.append('  fail "$1"\n}')
    plan.raw("\n".join(restore))
    for ct in running:
        plan.run(f"docker stop {q(ct.name)} >/dev/null")
    restart_all = "; ".join(f"docker start {q(ct.name)} >/dev/null 2>&1" for ct in running) or ":"
    if name == old:
        plan.run(f"docker volume create {q(keep)} >/dev/null && {copy(old, keep)}",
                 f"{restart_all}; fail {q('could not copy the data: nothing changed')}")
    else:
        plan.run(f"{create(new)} >/dev/null && {copy(old, name)}",
                 f"{restart_all}; fail {q('could not create or copy: nothing changed')}")
    for ct in cts:
        plan.run(f"docker rm {q(ct.name)} >/dev/null", f"restore {q('could not remove ' + ct.name + ': put back as it was')}")
    if name == old:
        plan.run(f"docker volume rm {q(old)} >/dev/null && {create(new)} >/dev/null && {copy(keep, name)}",
                 f"restore {q('could not re-create the volume: put back as it was')}")
    for ct in cts:
        for c in made(ct, name):
            plan.run(c, f"restore {q('could not create ' + ct.name + ' again (above): put back as it was')}")
    plan.emit(args.script, f"Edit volume '{old}':")
    return 0


# ------------------------------------------------------------------ images

def plan_image(args, want) -> int:
    img = (read_json(args.inspect, []) or [{}])[0]
    used = [u for u in read(args.users).split() if u]
    tags = sorted(img.get("RepoTags") or [])
    spec = Spec([("tag", "list")], {"tag": tags}, [], ["drop"])
    if args.mode == "values":
        print(spec.values())
        return 0
    ch = spec.wanted(want)
    if not ch:
        print("it already has these tags.")
        return NOTHING
    new = ch["tag"]
    for t in new:
        if not IMAGE_RE.match(t) or "@" in t:
            raise Refused(f"--tag must be a reference like repo/name:tag: {t}")
    if not new and used:
        raise Refused(f"--tag: {', '.join(used)} use it, so it keeps at least one tag")
    if not new and not args.drop:
        raise Refused("--tag: removing every tag deletes the image: pass --drop if that is meant")
    plan = Plan()
    plan.change("tag", tags, new)
    iid = img.get("Id", "")
    for t in new:
        if t not in tags:
            plan.run(f"docker tag {q(iid)} {q(t)}")
    for t in tags:
        if t not in new:
            plan.run(f"docker rmi {q(t)} >/dev/null")
    plan.emit(args.script, f"Edit image {iid[7:19]}:")
    return 0


# ------------------------------------------------------------------ Proxmox

PVE_CT = [("hostname", "one"), ("cores", "one"), ("cpulimit", "one"), ("memory", "one"), ("swap", "one"),
          ("onboot", "one"), ("startup", "one"), ("notes", "one"), ("protection", "one"),
          ("features", "one"), ("tag", "list"), ("net", "list"), ("mp", "list"), ("resize", "list")]
PVE_VM = [("name", "one"), ("sockets", "one"), ("cores", "one"), ("cpu", "one"), ("memory", "one"),
          ("balloon", "one"), ("onboot", "one"), ("startup", "one"), ("notes", "one"),
          ("protection", "one"), ("boot", "one"), ("agent", "one"), ("ciuser", "one"), ("tag", "list"),
          ("net", "list"), ("ipconfig", "list"), ("resize", "list")]
PVE_BOOL = {"onboot", "protection"}
PVE_STR = re.compile(r"^[A-Za-z0-9=,._:/@+;%-]*$")
DISK_RE = re.compile(r"^(rootfs|mp\d+|(?:ide|sata|scsi|virtio|efidisk|tpmstate)\d+)$")
TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_+.-]*$")          # Proxmox's pve-tag
NOTES_MAX = 8192                                                # Proxmox's limit on a description


def notes_out(text: str) -> str:
    """Notes (Proxmox's description) as one line: a line break is \\n, a backslash \\\\."""
    return text.replace("\\", "\\\\").replace("\n", "\\n")


def notes_in(text: str) -> str:
    """notes_out backwards; any other backslash stays as typed."""
    return re.sub(r"\\([n\\])", lambda m: "\n" if m.group(1) == "n" else "\\", text)


class Shell(str):
    """An argument that is already sh code: not quoted again."""


def sh_text(text: str) -> str:
    """text as one sh word on one line: line breaks through printf %b, which
    only reads backslashes (every one doubled here, so no \\c or \\0)."""
    if "\n" not in text:
        return q(text)
    return Shell('"$(printf %b ' + q(text.replace("\\", "\\\\").replace("\n", "\\n")) + ')"')


def pve_parse(text: str) -> Dict[str, str]:
    conf: Dict[str, str] = {}
    desc: List[str] = []
    for line in text.splitlines():
        if line.startswith("["):
            break                                      # snapshots follow
        if line.startswith("#"):                       # the config file: one line each, encoded
            desc.append(unquote(line[1:]))
            continue
        k, sep, v = line.partition(":")
        if sep:
            conf[k.strip()] = v.strip()
    if "description" in conf:                          # pct/qm config encode it (%0A, %3A, UTF-8)
        conf["description"] = unquote(conf["description"])
    elif desc:
        conf["description"] = "\n".join(desc)
    return conf


def _size_of(spec: str) -> str:
    m = re.search(r"(?:^|,)size=([0-9.]+[KMGT]?)", spec)
    return m.group(1) if m else ""


def pve_now(kind: str, conf: Dict[str, str]) -> Tuple[Dict[str, object], List[str]]:
    fields = PVE_CT if kind == "ct" else PVE_VM
    now: Dict[str, object] = {}
    notes = []
    for f, k in fields:
        if k == "one":
            v = conf.get("description" if f == "notes" else f, "")
            if f in PVE_BOOL:
                v = yesno(v == "1")
            if f == "notes":
                v = notes_out(v.rstrip("\n"))
            now[f] = v
    now["tag"] = [t for t in re.split(r"[;, ]+", conf.get("tags", "")) if t]
    idx = lambda p: sorted((int(k[len(p):]), v) for k, v in conf.items() if re.fullmatch(rf"{p}\d+", k))
    now["net"] = [f"{i}:{v}" for i, v in idx("net")]
    if kind == "ct":
        now["mp"] = [f"{i}:{re.sub(r',?size=[0-9.]+[KMGT]?', '', v)}" for i, v in idx("mp")]
    else:
        now["ipconfig"] = [f"{i}:{v}" for i, v in idx("ipconfig")]
    disks = []
    for k, v in sorted(conf.items()):
        if DISK_RE.match(k) and "media=cdrom" not in v and _size_of(v):
            disks.append(f"{k}={_size_of(v)}")
    now["resize"] = disks
    return now, notes


def _bytes(s: str) -> int:
    m = re.fullmatch(r"([0-9.]+)([KMGT]?)", s.upper())
    if not m:
        return -1
    return int(float(m.group(1)) * {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}[m.group(2)])


def plan_pve(args, want) -> int:
    kind, vmid = args.kind, args.vmid
    conf = pve_parse(read(args.config))
    fields = PVE_CT if kind == "ct" else PVE_VM
    now, notes = pve_now(kind, conf)
    spec = Spec(fields, now, notes, ["then-restart"] + (["drop"] if kind == "ct" else []))
    if args.mode == "values":
        print(spec.values())
        return 0
    ch = spec.wanted(want, lambda f, a, b: f == "notes" and notes_in(a) == notes_in(b))
    if not ch:
        print(f"{'container' if kind == 'ct' else 'VM'} {vmid} already has these settings.")
        return NOTHING
    tool = "pct" if kind == "ct" else "qm"
    sets: List[str] = []
    dels: List[str] = []
    resizes: List[Tuple[str, str]] = []
    plan = Plan()
    for f, v in ch.items():
        plan.change(f, now.get(f), v)
        if f == "tag":
            for t in v:
                if not TAG_RE.match(t):
                    raise Refused(f"--tag must be letters, digits and _ + . - (one tag per --tag): {t}")
            if v:
                sets += ["--tags", ";".join(dict.fromkeys(v))]
            else:
                dels.append("tags")
        elif f in ("net", "mp", "ipconfig"):
            old = {i.split(":", 1)[0]: i.split(":", 1)[1] for i in now[f]}
            new: Dict[str, str] = {}
            free = 0
            for item in v:
                n, sep, spec_ = item.partition(":")
                if not (sep and n.isdigit()):
                    spec_, n = item, ""
                if not PVE_STR.match(spec_):
                    raise Refused(f"--{f}: only letters, digits and = , . _ : / @ + ; % - : {item}")
                if not n:
                    while str(free) in old or str(free) in new:
                        free += 1
                    n = str(free)
                new[n] = spec_
            for n, s in new.items():
                if old.get(n) != s:
                    if f == "mp" and n in old:
                        size = _size_of(conf.get(f"mp{n}", ""))
                        s = s + (f",size={size}" if size and "size=" not in s else "")
                    sets += [f"--{f}{n}", s]
            for n in old:
                if n not in new:
                    if f == "mp" and not args.drop:
                        raise Refused(f"--mp: removing mp{n} detaches that volume from it: pass --drop if that is meant")
                    dels.append(f"{f}{n}")
        elif f == "resize":
            old = dict(i.split("=", 1) for i in now["resize"])
            for item in v:
                disk, sep, size = item.partition("=")
                if not sep or not DISK_RE.match(disk) or _bytes(size) < 0:
                    raise Refused(f"--resize must be DISK=SIZE like {'rootfs=20G' if kind == 'ct' else 'scsi0=40G'}: {item}")
                if disk not in old:
                    raise Refused(f"--resize: {disk} isn't one of its disks ({', '.join(old) or 'none'})")
                if _bytes(size) < _bytes(old[disk]):
                    raise Refused(f"--resize: {disk} is {old[disk]}; disks only grow, never shrink")
                if _bytes(size) > _bytes(old[disk]):
                    resizes.append((disk, size))
        else:
            if f in PVE_BOOL:
                v = "1" if parse_yesno(v, f) else "0"
            elif f in ("cores", "sockets", "memory", "swap", "balloon") and v and not v.isdigit():
                raise Refused(f"--{f} must be a whole number{' (MiB)' if f in ('memory', 'swap', 'balloon') else ''}: {v}")
            elif f == "cpulimit" and v and not re.fullmatch(r"\d+(\.\d+)?", v):
                raise Refused(f"--cpulimit must be a number like 1.5: {v}")
            elif f in ("hostname", "name") and v and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", v):
                raise Refused(f"--{f} must be a host name: {v}")
            elif f == "notes":
                v = notes_in(v)
                if len(v.encode("utf-8")) > NOTES_MAX:
                    raise Refused(f"--notes is longer than Proxmox keeps ({NOTES_MAX} bytes)")
            elif v and not PVE_STR.match(v):
                raise Refused(f"--{f}: only letters, digits and = , . _ : / @ + ; % - : {v}")
            opt = "description" if f == "notes" else f
            if v == "":
                dels.append(opt)
            else:
                sets += [f"--{opt}", sh_text(v) if f == "notes" else v]
    if not (sets or dels or resizes):
        print(f"{'container' if kind == 'ct' else 'VM'} {vmid} already has these settings.")
        return NOTHING
    if sets or dels:
        plan.run(f"{tool} set {vmid} " + " ".join(x if isinstance(x, Shell) else q(x) for x in sets) + (f" --delete {q(','.join(dels))}" if dels else ""))
    for disk, size in resizes:
        plan.run(f"{tool} resize {vmid} {q(disk)} {q(size)}")
    plan.raw(f"if {tool} pending {vmid} 2>/dev/null | grep -qE '^(new|del)'; then say 'some changes wait for a restart:'; "
             f"{tool} pending {vmid} | grep -E '^(new|del)' | sed 's/^/      /'; echo PENDING; fi")
    plan.emit(args.script, f"Edit {'container' if kind == 'ct' else 'VM'} {vmid}:")
    return 0


# ------------------------------------------------------------------ libvirt VMs (Unraid)

VM_FIELDS = [("name", "one"), ("vcpus", "one"), ("memory", "one"), ("autostart", "one"), ("nic", "list"),
             ("resize", "list")]


def vm_now(root, autostart: bool, disks: Dict[str, Tuple[str, int]]) -> Dict[str, object]:
    mem = root.find("memory")
    unit = {"b": 1, "bytes": 1, "KiB": 1024, "k": 1024, "MiB": 1024 ** 2, "M": 1024 ** 2,
            "GiB": 1024 ** 3, "G": 1024 ** 3}
    size = int(mem.text.strip()) * unit.get(mem.get("unit", "KiB"), 1024) if mem is not None and mem.text else 0
    nics = []
    for i in root.findall("devices/interface"):
        src = i.find("source")
        parts = []
        if src is not None and src.get("bridge"):
            parts.append(f"bridge={src.get('bridge')}")
        elif src is not None and src.get("network"):
            parts.append(f"network={src.get('network')}")
        mac = i.find("mac")
        if mac is not None:
            parts.append(f"mac={mac.get('address')}")
        model = i.find("model")
        if model is not None:
            parts.append(f"model={model.get('type')}")
        nics.append(",".join(parts))
    return {"name": root.findtext("name", ""), "vcpus": (root.findtext("vcpu") or "").strip(),
            "memory": fmt_size(size), "autostart": yesno(autostart), "nic": nics,
            "resize": [f"{dev}={fmt_size(cap) or cap}" for dev, (_, cap) in sorted(disks.items())]}


def plan_vm(args, want) -> int:
    xml = read(args.xml)
    root = ET.fromstring(xml)
    disks = {}
    for line in read(args.disks).splitlines():
        dev, path, cap = (line.split("\t") + ["", "", ""])[:3]
        if dev and path and cap.isdigit():
            disks[dev] = (path, int(cap))
    running = args.state == "running"
    now = vm_now(root, args.autostart == "yes", disks)
    spec = Spec(VM_FIELDS, now, [], ["then-restart"])
    if args.mode == "values":
        print(spec.values())
        return 0
    ch = spec.wanted(want, same_ct)
    if not ch:
        print(f"VM '{now['name']}' already has these settings.")
        return NOTHING
    plan = Plan()
    name = now["name"]
    changed_xml = False
    for f, v in ch.items():
        plan.change(f, now.get(f), v)
        if f == "name":
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]*", v):
                raise Refused(f"--name must be letters, digits, space _ . - : {v}")
            if running:
                raise Refused("--name: a running VM can't be renamed: shut it down first")
        elif f == "vcpus":
            if not v.isdigit() or int(v) < 1:
                raise Refused(f"--vcpus must be a whole number: {v}")
            root.find("vcpu").text = v
            topo = root.find("cpu/topology")
            if topo is not None:
                s, t = int(topo.get("sockets", "1")), int(topo.get("threads", "1"))
                if int(v) % (s * t):
                    raise Refused(f"--vcpus: {v} doesn't fit its CPU topology ({s} sockets x {t} threads): change it with raw")
                topo.set("cores", str(int(v) // (s * t)))
            pins = root.findall("cputune/vcpupin")
            if pins and len(pins) != int(v):
                plan.notes.append(f"it pins {len(pins)} vCPUs: the pinning is left as it is (raw changes it)")
            changed_xml = True
        elif f == "memory":
            kib = parse_size(v, "memory") // 1024
            for tag in ("memory", "currentMemory"):
                el = root.find(tag)
                if el is not None:
                    el.text = str(kib)
                    el.set("unit", "KiB")
            changed_xml = True
        elif f == "autostart":
            parse_yesno(v, "autostart")
        elif f == "nic":
            devs = root.find("devices")
            old = {}
            for i in devs.findall("interface"):
                mac = i.find("mac")
                old[mac.get("address").lower() if mac is not None else id(i)] = i
            keep = set()
            for item in v:
                d = dict(p.split("=", 1) for p in item.split(",") if "=" in p)
                if not d or set(d) - {"bridge", "network", "mac", "model"} or not all(re.fullmatch(r"[A-Za-z0-9:._-]+", x) for x in d.values()):
                    raise Refused(f"--nic must be bridge=br0[,mac=..][,model=virtio]: {item}")
                el = old.get(d.get("mac", "").lower())
                if el is None:
                    el = ET.SubElement(devs, "interface", {"type": "network" if "network" in d else "bridge"})
                    el.tail = "\n    "
                    if d.get("mac"):
                        ET.SubElement(el, "mac", {"address": d["mac"]})
                    ET.SubElement(el, "source", {})
                    ET.SubElement(el, "model", {"type": d.get("model", "virtio-net")})
                keep.add(id(el))
                src = el.find("source")
                if "bridge" in d:
                    el.set("type", "bridge")
                    src.attrib.clear()
                    src.set("bridge", d["bridge"])
                elif "network" in d:
                    el.set("type", "network")
                    src.attrib.clear()
                    src.set("network", d["network"])
                if "model" in d:
                    m = el.find("model")
                    if m is None:
                        m = ET.SubElement(el, "model")
                    m.set("type", d["model"])
            for el in devs.findall("interface"):
                if id(el) not in keep:
                    devs.remove(el)
            changed_xml = True
        elif f == "resize":
            if running:
                raise Refused("--resize: shut the VM down first (a disk grows while it is off)")
            olds = dict(i.split("=", 1) for i in now["resize"])
            for item in v:
                dev, sep, size = item.partition("=")
                if not sep or dev not in disks:
                    raise Refused(f"--resize must be DISK=SIZE for one of {', '.join(disks) or 'no disks'}: {item}")
                nb = parse_size(size, "resize")
                if nb < disks[dev][1]:
                    raise Refused(f"--resize: {dev} is {olds.get(dev)}; disks only grow, never shrink")
                if nb > disks[dev][1]:
                    plan.run(f"qemu-img resize {q(disks[dev][0])} {nb}")
    if not changed_xml and not plan.script and "autostart" not in ch and "name" not in ch:
        print(f"VM '{name}' already has these settings.")
        return NOTHING
    if changed_xml:
        body = ET.tostring(root, encoding="unicode")
        mark = "HOMELAB_EOF_vm"
        plan.files.append((f"VM '{name}' (virsh dumpxml)", xml, body))
        plan.raw(f"vmxml=$(mktemp) || fail 'mktemp failed: nothing changed'\ncat > \"$vmxml\" <<'{mark}'\n{body}\n{mark}")
        plan.run('virsh define "$vmxml" >/dev/null', f"rm -f \"$vmxml\"; fail {q('virsh define refused it (above): nothing changed')}")
        plan.shown[-1] = "virsh define <the changed XML>"
        plan.raw('rm -f "$vmxml"')
        if running:
            plan.notes.append("it is running: the new definition applies at its next start")
            plan.raw("echo PENDING")
    if "autostart" in ch:
        plan.run(f"virsh autostart {'' if ch['autostart'] == 'yes' else '--disable '}{q(name)} >/dev/null")
    if "name" in ch:
        plan.run(f"virsh domrename {q(name)} {q(ch['name'])} >/dev/null")
    plan.emit(args.script, f"Edit VM '{name}':")
    return 0


# ------------------------------------------------------------------ main

def main(argv: List[str]) -> int:
    p = argparse.ArgumentParser(prog="edit.py")
    p.add_argument("mode", choices=["values", "plan", "rollback"])
    p.add_argument("kind", choices=["container", "network", "volume", "image", "ct", "vm", "libvirt"])
    p.add_argument("--want")
    p.add_argument("--script", default="/dev/null")
    p.add_argument("--inspect")
    p.add_argument("--image")
    p.add_argument("--images")
    p.add_argument("--users")
    p.add_argument("--kept")
    p.add_argument("--template")
    p.add_argument("--compose-file")
    p.add_argument("--compose-path")
    p.add_argument("--compose-dir")
    p.add_argument("--compose-files")
    p.add_argument("--copy-image", default="alpine:3.20")
    p.add_argument("--config")
    p.add_argument("--vmid", default="")
    p.add_argument("--xml")
    p.add_argument("--disks")
    p.add_argument("--state", default="")
    p.add_argument("--autostart", default="no")
    p.add_argument("--drop", action="store_true")
    args = p.parse_args(argv)
    try:
        want = read_want(args.want)
        if args.mode == "rollback":
            return rollback_container(args)
        if args.kind == "container":
            return plan_container(args, want)
        if args.kind == "network":
            return plan_network(args, want)
        if args.kind == "volume":
            return plan_volume(args, want)
        if args.kind == "image":
            return plan_image(args, want)
        if args.kind in ("ct", "vm"):
            return plan_pve(args, want)
        return plan_vm(args, want)
    except Refused as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (ValueError, KeyError, ET.ParseError) as exc:
        print(f"can't read what is there now: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
