"""Where playbooks run: in the playbook container (default)
or directly on this machine.

Configuration: config/runtime.json, overridden by your runtime.json (paths.user_file:
~/.config/h9g/runtime.json, or a checkout's config/runtime.local.json until moved)
(gitignored). "mode": "container" runs everything via `<engine> run --rm` in
an image built from container/; "mode": "system" runs it on the host. Pack
scripts are refused in system mode unless "allow_packs_on_system" is true.

Inside the container:
  /homelab      this repo, read-only (core scripts only)
  /homelab/lib  shared helpers, read-only (always)
  /pack         the pack's checkout, read-only (pack scripts only)
  + user mounts from the config; a mount reaches pack scripts only if it
    sets "packs": true.

Environment variables are passed by name (`-e KEY`) with values supplied in
the engine's own environment, so values never appear in the process list.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from . import paths

CONTAINER_ROOT = "/homelab"
PACK_ROOT = "/pack"
RESERVED_TARGETS = (CONTAINER_ROOT, PACK_ROOT)
MODES = ("container", "system")
# Host variables a script gets in system mode, besides its settings.
SYSTEM_BASE_ENV = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "COLORTERM", "LANG",
                   "TMPDIR", "SSH_AUTH_SOCK", "TZ", "EDITOR", "VISUAL")
ENGINES = ("auto", "docker", "podman")
NETWORKS_SAFE = ("bridge", "host", "none")
IMAGE_LABEL = "homelab.context-sha"
# EDITOR/VISUAL: `stack edit` opens your editor (it falls back to vi when the
# container doesn't have it).
PASS_THROUGH = ("TERM", "COLORTERM", "LANG", "TZ", "EDITOR", "VISUAL")


class RuntimeConfigError(Exception):
    pass


ContainerError = RuntimeConfigError


@dataclass
class Mount:
    source: str
    target: str
    readonly: bool = True
    packs: bool = False
    name: str = ""      # what a pack playbook's @mounts calls it ("ssh" for ~/.ssh)


@dataclass
class ApiGrant:
    """A run's API connection (connect.py): its URL, pin or CA, and the token copy made for it."""
    url: str
    token_path: str               # the token copy's path here (removed when the run ends)
    pin: str = ""
    ca: str = ""                  # a CA file here, or "system"


API_ROOT = "/run/h9g-api"         # in the container: token and ca.pem, read-only


@dataclass
class LocalPath:
    """A path on this machine an action was given (an input with `local`,
    STANDARD.md §7.13): in the container, it alone is mounted for the run
    (read: the file or folder, read-only; write: the folder it is, or the
    one it goes into) and its input names the mounted path."""
    env: str            # its input's H9G_IN_*
    path: str           # absolute, on this machine
    access: str         # read or write


LOCAL_ROOT = "/run/h9g-local"


@dataclass
class Config:
    mode: str = "container"
    allow_packs_on_system: bool = False
    engine: str = "auto"
    image: str = "h9g:local"
    network: str = "default"
    selinux: str = "auto"
    mounts: List[Mount] = field(default_factory=list)
    run_args: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def detect_engine() -> str:
    """docker if installed, else podman (Fedora/RHEL default)."""
    for engine in ("docker", "podman"):
        if shutil.which(engine):
            return engine
    return "docker"  # the error on first use explains what's missing


def selinux_enforcing() -> bool:
    try:
        with open("/sys/fs/selinux/enforce") as fh:
            return fh.read().strip() == "1"
    except OSError:
        return False


