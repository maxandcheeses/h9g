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
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import discovery, hosts as H, packs, prefs

# The guest verbs (STANDARD.md §7.1): `h9g <host> <kind/name> <verb>` and
# The live view's keys, mapped onto the platform's hidden guests group. stop/reset are the
# hard versions of shutdown/reboot.
POWER = {"start": "start", "shutdown": "stop", "stop": "force-stop",
         "reboot": "restart", "reset": "force-restart"}
GUEST_ACTIONS = tuple(POWER) + ("info", "shell", "logs", "edit")
GUEST_VERB_NAMES = GUEST_ACTIONS + ("raw", "rollback", "update")   # manifest.GUEST_VERBS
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


def missing_playbook(root: str, host: H.Host, name: str) -> str:
    """Why `name` isn't one of a host's playbooks: the packs that can't be used."""
    _, warnings = discovery.pack_scripts(root)
    why = ("; " + "; ".join(warnings)) if warnings else \
        f" (no pack in packs/ has a {H.PAGE.get(host.platform, host.platform)}/{name} playbook)"
    return f"{host.name} ({host.platform}) has no '{name}' playbook{why}"


def unusable_pack_hint(root: str, host: H.Host, word: str) -> str:
    """"; '<word>' is in pack X, which is disabled (...)" when a pack that
    can't be used (disabled, untrusted, changed...) has that command for the
    host's pages; "" otherwise."""
    for pack in packs.all_packs(root):
        if pack.usable or pack.manifest is None:
            continue
        base = pack.manifest.playbooks_dir.rstrip("/") + "/"
        for f in pack.files:
            rel = f.path[len(base):] if f.path.startswith(base) else ""
            parts = rel.split("/")
            if f.executable and len(parts) >= 2 and parts[0] in host.pages \
                    and parts[1].rsplit(".", 1)[0] == word:
                return f"; '{word}' is in pack {pack.name}, which is {pack.state} ({pack.problem})"
    return ""


def host_playbooks(root: str, host: H.Host) -> Dict[str, discovery.Script]:
    """Action name -> playbook for a host. Pages rank as host.pages (its
    platform's page, the extras, then linux/); on one page the core comes
    before packs, and packs come in name order. The first gets the bare
    name; a pack playbook that loses a clash is `<pack>:<name>`."""
    out = Books(root, host)
    kinds = set(H.GUEST_KINDS.get(host.platform, ()))
    guest_only = host.guest_pages
    scripts = playbooks(root)                     # core first, packs in name order
    for page in host.pages:
        for s in scripts:
            if s.group:                           # an action: reached through its Group
                continue
            shown = s.pack is None or host.shows_pack(s.pack.name)   # <PREFIX>_PACKS: the host's own, not its guests'
            if s.platforms is not None:           # v3: its `for` platforms (and guest:<kind>s)
                own = page == host.pages[0]           # `for` names platforms (haos), or pages
                inside = page in guest_only               # Proxmox's docker page: for its CTs only
                fits = page in s.platforms or H.PAGE_PLATFORM.get(page, page) in s.platforms
                for_host = shown and ((fits and not inside) or (own and host.platform in s.platforms))
                if not (for_host or ((inside and fits) or own) and kinds & set(guest_kinds(s))):
                    continue
            elif s.category != page or (page in guest_only and not kinds & set(guest_kinds(s))):
                continue
            else:
                for_host = page not in guest_only
                if not shown and (for_host or not kinds & set(guest_kinds(s))):
                    continue
            name = s.short
            if s.pack is not None and name in CORE_ONLY:
                continue
            if any(o is s for o in out.values()):     # matched on another page already: one name
                if for_host:
                    out.inside.discard(next(n for n, o in out.items() if o is s))
                continue
            if name not in out:
                out[name] = s
            elif s.pack is not None and f"{s.pack.name}:{name}" not in out:
                name = f"{s.pack.name}:{name}"
                out[name] = s
            else:
                continue
            if not for_host:
                out.inside.add(name)
    out.pop("command", None)   # reached with `--`
    if not host.has_guests:
        out.pop("guests", None)
    return out


def guest_kinds(script: discovery.Script) -> List[str]:
    """`@guests: ct, vm` -> ["ct", "vm"]."""
    return [k.strip() for k in script.meta.get("guests", "").split(",") if k.strip()]


def guest_playbooks(root: str, host: H.Host, kind: str) -> Dict[str, discovery.Script]:
    """The host's playbooks that run on a guest of this kind (`@guests:`). Each
    takes the guest as `--vmid ID` or `--guest NAME` (guest_args)."""
    return {n: s for n, s in listed_playbooks(root, host, inside=True).items() if kind in guest_kinds(s)}


