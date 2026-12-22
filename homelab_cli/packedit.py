"""The live view's packs view (and the engine's `packs ...`): add, show, change and remove
playbook packs (docs/PACKS.md).

A pack is a git checkout in your packs folder (paths.user_file "packs":
~/.local/share/h9g/packs, or a checkout's packs/ until moved), never part of
h9g's repo. The platform packs are offered from config/default-packs.json
(state "available": its URL and the commit this h9g was tested with) and
added like any other. Each
one's entry in config/trusted-packs.json holds the exact commit you trusted,
plus the repo URL and the ref you asked for (a tag, branch or commit, or
"" for its default branch), so it can be fetched again on another machine.

Nothing here trusts a commit you haven't been shown. plan_add/plan_edit
fetch and resolve the ref, then build a review (the commit, the settings
its manifest may ask for, every playbook with whether it changes anything
and what it gets, lint for a new pack, and the diff from the commit trusted
before) without changing the pack in use. apply() checks the commit out and
records it only after you confirm; discard() drops a clone that wasn't
wanted. The CLI and the live view share these.
"""

import argparse
import json
import os
import re
import shutil
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from . import packs as P, paths

VERBS = ("list", "show", "add", "edit", "rm", "remove")
REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/+-]{0,199}$")
HEX_RE = re.compile(r"^[0-9a-f]{7,40}$")
STAGING = ".new-"         # packs/.new-*: a clone being reviewed (pack_dirs skips dot names)
DIFF_MAX = 1500           # diff lines shown in a review; the rest is a count
NET_TIMEOUT = 600


