"""Pack indexes (docs/PACKS.md "Pack indexes"): lists of packs someone
publishes, which `:packs` shows as rows you can add (state "indexed").

An index is named in the live view's settings (prefs `pack_indexes`: https
URLs only) and has the shape of config/default-packs.json:

    {"packs": {"NAME": {"url": "https://...", "description": "...",
                        "platforms": ["proxmox"], "homepage": "https://...",
                        "commit": "<40 hex, optional>"}}}

An index never makes anything trusted: `n` on its row starts the normal add
(clone, the review, Trust picked by you), and a commit it names only picks
what that review shows. Each one is fetched over https (a redirect elsewhere
is refused) with a size cap and a timeout, and kept in
~/.cache/h9g/pack-indexes (0600) for a day; reading the list
(entries(), what packedit.list_packs uses) never fetches: refresh() does,
from the live view's packs loader (Ctrl-R: again now). A broken entry is left
out, never guessed; a pack you have, trust or h9g offers always wins over an
index's entry of that name, and between indexes the first one listed wins.
"""

import hashlib
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from . import packs as P, paths

MAX_BYTES = 256 * 1024         # an index bigger than this is refused
MAX_PACKS = 500                # entries read from one index
TTL = 24 * 3600                # a cached copy is fresh this long
TIMEOUT = 10
URL_RE = re.compile(r"^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~%/+=&?:@!$,;-]*)?$")
PLATFORM_RE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class PackIndexError(Exception):
    pass


def check_url(url: Any) -> str:
    """"" for an index URL h9g fetches (https, no user or password in it), else why not."""
    if not isinstance(url, str) or not URL_RE.match(url) or len(url) > 500:
        return "an https:// URL (no user, password or spaces)"
    if "@" in url.split("/", 3)[2]:
        return "an https:// URL (no user, password or spaces)"
    return ""


@dataclass
class Entry:
    name: str
    url: str
    description: str = ""
    platforms: List[str] = field(default_factory=list)
    homepage: str = ""
    commit: str = ""
    index: str = ""            # the index URL it came from


def _text(v: Any, most: int = 200) -> str:
    return CONTROL.sub(" ", v)[:most] if isinstance(v, str) else ""


def parse(body: bytes, index: str) -> Tuple[List[Entry], List[str]]:
    """An index's entries, and what was wrong with it (bad entries left out)."""
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return [], [f"{index}: not JSON ({exc})"]
    got = data.get("packs") if isinstance(data, dict) else None
    if not isinstance(got, dict):
        return [], [f'{index}: expected {{"packs": {{NAME: {{"url": ...}}}}}}']
    out, bad = [], 0
    for name, e in list(got.items())[:MAX_PACKS]:
        url = e.get("url") if isinstance(e, dict) else None
        commit = e.get("commit", "") if isinstance(e, dict) else ""
        home = e.get("homepage", "") if isinstance(e, dict) else ""
        plats = e.get("platforms", []) if isinstance(e, dict) else None
        if (not isinstance(name, str) or not P.NAME_RE.match(name) or not isinstance(url, str)
                or _bad_repo(url) or (commit and not P.SHA_RE.match(str(commit)))
                or (home and check_url(home)) or not isinstance(plats, list)
                or not all(isinstance(p, str) and PLATFORM_RE.match(p) for p in plats)):
            bad += 1
            continue
        out.append(Entry(name, url, _text(e.get("description", "")), plats[:10], home, commit, index))
    problems = [f"{index}: {bad} entr{'y' if bad == 1 else 'ies'} left out (a bad name, URL, commit or platform)"] if bad else []
    if len(got) > MAX_PACKS:
        problems.append(f"{index}: only its first {MAX_PACKS} entries are read")
    return out, problems


def _bad_repo(url: str) -> bool:
    try:
        P.validate_url(url)
    except P.PackError:
        return True
    return False


# ------------------------------------------------------------------ the cache

def _folder() -> str:
    return os.path.join(paths.cache_dir(), "pack-indexes")


def _file(url: str) -> str:
    return os.path.join(_folder(), hashlib.sha256(url.encode()).hexdigest()[:32] + ".json")


def _cached(url: str) -> Optional[Dict[str, Any]]:
    try:
        with open(_file(url), encoding="utf-8") as fh:
            got = json.load(fh)
    except (OSError, ValueError):
        return None
    ok = isinstance(got, dict) and got.get("url") == url and isinstance(got.get("body"), str) \
        and isinstance(got.get("at"), (int, float))
    return got if ok else None


def _keep(url: str, body: bytes) -> None:
    folder = _folder()
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".new-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"url": url, "at": time.time(), "body": body.decode("utf-8")}, fh)
        os.chmod(tmp, 0o600)
        os.replace(tmp, _file(url))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ------------------------------------------------------------------ fetching

class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if check_url(newurl):
            raise urllib.error.URLError(f"redirected to {newurl[:80]}: not https")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str) -> bytes:
    """The index's bytes (at most MAX_BYTES), over https only."""
    opener = urllib.request.build_opener(_HttpsOnly)
    req = urllib.request.Request(url, headers={"User-Agent": "h9g", "Accept": "application/json"})
    with opener.open(req, timeout=TIMEOUT) as r:                 # nosec: https only (check_url, _HttpsOnly)
        body = r.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise PackIndexError(f"bigger than {MAX_BYTES // 1024} KiB")
    return body


def fetch(url: str) -> None:
    """Fetch one index and keep it; raises PackIndexError saying why not."""
    err = check_url(url)
    if err:
        raise PackIndexError(f"{url}: {err}")
    try:
        body = _open(url)
    except (OSError, urllib.error.URLError, ValueError) as exc:
        raise PackIndexError(f"{url}: {getattr(exc, 'reason', exc)}") from None
    except PackIndexError as exc:
        raise PackIndexError(f"{url}: {exc}") from None
    found, problems = parse(body, url)
    if problems and not found:
        raise PackIndexError(problems[0])             # nothing usable: the old copy stays
    _keep(url, body)


def refresh(urls: List[str], force: bool = False) -> List[str]:
    """Fetch each index whose copy is older than a day (force: each one).
    A fetch that fails keeps the old copy; its reason is returned."""
    problems = []
    for url in urls:
        got = _cached(url)
        if not force and got is not None and time.time() - got["at"] < TTL:
            continue
        try:
            fetch(url)
        except PackIndexError as exc:
            problems.append(str(exc) + (" (its copy from before is used)" if got else ""))
    return problems


def entries(urls: List[str]) -> Tuple[List[Entry], List[str]]:
    """Every entry of the indexes' kept copies, first index first (no fetching)."""
    out: List[Entry] = []
    problems: List[str] = []
    seen = set()
    for url in urls:
        got = _cached(url)
        if got is None:
            continue
        found, why = parse(got["body"].encode("utf-8"), url)
        problems += why
        for e in found:
            if e.name not in seen:
                seen.add(e.name)
                out.append(e)
    return out, problems


def configured() -> List[str]:
    """The index URLs in the live view's settings (prefs pack_indexes)."""
    from . import prefs
    try:
        return list(prefs.load()["pack_indexes"])
    except (KeyError, TypeError):
        return []
