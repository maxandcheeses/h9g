#!/usr/bin/env python3
"""This machine's side of the core `files` playbook (docs/STANDARD.md §7.13):
what a local path is, and the bytes of a copy, with progress. The remote side
is plain sh (`cat`, `tar`) through lib/common.sh's ssh_run/ssh_pipe, so the
same copy works on a host and inside every context (pct exec, docker exec, a
VM over ssh). Python 3.9+, standard library only.

  xfer.py info PATH               file SIZE MODE | dir SIZE | none | other
  xfer.py send PATH TOTAL         a file's bytes, or a folder as a tar stream, to stdout
  xfer.py recv-file DEST TOTAL    stdin to DEST (through DEST.h9g-part)
  xfer.py recv-dir DEST NAME TOTAL  a tar stream of the folder NAME from stdin, as DEST
                                  (through a .h9g-part folder beside it)

Progress goes to fd 3 when it is open (`::h9g progress KiB OF text`, a few
times a second): the playbook's stdout, while stdout carries the bytes. A
tar is written with owner root (uid 0, no names), so it lands as the remote
user's own, or root's. One read: nothing absolute, no `..`, no link that
leads out, no devices; anything else refuses the whole copy. H9G_LOCAL_OWNER
(uid:gid, h9g's in container mode) owns what is written here.
"""

import os
import shutil
import stat
import sys
import tarfile
import time

CHUNK = 256 * 1024
# Python 3.12+: its own checks too (the members are checked here first, for 3.9's sake)
CHECKED = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}


class Progress:
    def __init__(self, total: int):
        self.total, self.done, self.last, self.shown = max(total, 0), 0, 0.0, -1
        try:
            self.out = os.fdopen(3, "w", buffering=1)
        except OSError:
            self.out = None

    def add(self, n: int, final: bool = False) -> None:
        self.done += n
        now = time.time()
        if self.out is None or (not final and now - self.last < 0.25) or self.done == self.shown:
            return
        self.last, self.shown = now, self.done
        of = max(self.total, self.done)
        text = f"{human(self.done)} of {human(of)}"
        try:
            self.out.write(f"::h9g progress\t{self.done // 1024}\t{max(of // 1024, 1)}\t{text}\n")
        except OSError:
            self.out = None


def human(n: int) -> str:
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def tree_size(path: str) -> int:
    total = 0
    for base, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(base, f)).st_size
            except OSError:
                pass
    return total


def info(path: str) -> str:
    try:
        st = os.stat(path)
    except OSError:
        return "none"
    if stat.S_ISREG(st.st_mode):
        return f"file {st.st_size} {stat.S_IMODE(st.st_mode):o}"
    if stat.S_ISDIR(st.st_mode):
        return f"dir {tree_size(path)}"
    return "other"


class Counting:
    """A file-like stdout that counts what passes."""
    def __init__(self, raw, progress: Progress):
        self.raw, self.p = raw, progress

    def write(self, b) -> int:
        self.raw.write(b)
        self.p.add(len(b))
        return len(b)

    def flush(self) -> None:
        self.raw.flush()


def send(path: str, total: int) -> None:
    p = Progress(total)
    out = sys.stdout.buffer
    if os.path.isdir(path):
        def root(ti: tarfile.TarInfo) -> tarfile.TarInfo:
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = ""
            return ti if ti.type in (tarfile.REGTYPE, tarfile.DIRTYPE, tarfile.SYMTYPE) else None
        sink = Counting(out, p)
        with tarfile.open(fileobj=sink, mode="w|", format=tarfile.PAX_FORMAT) as tar:
            tar.add(path, arcname=os.path.basename(os.path.normpath(path)), filter=root)
    else:
        with open(path, "rb") as fh:
            while True:
                b = fh.read(CHUNK)
                if not b:
                    break
                out.write(b)
                p.add(len(b))
    out.flush()
    p.add(0, final=True)


def owner() -> tuple:
    got = os.environ.get("H9G_LOCAL_OWNER", "")
    if os.getuid() != 0 or ":" not in got:
        return ()
    uid, gid = got.split(":", 1)
    return (int(uid), int(gid)) if uid.isdigit() and gid.isdigit() else ()


def own(path: str) -> None:
    who = owner()
    if not who:
        return
    for base, dirs, files in os.walk(path) if os.path.isdir(path) else [("", [], [path])]:
        for name in ([base] if base else []) + [os.path.join(base, n) for n in dirs + files]:
            try:
                os.lchown(name, *who)
            except OSError:
                pass


def recv_file(dest: str, total: int) -> None:
    p = Progress(total)
    part = dest + ".h9g-part"
    try:
        with open(part, "wb") as fh:
            while True:
                b = sys.stdin.buffer.read(CHUNK)
                if not b:
                    break
                fh.write(b)
                p.add(len(b))
        os.replace(part, dest)
    except BaseException:
        if os.path.exists(part):
            os.unlink(part)
        raise
    own(dest)
    p.add(0, final=True)


def _safe(ti: tarfile.TarInfo, top: str) -> str:
    """Why a member can't be extracted, or ""."""
    name = ti.name.rstrip("/")
    parts = name.split("/")
    if name.startswith("/") or ".." in parts or parts[0] != top:
        return f"{ti.name}: outside the folder"
    if not (ti.isreg() or ti.isdir() or ti.issym()):
        return f"{ti.name}: not a file, folder or link"
    if ti.issym():
        target = ti.linkname
        lands = os.path.normpath("/".join(parts[:-1] + [target]))
        if target.startswith("/") or (lands != top and not lands.startswith(top + "/")):
            return f"{ti.name}: a link out of the folder ({target})"
    return ""


class CountingIn:
    def __init__(self, raw, progress: Progress):
        self.raw, self.p = raw, progress

    def read(self, n: int = -1) -> bytes:
        b = self.raw.read(n)
        self.p.add(len(b))
        return b


def recv_dir(dest: str, first: str, total: int) -> None:
    p = Progress(total)
    parent, top = os.path.dirname(dest), os.path.basename(dest)
    part = os.path.join(parent, f".{top}.h9g-part")
    os.mkdir(part, 0o700)
    try:
        with tarfile.open(fileobj=CountingIn(sys.stdin.buffer, p), mode="r|") as tar:
            for ti in tar:
                why = _safe(ti, first)
                if why:
                    raise SystemExit(f"xfer: refused: {why}")
                ti.uid, ti.gid, ti.uname, ti.gname = os.getuid(), os.getgid(), "", ""
                ti.mode &= 0o777
                ti.name = top + ti.name[len(first):]
                tar.extract(ti, part, set_attrs=not ti.issym(), **CHECKED)
        got = os.path.join(part, top)
        if not os.path.isdir(got):
            raise SystemExit("xfer: the stream held no folder")
        os.rename(got, dest)
    finally:
        shutil.rmtree(part, ignore_errors=True)
    own(dest)
    p.add(0, final=True)


def main(argv) -> int:
    try:
        if len(argv) == 2 and argv[0] == "info":
            print(info(argv[1]))
        elif len(argv) == 3 and argv[0] == "send":
            send(argv[1], int(argv[2]))
        elif len(argv) == 3 and argv[0] == "recv-file":
            recv_file(argv[1], int(argv[2]))
        elif len(argv) == 4 and argv[0] == "recv-dir":
            recv_dir(argv[1], argv[2], int(argv[3]))
        else:
            print(__doc__.split("\n\n")[1], file=sys.stderr)
            return 2
    except BrokenPipeError:
        return 1
    except (OSError, tarfile.TarError) as exc:
        print(f"xfer: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