class PackEditError(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _packs_dir(root: str) -> str:
    return P.packs_dir(root)


def check_url(url: str) -> str:
    """"" if `url` is a repo URL packs may come from (https, ssh), else why not."""
    try:
        P.validate_url(url)
    except P.PackError as exc:
        return str(exc)
    return ""


def check_ref(ref: str) -> str:
    """"" for a tag, branch or commit name git accepts and that is safe to
    pass on ("" itself means the default branch), else why not."""
    if not ref:
        return ""
    if (not REF_RE.match(ref) or ".." in ref or "//" in ref or ref.endswith((".lock", "/", "."))
            or "@{" in ref):
        return "a tag, branch or commit: letters, digits and . _ / + -, not starting with - or ."
    return ""


def _git(args: List[str], cwd: str, check: bool = True, timeout: int = 60) -> str:
    try:
        return P.git(args, cwd, check=check, timeout=timeout)
    except P.PackError as exc:
        raise PackEditError(str(exc))


def is_submodule(path: str) -> bool:
    """A submodule of h9g's repo (its .git is a file), not a plain clone."""
    return os.path.isfile(os.path.join(path, ".git"))


def remote_url(path: str) -> str:
    if not os.path.isdir(path):
        return ""
    return P.git(["remote", "get-url", "origin"], path, check=False).strip()


def dirty(path: str) -> bool:
    return bool(P.git(["status", "--porcelain", "--untracked-files=all"], path, check=False).strip())


# ------------------------------------------------------------------ listing

@dataclass
class Info:
    name: str
    path: str
    state: str                 # packs.Pack states, or "missing" (trusted, not checked out here)
    problem: str = ""
    head: str = ""             # the checkout's commit
    commit: str = ""           # the trusted commit
    url: str = ""
    ref: str = ""              # what you asked for; "" = the default branch
    submodule: bool = False
    playbooks: int = 0
    description: str = ""
    trusted_at: str = ""
    index: str = ""            # "indexed": the pack index it is listed in (packindex)
    homepage: str = ""
    platforms: List[str] = field(default_factory=list)


OFFERED = ("available", "indexed")   # listed so you can add it, not added: nothing here to change or remove


def list_packs(root: str) -> List[Info]:
    """Every pack: those in packs/, and those trusted but not checked out here."""
    trust = P.load_trust(root)
    out = []
    for pack in P.all_packs(root):
        e = trust.get(pack.name, {})
        books = len(P.executables_under(pack, pack.manifest.playbooks_dir)) if pack.manifest else 0
        out.append(Info(pack.name, pack.path, pack.state, pack.problem, pack.head or "", e.get("commit", ""),
                        e.get("url") or remote_url(pack.path), e.get("ref", ""), is_submodule(pack.path),
                        books, pack.manifest.description if pack.manifest else "", e.get("trusted_at", "")))
    have = {i.name for i in out}
    for name, e in sorted(trust.items()):
        if name not in have:
            out.append(Info(name, os.path.join(_packs_dir(root), name), "missing",
                            "trusted but not here (e fetches it)",
                            commit=e["commit"], url=e.get("url", ""), ref=e.get("ref", ""),
                            trusted_at=e.get("trusted_at", "")))
    have = {i.name for i in out}
    for name, d in sorted(defaults(root).items()):
        if name not in have:
            out.append(Info(name, os.path.join(_packs_dir(root), name), "available",
                            f"a platform pack: n adds it (reviewed at {d['commit'][:12]}, the commit this h9g "
                            "was tested with)", commit=d["commit"], url=d["url"], description=d.get("description", "")))
    have = {i.name for i in out}
    for e in index_entries()[0]:
        if e.name not in have:
            out.append(Info(e.name, os.path.join(_packs_dir(root), e.name), "indexed",
                            "listed in a pack index: n clones it and shows you the review (nothing about it is "
                            "trusted until you pick Trust)", commit=e.commit, url=e.url, description=e.description,
                            index=e.index, homepage=e.homepage, platforms=list(e.platforms)))
    return sorted(out, key=lambda i: i.name)


def index_entries():
    """The pack indexes' entries from their kept copies (packindex.entries): never fetches."""
    from . import packindex
    return packindex.entries(packindex.configured())


DEFAULTS_FILE = os.path.join("config", "default-packs.json")


def defaults(root: str) -> Dict[str, Dict[str, str]]:
    """The platform packs h9g offers (config/default-packs.json in its code):
    name -> url, commit (the one this version was tested with), description.
    A broken entry is left out, never guessed."""
    try:
        with open(os.path.join(root, DEFAULTS_FILE), encoding="utf-8") as fh:
            data = json.load(fh).get("packs", {})
    except (OSError, ValueError, AttributeError):
        return {}
    out = {}
    for name, e in data.items() if isinstance(data, dict) else ():
        if isinstance(e, dict) and P.NAME_RE.match(name) and not check_url(str(e.get("url", ""))) \
                and P.SHA_RE.match(str(e.get("commit", ""))):
            out[name] = {"url": e["url"], "commit": e["commit"], "description": str(e.get("description", ""))}
    return out


def find(root: str, name: str) -> Info:
    for i in list_packs(root):
        if i.name == name:
            return i
    names = ", ".join(i.name for i in list_packs(root)) or "none"
    raise PackEditError(f"no pack '{name}' (packs: {names}; h9g packs add URL)")


def show(root: str, name: str) -> List[str]:
    """What `h9g packs show` and the live view's describe print."""
    i = find(root, name)
    lines = [f"{i.name}: {i.description or '-'}",
             f"  state      {i.state}{f'  ({i.problem})' if i.problem and i.state != 'trusted' else ''}",
             f"  repo       {i.url or '-'}" + ("   (a git submodule of h9g)" if i.submodule else ""),
             *([f"  tested     {i.commit}  (n adds it at this commit, after its review)"] if i.state == "available" else []),
             *([f"  index      {i.index}  (a list someone publishes: it makes nothing trusted)",
                f"  homepage   {i.homepage or '-'}", f"  platforms  {', '.join(i.platforms) or '-'}",
                f"  commit     {i.commit or '(its default branch, newest)'}  (n reviews this; Trust is yours)"]
               if i.state == "indexed" else []),
             f"  ref        {i.ref or '(default branch)'}",
             *([] if i.state in OFFERED else
               [f"  trusted    {i.commit or '-'}" + (f"  ({i.trusted_at})" if i.trusted_at else "")]),
             f"  checkout   {i.head or '-'}",
             f"  folder     {os.path.relpath(i.path, root)}"]
    if i.state not in ("missing",) + OFFERED and i.head:
        lines += [""] + _playbook_lines(root, i.name, i.path, i.head)
    return lines


# ------------------------------------------------------------------ fetching

def _default_branch(path: str, src: str) -> str:
    out = _git(["ls-remote", "--symref", "--", src, "HEAD"], path, timeout=NET_TIMEOUT)
    m = re.search(r"^ref: refs/heads/(\S+)\s+HEAD$", out, re.M)
    if not m:
        raise PackEditError("the repository has no default branch: give a tag, branch or commit")
    return m.group(1)


def _fetch(path: str, src: str = "origin") -> None:
    """Branches into refs/remotes/origin/*, and tags, from `src` (a URL, or origin)."""
    _git(["fetch", "--quiet", "--force", "--tags", "--", src, "+refs/heads/*:refs/remotes/origin/*"],
         path, timeout=NET_TIMEOUT)


def resolve(path: str, ref: str, src: str = "origin") -> Tuple[str, str]:
    """(commit, what it is) for `ref` after _fetch: a tag, then a branch, then
    a commit id. "" is the default branch."""
    if not ref:
        branch = _default_branch(path, src)
        sha = _git(["rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}^{{commit}}"],
                   path, check=False).strip()
        if P.SHA_RE.match(sha):
            return sha, f"default branch {branch}"
        raise PackEditError(f"can't find the default branch {branch}")
    for cand, what in ((f"refs/tags/{ref}", "tag"), (f"refs/remotes/origin/{ref}", "branch")):
        sha = _git(["rev-parse", "--verify", "--quiet", f"{cand}^{{commit}}"], path, check=False).strip()
        if P.SHA_RE.match(sha):
            return sha, f"{what} {ref}"
    if HEX_RE.match(ref):
        sha = _git(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], path, check=False).strip()
        if not P.SHA_RE.match(sha) and P.SHA_RE.match(ref):     # a commit no branch or tag reaches
            _git(["fetch", "--quiet", "--", src, ref], path, check=False, timeout=NET_TIMEOUT)
            sha = _git(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], path, check=False).strip()
        if P.SHA_RE.match(sha):
            return sha, f"commit {ref[:12]}"
    raise PackEditError(f"no tag, branch or commit '{ref}' in that repository")


