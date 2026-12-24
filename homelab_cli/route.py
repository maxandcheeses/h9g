"""The host-first command line:

    h9g [platform] <host> <command> [args]

    h9g pve-ha shell             h9g pve-ha ct shutdown 101
    h9g pve-ha logs -f           h9g pve-ha vm 104 reset
    h9g pve-ha debug cluster     h9g unraid ct restart plex
    h9g pve-ha guests -o wide    h9g pve-ha pct set 101 --memory 2048
    h9g pve-ha -- uptime         h9g ha recovery diagnose
    h9g hosts                    h9g proxmox

A host's commands are built-ins (info, logs, guests, help, --) plus every
playbook on its platform's page and on playbooks/linux, named by file
(ct.sh is "ct") or by its `@aliases`. Everything after the command belongs
to the playbook: one with an `@args:` header gets the words unchanged and
parses them itself. A group (a folder of one-action playbooks) takes the
action as its first word (`h9g ha recovery unblock`), or runs its @default;
the rest go to that action's playbook. Playbooks run with the host filled in (TARGET_*), so the
runtime and the confirmations match the live view.
"""

import argparse
import sys
import time
import re
import shlex
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import discovery, hosts as H, packs, prefs, protocol

# The guest verbs (STANDARD.md §7.1): `h9g <host> <kind/name> <verb>` and
# the live view's keys, each the action of that name of the v3 resource the
# guest's kind comes from (GuestSource). stop/reset are the hard versions of
# shutdown/reboot.
POWER = ("start", "shutdown", "stop", "reboot", "reset")
GUEST_ACTIONS = POWER + ("info", "shell", "logs", "edit")
GUEST_VERB_NAMES = GUEST_ACTIONS + ("raw", "rollback", "update", "attach")   # manifest.GUEST_VERBS
GUEST_RE_PLACEHOLDER = ("VMID", "NAME", "GUEST")
HOST_BUILTINS = ("info", "logs", "guests", "help")
TOOL_COMMANDS = ("hosts", "packs", "ui", "help")


class RouteError(Exception):
    """A command that can't run. `code` is the exit status: 2 (the default)
    for a usage error, such as an unknown host or command; 1 when something
    failed along the way (docs/STANDARD.md §4)."""

    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


@dataclass
class Env:
    root: str
    settings: Callable[[], Dict[str, str]]
    run: Callable[[str, List[str], Dict[str, str]], int]                       # attached
    capture: Callable[[str, List[str], Dict[str, str]], Tuple[int, str, str]]  # quiet
    stream: Optional[Callable[[str, List[str], Dict[str, str]], Any]] = None   # runner.Stream
    terminal: Optional[Callable[..., Any]] = None                                # runner.Terminal (+ rows, cols)
    keep: Optional[Callable[..., Any]] = None      # keeper.start(run, calls): it outlives the live view


# ------------------------------------------------------------------ actions

# Names only the core's playbooks/linux/ answers to: a pack can't stand in
# for your interactive shell or the `--` command (docs/PACKS.md).
CORE_ONLY = ("shell", "command")
INTERNAL_PREFIX = "--h9g-"     # the runner's own (inputs.INTERNAL_PREFIX): never from the command line


def playbooks(root: str) -> List[discovery.Script]:
    """The core's playbooks, then every usable pack's."""
    scripts, _ = discovery.discover_all(root)
    return scripts


class Books(dict):
    """A host's playbooks by name. Asking for one it hasn't (a pack that isn't
    installed, trusted or unchanged) is a RouteError that says so."""

    def __init__(self, root: str, host: H.Host):
        super().__init__()
        self.root, self.host = root, host
        self.inside: set = set()   # names that run only inside its guests (Proxmox CTs' docker playbooks)

    def __missing__(self, name: str):
        raise RouteError(missing_playbook(self.root, self.host, name), code=1)

    def add(self, s: "discovery.Script", for_host: bool) -> None:
        """Adds a playbook under its name (`<pack>:<name>` when a pack's loses
        a clash), once; not for_host: it runs only for the host's guests."""
        name = s.short
        if (s.pack is not None and name in CORE_ONLY) or any(o is s for o in self.values()):
            return
        if name in self:
            if s.pack is None or f"{s.pack.name}:{name}" in self:
                return
            name = f"{s.pack.name}:{name}"
        self[name] = s
        if not for_host:
            self.inside.add(name)


def missing_playbook(root: str, host: H.Host, name: str) -> str:
    """Why `name` isn't one of a host's playbooks: the packs that can't be used."""
    _, warnings = discovery.pack_scripts(root)
    why = ("; " + "; ".join(warnings)) if warnings else \
        f" (no pack in packs/ has a {H.PAGE.get(host.platform, host.platform)}/{name} playbook)"
    return f"{host.name} ({host.platform}) has no '{name}' playbook{why}"


def unusable_pack_hint(root: str, host: H.Host, word: str) -> str:
    """"; '<word>' is in pack X, which is disabled (...)" when a pack that
    can't be used (disabled, untrusted, changed...) has a playbook of that
    name (v3, or an old-format one on a page of the host's capabilities); "" otherwise."""
    pages = {H.PAGE.get(c, c) for c in host.caps}
    for pack in packs.all_packs(root):
        if pack.usable or pack.manifest is None:
            continue
        base = pack.manifest.playbooks_dir.rstrip("/") + "/"
        for f in pack.files:
            rel = f.path[len(base):] if f.path.startswith(base) else ""
            parts = rel.split("/")
            v3 = len(parts) >= 2 and parts[0] == word and parts[1] == "playbook.json"
            old = f.executable and len(parts) >= 2 and parts[0] in pages and parts[1].rsplit(".", 1)[0] == word
            if v3 or old:
                return f"; '{word}' is in pack {pack.name}, which is {pack.state} ({pack.problem})"
    return ""


def ranked_playbooks(root: str, host: H.Host, caps: Sequence[str], own: str = "",
                     host_packs: bool = True) -> "Books":
    """Name -> playbook: the v3 playbooks whose `for` names one of `caps`,
    ranked by them (on one word the core before packs, packs in name order;
    `own`, a platform name, counts as the first word). The first gets the
    bare name; a pack playbook that loses a clash is `<pack>:<name>`.
    host_packs: only the packs the host shows (<PREFIX>_PACKS)."""
    out = Books(root, host)
    scripts = [s for s in playbooks(root) if not s.group]   # core first, packs in name order
    for cap in caps:
        for s in scripts:
            if host_packs and s.pack is not None and not host.shows_pack(s.pack.name):
                continue
            words = s.platforms if s.platforms is not None else [s.category]
            if cap in words or (own and cap == caps[0] and own in words):
                out.add(s, True)
    return out


def host_playbooks(root: str, host: H.Host) -> Dict[str, discovery.Script]:
    """Action name -> playbook for a host (STANDARD.md §7.10): the v3
    playbooks whose `for` names one of its capabilities (ranked_playbooks,
    as host.caps: its platform's first, linux last), then those `for:
    guest:<kind>` of its guest kinds (`inside`: offered on its guests, no
    host action)."""
    out = ranked_playbooks(root, host, host.caps, own=host.platform)
    kinds = set(H.GUEST_KINDS.get(host.platform, ()))
    for s in playbooks(root):                        # about its guests (guest:ct): offered on them only
        if not s.group and kinds & set(guest_kinds(s)):
            out.add(s, False)
    out.pop("command", None)   # reached with `--`
    if not host.has_guests:
        out.pop("guests", None)
    return out


def guest_kinds(script: discovery.Script) -> List[str]:
    """`@guests: ct, vm` -> ["ct", "vm"]."""
    return [k.strip() for k in script.meta.get("guests", "").split(",") if k.strip()]