def guest_playbook_call(env: "Env", host: H.Host, guest: H.Guest, name: str) -> "Call":
    """Run playbook `name` on one guest: what the live view's action menu does."""
    books = guest_playbooks(env.root, host, guest.kind)
    if name not in books:
        raise RouteError(f"'{name}' doesn't run on {H.KIND_LABEL.get(guest.kind, guest.kind)} guests")
    return books[name].id, guest_args(host, guest.id, books[name]), host.settings(env.settings())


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
    ref_args(host, ref)                               # the checks and their messages
    if "/" not in ref:
        return "", ref
    kind, ident = ref.split("/", 1)
    return kind, ident


def v3_guest(env: "Env", host: H.Host, ref: str) -> Optional[Tuple[GuestSource, str, str]]:
    """(source, kind, id) when a guest word's kind comes from a v3 resource."""
    kind, ident = split_ref(host, ref)
    src = guest_sources(env.root, host).get(kind) if kind else None
    return (src, kind, ident) if src is not None else None


def v3_guest_call(env: "Env", host: H.Host, ref: str, verb: str, args: Sequence[str] = ()) -> Optional["Call"]:
    """The run behind guest verb `verb` on a guest of a v3 source: its
    action of that name, on the row (H9G_TARGET, H9G_ROW_KIND). None when
    the guest's kind is the old guests group's."""
    found = v3_guest(env, host, ref)
    if found is None:
        return None
    src, kind, ident = found
    if src.action(verb) is None:
        raise RouteError(f"{H.KIND_LABEL.get(kind, kind)} guests on {host.name} have no '{verb}' "
                         f"({src.book} has: {', '.join(guest_verbs(src)) or 'none'})")
    return src.script.id, ["--action", verb, "--h9g-target", ident, "--h9g-row", f"KIND={kind}", *args], \
        host.settings(env.settings())


def v3_guest_base(env: "Env", host: H.Host, ref: str) -> Optional[Tuple[GuestSource, List[str]]]:
    """(source, the row's arguments) for a guest of a v3 source: what its
    actions on the guest get before their own (the live view's forms)."""
    found = v3_guest(env, host, ref)
    if found is None:
        return None
    src, kind, ident = found
    return src, ["--h9g-target", ident, "--h9g-row", f"KIND={kind}"]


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


