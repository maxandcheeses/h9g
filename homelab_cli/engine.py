"""The engine behind the live view, as a command line: for tests and
development only, never part of `h9g` (which is a launcher, like k9s:
startup flags, `version`, `info`; docs/STANDARD.md §2).

    python3 -m homelab_cli.engine [platform] <host> <command> [args]
    python3 -m homelab_cli.engine hosts [add|edit|rm|import ...]
    python3 -m homelab_cli.engine packs [list|show|add|edit|rm ...]
    python3 -m homelab_cli.engine ui [LAUNCHER FLAGS]      (the launcher itself)

The live view does all of this through the same code (route.py, hostedit.py,
packedit.py), so the tests drive it here. tests/repo_copy.py puts an
`h9g-dev` wrapper for it in each scratch copy, never in the repo.
"""

import sys

from . import ROOT, _route_env, main as launcher, route, runner
from . import hostedit, packedit


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if args[:1] == ["ui"]:
            return launcher(args[1:])
        if args[:1] == ["hosts"] and args[1:2] and args[1] in hostedit.VERBS:
            return hostedit.main(ROOT, args[1:])
        if args[:1] == ["hosts"]:
            return route.list_hosts(_route_env(), args[1:])
        if args[:1] == ["packs"]:
            return packedit.main(ROOT, args[1:])
        if not args or args[0].startswith("-"):
            print(__doc__.strip(), file=sys.stderr)
            return 2
        return route.main(_route_env(), args)
    except KeyboardInterrupt:
        print()
        return runner.INTERRUPTED


if __name__ == "__main__":
    sys.exit(main())
