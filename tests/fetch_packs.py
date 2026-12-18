#!/usr/bin/env python3
"""Clone the platform packs (config/default-packs.json) into DIR, each at
its tested commit: for CI (then H9G_TEST_PACKS=DIR) or a fresh development
setup. Private repositories need git credentials (CI rewrites the URLs with
its token). This never trusts anything: the live view's :packs does that.

    python3 tests/fetch_packs.py DIR
"""

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main(argv) -> int:
    if len(argv) != 1:
        print(__doc__.strip().splitlines()[-1].strip(), file=sys.stderr)
        return 2
    dest = argv[0]
    os.makedirs(dest, exist_ok=True)
    with open(os.path.join(REPO, "config", "default-packs.json"), encoding="utf-8") as fh:
        packs = json.load(fh)["packs"]
    for name, e in sorted(packs.items()):
        path = os.path.join(dest, name)
        if not os.path.isdir(path):
            subprocess.run(["git", "clone", "-q", "--", e["url"], path], check=True)
        subprocess.run(["git", "-C", path, "fetch", "-q", "origin", e["commit"]], check=False)
        subprocess.run(["git", "-C", path, "checkout", "-q", "--detach", e["commit"]], check=True)
        print(f"{name}: {e['commit'][:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