def guest_playbooks(root: str, host: H.Host, kind: str) -> Dict[str, discovery.Script]:
    """The playbooks a guest of this kind offers: those about it (`for:
    guest:<kind>`, run on the host with --h9g-guest), then those that run
    inside it (STANDARD.md §7.10: its entry's capabilities, and its probes',
    which run before one is used)."""
    out = {n: s for n, s in listed_playbooks(root, host, inside=True).items() if kind in guest_kinds(s)}
    for n, s in inside_books(root, host, kind).items():
        if not s.hidden and not s.denied and n not in out and n not in ("shell", "debug"):   # the verbs have those
            out[n] = s
    return out


def inside_books(root: str, host: H.Host, kind: str) -> Dict[str, discovery.Script]:
    """Every playbook that could run inside a guest of this kind: its entry's
    capabilities and its probes' (not yet run)."""
    ent = entrances(root, Context(host)).get(kind)
    if ent is None:
        return {}
    e = ent.res.enter.get(kind) or ent.res.enter.get("*")
    return Context(host, ((kind, "-"),), caps=tuple(e.is_) + tuple(ent.res.probe)).books(root)


def guest_playbook_call(env: "Env", host: H.Host, guest: H.Guest, name: str) -> "Call":
    """Run playbook `name` on one guest: what the live view's action menu
    does. One about the guest gets it as --h9g-guest; one inside it runs in
    its context (probing first when it needs a probe's capability)."""
    books = guest_playbooks(env.root, host, guest.kind)
    if name not in books:
        raise RouteError(f"'{name}' doesn't run on {H.KIND_LABEL.get(guest.kind, guest.kind)} guests")
    script = books[name]
    if guest.kind in guest_kinds(script):
        return script.id, guest_args(host, guest.id, script), host.settings(env.settings())
    ctx = enter(env, Context(host), guest.ref)
    found = context_playbook(env, ctx, name)
    if found is None:
        raise RouteError(f"'{name}' doesn't run in {ctx.label}")
    return found[1].id, ctx.args(), ctx.settings(env)


@dataclass
class Context:
    """Where a playbook runs (docs/STANDARD.md §7.10): a host, or rows
    entered from it (`ct/105`, then `container/plex`). Each entered row adds
    its entry's exec words to `inner` (H9G_INNER: lib/common.sh's SSH_INNER),
    and its capabilities are its entry's `is` words plus those its probes
    found; probes not yet run wait in `probes` (word -> command)."""
    host: H.Host
    path: Tuple[Tuple[str, str], ...] = ()          # (kind, id) words entered
    inner: str = ""
    inner_tty: str = ""
    caps: Tuple[str, ...] = ()
    probes: Dict[str, str] = field(default_factory=dict)
    found: Tuple[str, ...] = ()                     # the capabilities its probes found
    open: str = ""                                  # its entry's `open`: the resource kind `o` opens
    target: Dict[str, str] = field(default_factory=dict)   # TARGET_* of a VM entered over ssh (none: the host's)
    via: str = ""                                   # how that ssh step was chosen, for messages

    def settings(self, env: "Env") -> Dict[str, str]:
        """A run's settings here: the host's, or a VM's own TARGET_* in place of its."""
        out = self.host.settings(env.settings())
        if self.target:
            out = {k: v for k, v in out.items() if not k.startswith("TARGET_")}
            out.update(self.target)
        return out

    @property
    def name(self) -> str:
        return "/".join(f"{k}/{i}" for k, i in self.path)

    @property
    def label(self) -> str:
        return " ".join([self.host.name] + [f"{k}/{i}" for k, i in self.path])

    def args(self) -> List[str]:
        """A run's arguments for it (the runner's H9G_CONTEXT, H9G_INNER[_TTY]); none on the host."""
        if not self.path:
            return []
        out = ["--h9g-context", self.name, "--h9g-inner", self.inner]
        return out + (["--h9g-inner-tty", self.inner_tty] if self.inner_tty and self.inner_tty != self.inner else [])

    def books(self, root: str, extra: Sequence[str] = ()) -> "Books":
        """Its playbooks: the host's, or inside a row those whose `for` names
        its capabilities (and `extra` words: a probe's, before it runs)."""
        if not self.path:
            return host_playbooks(root, self.host)       # type: ignore[return-value]
        out = ranked_playbooks(root, self.host, tuple(self.caps) + tuple(extra), host_packs=False)
        out.pop("command", None)
        out.pop("guests", None)
        return out


@dataclass
class Entrance:
    """A resource whose rows can be entered from a context, for one word kind."""
    script: discovery.Script         # its playbook (the Group)
    res: Any                         # its manifest.Resource
    entry: Any                       # its manifest.Entry for this kind


def entrances(root: str, ctx: Context, extra: Sequence[str] = ()) -> Dict[str, Entrance]:
    """Word kind -> what enters rows of that kind from ctx: resources with
    `enter`, by KIND value (`ct`, `vm`), or for "*" by the resource kind and
    its guest kinds (`container`, `docker`). The first playbook wins.
    extra: capabilities to count as well (a waiting probe's)."""
    out: Dict[str, Entrance] = {}
    books = ctx.books(root, extra)
    for name, s in books.items():
        m = getattr(s, "v3", None)
        if m is None or not s.is_group or s.denied or name in books.inside:
            continue
        allowed = s.allowed_actions()                 # type: ignore[attr-defined]
        for rk, r in m.resources.items():
            if r.list not in allowed:
                continue
            for k, e in r.enter.items():
                for word in ([rk] + list(r.guests) if k == "*" else [k]):
                    out.setdefault(word, Entrance(s, r, e))
    return out


def entrance(env: "Env", ctx: Context, kind: str) -> Entrance:
    """What enters `kind` rows from ctx, running a waiting probe when only its
    capability has one (a CT's containers need docker)."""
    ent = entrances(env.root, ctx).get(kind)
    if ent is not None:
        return ent
    for w in list(ctx.probes):
        ent = entrances(env.root, ctx, (w,)).get(kind)
        if ent is not None:
            if not probe(env, ctx, w):
                raise RouteError(f"{ctx.label}: '{kind}' rows need {w}, which it hasn't", code=1)
            return ent
    have = ", ".join(entrances(env.root, ctx, tuple(ctx.probes))) or "nothing"
    raise RouteError(f"{ctx.label}: can't enter a '{kind}' (can enter: {have})")


def context_rows(env: "Env", ctx: Context, ent: Entrance) -> List[Dict[str, str]]:
    """The rows of an entrance's resource in ctx (its list action, read-only), by column."""
    cols = ent.res.columns
    rc, out, err = env.capture(ent.script.id, ["--action", ent.res.list, *ctx.args()], ctx.settings(env))
    got = protocol.parse(out)
    if rc != 0:
        why = (err.strip() or "\n".join(got.logs).strip()).splitlines()
        raise RouteError(f"{ctx.label}: can't list {ent.res.title}: " + (why[-1] if why else f"exit {rc}"), code=1)
    return [{c: (cells[i].strip() if i < len(cells) else "") for i, c in enumerate(cols)} for cells in got.rows]


def _holds(when: Dict[str, str], row: Dict[str, str]) -> Optional[str]:
    """None when a `when` holds for the row, else why not."""
    for col, want in when.items():
        if row.get(col, "") != want:
            return f"{col.lower()} is {row.get(col, '') or 'empty'}, not {want}"
    return None