def _clone(root: str, url: str) -> str:
    """A fresh clone in packs/.new-<id>, nothing checked out. Not a pack yet."""
    os.makedirs(_packs_dir(root), exist_ok=True)
    for old in os.listdir(_packs_dir(root)):              # left by a review that was abandoned
        full = os.path.join(_packs_dir(root), old)
        if old.startswith(STAGING) and time.time() - os.path.getmtime(full) > 3600:
            shutil.rmtree(full, ignore_errors=True)
    staging = os.path.join(_packs_dir(root), STAGING + uuid.uuid4().hex[:8])
    _git(["clone", "--quiet", "--no-checkout", "--", url, staging], _packs_dir(root), timeout=NET_TIMEOUT)
    return staging


# ------------------------------------------------------------------ review

def _playbook_lines(root: str, name: str, path: str, commit: str) -> List[str]:
    """The manifest's settings, then each v3 playbook at `commit` as its
    manifest says (§15): every action read-only or CHANGES with the settings
    and mounts it gets, and what its resources run to enter a row or probe
    one (§7.10 rule 9): commands from the pack that run on your hosts."""
    from . import discovery, runtime
    pack = P.inspect(root, name, path, trust={}, at=commit)
    if pack.manifest is None:
        raise PackEditError(f"pack {name} at {commit[:12]}: {pack.problem}")
    pack.head = commit                       # read every file at the reviewed commit
    allowed = sorted(m.name for m in runtime.load_config(root).mounts if m.packs)
    env = [k for k in pack.manifest.env if not k.startswith("TARGET_")]
    lines = [f"Settings it may ask for (manifest env): {', '.join(env) or 'none'}",
             f"Mounts packs may get on this machine (config/runtime*.json, \"packs\": true): "
             f"{', '.join(allowed) or 'none'}",
             "Playbooks (each action gets only its own settings and mounts):"]
    books = pack.manifest.playbooks_dir
    folders = P.v3_folders(pack, books)
    for d in folders:
        got, problems = discovery.v3_pack(pack, books, d)
        if not got:
            lines.append(f"  {d}: not usable: {'; '.join(problems)}")
            continue
        m = got[0].v3
        where = list(m.platforms) + [f"guest:{k}" for k in m.guests]
        lines.append(f"  {m.name}  (for {', '.join(where) or '-'}{', hidden' if m.hidden else ''})")
        width = max(len(a) for a in m.actions)
        for a in sorted(m.actions.values(), key=lambda a: (a.order, a.name)):
            what = "recipe" if a.recipe else "CHANGES" if a.changes else "read-only"
            lines.append(f"    {a.name:<{width}}  {what:<9}  settings: {', '.join(a.settings) or 'none'}; "
                         f"mounts: {', '.join(a.mounts) or 'none'}")
        for kind, r in m.resources.items():
            for k, e in sorted(r.enter.items()):
                how = f"ssh to {e.ssh}" if e.ssh else " ".join(e.exec)
                lines.append(f"    enters {kind} {k}: {how}" + (f"  (a terminal: {' '.join(e.tty)})" if e.tty else ""))
            for word, pr in sorted(r.probe.items()):
                lines.append(f"    probes {kind} for {word}: {pr.run}")
    stray = [rel for rel, _ in P.executables_under(pack, books) if rel.split("/", 1)[0] not in folders]
    for rel in stray:
        lines.append(f"  {rel}: an executable outside a playbook folder (never run)")
    if not folders and not stray:
        lines.append("  (none)")
    return lines