def _read_json(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except ValueError as exc:
        raise ContainerError(f"{path} is not valid JSON: {exc}")
    if not isinstance(data, dict):
        raise ContainerError(f"{path} must be a JSON object")
    return data


def _parse_mount(raw, warnings: List[str]) -> Optional[Mount]:
    if not isinstance(raw, dict) or not isinstance(raw.get("source"), str) or not isinstance(raw.get("target"), str):
        raise ContainerError(f"mount entries need string 'source' and 'target': {raw!r}")
    source = os.path.realpath(os.path.expanduser(raw["source"]))
    target = os.path.normpath(raw["target"])
    if not target.startswith("/") or target == "/":
        raise ContainerError(f"mount target must be an absolute path other than /: {raw['target']}")
    if any(target == r or target.startswith(r + "/") for r in RESERVED_TARGETS):
        raise ContainerError(f"mount target {target} is reserved for the CLI")
    if "," in source or "," in target:
        raise ContainerError(f"mount paths may not contain commas: {raw!r}")
    if not os.path.exists(source):
        warnings.append(f"mount source {raw['source']} does not exist; skipped")
        return None
    name = raw.get("name") if isinstance(raw.get("name"), str) else ""
    if not name:     # ~/.ssh -> ssh, ~/.kube -> kube
        name = os.path.basename(os.path.normpath(raw["source"])).lstrip(".")
    return Mount(source=source, target=target,
                 readonly=raw.get("readonly", True) is not False,
                 packs=raw.get("packs", False) is True, name=name)


def load_config(root: str) -> Config:
    base = _read_json(os.path.join(root, "config", "runtime.json"))
    local = _read_json(paths.user_file(root, "runtime"))
    merged = dict(base)
    merged.update({k: v for k, v in local.items() if k != "extra_mounts"})
    raw_mounts = list(merged.get("mounts", [])) + list(local.get("extra_mounts", []))

    cfg = Config()
    cfg.mode = merged.get("mode", cfg.mode)
    if cfg.mode not in MODES:
        raise ContainerError(f"mode must be one of {', '.join(MODES)}, not {cfg.mode!r}")
    cfg.allow_packs_on_system = merged.get("allow_packs_on_system", False) is True
    cfg.engine = merged.get("engine", cfg.engine)
    if cfg.engine not in ENGINES:
        raise ContainerError(f"engine must be one of {', '.join(ENGINES)}, not {cfg.engine!r}")
    if cfg.engine == "auto":
        cfg.engine = detect_engine()
    cfg.selinux = merged.get("selinux", cfg.selinux)
    if cfg.selinux not in ("auto", "disable-labels", "keep"):
        raise ContainerError("selinux must be auto, disable-labels or keep")
    cfg.image = str(merged.get("image", cfg.image))
    cfg.network = str(merged.get("network", cfg.network))
    run_args = merged.get("run_args", [])
    if not isinstance(run_args, list) or not all(isinstance(a, str) for a in run_args):
        raise ContainerError("run_args must be a list of strings")
    cfg.run_args = run_args
    if cfg.mode == "system":
        return cfg  # mounts only apply to the container
    for raw in raw_mounts:
        m = _parse_mount(raw, cfg.warnings)
        if m:
            cfg.mounts.append(m)
    return cfg


# ------------------------------------------------------------------ image

def _context_sha(root: str) -> str:
    h = hashlib.sha256()
    ctx = os.path.join(root, "container")
    for dirpath, dirs, files in os.walk(ctx):
        dirs.sort()
        for name in sorted(files):
            path = os.path.join(dirpath, name)
            h.update(os.path.relpath(path, ctx).encode() + b"\0")
            with open(path, "rb") as fh:
                h.update(fh.read())
            h.update(b"\0")
    return h.hexdigest()


def image_status(cfg: Config, root: str) -> str:
    """'ok', 'missing' or 'stale'."""
    try:
        out = subprocess.run(
            [cfg.engine, "image", "inspect", "--format", "{{ index .Config.Labels \"%s\" }}" % IMAGE_LABEL, cfg.image],
            capture_output=True, text=True, timeout=20)
    except FileNotFoundError:
        raise ContainerError(f"'{cfg.engine}' not found; install it or set 'engine' (or \"mode\": \"system\") in your runtime.json (~/.config/h9g)")
    except subprocess.TimeoutExpired:
        raise ContainerError(f"'{cfg.engine}' is not responding (is it running?)")
    if out.returncode != 0:
        if "Cannot connect" in out.stderr or "daemon" in out.stderr.lower() and "running" in out.stderr.lower():
            raise ContainerError(f"{cfg.engine} isn't running: {out.stderr.strip()}")
        return "missing"
    return "ok" if out.stdout.strip() == _context_sha(root) else "stale"


def build_image(cfg: Config, root: str) -> None:
    print(f"building container image {cfg.image} from container/ ...", file=sys.stderr, flush=True)
    code = subprocess.call([cfg.engine, "build", "--label", f"{IMAGE_LABEL}={_context_sha(root)}",
                            "-t", cfg.image, os.path.join(root, "container")],
                           stdout=sys.stderr)
    if code != 0:
        raise ContainerError(f"image build failed (exit {code})")


def ensure_image(cfg: Config, root: str) -> None:
    if cfg.mode != "container":
        return
    if image_status(cfg, root) != "ok":
        build_image(cfg, root)


# ------------------------------------------------------------------ run

@dataclass
class Invocation:
    argv: List[str]               # command line to execute on the host
    env: Dict[str, str]           # its environment
    cwd: Optional[str] = None
    name: str = ""                # container name, for cleanup after a timeout
    engine: str = ""
    files: List[str] = field(default_factory=list)   # this run's own (its API token copy): done() removes them

    def done(self) -> None:
        """The run ended: remove its own files (every way of running calls this)."""
        for path in self.files:
            try:
                os.unlink(path)
            except OSError:
                pass

    def cleanup(self) -> None:
        try:
            if self.name:
                subprocess.run([self.engine, "rm", "-f", self.name], capture_output=True, timeout=20)
        finally:
            self.done()


def prepare(cfg: Config, root: str, host_path: str, args: List[str], settings: Dict[str, str],
            pack_path: Optional[str] = None, tty: bool = False,
            mounts: Optional[List[str]] = None, driver: Optional[str] = None,
            local: Optional[List[LocalPath]] = None, api: Optional[ApiGrant] = None) -> Invocation:
    """How to run the executable at `host_path` (inside the repo or a pack).
    `driver` (a file in the repo's lib/: h9g-run.sh) runs first, with the
    executable as its first argument. `local`: paths on this machine its
    inputs name (each H9G_LOCAL_<NAME> keeps the path as you gave it).
    `api`: its API connection (connect.py): TARGET_API_*, the token copy
    and a CA file as read-only file mounts in the container."""
    settings = dict(settings)
    files = [api.token_path] if api is not None else []
    if api is not None:
        settings["TARGET_API_URL"] = api.url
        if api.pin:
            settings["TARGET_API_PIN"] = api.pin
        if api.ca:
            settings["TARGET_API_CA"] = api.ca
    for lp in local or []:
        settings["H9G_LOCAL_" + lp.env[len("H9G_IN_"):]] = lp.path
    if cfg.mode == "system":
        if pack_path is not None and not cfg.allow_packs_on_system:
            raise ContainerError("pack scripts don't run in system mode (no sandbox) unless "
                                 "\"allow_packs_on_system\": true is set in your runtime.json (~/.config/h9g)")
        env = {k: os.environ[k] for k in SYSTEM_BASE_ENV if k in os.environ}
        env.update(settings)
        env["HOMELAB_ROOT"] = root
        env["HOMELAB_LIB"] = os.path.join(root, "lib")
        if pack_path:
            env["HOMELAB_PACK_ROOT"] = pack_path
        env["H9G_SSH_MUX"] = ssh_mux_dir(pack_path)       # h9g's, never a setting's
        if api is not None:
            env["TARGET_API_TOKEN_FILE"] = api.token_path
        return Invocation(argv=([driver] if driver else []) + [host_path] + list(args), env=env,
                          cwd=pack_path or root, files=files)
    extra: List[Mount] = []
    if api is not None:
        extra.append(Mount(api.token_path, API_ROOT + "/token", readonly=True))
        settings["TARGET_API_TOKEN_FILE"] = API_ROOT + "/token"
        if api.ca and api.ca != "system":
            extra.append(Mount(api.ca, API_ROOT + "/ca.pem", readonly=True))
            settings["TARGET_API_CA"] = API_ROOT + "/ca.pem"
    for n, lp in enumerate(local or []):
        target = f"{LOCAL_ROOT}/{n}"
        if lp.access == "read":
            extra.append(Mount(lp.path, f"{target}/{os.path.basename(lp.path)}", readonly=True))
            settings[lp.env] = f"{target}/{os.path.basename(lp.path)}"
        elif os.path.isdir(lp.path):
            extra.append(Mount(lp.path, target, readonly=False))
            settings[lp.env] = target
        else:
            extra.append(Mount(os.path.dirname(lp.path), target, readonly=False))
            settings[lp.env] = f"{target}/{os.path.basename(lp.path)}"
    if local:                                                # files it writes there become yours, not root's
        settings["H9G_LOCAL_OWNER"] = f"{os.getuid()}:{os.getgid()}"
    settings["H9G_SSH_MUX"] = "/tmp/h9g-ssh"                 # inside the container: this run only
    settings["HOMELAB_LIB"] = CONTAINER_ROOT + "/lib"
    if pack_path:
        settings["HOMELAB_PACK_ROOT"] = PACK_ROOT
    else:
        settings["HOMELAB_ROOT"] = CONTAINER_ROOT
    command = ([to_container_path(root, driver, None)] if driver else []) + \
        [to_container_path(root, host_path, pack_path)] + list(args)
    inv = invocation(cfg, root, command, settings, pack_path=pack_path, tty=tty, mounts=mounts, extra=extra)
    inv.files = files
    return inv


def ssh_mux_dir(pack_path: Optional[str] = None) -> str:
    """Where a system-mode run keeps its ssh control sockets (lib/common.sh's
    SSH_MUX): the cache folder's ssh/, and for a pack its own folder, so a
    pack never rides on a connection the core (or another pack) opened."""
    from . import paths
    name = "ssh" if pack_path is None else "ssh-" + os.path.basename(os.path.normpath(pack_path))
    return os.path.join(paths.cache_dir(), name)


def invocation(cfg: Config, root: str, command: List[str], settings: Dict[str, str],
               pack_path: Optional[str] = None, tty: bool = False, workdir: Optional[str] = None,
               mounts: Optional[List[str]] = None, extra: Optional[List[Mount]] = None) -> Invocation:
    """Engine command running `command` (paths as seen in the container). A
    pack's playbook gets a mount only when the config allows packs on it
    ("packs": true) and the playbook names it (`mounts`, its @mounts).
    `extra`: this run's own (its local paths, LocalPath)."""
    name = f"homelab-{uuid.uuid4().hex[:12]}"
    argv = [cfg.engine, "run", "--rm", "--init", "-i", "--name", name,
            "--hostname", "h9g", "--security-opt", "no-new-privileges"]
    if cfg.network != "default":
        argv += ["--network", cfg.network]
    # SELinux (Fedora, RHEL, ...) blocks bind mounts unless they're relabeled.
    # Relabeling (:z) would change labels on host folders like ~/.ssh and can
    # break the host's own sshd, so instead this container runs without
    # SELinux label separation. "keep" leaves it on (mounts then need labels).
    if cfg.selinux == "disable-labels" or (cfg.selinux == "auto" and selinux_enforcing()):
        argv += ["--security-opt", "label=disable"]
    if tty:
        argv.append("-t")
    lib = os.path.join(root, "lib")
    if pack_path is None:
        argv += ["--mount", f"type=bind,source={root},target={CONTAINER_ROOT},readonly"]
    else:
        argv += ["--mount", f"type=bind,source={lib},target={CONTAINER_ROOT}/lib,readonly",
                 "--mount", f"type=bind,source={pack_path},target={PACK_ROOT},readonly"]
    for m in cfg.mounts:
        if pack_path is not None and (not m.packs or m.name not in (mounts or [])):
            continue
        argv += ["--mount", f"type=bind,source={m.source},target={m.target}" + (",readonly" if m.readonly else "")]
    for m in extra or []:
        argv += ["--mount", f"type=bind,source={m.source},target={m.target}" + (",readonly" if m.readonly else "")]
    argv += ["--workdir", workdir or (PACK_ROOT if pack_path else CONTAINER_ROOT)]

    env = dict(settings)
    for key in PASS_THROUGH:
        if key in os.environ and key not in env:
            env[key] = os.environ[key]
    for key in sorted(env):
        argv += ["-e", key]
    argv += cfg.run_args + [cfg.image] + command

    engine_env = {k: os.environ[k] for k in ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONTEXT",
                                               "DOCKER_CONFIG", "XDG_RUNTIME_DIR", "CONTAINER_HOST")
                  if k in os.environ}
    engine_env["DOCKER_CLI_HINTS"] = "false"  # no Docker Desktop adverts after failures
    engine_env.update(env)
    return Invocation(argv=argv, env=engine_env, name=name, engine=cfg.engine)


def to_container_path(root: str, host_path: str, pack_path: Optional[str] = None) -> str:
    base, mount = (pack_path, PACK_ROOT) if pack_path else (root, CONTAINER_ROOT)
    rel = os.path.relpath(host_path, base)
    if rel.startswith(".."):
        raise ContainerError(f"{host_path} is outside {base}")
    return mount + "/" + rel.replace(os.sep, "/")