def arg_grammar(script: discovery.Script) -> List[Tuple[List[str], List[str]]]:
    """`@args: [start|stop|PCT-COMMAND] [VMID] [force]` -> per position
    (literal words, placeholders): ([start, stop], [PCT-COMMAND]), ([], [VMID]), ..."""
    out = []
    for tok in script.meta.get("args", "").split():
        alts = tok.strip("[]<>").split("|")
        lits = [a for a in alts if a and not a.isupper() and not a.rstrip(".").isupper()]
        holders = [a for a in alts if a and a not in lits]
        out.append((lits, holders))
    return out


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
    books = [(n, s) for n, s in all_books.items() if not s.hidden and not s.denied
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
    """A host's guests: those of v3 resources (guest_sources), then the old
    guests group's (`--list`) of the kinds no v3 resource has."""
    if not host.has_guests:
        raise RouteError(f"{host.name} ({host.platform}) has no guests")
    from . import protocol
    srcs = guest_sources(env.root, host)
    page = host_playbooks(env.root, host).get("guests")
    if page is not None and page.v3 is not None:      # a v3 guests playbook is one of the sources
        page = None
    if page is None and not srcs:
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
    if page is not None:
        rc, out, err = env.capture(page.id, ["--list"], settings)
        if rc != 0:
            msg = (err or out).strip().splitlines()
            raise RouteError(f"listing guests on {host.name} failed: {msg[-1] if msg else f'exit {rc}'}", code=1)
        local, old = H.parse_guests(out)
        guests += [g for g in old if g.kind not in srcs]
    return local, guests


def list_guests(env: Env, host: H.Host) -> Tuple[str, List[H.Guest]]:
    return _guests(env, host)


def guest_args(host: H.Host, ident: str, script: Optional[discovery.Script] = None) -> List[str]:
    """--vmid ID or --guest NAME for a bare guest id (playbooks run on a
    guest); a v3 playbook (`for: guest:<kind>`) gets it as --h9g-guest ID
    (H9G_GUEST)."""
    if host.platform == "proxmox":
        if not ident.isdigit():
            raise RouteError(f"not a Proxmox VMID: '{ident}'")
        return ["--h9g-guest", ident] if script is not None and script.v3 is not None else ["--vmid", ident]
    if not H.GUEST_RE.match(ident):
        raise RouteError(f"not a container or VM name: '{ident}'")
    return ["--h9g-guest", ident] if script is not None and script.v3 is not None else ["--guest", ident]


def is_guest_ref(host: H.Host, word: str) -> bool:
    """A guest word: kind/name, or on Proxmox a bare VMID. Command names
    never contain a slash or start with a digit (lint: bad-name), so a word is
    never both."""
    return host.has_guests and ("/" in word or (host.platform == "proxmox" and word.isdigit()))


def ref_args(host: H.Host, ref: str) -> List[str]:
    """The guests group's flags for a guest word: `--kind KIND --vmid ID|--guest NAME`.
    The kind is checked, so `vm/plex` never reaches a container named plex."""
    kinds = H.GUEST_KINDS.get(host.platform, ())
    form = "kind/name: " + ", ".join(f"{k}/..." for k in kinds)
    if "/" not in ref:
        if host.platform == "proxmox" and ref.isdigit():
            return ["--vmid", ref]
        raise RouteError(f"guests are named {form} (h9g {host.name} guests lists them)")
    kind, ident = ref.split("/", 1)
    if kind not in kinds:
        raise RouteError(f"{host.name} ({host.platform}) has no '{kind}' guests: {form}")
    if not ident:
        raise RouteError(f"which {kind}? {kind}/NAME (h9g {host.name} guests lists them)")
    return ["--kind", kind] + guest_args(host, ident)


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
        o = p.parse_args(args)
        a = ["--action", "logs", "--lines", str(o.lines)]
        a += (["--mode", "follow"] if o.follow else ["--mode", "unit", "--unit", o.unit] if o.unit
              else ["--mode", "errors"] if o.errors else ["--mode", "recent"])
        return books["debug"].id, a, settings
    raise RouteError(f"no call for host action '{action}'", code=1)


def shell_call(env: Env, host: H.Host, ident: Optional[str] = None, also: Sequence[str] = ()) -> Call:
    """The playbook run behind a shell on a host (its `shell`, the core's
    alone) or on a guest (`kind/name`: the guests group's shell action):
    what `h9g <host> shell` runs attached and the live view runs in a pane.
    A guest that is a host of its own (<PREFIX>_GUEST_OF: `pve:vm/200` on
    ha) gets that host's shell; `also` are its other refs (kind/id)."""
    if ident is not None:
        other = H.guest_host(H.all_hosts(env.settings()), host, [ident, *also])
        if other is not None:
            return shell_call(env, other)
    settings = host.settings(env.settings())
    books = host_playbooks(env.root, host)
    if ident is None:
        return books["shell"].id, [], settings
    call = v3_guest_call(env, host, ident, "shell")
    if call is not None:
        return call
    if "guests" not in books:
        _no_guests(env, host)
    return books["guests"].id, ref_args(host, ident) + ["--action", "shell"], settings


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
        if rest[:1] == args[:1] and args and not args[0].startswith("-") and not picked.meta.get("args"):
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
    (see host_action_call). ident is a guest word (ref_args)."""
    settings = host.settings(env.settings())
    books = host_playbooks(env.root, host)
    p = _parser(f"h9g {host.name} {ident} {action}")
    v3 = v3_guest(env, host, ident) is not None
    if action == "info":
        p.parse_args(args)
        if v3:
            return v3_guest_call(env, host, ident, "info")   # type: ignore[return-value]
        return books["guests"].id, ref_args(host, ident) + ["--action", "describe"], settings
    if action == "logs":
        p.add_argument("--follow", "-f", action="store_true")
        p.add_argument("--lines", "-n", type=int, default=100)
        o = p.parse_args(args)
        more = ["--lines", str(o.lines)] + (["--follow"] if o.follow else [])
        if v3:
            return v3_guest_call(env, host, ident, "logs", more)   # type: ignore[return-value]
        return books["guests"].id, ref_args(host, ident) + ["--action", "logs"] + more, settings
    raise RouteError(f"no call for guest action '{action}'", code=1)


def guest_power_call(env: Env, host: H.Host, ident: str, verb: str, force: bool = False) -> Call:
    """The guests group's run behind a power verb (POWER), without --yes: the live view
    adds it once the user has confirmed."""
    if verb not in POWER:
        raise RouteError(f"not a power verb: '{verb}' ({', '.join(POWER)})")
    call = v3_guest_call(env, host, ident, verb, ["--force"] if force else [])
    if call is not None:
        return call
    books = host_playbooks(env.root, host)
    if "guests" not in books:
        _no_guests(env, host)
    action = "stop-start" if verb == "reboot" and force else POWER[verb]
    return books["guests"].id, ref_args(host, ident) + ["--action", action], host.settings(env.settings())


def guest_edit_call(env: Env, host: H.Host, ident: str, args: List[str]) -> Call:
    """The guests group's run behind `h9g <host> <kind/name> edit [flags]`
    (STANDARD.md §7.8): guests/edit gets the field flags, --values, --drop,
    --then-restart and --yes unchanged; --raw is guests/raw (the definition
    in an editor) and --rollback guests/rollback (back to what the last edit
    kept), where the platform has them."""
    books = host_playbooks(env.root, host)
    if "guests" not in books and v3_guest(env, host, ident) is None:
        _no_guests(env, host)
    action, rest = "edit", []
    for a in args:
        if a == "--raw":
            action = "raw"
        elif a == "--rollback":
            action = "rollback"
        elif a in ("--action", "--vmid", "--guest", "--kind", "--list") or a.startswith(("--action=", "--vmid=", "--guest=", "--kind=")):
            raise RouteError(f"{a} is set by h9g {host.name} {ident} edit")
        else:
            rest.append(a)
    if v3_guest(env, host, ident) is not None:
        return v3_guest_call(env, host, ident, action, rest)   # type: ignore[return-value]
    group = books["guests"]
    if group.is_group and action not in group.actions:   # type: ignore[attr-defined]
        raise RouteError(f"{host.platform} guests have no edit --{action}")
    return group.id, ref_args(host, ident) + ["--action", action] + rest, host.settings(env.settings())


def run_guest_action(env: Env, host: H.Host, ident: str, action: Optional[str], args: List[str]) -> int:
    """`h9g <host> <kind/name> [verb] [args]`: a verb from GUEST_ACTIONS,
    run by the host's guests group (one playbook per verb). Without a verb
    it runs the group's @default (describe). Changes keep the playbook's
    y/n; --yes skips it."""
    settings = host.settings(env.settings())
    books = host_playbooks(env.root, host)
    v3 = v3_guest(env, host, ident) is not None
    if "guests" not in books and not v3:
        _no_guests(env, host)
    prog = f"h9g {host.name} {ident} {action or ''}".strip()
    if action is None:
        if v3:
            return env.run(*v3_guest_call(env, host, ident, "info"))   # type: ignore[misc]
        return env.run(books["guests"].id, ref_args(host, ident), settings)
    if v3 and action not in GUEST_ACTIONS and action in GUEST_VERB_NAMES:   # raw, rollback, update: their actions
        if any(a.startswith(INTERNAL_PREFIX) for a in args):
            raise RouteError(f"{INTERNAL_PREFIX}* arguments are h9g's own")
        return env.run(*v3_guest_call(env, host, ident, action, args))   # type: ignore[misc]
    if action not in GUEST_ACTIONS:
        kind = ident.split("/", 1)[0] if "/" in ident else "ct"
        inside = guest_playbooks(env.root, host, kind)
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
        raise RouteError(f"no guest verb '{action}' (verbs: {', '.join(GUEST_ACTIONS)}"
                         + (f"; playbooks inside it: {', '.join(inside)}" if inside else "") + ")")
    p = _parser(prog)
    if action == "shell":
        p.parse_args(args)
        return env.run(*shell_call(env, host, ident))
    if action in ("info", "logs"):
        return env.run(*guest_action_call(env, host, ident, action, args))
    if action == "edit":
        return env.run(*guest_edit_call(env, host, ident, args))
    p.add_argument("--yes", "-y", action="store_true", help="don't ask (needed without a terminal)")
    p.add_argument("--timeout", type=int, help="seconds to wait for a clean shutdown")
    p.add_argument("--force", action="store_true", help="hard-stop if a clean shutdown times out")
    o = p.parse_args(args)
    if v3:                                  # its action of the verb's name: --timeout, --force inputs where it has them
        more = (["--timeout", str(o.timeout)] if o.timeout is not None else []) + (["--force"] if o.force else []) \
            + (["--yes"] if o.yes else [])
        return env.run(*v3_guest_call(env, host, ident, action, more))   # type: ignore[misc]
    who = ref_args(host, ident)
    # reboot --force: a clean shutdown (hard stop if it times out), then start.
    a = who + ["--action", "stop-start" if action == "reboot" and o.force else POWER[action]]
    if o.timeout is not None:
        a += ["--timeout", str(o.timeout)]
    for flag, on in (("--force", o.force), ("--yes", o.yes)):
        if on:
            a.append(flag)
    return env.run(books["guests"].id, a, settings)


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
        elif s is not None and s.meta.get("args"):
            lines.append(f"  {'':<12}   {a} {s.meta['args']}")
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
        if s.meta.get("args"):
            lines.append(f"  {'':<14}   {name} {a} {s.meta['args']}")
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