def review(root: str, name: str, path: str, commit: str, what: str, url: str, old: str = "",
           lint: bool = False) -> List[str]:
    """What you are asked to trust: `commit` of the checkout at `path`."""
    subject = P.git(["log", "-1", "--format=%s (%an, %ad)", "--date=short", commit], path, check=False).strip()
    lines = [f"Repository  {url or remote_url(path) or '-'}",
             f"Commit      {commit}  ({what})",
             f"            {subject}",
             f"Trusted now {old or '(nothing: a new pack)'}", ""]
    lines += _playbook_lines(root, name, path, commit)
    if lint:
        from . import lint as L
        try:
            found = L.pack_findings(root, name, path)
        except (OSError, ValueError, P.PackError) as exc:
            found, lines = [], lines + ["", f"lint: {exc}"]
        errors = [f for f in found if f.level == "error"]
        lines += ["", f"lint: {len(errors)} error(s), {len(found) - len(errors)} warning(s)"]
        lines += [f"  {f.level}: [{f.code}] {os.path.basename(f.path)}: {f.message}" for f in found[:30]]
    lines.append("")
    if old and old != commit:
        if P.git_ok(["cat-file", "-e", f"{old}^{{commit}}"], path):
            log = P.git(["log", "--oneline", "--no-decorate", f"{old}..{commit}"], path, check=False).splitlines()
            back = not log and P.git_ok(["merge-base", "--is-ancestor", commit, old], path)
            lines.append("Going back to an older commit" if back else f"Commits since the trusted one ({len(log)}):")
            lines += [f"  {line}" for line in log[:50]] + ([f"  ... {len(log) - 50} more"] if len(log) > 50 else [])
            stat = P.git(["diff", "--stat", old, commit], path, check=False).splitlines()
            diff = P.git(["diff", old, commit], path, check=False).splitlines()
            lines += ["", "Changed files:"] + [f"  {s}" for s in stat] + ["", "Diff:"]
            lines += diff[:DIFF_MAX]
            if len(diff) > DIFF_MAX:
                lines.append(f"... {len(diff) - DIFF_MAX} more lines: git -C {os.path.relpath(path, root)} "
                             f"diff {old[:12]} {commit[:12]}")
        else:
            lines.append("The trusted commit isn't in this repository: no diff. Read all of it before trusting.")
    elif not old:
        files = P.git(["ls-tree", "-r", "--name-only", commit], path, check=False).splitlines()
        lines.append(f"Files ({len(files)}): read them before trusting (the repository's web page at "
                     f"{commit[:12]}, or after adding: git -C packs/{name} show {commit[:12]}:FILE)")
        lines += [f"  {f}" for f in files[:200]] + ([f"  ... {len(files) - 200} more"] if len(files) > 200 else [])
    return lines


