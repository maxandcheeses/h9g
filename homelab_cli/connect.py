"""A host's connections (docs/STANDARD.md §16): `ssh` (every host) and `api`
(a platform's HTTP API with a token, from <PREFIX>_API_* settings).

h9g never calls the API itself: it picks the connection an action may use
(its `uses`, first the host has), checks the API settings, and gives the
run what lib/api.sh needs: TARGET_API_URL, TARGET_API_PIN or TARGET_API_CA,
and TARGET_API_TOKEN_FILE, a copy of the token made for that run only
(0600 in a 0700 folder; the container gets it as a read-only file mount),
removed when the run ends (runtime.Invocation.done) or, after a crash, by
the next run (sweep). The token is never in a run's environment, on a
command line or in a setting: only *_API_TOKEN_FILE (a 0600 file of yours)
or *_API_TOKEN_ENV (the name of a variable) say where it is, and no run
gets those two settings.
"""

import os
import re
import stat
import uuid
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

CONNECTIONS = ("ssh", "api")
TOKEN_KEY_RE = re.compile(r"_API_TOKEN_(FILE|ENV)$")     # never passed to a run
PIN_RE = re.compile(r"^sha256//[A-Za-z0-9+/]{43}=$")
URL_RE = re.compile(r"^(https?)://([A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(:[0-9]{1,5})?(/[A-Za-z0-9._~%/+-]*)?$")
ENV_NAME_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
MAX_TOKEN = 4096


class ConnectError(Exception):
    pass


@dataclass
class Api:
    prefix: str                  # PVE_
    url: str
    pin: str = ""
    ca: str = ""                 # a CA file, or "system" (the system's trust store)
    plain: bool = False
    token_file: str = ""
    token_env: str = ""

    def setting(self, name: str) -> str:
        return self.prefix + "API_" + name


def api_of(settings: Dict[str, str]) -> Optional[Api]:
    """The API connection of the host a run's settings are for (its
    TARGET_KEY's <PREFIX>_API_*), or None when it has no <PREFIX>_API_URL."""
    from . import sshimport
    key = settings.get("TARGET_KEY", "")
    if not key:
        return None
    prefix = sshimport.group_prefix(key)
    url = settings.get(prefix + "API_URL", "").strip()
    if not url:
        return None
    return Api(prefix, url.rstrip("/"), settings.get(prefix + "API_PIN", "").strip(),
               settings.get(prefix + "API_CA", "").strip(),
               settings.get(prefix + "API_PLAIN", "").strip().lower() in ("yes", "1", "true"),
               os.path.expanduser(settings.get(prefix + "API_TOKEN_FILE", "").strip()),
               settings.get(prefix + "API_TOKEN_ENV", "").strip())


def problems(api: Api) -> List[str]:
    """What is wrong with a host's API settings (nothing is read from the token here)."""
    out = []
    m = URL_RE.match(api.url)
    if not m:
        out.append(f"{api.setting('URL')}: an http(s)://host[:port][/path] URL")
    elif m.group(1) == "http" and not api.plain:
        out.append(f"{api.setting('URL')}: plain http:// is refused unless {api.setting('PLAIN')}=yes")
    elif m.group(1) == "https":
        if api.pin and api.ca:
            out.append(f"{api.setting('PIN')} or {api.setting('CA')}, not both")
        elif api.pin and not PIN_RE.match(api.pin):
            out.append(f"{api.setting('PIN')}: sha256//BASE64 (the server's public key, as curl's --pinnedpubkey)")
        elif api.ca and api.ca != "system" and not os.path.isfile(os.path.expanduser(api.ca)):
            out.append(f"{api.setting('CA')}: no such file: {api.ca} (or \"system\": the system's trust store)")
        elif not api.pin and not api.ca:
            out.append(f"{api.setting('PIN')} or {api.setting('CA')} is needed: an https API is never used "
                       "unverified (:<host> doctor shows the server's pin)")
    if api.token_file and api.token_env:
        out.append(f"{api.setting('TOKEN_FILE')} or {api.setting('TOKEN_ENV')}, not both")
    elif not api.token_file and not api.token_env:
        out.append(f"{api.setting('TOKEN_FILE')} (a 0600 file) or {api.setting('TOKEN_ENV')} (a variable's name) "
                   "says where its token is")
    elif api.token_file:
        out += file_problems(api.token_file, api.setting("TOKEN_FILE"))
    elif not ENV_NAME_RE.match(api.token_env):
        out.append(f"{api.setting('TOKEN_ENV')}: an environment variable's name")
    return out


def file_problems(path: str, what: str) -> List[str]:
    """A secret file h9g reads: yours, a regular file (not a link), mode 0600 or stricter."""
    try:
        st = os.lstat(path)
    except OSError:
        return [f"{what}: no such file: {path}"]
    if not stat.S_ISREG(st.st_mode):
        return [f"{what}: {path} isn't a plain file (a link or a folder is refused)"]
    if st.st_uid != os.getuid():
        return [f"{what}: {path} isn't yours"]
    if st.st_mode & 0o077:
        return [f"{what}: {path} is mode {stat.S_IMODE(st.st_mode):04o}: chmod 600 {path}"]
    return []


def read_token(api: Api) -> str:
    if api.token_file:
        bad = file_problems(api.token_file, api.setting("TOKEN_FILE"))
        if bad:
            raise ConnectError(bad[0])
        with open(api.token_file, "rb") as fh:
            raw = fh.read(MAX_TOKEN + 1)
        where = api.token_file
    else:
        raw = os.environ.get(api.token_env, "").encode()
        where = f"${api.token_env}"
    value = raw.decode("utf-8", "replace").strip()
    if not value:
        raise ConnectError(f"{where} is empty: no API token")
    if len(raw) > MAX_TOKEN or any(c in value for c in "\r\n\0"):
        raise ConnectError(f"{where}: an API token is one line of at most {MAX_TOKEN} bytes")
    return value


def pick(uses: Sequence[str], api: Optional[Api], allowed: Sequence[str] = CONNECTIONS) -> str:
    """The first of an action's connections the host has (and its pack may
    use): "ssh" or "api"; ConnectError when there is none."""
    have = ["ssh"] + (["api"] if api is not None else [])
    for c in uses or ("ssh",):
        if c in have and c in allowed:
            return c
    if "api" in uses and "api" not in allowed:
        raise ConnectError("its pack doesn't declare the api connection (homelab-pack.json \"connections\")")
    if "api" in uses:
        raise ConnectError("needs an API connection, which its host doesn't have (<PREFIX>_API_URL and its API token, "
                           "e on the host)")
    raise ConnectError("needs an ssh connection")


# ------------------------------------------------------------------ a run's token copy

def _folder() -> str:
    from . import paths
    return os.path.join(paths.cache_dir(), "api-tokens")


def token_copy(value: str) -> str:
    """A file holding the token `value` for one run: 0600 in a 0700 folder, named after
    this process so sweep() can tell a crashed run's copy."""
    folder = _folder()
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    sweep()
    path = os.path.join(folder, f"{os.getpid()}-{uuid.uuid4().hex}")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(value)
    return path


def sweep() -> None:
    """Remove the copies of h9g processes that no longer run (a crash or a kill)."""
    try:
        names = os.listdir(_folder())
    except OSError:
        return
    for name in names:
        pid = name.split("-", 1)[0]
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            os.kill(int(pid), 0)
            continue                                  # still running (or not ours to ask: kept)
        except ProcessLookupError:
            pass
        except PermissionError:
            continue
        try:
            os.unlink(os.path.join(_folder(), name))
        except OSError:
            pass
