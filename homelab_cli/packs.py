"""Script packs: external script collections pulled in as git submodules.

Security model (see docs/PACKS.md):

* Nothing in packs/ runs until you trust it. Trust is recorded in
  config/trusted-packs.json and pinned to one commit SHA.
* A pack loads only while its checkout is exactly that commit with a clean
  working tree (no modified or untracked files).
* Scripts are enumerated from the git tree at the pinned commit (mode 100755
  only), never from the filesystem. Symlinks are refused, and every path must
  resolve inside the pack.
* The manifest is read from the pinned commit, validated strictly, and
  declares the config keys the pack may see; pack scripts get only those.
* A pack's playbooks run only when you pick or type one, sandboxed in the
  container with its own checkout and lib/ read-only.
* Git runs with hooks and fsmonitor disabled, and remote transports are
  limited to https and ssh.
"""

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from . import paths

PACKS_DIRNAME = "packs"
MANIFEST = "homelab-pack.json"
TRUST_FILE = "trusted-packs.json"   # paths.user_file(root, "trust"): ~/.config/h9g or a checkout's config/
SCHEMA_VERSION = 1
MAX_MANIFEST_BYTES = 64 * 1024

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SAFE_PATH_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
TOKEN_SETTING_RE = re.compile(r"_API_TOKEN_(FILE|ENV)$")
MANIFEST_KEYS = {"schema", "name", "description", "playbooks_dir", "env", "connections"}

# Settings every pack script gets, on top of the keys its manifest declares.
BASE_SETTINGS = ("HOMELAB_ASSUME_YES",)

GIT_SAFE = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
            "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
            "-c", "protocol.ssh.allow=always"]

# Remote URLs accepted by `packs add`: https, ssh://, or scp-style user@host:path.
URL_RES = [
    re.compile(r"^https://[A-Za-z0-9.-]+(:\d+)?/[A-Za-z0-9._~/-]+$"),
    re.compile(r"^ssh://[A-Za-z0-9._-]+@[A-Za-z0-9.-]+(:\d+)?/[A-Za-z0-9._~/-]+$"),
    re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[A-Za-z0-9._~][A-Za-z0-9._~/-]*$"),
]


class PackError(Exception):
    pass