def _fill(words: Sequence[str], row: Dict[str, str], pattern: str) -> str:
    """An entry's words with {COLUMN}s from the row, each value checked
    against the resource's id_pattern and shell-quoted."""
    def one(m: "re.Match") -> str:
        v = row.get(m.group(1), "")
        if not v or not re.match(pattern, v) or "\n" in v:
            raise RouteError(f"can't enter: {m.group(1)} '{v}' isn't a safe value")
        return v
    return " ".join(shlex.quote(re.sub(r"\{([A-Z][A-Z0-9_-]*)\}", one, w)) for w in words)


def enter(env: "Env", ctx: Context, word: str) -> Context:
    """The context inside one row (`ct/105`, `container/plex`; on a Proxmox
    host a bare VMID), checked: its resource lists it, its entry's `when`
    holds, and its values are safe. Its probes wait until a playbook needs them."""
    kind, _, ident = word.partition("/") if "/" in word else ("", "", word)
    where = ctx.label
    if kind:
        cands = [entrance(env, ctx, kind)]
    elif not ctx.path and ctx.host.platform == "proxmox" and ident.isdigit():
        ents = entrances(env.root, ctx)
        cands = list({id(e): e for k, e in ents.items() if k in ("ct", "vm")}.values())
    else:
        raise RouteError(f"{where}: rows are entered as KIND/ID")
    for ent in cands:
        r = ent.res
        for row in context_rows(env, ctx, ent):
            rkind = row.get("KIND", "") or kind
            if ident not in (row.get(r.id, ""), row.get("NAME", "")) or (kind and "KIND" in row and rkind != kind):
                continue
            e = r.enter.get(rkind) or r.enter.get("*")
            if e is None:
                raise RouteError(f"{where}: {rkind}/{ident} can't be entered")
            why = _holds(e.when, row)
            if why:
                raise RouteError(f"{where}: can't enter {rkind}/{ident}: {why}")
            return inside(env, ctx, ent, row, rkind)
    raise RouteError(f"{where}: no {kind or 'guest'} '{ident}'", code=1)


def inside(env: "Env", ctx: Context, ent: Entrance, row: Dict[str, str], kind: str) -> Context:
    """The context inside a row already listed (by column; enter checked its
    `when`): its exec words added to ctx's (none: a part of the place, the
    same connection), or for an ssh entry the VM as the target (ssh_target);
    its probes waiting. A VM's target carries on inside it."""
    r = ent.res
    e = r.enter.get(kind) or r.enter["*"]
    probes = {w: p.run for w, p in r.probe.items() if _holds(p.when, row) is None}
    if e.ssh:
        target, via = ssh_target(env, ctx, kind, row, e.ssh)
        return Context(ctx.host, ctx.path + ((kind, row.get(r.id, "")),), "", "", tuple(e.is_), probes,
                       open=e.open, target=target, via=via)
    step = _fill(e.exec, row, r.id_pattern)
    tty = _fill(e.tty, row, r.id_pattern) if e.tty else step
    join = lambda a, b: f"{a} {b}" if a and b else a or b   # noqa: E731
    return Context(ctx.host, ctx.path + ((kind, row.get(r.id, "")),), join(ctx.inner, step),
                   join(ctx.inner_tty or ctx.inner, tty), tuple(e.is_), probes, open=e.open,
                   target=ctx.target, via=ctx.via)


ADDRESS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:%-]*$")
ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def link_key(host: H.Host, kind: str, ident: str) -> str:
    """The setting that links a host's guest to an ssh config entry:
    `<PREFIX>_GUEST_<KIND>_<ID>_SSH` (PVE_GUEST_VM_101_SSH)."""
    prefix = host.key[:-len("_HOST")] if host.key.endswith("_HOST") else host.key
    word = re.sub(r"[^A-Z0-9]", "_", f"{kind}_{ident}".upper())
    return f"{prefix}_GUEST_{word}_SSH"


def vm_user_key(host: H.Host) -> str:
    """The setting naming the user for a VM reached by its address
    (PVE_VM_SSH_USER, UNRAID_VM_SSH_USER): the platform's ssh port setting's prefix."""
    port_key = H.PLATFORM_DEFAULTS.get(host.platform, ("", ""))[0]
    return (port_key[:-len("_SSH_PORT")] if port_key.endswith("_SSH_PORT") else host.platform.upper()) + "_VM_SSH_USER"


def ssh_target(env: "Env", ctx: Context, kind: str, row: Dict[str, str], column: str) -> Tuple[Dict[str, str], str]:
    """Where an ssh entry connects (STANDARD.md §7.10 rule 5), the first of:
    a linked ssh config entry (link_key), an h9g host with the row's address
    or whose <PREFIX>_GUEST_OF names it, else its address through the host
    (ProxyJump, as vm_user_key, keys only). (TARGET_*, which) or a RouteError."""
    if ctx.path:
        raise RouteError(f"{ctx.label}: an ssh entry only from a host (not inside {ctx.name})")
    host, settings = ctx.host, env.settings()
    ident = row.get("ID", "") or row.get("NAME", "")
    ref = f"{kind}/{ident}"
    base = {"TARGET_PLATFORM": "linux"}
    alias = settings.get(link_key(host, kind, ident), "").strip()
    if alias:
        if not ALIAS_RE.match(alias):
            raise RouteError(f"{link_key(host, kind, ident)}: not an ssh config Host: {alias!r}")
        return {**base, "TARGET_ALIAS": alias}, f"ssh config entry {alias}"
    addresses = [a for a in re.split(r"[\s,]+", row.get(column.strip("{}"), "")) if a]
    hosts = H.all_hosts(settings)
    other = H.guest_host(hosts, host, [ref, f"{kind}/{row.get('NAME', '')}"]) \
        or next((h for h in hosts if h is not host and h.value in addresses), None)
    if other is not None:
        mine = {k: v for k, v in other.settings(settings).items() if k.startswith("TARGET_")}
        return mine, f"h9g host {other.name}"
    addr = next((a for a in addresses if ADDRESS_RE.match(a) and not a.startswith("127.")), "")
    if not addr:
        raise RouteError(f"{host.name}: {ref} has no address (no guest agent?): link an ssh config entry "
                         f"(a on it: link ssh entry, or {link_key(host, kind, ident)}=<Host>)", code=1)
    hs = host.settings(settings)
    jump = hs.get("TARGET_ALIAS") or (f"{hs['TARGET_USER']}@" if hs.get("TARGET_USER") else "") \
        + hs.get("TARGET_HOST", "") + (f":{hs['TARGET_PORT']}" if hs.get("TARGET_PORT") else "")
    user = settings.get(vm_user_key(host), "").strip() or "root"
    if not ALIAS_RE.match(user):
        raise RouteError(f"{vm_user_key(host)}: not a user name: {user!r}")
    return {**base, "TARGET_HOST": addr, "TARGET_USER": user, "TARGET_PORT": "22", "TARGET_JUMP": jump}, \
        f"{user}@{addr} via {host.name}"


def knew(ctx: Context, known: Dict[str, bool]) -> Context:
    """Fills in probe answers already had (the live view's): a yes adds its
    word, a no drops the probe; the rest still wait."""
    for w, ok in known.items():
        if w in ctx.probes:
            del ctx.probes[w]
            if ok:
                ctx.caps, ctx.found = tuple(ctx.caps) + (w,), tuple(ctx.found) + (w,)
    return ctx


def probe(env: "Env", ctx: Context, word: str) -> bool:
    """Runs a waiting probe (read-only, through the core's command playbook
    in ctx); true adds its word to ctx.caps."""
    cmd = ctx.probes.pop(word, None)
    if cmd is None:
        return word in ctx.caps
    rc, _, _ = env.capture("command", ["--command", cmd, *ctx.args()], ctx.settings(env))
    if rc == 0:
        ctx.caps = tuple(ctx.caps) + (word,)
        ctx.found = tuple(ctx.found) + (word,)
    return rc == 0