# ------------------------------------------------------------------ plans

@dataclass
class Plan:
    root: str
    name: str
    title: str
    lines: List[str] = field(default_factory=list)    # what will change
    review: List[str] = field(default_factory=list)   # what you'd trust
    notes: List[str] = field(default_factory=list)
    path: str = ""          # packs/<name>
    staging: str = ""       # a clone moved to `path` on apply
    commit: str = ""        # check this out ("" leaves the checkout alone)
    url: str = ""           # set as origin ("" leaves it)
    entry: Optional[dict] = None   # the trust entry to write; None with remove deletes it
    remove: bool = False
    delete: bool = False    # remove: also delete the folder (a plain clone)

    @property
    def empty(self) -> bool:
        return not self.lines

    def all_lines(self) -> List[str]:
        return self.lines + (["", "Review what you are trusting:", ""] + self.review if self.review else [])


def discard(plan: Optional[Plan]) -> None:
    """Drop what a plan fetched but wasn't wanted (a clone being reviewed)."""
    if plan is not None and plan.staging and os.path.isdir(plan.staging):
        shutil.rmtree(plan.staging, ignore_errors=True)


def _manifest_name(path: str, commit: str) -> str:
    raw = P.git(["show", f"{commit}:{P.MANIFEST}"], path, check=False)
    if not raw:
        raise PackEditError(f"no {P.MANIFEST} at {commit[:12]}: not a h9g pack")
    try:
        name = json.loads(raw).get("name", "")
    except (ValueError, AttributeError):
        raise PackEditError(f"{P.MANIFEST} at {commit[:12]} isn't valid JSON")
    if not isinstance(name, str) or not P.NAME_RE.match(name):
        raise PackEditError(f"{P.MANIFEST} names it {name!r}: not a valid pack name")
    return name


