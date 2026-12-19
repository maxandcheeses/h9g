"""python3 -m homelab_cli.testkit [PACK_DIR... | --pack NAME... | --all] [-k TEXT]

Runs packs' tests/fixtures/*.json (docs/PACKS.md, "Testing a pack"). A
PACK_DIR is a pack's folder (its working tree is tested, uncommitted changes
too); --pack NAME and --all use your packs folder (`h9g info` shows it).
-k runs only fixtures whose file name contains TEXT. Exit 0 when every
fixture passed, 1 when one failed, 2 for a usage error.
"""

import argparse
import os
import sys

from .run import run_pack


def _packs_folder() -> str:
    from .. import paths
    return paths.user_file(paths.code_dir(), "packs")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python3 -m homelab_cli.testkit", description=__doc__.split("\n\n")[1],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("dirs", nargs="*", metavar="PACK_DIR")
    p.add_argument("--pack", action="append", default=[], metavar="NAME")
    p.add_argument("--all", action="store_true", help="every pack in your packs folder that has fixtures")
    p.add_argument("-k", default="", metavar="TEXT", help="only fixtures whose file name contains TEXT")
    o = p.parse_args(argv)
    folder = _packs_folder()
    dirs = list(o.dirs) + [os.path.join(folder, n) for n in o.pack]
    if o.all:
        dirs += [os.path.join(folder, n) for n in sorted(os.listdir(folder))
                 if os.path.isdir(os.path.join(folder, n, "tests", "fixtures"))] if os.path.isdir(folder) else []
    if not dirs:
        p.error("name a PACK_DIR, --pack NAME or --all")
    bad = [d for d in dirs if not os.path.isfile(os.path.join(d, "homelab-pack.json"))]
    if bad:
        p.error("not a pack (no homelab-pack.json): " + ", ".join(bad))
    results = []
    for d in dirs:
        results += run_pack(d, o.k)
    failed = [r for r in results if not r.ok]
    print(f"{len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