def context_playbook(env: "Env", ctx: Context, word: str) -> Optional[Tuple[str, discovery.Script]]:
    """(name, playbook) for a word in ctx, running a waiting probe when only
    that probe's capability has it (compose in a CT runs `command -v
    docker` first). None when nothing has it; a failed probe says so."""
    books = ctx.books(env.root)
    name = resolve(books, word)
    if name is not None or not ctx.path:
        return (name, books[name]) if name is not None else None
    for w in list(ctx.probes):
        more = ctx.books(env.root, (w,))
        name = resolve(more, word)
        if name is not None:
            if not probe(env, ctx, w):
                raise RouteError(f"'{word}' needs {w}, which {ctx.label} hasn't", code=1)
            return name, more[name]
    return None


def run_in_context(env: "Env", ctx: Context, word: str, args: List[str]) -> int:
    """A playbook (and its action words) inside a context."""
    found = context_playbook(env, ctx, word)
    if found is None:
        names = ", ".join(n for n, s in ctx.books(env.root, tuple(ctx.probes)).items() if not s.hidden) or "none"
        raise RouteError(f"no command '{word}' in {ctx.label} (commands there: {names})")
    _, script = found
    if any(a.startswith(INTERNAL_PREFIX) for a in args):
        raise RouteError(f"{INTERNAL_PREFIX}* arguments are h9g's own")
    if script.v3 is None:
        raise RouteError(f"{script.id} isn't a v3 playbook: it can't run inside {ctx.label}")
    try:
        picked, rest = discovery.pick_action(script, args)
    except LookupError as exc:
        raise RouteError(f"{ctx.label} {exc}")
    words = ["--action", picked.v3.name] + (v3_row_word(picked, rest) if picked.v3 is not None
                                            and picked.v3.on not in ("", "host") else rest)
    return env.run(script.id, words + ctx.args(), ctx.settings(env))


def run_path(env: "Env", host: H.Host, refs: List[str], args: List[str]) -> int:
    """`h9g <host> ct/105 container/plex [verb|playbook] [args]`: enters every
    word but the last; the last is a row of that context, then a guest verb
    (its resource's action of that name) or a playbook inside it."""
    ctx = Context(host)
    for r in refs[:-1]:
        ctx = enter(env, ctx, r)
    last = refs[-1]
    verb = args[0] if args else "info"
    if verb in GUEST_VERB_NAMES:
        kind, _, ident = last.partition("/")
        ent = entrance(env, ctx, kind)
        if any(a.startswith(INTERNAL_PREFIX) for a in args[1:]):
            raise RouteError(f"{INTERNAL_PREFIX}* arguments are h9g's own")
        if ent.script.allowed_actions().get(verb) is None:   # type: ignore[attr-defined]
            raise RouteError(f"{ent.script.id} has no '{verb}' for {kind} rows")
        row = ["--h9g-target", ident] + (["--h9g-row", f"KIND={kind}"] if "KIND" in ent.res.columns else [])
        return env.run(ent.script.id, ["--action", verb, *row, *args[1:], *ctx.args()], ctx.settings(env))
    return run_in_context(env, enter(env, ctx, last), args[0], args[1:])


@dataclass
class GuestSource:
    """A v3 resource whose rows are a host's guests (`"guests": [kinds]`,
    docs/STANDARD.md §15): the guests table lists them, and the guest verbs
    on a guest of its kinds are its actions of that name."""
    book: str                        # the playbook's name on the host
    script: discovery.Script         # the playbook (its Group)
    kind: str                        # the resource kind (container)
    res: Any                         # its manifest.Resource

    def action(self, verb: str) -> Optional[discovery.Script]:
        """Its action for a guest verb (on its kind), if it has one the access rules allow."""
        a = self.script.allowed_actions().get(verb)   # type: ignore[attr-defined]
        return a if a is not None and a.v3 is not None and a.v3.on == self.kind else None

    def guests(self, rows: List[List[str]]) -> List[H.Guest]:
        """Its list action's rows as guests, by column name (KIND ID STATUS
        NAME HOST CPU MEM MAXMEM UPTIME INFO ADDRESSES; the id is its `id`
        column, the kind its only one without KIND). Rows of other kinds are dropped."""
        cols = self.res.columns

        def cell(cells: List[str], col: str) -> str:
            i = cols.index(col) if col in cols else -1
            return cells[i].strip() if 0 <= i < len(cells) else ""

        def num(v: str) -> int:
            return int(v) if v.isdigit() else 0
        out = []
        for cells in rows:
            kind = cell(cells, "KIND") or self.res.guests[0]
            ident = cell(cells, self.res.id)
            if kind not in self.res.guests or not ident:
                continue
            out.append(H.Guest(kind, ident, cell(cells, "STATUS"), cell(cells, "NAME") or ident, cell(cells, "HOST"),
                               cell(cells, "CPU"), num(cell(cells, "MEM")), num(cell(cells, "MAXMEM")),
                               num(cell(cells, "UPTIME")), cell(cells, "INFO"), cell(cells, "ADDRESSES")))
        return out


def guest_sources(root: str, host: H.Host) -> Dict[str, GuestSource]:
    """Guest kind -> the v3 resource its guests come from, on a host with
    guests: a playbook for the host itself (not only for its guests), the
    first that declares the kind. Kinds no v3 resource has come from the
    old-format guests group."""
    out: Dict[str, GuestSource] = {}
    if not host.has_guests:
        return out
    kinds = H.GUEST_KINDS.get(host.platform, ())
    books = host_playbooks(root, host)
    for name, s in books.items():
        m = getattr(s, "v3", None)
        if m is None or not s.is_group or s.denied or name in books.inside:
            continue
        allowed = s.allowed_actions()                 # type: ignore[attr-defined]
        for kind, r in m.resources.items():
            if r.list in allowed:
                for g in r.guests:
                    if g in kinds:
                        out.setdefault(g, GuestSource(name, s, kind, r))
    return out


def split_ref(host: H.Host, ref: str) -> Tuple[str, str]:
    """A guest word -> (kind, id), checked: `docker/plex` -> ("docker",
    "plex"); a bare Proxmox VMID has no kind ("")."""
    check_ref(host, ref)                              # the checks and their messages
    if "/" not in ref:
        return "", ref
    kind, ident = ref.split("/", 1)
    return kind, ident


def v3_guest(env: "Env", host: H.Host, ref: str) -> Optional[Tuple[GuestSource, str, str]]:
    """(source, kind, id) when a guest word's kind comes from a v3 resource.
    A bare Proxmox VMID (kind "") goes to the source every kind of the host
    comes from, which finds the guest's kind itself."""
    kind, ident = split_ref(host, ref)
    srcs = guest_sources(env.root, host)
    if kind:
        src = srcs.get(kind)
        return (src, kind, ident) if src is not None else None
    one = {s.script.id: s for s in srcs.values()}
    if len(one) == 1 and set(srcs) == set(H.GUEST_KINDS.get(host.platform, ())):
        return next(iter(one.values())), "", ident
    return None


def _row_args(kind: str, ident: str) -> List[str]:
    return ["--h9g-target", ident] + (["--h9g-row", f"KIND={kind}"] if kind else [])


def v3_guest_call(env: "Env", host: H.Host, ref: str, verb: str, args: Sequence[str] = ()) -> Optional["Call"]:
    """The run behind guest verb `verb` on a guest of a v3 source: its
    action of that name, on the row (H9G_TARGET, H9G_ROW_KIND). None when
    no v3 resource has the guest's kind (its pack is missing or disabled)."""
    found = v3_guest(env, host, ref)
    if found is None:
        return None
    src, kind, ident = found
    if src.action(verb) is None:
        raise RouteError(f"{H.KIND_LABEL.get(kind, kind) or 'the'} guests on {host.name} have no '{verb}' "
                         f"({src.book} has: {', '.join(guest_verbs(src)) or 'none'})")
    return src.script.id, ["--action", verb, *_row_args(kind, ident), *args], host.settings(env.settings())