def plan_add(root: str, url: str, ref: str = "", name: str = "", at: str = "") -> Plan:
    """Clone `url`, resolve `ref`, and review it: nothing is trusted or moved
    into packs/ until apply(). `at`: a commit to take instead of the ref's
    newest (a platform pack's tested commit); `ref` is still what updates follow."""
    for err in (check_url(url), check_ref(ref)):
        if err:
            raise PackEditError(err)
    if name and not P.NAME_RE.match(name):
        raise PackEditError(f"pack name '{name}': 1-40 of a-z, 0-9 and -")
    if at and not P.SHA_RE.match(at):
        raise PackEditError(f"not a full commit id: {at}")
    staging = _clone(root, url)
    try:
        commit, what = resolve(staging, at or ref)
        if at:
            what = f"commit {at[:12]}, the one this h9g was tested with"
        _git(["checkout", "--quiet", "--detach", commit], staging)
        real = _manifest_name(staging, commit)
        if name and name != real:
            raise PackEditError(f"the pack calls itself '{real}' (its {P.MANIFEST}): its name must match")
        dest = os.path.join(_packs_dir(root), real)
        if os.path.exists(dest):
            raise PackEditError(f"packs/{real} is already there (e on its row edits it)")
        if real in P.load_trust(root):
            raise PackEditError(f"'{real}' is already in {paths.shown(P.trust_path(root), root)} (e on its row fetches it)")
        plan = Plan(root, real, f"Add pack {real}", path=dest, staging=staging, commit=commit,
                    entry={"commit": commit, "trusted_at": "", "url": url, "ref": ref})
        plan.lines = [f"clone {url} into packs/{real} (git ignores it)",
                      f"trust commit {commit[:12]} ({what}) in {paths.shown(P.trust_path(root), root)}"]
        plan.review = review(root, real, staging, commit, what, url, lint=True)
        return plan
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def plan_edit(root: str, name: str, url: Optional[str] = None, ref: Optional[str] = None,
              update: bool = False, enable: Optional[bool] = None) -> Plan:
    """Change a pack: another repo URL, another ref (or --update: that ref's
    newest commit), disable it, or enable it (trust its checkout as it is,
    after the review). A pack trusted but not checked out here is fetched."""
    info = find(root, name)
    if info.state in OFFERED:
        raise PackEditError(f"{name} isn't added yet: n adds it")
    if url is not None and url != info.url:
        err = check_url(url)
        if err:
            raise PackEditError(err)
    if ref is not None and check_ref(ref):
        raise PackEditError(check_ref(ref))
    trust = P.load_trust(root)
    entry = dict(trust.get(name, {}))
    plan = Plan(root, name, f"Edit pack {name}", path=info.path)
    new_url = url if url is not None and url != info.url else ""
    if enable is False:
        if new_url or ref is not None or update:
            raise PackEditError("--disable changes nothing else: run it on its own")
        if not entry:
            raise PackEditError(f"{name} isn't trusted: nothing to disable")
        if entry.get("disabled"):
            return plan
        entry["disabled"] = True
        plan.entry = entry
        plan.lines = [f"disable it: its playbooks are hidden and never run (h9g packs edit {name} --enable)"]
        return plan
    want = ref if ref is not None else entry.get("ref", "")
    src = new_url or info.url
    old = entry.get("commit", "")
    what = ""
    if info.state == "missing":
        if not src:
            raise PackEditError(f"no repository recorded for {name}: h9g packs edit {name} --url URL")
        plan.staging = _clone(root, src)
        try:
            if ref is None and not update and old:
                _git(["fetch", "--quiet", "--", "origin", old], plan.staging, check=False, timeout=NET_TIMEOUT)
                commit, what = resolve(plan.staging, old)
            else:
                commit, what = resolve(plan.staging, want)
            _git(["checkout", "--quiet", "--detach", commit], plan.staging)
        except BaseException:
            discard(plan)
            raise
        plan.lines.append(f"clone {src} into packs/{name}")
        look = plan.staging
    else:
        if info.state == "invalid" and not info.head:
            raise PackEditError(f"{name}: {info.problem}")
        if dirty(info.path):
            raise PackEditError(f"packs/{name} has local changes (git -C packs/{name} status): "
                                "commit or drop them first")
        if new_url or ref is not None or update:
            _fetch(info.path, new_url or "origin")
            commit, what = resolve(info.path, want, new_url or "origin")
        else:
            commit, what = info.head, "its checkout"
        look = info.path
    if new_url:
        plan.url = new_url
        plan.lines.append(f"repository: {info.url or '-'} -> {new_url}")
        if info.submodule:
            plan.notes.append(f"packs/{name} is a submodule of h9g: .gitmodules keeps the old URL")
    if ref is not None and ref != entry.get("ref", ""):
        plan.lines.append(f"ref: {entry.get('ref') or '(default branch)'} -> {ref or '(default branch)'}")
    if commit != info.head or info.state == "missing":
        plan.commit = commit
    if commit != old or entry.get("disabled") or info.state in ("untrusted", "changed", "missing"):
        plan.lines.append(f"trust commit {commit[:12]} ({what})"
                          + (f", was {old[:12]}" if old and old != commit else ""))
    elif not plan.lines:
        if enable:
            return plan                             # trusted, enabled, nothing else asked
        plan.notes.append(f"{name} is already at {commit[:12]} ({what})")
        return plan
    if plan.commit and info.submodule:
        plan.notes.append(f"packs/{name} is a submodule of h9g: git status in h9g shows its new commit")
    entry.update(commit=commit, url=new_url or info.url or entry.get("url", ""), ref=want)
    entry.pop("disabled", None)
    plan.entry = entry
    plan.review = review(root, name, look, commit, what, src, old=old, lint=bool(plan.staging))
    return plan