def git(args: List[str], cwd: str, check: bool = True, timeout: int = 60) -> str:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1")
    try:
        proc = subprocess.run(GIT_SAFE + args, cwd=cwd, capture_output=True, text=True,
                              timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise PackError(f"git {args[0]} failed: {exc}")
    if check and proc.returncode != 0:
        raise PackError(f"git {' '.join(args[:2])} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def git_ok(args: List[str], cwd: str) -> bool:
    """True if the git command exits 0 (for yes/no queries like merge-base --is-ancestor)."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1")
    try:
        return subprocess.run(GIT_SAFE + args, cwd=cwd, capture_output=True, timeout=60, env=env).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def validate_url(url: str) -> None:
    if url.startswith("-") or not any(r.match(url) for r in URL_RES):
        raise PackError("URL must be https://host/path, ssh://user@host/path or user@host:path "
                        "(plain http, file, ext and local paths are refused)")


def validate_name(name: str) -> None:
    if not NAME_RE.match(name):
        raise PackError(f"pack name '{name}' must be 1-40 chars of a-z, 0-9 and '-', starting with a letter or digit")


def _safe_rel(value, key: str) -> str:
    if not isinstance(value, str) or not value or not SAFE_PATH_RE.match(value):
        raise PackError(f"manifest '{key}' must be a relative path of [A-Za-z0-9._/-]")
    norm = os.path.normpath(value)
    if norm.startswith("/") or norm == ".." or norm.startswith("../") or "/../" in norm:
        raise PackError(f"manifest '{key}' must stay inside the pack")
    return norm


@dataclass
class Manifest:
    name: str
    description: str
    playbooks_dir: str
    env: List[str]
    connections: List[str] = field(default_factory=lambda: ["ssh"])   # what its actions may use (STANDARD.md §16)


def parse_manifest(raw: str, dir_name: str) -> Manifest:
    if len(raw.encode()) > MAX_MANIFEST_BYTES:
        raise PackError(f"{MANIFEST} is larger than {MAX_MANIFEST_BYTES} bytes")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise PackError(f"{MANIFEST} is not valid JSON: {exc}")
    if not isinstance(data, dict):
        raise PackError(f"{MANIFEST} must be a JSON object")
    unknown = set(data) - MANIFEST_KEYS
    if unknown:
        raise PackError(f"{MANIFEST} has unknown keys: {', '.join(sorted(unknown))}")
    if data.get("schema") != SCHEMA_VERSION:
        raise PackError(f"{MANIFEST} 'schema' must be {SCHEMA_VERSION}")
    name = data.get("name")
    if name != dir_name:
        raise PackError(f"{MANIFEST} 'name' ({name!r}) must match the folder name packs/{dir_name}")
    validate_name(name)
    desc = data.get("description", "")
    if not isinstance(desc, str) or len(desc) > 200:
        raise PackError(f"{MANIFEST} 'description' must be a string of at most 200 chars")
    env = data.get("env", [])
    if not isinstance(env, list) or not all(isinstance(k, str) and ENV_KEY_RE.match(k) for k in env):
        raise PackError(f"{MANIFEST} 'env' must be a list of UPPER_CASE setting names")
    if any(TOKEN_SETTING_RE.search(k) for k in env):
        raise PackError(f"{MANIFEST} 'env': a pack never gets *_API_TOKEN_FILE or *_API_TOKEN_ENV "
                        "(the token comes with the api connection: \"connections\")")
    conns = data.get("connections", ["ssh"])
    if not isinstance(conns, list) or not conns or not all(c in ("ssh", "api") for c in conns):
        raise PackError(f"{MANIFEST} 'connections' must be a list of: ssh, api")
    return Manifest(
        name=name,
        description=desc,
        playbooks_dir=_safe_rel(data.get("playbooks_dir", "playbooks"), "playbooks_dir"),
        env=sorted(set(env)),
        connections=list(dict.fromkeys(conns)),
    )


# ------------------------------------------------------------------ trust store

def trust_path(root: str) -> str:
    return paths.user_file(root, "trust")


def packs_dir(root: str) -> str:
    return paths.user_file(root, "packs")


def load_trust(root: str) -> Dict[str, dict]:
    path = trust_path(root)
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    packs = data.get("packs", {}) if isinstance(data, dict) else {}
    return {k: v for k, v in packs.items()
            if NAME_RE.match(k) and isinstance(v, dict) and SHA_RE.match(str(v.get("commit", "")))}


def save_trust(root: str, trust: Dict[str, dict]) -> None:
    path = trust_path(root)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"_comment": "Each pack runs only at the commit recorded here.",
                   "packs": dict(sorted(trust.items()))}, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def set_trust(root: str, name: str, commit: str) -> None:
    """Trust `commit`, keeping the entry's other keys (url, ref) and
    re-enabling it."""
    trust = load_trust(root)
    entry = {k: v for k, v in trust.get(name, {}).items() if k != "disabled"}
    entry.update(commit=commit, trusted_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    trust[name] = entry
    save_trust(root, trust)


def save_entry(root: str, name: str, entry: Optional[dict]) -> None:
    """Write one pack's trust entry as it is (None removes it): `commit`
    (required), `trusted_at`, `url`, `ref` and `disabled` (packedit.py)."""
    trust = load_trust(root)
    if entry is None:
        trust.pop(name, None)
    else:
        if not SHA_RE.match(str(entry.get("commit", ""))):
            raise PackError(f"pack {name}: a trust entry needs a full commit")
        trust[name] = entry
    save_trust(root, trust)


def remove_trust(root: str, name: str) -> bool:
    trust = load_trust(root)
    if name not in trust:
        return False
    del trust[name]
    save_trust(root, trust)
    return True


# ------------------------------------------------------------------ inspection

@dataclass
class TreeFile:
    path: str        # relative to the pack root
    executable: bool


@dataclass
class Pack:
    name: str
    path: str
    head: Optional[str] = None
    trusted_commit: Optional[str] = None
    manifest: Optional[Manifest] = None
    state: str = "untrusted"   # trusted | untrusted | disabled | changed | dirty | invalid
    problem: str = ""
    files: List[TreeFile] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        return self.state == "trusted"


def pack_dirs(root: str) -> List[Tuple[str, str]]:
    base = packs_dir(root)
    if not os.path.isdir(base):
        return []
    out = []
    for name in sorted(os.listdir(base)):
        path = os.path.join(base, name)
        if name.startswith(".") or not os.path.isdir(path) or os.path.islink(path):
            continue
        out.append((name, path))
    return out


def tree_files(pack_path: str, commit: str) -> List[TreeFile]:
    """Regular files at `commit`. Refuses packs containing symlinks or submodules."""
    files = []
    out = git(["ls-tree", "-r", "-z", "--full-tree", commit], pack_path)
    for entry in out.split("\0"):
        if not entry:
            continue
        meta, _, path = entry.partition("\t")
        mode = meta.split()[0]
        if mode == "120000":
            raise PackError(f"contains a symlink ({path}); packs may not contain symlinks")
        if mode == "160000":
            raise PackError(f"contains a nested submodule ({path}); not supported")
        if not SAFE_PATH_RE.match(path):
            raise PackError(f"contains a file with an unsafe name: {path!r}")
        files.append(TreeFile(path=path, executable=(mode == "100755")))
    return files


def inspect(root: str, name: str, path: str, trust: Optional[Dict[str, dict]] = None,
            at: Optional[str] = None) -> Pack:
    """Check a pack. `at` inspects a specific commit (used when reviewing)."""
    trust = load_trust(root) if trust is None else trust
    entry = trust.get(name, {})
    pack = Pack(name=name, path=path, trusted_commit=entry.get("commit"))
    try:
        validate_name(name)
        if not os.path.exists(os.path.join(path, ".git")):
            raise PackError("not a git checkout (packs are git submodules)")
        top = git(["rev-parse", "--show-toplevel"], path).strip()
        if os.path.realpath(top) != os.path.realpath(path):
            raise PackError("not the root of its own git repository (is the submodule initialised?)")
        pack.head = git(["rev-parse", "HEAD"], path).strip()
        commit = at or pack.head
        pack.files = tree_files(path, commit)
        raw = git(["show", f"{commit}:{MANIFEST}"], path, check=False)
        if not raw:
            raise PackError(f"no {MANIFEST} at {commit[:12]}")
        pack.manifest = parse_manifest(raw, name)
        if at:
            return pack
        if not pack.trusted_commit:
            pack.state, pack.problem = "untrusted", "not trusted"
            return pack
        if entry.get("disabled"):
            pack.state, pack.problem = "disabled", "disabled (:packs, e on it: Enabled)"
            return pack
        if pack.head != pack.trusted_commit:
            pack.state = "changed"
            pack.problem = (f"checkout is {pack.head[:12]} but trusted commit is {pack.trusted_commit[:12]}")
            return pack
        dirty = git(["status", "--porcelain", "--untracked-files=all", "--ignored=matching", "--ignore-submodules=none"], path)
        if dirty.strip():
            pack.state = "dirty"
            pack.problem = "has modified or untracked files; disabled until `git -C packs/%s status` is clean" % name
            return pack
        pack.state = "trusted"
    except PackError as exc:
        pack.state, pack.problem = "invalid", str(exc)
    return pack


def all_packs(root: str) -> List[Pack]:
    trust = load_trust(root)
    return [inspect(root, name, path, trust) for name, path in pack_dirs(root)]


def resolve_inside(pack: Pack, rel: str) -> Optional[str]:
    """Absolute path for a tree file, or None if it isn't a real file inside the pack."""
    full = os.path.join(pack.path, rel)
    if os.path.islink(full) or not os.path.isfile(full):
        return None
    real_root = os.path.realpath(pack.path)
    if os.path.commonpath([os.path.realpath(full), real_root]) != real_root:
        return None
    return full


def playbook_count(pack: Pack) -> int:
    """How many playbooks a pack has: its committed playbooks/<name>/playbook.json files."""
    subdir = pack.manifest.playbooks_dir if pack.manifest else ""
    if not subdir:
        return 0
    prefix = subdir.rstrip("/") + "/"
    return sum(1 for f in pack.files if f.path.startswith(prefix)
               and f.path[len(prefix):].count("/") == 1 and f.path.endswith("/playbook.json"))


def executables_under(pack: Pack, subdir: Optional[str]) -> List[Tuple[str, str]]:
    """(path relative to subdir, absolute path) of trusted executables under subdir."""
    if not subdir:
        return []
    prefix = subdir.rstrip("/") + "/"
    out = []
    for f in pack.files:
        if not f.executable or not f.path.startswith(prefix):
            continue
        rel = f.path[len(prefix):]
        if any(part.startswith(("_", ".")) for part in rel.split("/")):
            continue
        full = resolve_inside(pack, f.path)
        if full:
            out.append((rel, full))
    return out


def v3_folders(pack: Pack, subdir: Optional[str]) -> List[str]:
    """The v3 playbooks (folders with a committed playbook.json) right under
    the pack's playbooks folder."""
    if not subdir:
        return []
    prefix = subdir.rstrip("/") + "/"
    out = []
    for f in pack.files:
        rel = f.path[len(prefix):] if f.path.startswith(prefix) else ""
        parts = rel.split("/")
        if len(parts) == 2 and parts[1] == "playbook.json" and not parts[0].startswith(("_", ".")):
            out.append(parts[0])
    return sorted(out)


_COMMITTED: Dict[Tuple[str, str, str], Optional[str]] = {}


def read_committed(pack: Pack, rel: str) -> Optional[str]:
    """A file's text as committed at the pack's HEAD (the trusted commit when
    it is usable), never the working tree. Cached by commit, here and in the
    cache folder (paths.cache_dir()/manifests): a commit's files never change."""
    commit = pack.head or ""
    key = (pack.path, commit, rel)
    if key in _COMMITTED:
        return _COMMITTED[key]
    import hashlib
    cache = os.path.join(paths.cache_dir(), "manifests", hashlib.sha256(f"{commit}:{rel}".encode()).hexdigest())
    text: Optional[str] = None
    try:
        with open(cache, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        if re.match(r"^[0-9a-f]{40}$", commit) and SAFE_PATH_RE.match(rel):
            try:
                text = git(["show", f"{commit}:{rel}"], pack.path)
            except PackError:
                text = None
            if text is not None:
                try:
                    os.makedirs(os.path.dirname(cache), mode=0o700, exist_ok=True)
                    tmp = f"{cache}.{os.getpid()}"
                    with open(tmp, "w", encoding="utf-8") as fh:
                        fh.write(text)
                    os.replace(tmp, cache)
                except OSError:
                    pass
    _COMMITTED[key] = text
    return text


def pack_settings(settings: Dict[str, str], pack: Pack, wanted: Optional[List[str]] = None) -> Dict[str, str]:
    """Only the settings the pack's manifest declares (shown when trusting it).
    With `wanted` (a playbook's @settings), only those of them it names, plus
    the TARGET_* keys of the host it runs on: each playbook gets what it says
    it needs, never the whole pack's (docs/PACKS.md)."""
    declared = set(pack.manifest.env if pack.manifest else [])
    if wanted is not None:
        declared &= set(wanted) | {k for k in declared if k.startswith("TARGET_")}
    allowed = set(BASE_SETTINGS) | declared
    out = {k: v for k, v in settings.items() if k in allowed}
    out["HOMELAB_PACK"] = pack.name
    return out