def v3_guest_base(env: "Env", host: H.Host, ref: str) -> Optional[Tuple[GuestSource, List[str]]]:
    """(source, the row's arguments) for a guest of a v3 source: what its
    actions on the guest get before their own (the live view's forms)."""
    found = v3_guest(env, host, ref)
    if found is None:
        return None
    src, kind, ident = found
    return src, _row_args(kind, ident)


def guest_verbs(src: GuestSource) -> List[str]:
    """The guest verbs a source has."""
    return [n for n, a in src.script.allowed_actions().items()   # type: ignore[attr-defined]
            if a.v3 is not None and a.v3.on == src.kind and n in GUEST_VERB_NAMES]


def aliases(books: Dict[str, discovery.Script]) -> Dict[str, str]:
    """`@aliases: lxc, container` -> {"lxc": "ct", ...}; a real name wins."""
    out: Dict[str, str] = {}
    for name, s in books.items():
        for a in s.meta.get("aliases", "").split(","):
            a = a.strip()
            if a and a not in books:
                out.setdefault(a, name)
    return out


def resolve(books: Dict[str, discovery.Script], word: str) -> Optional[str]:
    """The books key `word` names: a name, an @aliases word, or `<pack>:<name>`
    for a pack's playbook (it works whether or not that one won the bare name)."""
    if word in books:
        return word
    if ":" in word:
        pack, _, name = word.partition(":")
        for key, s in books.items():
            if s.pack is not None and s.pack.name == pack and s.short == name:
                return key
        return None
    return aliases(books).get(word)


def reachable(script: discovery.Script, host: Optional[H.Host]) -> bool:
    """Whether a host can run an action (a playbook: any of its actions) by
    the connections it `uses` (STANDARD.md §16): ssh always, api only where
    the host has one. host None: inside a context, where only ssh exists."""
    if script.is_group:
        return any(reachable(a, host) for a in script.actions.values())   # type: ignore[attr-defined]
    a = script.v3
    return a is None or "ssh" in a.uses or (host is not None and host.api)


def via(script: discovery.Script, args: Sequence[str], host: Optional[H.Host]) -> str:
    """The connection a run of script with args will use (what the runner
    picks: its action's `uses`, the host's, its pack's): "ssh", "api", or ""
    when it can't run at all. host None: inside a context (ssh only)."""
    from . import connect
    try:
        picked, _ = discovery.pick_action(script, list(args))
    except LookupError:
        return ""
    a = picked.v3
    if a is None:
        return "ssh"
    pack = getattr(picked, "pack", None)
    allowed = tuple(pack.manifest.connections) if pack is not None and pack.manifest else connect.CONNECTIONS
    have = ["ssh"] + (["api"] if host is not None and host.api else [])
    return next((c for c in a.uses or ("ssh",) if c in have and c in allowed), "")


def playbook_actions(script: discovery.Script) -> List[str]:
    """A group's actions (those the access rules allow), for help; a single
    playbook has none."""
    if script.is_group:
        return [n for n, a in script.allowed_actions().items() if not a.hidden]   # type: ignore[attr-defined]
    return []


def listed_playbooks(root: str, host: H.Host, inside: bool = False) -> Dict[str, discovery.Script]:
    """host_playbooks without the @hidden ones (the guests group) and those
    config/access.local.json denies, the ones your playbook order names
    first (prefs.py): what help and the live view's action menu offer.
    Those that run only inside its guests (a Proxmox host's docker
    playbooks) only with inside (guest_playbooks): they are no host action."""
    all_books = host_playbooks(root, host)
    books = [(n, s) for n, s in all_books.items() if not s.hidden and not s.denied and reachable(s, host)
             and (inside or n not in getattr(all_books, "inside", ()))]
    rank = {i: at for at, i in enumerate(prefs.ordered([s.id for _, s in books], prefs.load()["playbook_order"]))}
    return dict(sorted(books, key=lambda b: rank[b[1].id]))   # stable: names of one playbook keep their order


def denied_playbooks(root: str, host: H.Host) -> Dict[str, discovery.Script]:
    """A host's playbooks the access rules hide (whole playbooks or groups)."""
    return {n: s for n, s in host_playbooks(root, host).items() if not s.hidden and s.denied}


def host_actions(root: str, host: H.Host) -> List[str]:
    names = [a for a in HOST_BUILTINS if a != "guests" or host.has_guests]
    return names + [n for n in listed_playbooks(root, host) if n not in names]


def _script_id(script: discovery.Script) -> str:
    return script.id


# ------------------------------------------------------------------ parsing

def _parser(prog: str) -> argparse.ArgumentParser:
    return argparse.ArgumentParser(prog=prog, add_help=True)


def _no_guests(env: Env, host: H.Host) -> None:
    """Why a host's guests can't be reached: it has none, or the pack that
    lists them can't be used."""
    if not host.has_guests:
        raise RouteError(f"{host.name} ({host.platform}) has no guests")
    raise RouteError(missing_playbook(env.root, host, "guests"), code=1)


def _guests(env: Env, host: H.Host) -> Tuple[str, List[H.Guest]]:
    """A host's guests (the rows of its v3 guest resources: guest_sources)
    and the host's own name in a cluster (a `host` kv line)."""
    if not host.has_guests:
        raise RouteError(f"{host.name} ({host.platform}) has no guests")
    from . import protocol
    srcs = guest_sources(env.root, host)
    if not srcs:
        raise RouteError(missing_playbook(env.root, host, "guests"), code=1)
    settings = host.settings(env.settings())
    local, guests, seen = "", [], set()
    for src in srcs.values():
        if (src.script.id, src.kind) in seen:
            continue
        seen.add((src.script.id, src.kind))
        rc, out, err = env.capture(src.script.id, ["--action", src.res.list], settings)
        got = protocol.parse(out)
        if rc != 0:
            msg = (err.strip() or "\n".join(got.logs).strip()).splitlines()
            raise RouteError(f"listing guests on {host.name} failed: {msg[-1] if msg else f'exit {rc}'}", code=1)
        guests += src.guests(got.rows)
        local = local or got.kv.get("host", "")         # the host's own name, in a cluster's list
    return local, guests


def list_guests(env: Env, host: H.Host) -> Tuple[str, List[H.Guest]]:
    return _guests(env, host)


def guest_args(host: H.Host, ident: str, script: Optional[discovery.Script] = None) -> List[str]:
    """A playbook about a guest (`for: guest:<kind>`) gets its bare id as
    --h9g-guest ID (H9G_GUEST), checked first."""
    if host.platform == "proxmox":
        if not ident.isdigit():
            raise RouteError(f"not a Proxmox VMID: '{ident}'")
    elif not H.GUEST_RE.match(ident):
        raise RouteError(f"not a container or VM name: '{ident}'")
    return ["--h9g-guest", ident]


def is_guest_ref(host: H.Host, word: str) -> bool:
    """A guest word: kind/name, or on Proxmox a bare VMID. Command names
    never contain a slash or start with a digit (lint: bad-name), so a word is
    never both."""
    return host.has_guests and ("/" in word or (host.platform == "proxmox" and word.isdigit()))