def plan_remove(root: str, name: str) -> Plan:
    info = find(root, name)
    if info.state in OFFERED:
        raise PackEditError(f"{name} isn't added: nothing to remove")
    plan = Plan(root, name, f"Remove pack {name}", path=info.path, remove=True)
    if info.state != "missing" and not info.submodule:
        plan.delete = True
        plan.lines.append(f"delete packs/{name} (a clone of {info.url or 'its repository'})")
        if dirty(info.path):
            plan.notes.append(f"packs/{name} has local changes: they are lost")
    if name in P.load_trust(root):
        plan.lines.append(f"remove its entry from {paths.shown(P.trust_path(root), root)}: its playbooks are gone")
    if info.submodule:
        plan.notes.append(f"packs/{name} is a git submodule of h9g: its files stay. To delete them too: "
                          f"git rm packs/{name}")
    return plan


def apply(plan: Plan) -> str:
    """Do what the plan says (after you confirmed it). Returns a one-line result."""
    root, name = plan.root, plan.name
    if plan.remove:
        if plan.delete and os.path.isdir(plan.path):
            shutil.rmtree(plan.path)
        P.save_entry(root, name, None)
        return f"removed pack {name}"
    try:
        if plan.staging:
            if os.path.exists(plan.path):
                raise PackEditError(f"packs/{name} appeared meanwhile: nothing changed")
            os.rename(plan.staging, plan.path)
            plan.staging = ""
        if plan.url:
            _git(["remote", "set-url", "origin", plan.url], plan.path)
        if plan.commit:
            _git(["checkout", "--quiet", "--detach", plan.commit], plan.path)
        if plan.entry is not None:
            entry = dict(plan.entry)
            if not entry.get("disabled") and (plan.commit or plan.review):
                entry["trusted_at"] = _now()
            entry = {k: v for k, v in entry.items() if v not in ("", None) or k == "ref"}
            P.save_entry(root, name, entry)
    finally:
        discard(plan)
    pack = P.inspect(root, name, plan.path)
    if plan.entry and plan.entry.get("disabled"):
        return f"disabled pack {name}"
    if pack.state != "trusted":
        raise PackEditError(f"pack {name} is {pack.state}: {pack.problem}")
    return f"pack {name} trusted at {pack.head[:12]}"


# ------------------------------------------------------------------ CLI

def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _ask(question: str, default: str = "", check=None) -> str:
    while True:
        raw = input(f"{question}{f' [{default}]' if default else ''}: ").strip() or default
        err = check(raw) if check else ""
        if not err:
            return raw
        print(f"  {err}")


def _confirm(question: str) -> bool:
    return input(f"{question} [y/N]: ").strip().lower() in ("y", "yes")


def run_plan(plan: Plan, yes: bool) -> int:
    """Print the plan and its review, confirm, apply."""
    print(f"\n{plan.title}")
    for note in plan.notes:
        print(f"  {note}")
    if plan.empty:
        print("Nothing to change.")
        discard(plan)
        return 0
    print("\nIt will:")
    for line in plan.lines:
        print(f"  {line}")
    if plan.review:
        print("\nReview what you are trusting:\n")
        for line in plan.review:
            print(f"  {line}")
    question = (f"Trust {plan.name} at {plan.entry['commit'][:12]}?" if plan.review and plan.entry
                else "Remove it?" if plan.remove else "Do it?")
    try:
        if not yes:
            if not _interactive():
                print("\nNothing changed (no terminal to confirm): add --yes.")
                discard(plan)
                return 1
            if not _confirm(question):
                print("Nothing changed.")
                discard(plan)
                return 1
        print(apply(plan))
        return 0
    finally:
        discard(plan)


def render(infos: List[Info], output: str = "table") -> str:
    if output == "json":
        return json.dumps([i.__dict__ for i in infos], indent=2)
    rows = [["NAME", "STATE", "COMMIT", "REF", "PLAYBOOKS", "REPOSITORY"]]
    for i in infos:
        rows.append([i.name, i.state, (i.commit or i.head)[:12] or "-", i.ref or "(default)",
                     str(i.playbooks) if i.state not in ("missing",) + OFFERED else "-",
                     (i.url or "-") + (" (submodule)" if i.submodule else "")])
    widths = [max(len(r[c]) for r in rows) for c in range(len(rows[0]) - 1)]
    return "\n".join("  ".join(r[c].ljust(widths[c]) for c in range(len(widths))) + "  " + r[-1]
                     for r in rows)


