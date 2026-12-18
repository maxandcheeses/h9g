#!/usr/bin/env python3
"""Edit plans for h9g playbooks (docs/STANDARD.md §7.8): the shared part
(Spec, Plan, sizes, quoting, the command line: run()), and the plans for a
Proxmox config and a libvirt domain. A pack adds its own kinds with a
module that imports this one and calls run() with its handlers (the docker
pack's lib/dkedit.py: containers, compose files, Unraid templates,
networks, volumes, images).

A playbook fetches what something is now (a Proxmox config, a libvirt
domain, docker inspect...) into local files and asks this helper, which
only reads those files and writes a plan:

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
from typing import Callable, Dict, List, Optional, Tuple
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


def same_ct(flag: str, a: str, b: str) -> bool:
    try:
        if flag == "memory":
            return parse_size(a, flag) == parse_size(b, flag)
        if flag == "cpus":
            return float(a) == float(b)
    except (Refused, ValueError):
        return False
    return False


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

def parser(prog: str, kinds) -> argparse.ArgumentParser:
    """Every kind's arguments: a kind ignores the ones it doesn't read."""
    p = argparse.ArgumentParser(prog=prog)
    p.add_argument("mode", choices=["values", "plan", "rollback"])
    p.add_argument("kind", choices=list(kinds))
    for a in ("--want", "--inspect", "--image", "--images", "--users", "--kept", "--template", "--compose-file",
              "--compose-path", "--compose-dir", "--compose-files", "--config", "--xml", "--disks"):
        p.add_argument(a)
    p.add_argument("--script", default="/dev/null")
    p.add_argument("--copy-image", default="alpine:3.20")
    p.add_argument("--vmid", default="")
    p.add_argument("--state", default="")
    p.add_argument("--autostart", default="no")
    p.add_argument("--drop", action="store_true")
    return p


def run(argv: List[str], handlers: Dict[str, Callable], rollback: Optional[Callable] = None,
        prog: str = "edit.py", errors: Tuple[type, ...] = ()) -> int:
    """The command line: `values|plan KIND ...` runs handlers[KIND](args,
    want); `rollback KIND ...` runs rollback(args) where there is one. Exit 0
    a plan, 3 nothing to change, 2 refused (the reason on stderr), 1 when
    what is there now can't be read."""
    args = parser(prog, handlers).parse_args(argv)
    try:
        want = read_want(args.want)
        if args.mode == "rollback":
            if rollback is None:
                raise Refused(f"a {args.kind} has no rollback")
            return rollback(args)
        return handlers[args.kind](args, want)
    except Refused as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (ValueError, KeyError, ET.ParseError) + tuple(errors) as exc:
        print(f"can't read what is there now: {exc}", file=sys.stderr)
        return 1


def main(argv: List[str]) -> int:
    return run(argv, {"ct": plan_pve, "vm": plan_pve, "libvirt": plan_vm})


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