def check_ref(host: H.Host, ref: str) -> None:
    """Checks a guest word (kind/name, or a bare Proxmox VMID) and says what
    is wrong: its kind is one of the host's, so `vm/plex` never reaches a
    container named plex."""
    kinds = H.GUEST_KINDS.get(host.platform, ())
    form = "kind/name: " + ", ".join(f"{k}/..." for k in kinds)
    if "/" not in ref:
        if host.platform == "proxmox" and ref.isdigit():
            return
        raise RouteError(f"guests are named {form} (h9g {host.name} guests lists them)")
    kind, ident = ref.split("/", 1)
    if kind not in kinds:
        raise RouteError(f"{host.name} ({host.platform}) has no '{kind}' guests: {form}")
    if not ident:
        raise RouteError(f"which {kind}? {kind}/NAME (h9g {host.name} guests lists them)")
    guest_args(host, ident)


host_actions_cache: Dict[str, List[str]] = {}


Call = Tuple[str, List[str], Dict[str, str]]   # (playbook id, its arguments, settings)


def host_action_call(env: Env, host: H.Host, action: str, args: List[str]) -> Call:
    """The playbook run behind `h9g <host> info|logs [args]`, without running
    it: the CLI runs it attached, the live view captures or streams it."""
    settings = host.settings(env.settings())
    books = host_playbooks(env.root, host)
    p = _parser(f"h9g {host.name} {action}")
    if action == "info":
        p.parse_args(args)
        return books["debug"].id, ["--action", "overview"], settings
    if action == "logs":
        p.add_argument("--follow", "-f", action="store_true", help="follow live until Ctrl-C")
        p.add_argument("--unit", "-u", help="only this service")
        p.add_argument("--errors", "-e", action="store_true", help="errors since boot")
        p.add_argument("--lines", "-n", type=int, default=100, help="how many lines (default 100)")
        log_options(p)
        o = p.parse_args(args)
        a = ["--action", "logs", "--lines", str(o.lines)]
        a += (["--mode", "follow"] if o.follow else ["--mode", "unit", "--unit", o.unit] if o.unit
              else ["--mode", "errors"] if o.errors else ["--mode", "recent"])
        logs = books["debug"].allowed_actions().get("logs")
        has = {i.name for i in logs.v3.inputs} if logs is not None and logs.v3 is not None else set()
        return books["debug"].id, a + log_args(o, has, f"{host.name}'s system log"), settings
    raise RouteError(f"no call for host action '{action}'", code=1)


def shell_call(env: Env, host: H.Host, ident: Optional[str] = None, also: Sequence[str] = (),
               args: Sequence[str] = ()) -> Call:
    """The playbook run behind a shell on a host (its `shell`, the core's
    alone) or on a guest (`kind/name`: the guests group's shell action):
    what `h9g <host> shell` runs attached and the live view runs in a pane.
    A guest that is a host of its own (<PREFIX>_GUEST_OF: `pve:vm/200` on
    ha) gets that host's shell; `also` are its other refs (kind/id). `args`
    are the guest's shell inputs (--shell, --user: STANDARD.md §7.1)."""
    if ident is not None:
        other = H.guest_host(H.all_hosts(env.settings()), host, [ident, *also])
        if other is not None:
            if args:
                raise RouteError(f"{ident} is the host {other.name}: its shell is ssh, without --shell or --user")
            return shell_call(env, other)
    settings = host.settings(env.settings())
    books = host_playbooks(env.root, host)
    if ident is None:
        return books["shell"].id, [], settings
    return _verb_call(env, host, ident, "shell", args)


def _verb_call(env: Env, host: H.Host, ident: str, verb: str, args: Sequence[str] = ()) -> Call:
    """The v3 action behind a guest verb, or why there is none."""
    call = v3_guest_call(env, host, ident, verb, args)
    if call is None:
        check_ref(host, ident)
        _no_guests(env, host)
    return call   # type: ignore[return-value]


def run_host_action(env: Env, host: H.Host, action: str, args: List[str]) -> int:
    settings = host.settings(env.settings())
    books = host_playbooks(env.root, host)
    prog = f"h9g {host.name} {action}"
    if action == "help":
        print(host_help(env, host))
        return 0
    if action == "info":
        call = host_action_call(env, host, action, args)
        print(H.render_hosts([host], H.status([host], env.settings()), "wide"))
        print()
        return env.run(*call)
    if action == "logs":
        return env.run(*host_action_call(env, host, action, args))
    if action == "guests":
        p = _parser(prog)
        p.add_argument("--output", "-o", choices=H.FORMATS, default="table")
        p.add_argument("--all", "-A", action="store_true", help="guests on every member of a Proxmox cluster")
        p.add_argument("--watch", "-w", type=int, nargs="?", const=3, default=0, metavar="S",
                       help="refresh every S seconds (default 3) until Ctrl-C")
        o = p.parse_args(args)
        while True:
            local, guests = _guests(env, host)
            if not o.all and local:
                guests = [g for g in guests if not g.host or g.host == local]
            text = H.render_guests(guests, o.output, o.all)
            if not o.watch:
                print(text)
                return 0
            sys.stdout.write(f"\033[H\033[2J{time.strftime('%H:%M:%S')}  {host.name}, every {o.watch}s, "
                             f"Ctrl-C to stop\n\n{text}\n")
            sys.stdout.flush()
            time.sleep(o.watch)
    name = resolve(listed_playbooks(env.root, host), action)
    if name is None:
        refused = resolve(denied_playbooks(env.root, host), action)
        if refused is not None:
            raise RouteError(f"{action} on {host.name}: {books[refused].denied}")
        raise RouteError(f"no command '{action}' on {host.name} ({host.platform}); "
                         f"commands: {', '.join(host_actions(env.root, host))}")
    script = books[name]
    if any(a.startswith(INTERNAL_PREFIX) for a in args):
        raise RouteError(f"{INTERNAL_PREFIX}* arguments are h9g's own")
    if script.v3 is not None:             # v3: help from the manifest; no action and no default: help
        from . import clihelp
        if args[:1] == ["help"] or (args[:1] in (["--help"], ["-h"]) and not script.default) or \
                (not script.default and not [a for a in args if not a.startswith("-")]):
            print(clihelp.playbook_help(script, host.name, name))
            return 0
    if script.is_group:                   # its first word picks the action (pick_action)
        if args[:1] == ["help"]:
            print(group_help(host, name, script))
            return 0
        try:
            picked, rest = discovery.pick_action(script, args)
        except LookupError as exc:
            raise RouteError(f"{host.name} {exc}")
        # A first word that isn't an action, for an action that takes no words: a typo.
        if rest[:1] == args[:1] and args and not args[0].startswith("-"):
            names = ", ".join(script.allowed_actions())   # type: ignore[attr-defined]
            raise RouteError(f"{host.name} {name}: no action '{args[0]}' (actions: {names}; "
                             f"h9g {host.name} {name} help)")
        if picked.v3 is not None and picked.v3.on not in ("", "host"):
            args = ["--action", picked.v3.name] + v3_row_word(picked, rest)
        return env.run(script.id, args, settings)
    return env.run(script.id, args, settings)       # the playbook parses its own words


def v3_row_word(action: discovery.Script, args: List[str]) -> List[str]:
    """A v3 action `on` a kind takes its row as a word: `ID` or `KIND/ID`
    (`h9g box networks inspect lab-net`), passed as --h9g-target ID (what
    the live view passes for the selected row). Inputs stay --flags."""
    kind = action.v3.on
    out: List[str] = []
    found = ""
    takes_value = False                       # the word after a flag that takes one is its value
    for a in args:
        if takes_value:
            out.append(a)
            takes_value = False
        elif a.startswith("-"):
            out.append(a)
            takes_value = a.startswith("--") and "=" not in a and a not in ("--yes", "--help") \
                and not _is_bool(action, a)
        elif not found:
            ident = a.split("/", 1)[1] if a.startswith(kind + "/") else a
            if not ident or "\t" in ident or "\n" in ident:
                raise RouteError(f"not a {kind}: {a}")
            found = ident
        else:
            out.append(a)
    return (["--h9g-target", found] if found else []) + out