def main(root: str, argv: List[str]) -> int:
    """`h9g packs [list|show|add|edit|rm] ...`"""
    p = argparse.ArgumentParser(prog="h9g packs", description="List, add, change and remove playbook packs "
                                "(docs/PACKS.md). Every commit is shown for review before it is trusted.")
    sub = p.add_subparsers(dest="verb")
    sp = sub.add_parser("list", help="the packs, their state and trusted commit")
    sp.add_argument("-o", "--output", choices=["table", "json"], default="table")
    sp = sub.add_parser("show", help="a pack: its repository, ref, commits and playbooks with what they get")
    sp.add_argument("name")
    sp = sub.add_parser("add", help="clone a pack, review it, trust a commit")
    sp.add_argument("url", nargs="?", help="https://host/path, ssh://user@host/path or user@host:path")
    sp.add_argument("--ref", help="a tag, branch or commit (default: its default branch)")
    sp.add_argument("--name", help="its name (must match its manifest; default: what the manifest says)")
    sp.add_argument("--yes", "-y", action="store_true", help="trust without asking (needed without a terminal)")
    sp = sub.add_parser("edit", help="another ref or URL, the newest commit, enable or disable")
    sp.add_argument("name")
    sp.add_argument("--url", help="another repository (a fork or a mirror)")
    sp.add_argument("--ref", help="another tag, branch or commit ('' for the default branch)")
    sp.add_argument("--update", action="store_true", help="the newest commit of its ref")
    on = sp.add_mutually_exclusive_group()
    on.add_argument("--enable", dest="enable", action="store_true", default=None,
                    help="trust its checkout as it is (re-enables it; reviews a changed checkout)")
    on.add_argument("--disable", dest="enable", action="store_false", help="hide its playbooks; keep it")
    sp.add_argument("--yes", "-y", action="store_true")
    sp = sub.add_parser("rm", aliases=["remove"], help="delete a pack you added, and its trust entry")
    sp.add_argument("name")
    sp.add_argument("--yes", "-y", action="store_true")
    o = p.parse_args(argv)
    verb = o.verb or "list"
    try:
        if verb == "list":
            print(render(list_packs(root), getattr(o, "output", "table")))
            return 0
        if verb == "show":
            print("\n".join(show(root, o.name)))
            return 0
        if verb == "add":
            url, ref = o.url, o.ref
            if url is None:
                if not _interactive():
                    raise PackEditError("which repository? h9g packs add URL")
                url = _ask("Repository URL", check=check_url)
            if ref is None:
                ref = _ask("Tag, branch or commit (empty: the default branch)", check=check_ref) \
                    if _interactive() and not o.yes else ""
            err = check_url(url) or check_ref(ref)
            if err:
                raise PackEditError(err)
            print(f"fetching {url}...", flush=True)
            return run_plan(plan_add(root, url, ref, o.name or ""), o.yes)
        if verb == "edit":
            url, ref = o.url, o.ref
            if url is None and ref is None and not o.update and o.enable is None \
                    and find(root, o.name).state != "missing":       # missing: fetch it again
                if not _interactive():
                    raise PackEditError("what should change? --ref, --url, --update, --enable or --disable")
                cur = find(root, o.name)
                url = _ask("Repository URL", cur.url, check=check_url)
                ref = _ask("Tag, branch or commit ('-': the default branch)", cur.ref or "-",
                           check=lambda v: check_ref("" if v == "-" else v))
                ref = "" if ref == "-" else ref
                o.update = _confirm("Fetch its newest commit?")
            return run_plan(plan_edit(root, o.name, url, ref, o.update, o.enable), o.yes)
        return run_plan(plan_remove(root, o.name), o.yes)
    except (PackEditError, P.PackError) as exc:
        print(f"h9g packs {verb}: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\ncancelled: nothing changed")
        return 130
    except EOFError:
        print("\ncancelled: nothing changed")
        return 1