def _is_bool(action: discovery.Script, flag: str) -> bool:
    """`--x` is a bool input (no value follows), or `--no-x`."""
    name = flag[2:]
    names = {i.name: i.type for i in action.v3.inputs}
    return names.get(name) == "bool" or (name.startswith("no-") and names.get(name[3:]) == "bool")


def guest_action_call(env: Env, host: H.Host, ident: str, action: str, args: List[str]) -> Call:
    """The playbook run behind `h9g <host> <kind/name> info|logs [args]`
    (see host_action_call). ident is a guest word (check_ref)."""
    p = _parser(f"h9g {host.name} {ident} {action}")
    if action == "info":
        p.parse_args(args)
        return _verb_call(env, host, ident, "info")
    if action == "logs":
        p.add_argument("--follow", "-f", action="store_true")
        p.add_argument("--lines", "-n", type=int, default=100)
        log_options(p)
        o = p.parse_args(args)
        found = v3_guest(env, host, ident)
        act = found[0].action("logs") if found is not None else None
        has = {i.name for i in act.v3.inputs} if act is not None else set()
        return _verb_call(env, host, ident, "logs", ["--lines", str(o.lines)] + (["--follow"] if o.follow else [])
                          + log_args(o, has, f"{ident}'s logs"))
    raise RouteError(f"no call for guest action '{action}'", code=1)


# The logs verb's optional inputs (docs/STANDARD.md §7.1): the live view's
# 0-9 (a time range), t and p in a logs pane.
LOG_INPUTS = ("since", "timestamps", "previous")
SINCE_RE = re.compile(r"^([1-9][0-9]*[mh]|all)$")


def log_options(p) -> None:
    p.add_argument("--since", help="from this long ago: 5m, 1h, 24h, or all")
    p.add_argument("--timestamps", "-t", action="store_true", help="each line's time")
    p.add_argument("--previous", "-p", action="store_true", help="the run (boot) before this one")


def log_args(o, has, what: str = "these logs") -> List[str]:
    """The logs inputs asked for, as the action's --flags; one it lacks is a
    RouteError that says so (the platform can't, or its pack predates them)."""
    if o.since is not None and not SINCE_RE.match(o.since):
        raise RouteError(f"--since: 5m, 1h, 24h or all, not '{o.since}'")
    want = [("since", ["--since", o.since] if o.since else []), ("timestamps", ["--timestamps"] if o.timestamps else []),
            ("previous", ["--previous"] if o.previous else [])]
    out = []
    for name, flags in want:
        if flags and name not in has:
            raise RouteError(f"{what} can't do --{name}", code=2)
        out += flags
    return out


def guest_power_call(env: Env, host: H.Host, ident: str, verb: str, force: bool = False) -> Call:
    """The run behind a power verb (POWER), without --yes: the live view
    adds it once the user has confirmed."""
    if verb not in POWER:
        raise RouteError(f"not a power verb: '{verb}' ({', '.join(POWER)})")
    return _verb_call(env, host, ident, verb, ["--force"] if force else [])


def guest_edit_call(env: Env, host: H.Host, ident: str, args: List[str]) -> Call:
    """The run behind `h9g <host> <kind/name> edit [inputs]` (STANDARD.md
    §7.8): its edit action gets the inputs and --yes unchanged; --raw is its
    raw action (the definition in an editor) and --rollback its rollback
    (back to what the last edit kept), where the source has them."""
    action, rest = "edit", []
    for a in args:
        if a == "--raw":
            action = "raw"
        elif a == "--rollback":
            action = "rollback"
        elif a.startswith(INTERNAL_PREFIX) or a == "--action" or a.startswith("--action="):
            raise RouteError(f"{a} is set by h9g {host.name} {ident} edit")
        else:
            rest.append(a)
    return _verb_call(env, host, ident, action, rest)


def run_guest_action(env: Env, host: H.Host, ident: str, action: Optional[str], args: List[str]) -> int:
    """`h9g <host> <kind/name> [verb] [args]`: a guest verb, run as the
    action of that name of the guest's v3 source; without a verb its info.
    Another word is a playbook that runs inside the guest. Changes keep the
    playbook's plan and confirm; --yes skips it."""
    settings = host.settings(env.settings())
    prog = f"h9g {host.name} {ident} {action or ''}".strip()
    if action is None:
        return env.run(*_verb_call(env, host, ident, "info"))
    if action not in GUEST_ACTIONS and action in GUEST_VERB_NAMES:   # raw, rollback, update: their actions
        if any(a.startswith(INTERNAL_PREFIX) for a in args):
            raise RouteError(f"{INTERNAL_PREFIX}* arguments are h9g's own")
        return env.run(*_verb_call(env, host, ident, action, args))
    if action not in GUEST_ACTIONS:
        kind = ident.split("/", 1)[0] if "/" in ident else "ct"
        inside = {n: s for n, s in guest_playbooks(env.root, host, kind).items() if kind in guest_kinds(s)}
        name = resolve(inside, action)
        if name is not None and inside[name].v3 is not None:   # a v3 playbook inside the guest
            script = inside[name]
            if any(a.startswith(INTERNAL_PREFIX) for a in args):
                raise RouteError(f"{INTERNAL_PREFIX}* arguments are h9g's own")
            try:
                picked, rest = discovery.pick_action(script, args)
            except LookupError as exc:
                raise RouteError(f"{host.name} {ident} {exc}")
            words = ["--action", picked.v3.name] + (v3_row_word(picked, rest) if picked.v3 is not None
                                                    and picked.v3.on not in ("", "host") else rest)
            return env.run(script.id, guest_args(host, ident.split("/", 1)[-1], script) + words, settings)
        ents = entrances(env.root, Context(host))
        why = ""
        if ident.split("/", 1)[0] in ents or (host.platform == "proxmox" and ident.isdigit()):
            try:
                ctx = enter(env, Context(host), ident)  # a playbook inside it (STANDARD.md §7.10)
            except RouteError as exc:
                if resolve(inside_books(env.root, host, kind), action):   # a playbook for inside it: why it can't
                    raise
                why = f"; nothing runs inside it: {exc}"
            else:
                if context_playbook(env, ctx, action) is not None:
                    return run_in_context(env, ctx, action, args)
                inside = {**inside, **{n: s for n, s in ctx.books(env.root, tuple(ctx.probes)).items()
                                       if not s.hidden}}
        raise RouteError(f"no guest verb '{action}' (verbs: {', '.join(GUEST_ACTIONS)}"
                         + (f"; playbooks inside it: {', '.join(inside)}" if inside else "") + ")" + why)
    p = _parser(prog)
    if action == "shell":
        p.add_argument("--shell", help="bash, sh, ash, zsh or a path (default: bash, else sh)")
        p.add_argument("--user", help="the user to be in it")
        o = p.parse_args(args)
        more = (["--shell", o.shell] if o.shell else []) + (["--user", o.user] if o.user else [])
        return env.run(*shell_call(env, host, ident, args=more))
    if action in ("info", "logs"):
        return env.run(*guest_action_call(env, host, ident, action, args))
    if action == "edit":
        return env.run(*guest_edit_call(env, host, ident, args))
    p.add_argument("--yes", "-y", action="store_true", help="don't ask (needed without a terminal)")
    p.add_argument("--timeout", type=int, help="seconds to wait for a clean shutdown")
    p.add_argument("--force", action="store_true", help="hard-stop if a clean shutdown times out")
    o = p.parse_args(args)
    more = (["--timeout", str(o.timeout)] if o.timeout is not None else []) + (["--force"] if o.force else []) \
        + (["--yes"] if o.yes else [])
    return env.run(*_verb_call(env, host, ident, action, more))


def host_help(env: Env, host: H.Host) -> str:
    books = host_playbooks(env.root, host)
    desc = {"info": "overview: OS, uptime, memory, disks",
            "logs": "system log: -f follow, -u UNIT, -e errors, -n LINES",
            "guests": "list guests: -o table|wide|json|name, -A, -w",
            "help": "this list"}
    lines = [f"h9g {host.name} <command> [args]   ({host.platform}, {host.value})", ""]
    for a in host_actions(env.root, host):
        s = books.get(a)
        d = desc.get(a) or (s.description if s else "")
        al = [k for k, v in aliases(books).items() if v == a]
        lines.append(f"  {a:<12} {d}" + (f" (also: {', '.join(al)})" if al else "")
                     + (f"   [pack {s.pack.name}]" if s is not None and s.pack is not None else ""))
        if s is not None and s.is_group and not s.hidden:
            lines.append(f"  {'':<12}   {a} [{'|'.join(playbook_actions(s))}]"
                         + (f"   ({a} alone: {s.default})" if s.default else ""))   # type: ignore[attr-defined]
    if host.has_guests:
        kinds = H.GUEST_KINDS.get(host.platform, ())
        guest = "KIND/NAME"
        lines.append(f"  {guest:<12} a guest ({', '.join(k + '/' for k in kinds)}"
                     f"{'; a bare VMID too' if host.platform == 'proxmox' else ''}):")
        lines.append(f"  {'':<12}   {guest} <{'|'.join(GUEST_ACTIONS)}> [--force] [--yes]")
        lines.append(f"  {'':<12}   {guest} edit [--FIELD VALUE ...] [--raw | --rollback]   (--values lists the fields)")
    lines.append(f"  {'-- CMD':<12} run CMD on {host.name}")
    lines += ["", f"h9g {host.name} <command> --help   shows a command's own help",
              f"h9g {host.name} <group> help       lists a group's actions"]
    hidden = len(denied_playbooks(env.root, host)) + sum(
        len(s.actions) - len(s.allowed_actions())             # type: ignore[attr-defined]
        for s in listed_playbooks(env.root, host).values() if s.is_group)
    if hidden:
        lines.append(f"({hidden} playbook(s) hidden by config/access.local.json)")
    return "\n".join(lines)


def group_help(host: H.Host, name: str, group: discovery.Script) -> str:
    """`h9g <host> <group> help`: its actions, what each does, its words,
    and what a pack's gets (@settings, @mounts)."""
    lines = [f"h9g {host.name} {name} [action] [args]   {group.description}", ""]
    for a, s in group.allowed_actions().items():              # type: ignore[attr-defined]
        mark = " (default)" if a == group.default else ""      # type: ignore[attr-defined]
        lines.append(f"  {a:<14} {s.description}{mark}" + ("" if s.read_only else "   [changes]"))
        if s.pack is not None:
            got = ", ".join(s.settings) or "no settings"
            lines.append(f"  {'':<14}   gets: {got}" + (f"; mounts: {', '.join(s.mounts)}" if s.mounts else ""))
    lines += ["", f"h9g {host.name} {name} <action> --help   shows an action's own help"]
    return "\n".join(lines)


def route(env: Env, argv: List[str]) -> int:
    """Run `h9g [platform] <host> <command> [args]`."""
    settings = env.settings()
    all_hosts = H.all_hosts(settings)
    words = list(argv)
    w0 = words[0]
    platform = H.PLATFORM_WORDS.get(w0)
    host: Optional[H.Host] = None
    nxt = H.find(all_hosts, words[1]) if len(words) > 1 else None
    if platform and nxt is not None and nxt.platform == platform:
        host, words = nxt, words[2:]          # h9g proxmox pve-ha ...
    elif H.find(all_hosts, w0) is not None:
        host, words = H.find(all_hosts, w0), words[1:]
        if platform is None:
            pass
    elif platform:
        words = words[1:]
        if not words:                          # h9g proxmox: its hosts
            fits = [h for h in all_hosts if h.platform == platform]
            print(H.render_hosts(fits, H.status(fits, settings), "table"))
            return 0
        host = H.pick(all_hosts, platform)     # h9g proxmox shell
    else:
        names = ", ".join(h.name for h in all_hosts) or "none configured"
        raise RouteError(f"'{w0}' isn't a command or a host (hosts: {names}; commands: h9g --help)")

    host_actions_cache[host.name] = host_actions(env.root, host)
    if not words:
        print(host_help(env, host))                # no command: what it can do
        return 0
    first, rest = words[0], words[1:]
    if first == "--":
        if not rest:
            raise RouteError(f"h9g {host.name} -- COMMAND")
        return env.run("command", ["--command", " ".join(rest)], host.settings(settings))
    if first in ("-h", "--help"):
        print(host_help(env, host))
        return 0
    if first == "help":
        print(host_help(env, host))
        return 0
    if is_guest_ref(host, first):
        # h9g pve ct/101 start, unraid docker/plex logs: a guest, then a verb.
        # More kind/id words go deeper (STANDARD.md §7.10): pve ct/105 container/plex logs.
        refs = [first]
        while rest and "/" in rest[0] and not rest[0].startswith("-"):
            refs.append(rest.pop(0))
        if len(refs) > 1:
            return run_path(env, host, refs, rest)
        return run_guest_action(env, host, first, rest[0] if rest else None, rest[1:])
    if first in HOST_BUILTINS or resolve(listed_playbooks(env.root, host), first) \
            or resolve(denied_playbooks(env.root, host), first):     # denied: says why
        return run_host_action(env, host, first, rest)
    hint = ""
    if host.has_guests and H.GUEST_RE.match(first) and not first.startswith("-"):
        # A bare word is only ever a command; if it names a guest, say how to write it.
        try:
            refs = [g.ref for g in list_guests(env, host)[1] if first in (g.id, g.name)]
        except RouteError:
            refs = []
        if refs:
            raise RouteError(f"'{first}' is a guest, not a command: h9g {host.name} "
                             + " or ".join(f"{r} {' '.join(rest) or '<verb>'}" for r in refs))
        hint = f"; guests are KIND/NAME ({', '.join(k + '/...' for k in H.GUEST_KINDS[host.platform])})"
    hint += unusable_pack_hint(env.root, host, first)
    raise RouteError(f"no command '{first}' on {host.name} ({host.platform}); "
                     f"commands: {', '.join(host_actions_cache[host.name])}{hint}")


def list_hosts(env: Env, args: List[str]) -> int:
    p = argparse.ArgumentParser(prog="h9g hosts")
    p.add_argument("platform", nargs="?", choices=sorted(H.PLATFORM_WORDS))
    p.add_argument("--output", "-o", choices=H.FORMATS, default="table")
    o = p.parse_args(args)
    settings = env.settings()
    hs = H.all_hosts(settings)
    if o.platform:
        hs = [h for h in hs if h.platform == H.PLATFORM_WORDS[o.platform]]
    print(H.render_hosts(hs, H.status(hs, settings) if o.output != "name" else {}, o.output))
    return 0


def main(env: Env, argv: List[str]) -> int:
    try:
        return route(env, argv)
    except (RouteError, H.HostError, discovery.AccessError) as exc:
        print(f"h9g: {exc}", file=sys.stderr)
        return getattr(exc, "code", 2)
