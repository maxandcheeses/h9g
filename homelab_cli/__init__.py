"""h9g (homelabbing): the live view of hosts and guests (ui.py), and the
command line that runs playbooks under playbooks/ on them (route.py)."""

import argparse
import os
import sys

from . import config, discovery, hostedit, packedit, route, runner

__version__ = "0.1.0"

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
PLAYBOOKS_DIR = os.path.join(ROOT, "playbooks")


# ------------------------------------------------------------------ host commands

def _script(script_id):
    """The playbook with this exact id: the core's (page/name) or a trusted
    pack's (pack:page/name). route.py picks the id; this never guesses."""
    scripts, _ = discovery.discover_all(ROOT)
    for s in scripts:
        if s.id == script_id:
            return s
    raise route.RouteError(f"playbook {script_id} is missing", code=1)


def _route_env():
    return route.Env(
        root=ROOT,
        settings=lambda: config.settings(ROOT),
        run=lambda sid, args, settings: runner.run_script(_script(sid), args, settings, ROOT),
        capture=lambda sid, args, settings: runner.capture_script(_script(sid), args, settings, ROOT),
        stream=lambda sid, args, settings: runner.stream_script(_script(sid), args, settings, ROOT),
        terminal=lambda sid, args, settings, rows, cols: runner.terminal_script(_script(sid), args, settings, ROOT,
                                                                                rows, cols),
    )


# ------------------------------------------------------------------ main

def main(argv=None) -> int:
    """Entry point. Ctrl-C exits quietly with 130 instead of a traceback."""
    try:
        return _main(argv)
    except KeyboardInterrupt:
        print()
        return runner.INTERRUPTED


def _main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="h9g",
        usage="h9g [platform] <host> <command> [args]\n       h9g [ui [host]] | hosts",
        description="h9g (homelabbing): homelab playbooks on your hosts. With no command, opens the live view.",
        epilog="host commands:\n"
               "  h9g hosts                      hosts and whether they're up\n"
               "  h9g hosts add|edit|rm|import   change them (writes your local.env)\n"
               "  h9g packs [list|show|add|edit|rm]   playbook packs: add one, change its ref,\n"
               "                                     URL or trust (each commit reviewed first)\n"
               "  h9g <host>                     that host's commands (same as help)\n"
               "  h9g <host> help                list them, with their arguments\n"
               "  h9g <host> shell | info | logs [-f] | debug [check] | guests\n"
               "  h9g <host> <kind/name> [verb] [--force] [--yes]   (vm/101, docker/plex)\n"
               "                                     start shutdown stop reboot reset info shell logs\n"
               "  h9g <host> -- COMMAND          run a command there\n"
               "  h9g [ui [host]]                the live view of hosts and guests (needs a terminal)\n"
               "  h9g <platform> ...             proxmox (pve), unraid, haos, linux: list its hosts,\n"
               "                                     or act on its only host\n",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version",
                        version=f"h9g {__version__} (Python {sys.version.split()[0]})")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("hosts", help="list hosts: hosts [platform] [-o json]; change them: hosts add|edit|rm|import")
    sub.add_parser("packs", help="playbook packs: packs [list|show|add|edit|rm]")
    p_ui = sub.add_parser("ui", prog="h9g ui", help="the live view of hosts and guests",
                          description="h9g ui: the live view of hosts and guests.")
    p_ui.add_argument("host", nargs="?", help="open this host's guests")
    p_ui.add_argument("--refresh", type=int, default=None,
                      help="seconds between refreshes, for this run (default: its settings, the , key; else 5)")
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["hosts"] and args[1:2] and args[1] in hostedit.VERBS:
        return hostedit.main(ROOT, args[1:])          # hosts add|edit|rm|import
    if args[:1] == ["hosts"]:
        return route.list_hosts(_route_env(), args[1:])
    if args[:1] == ["packs"]:
        return packedit.main(ROOT, args[1:])          # packs [list|show|add|edit|rm]
    if args and not args[0].startswith("-") and args[0] not in sub.choices:
        # h9g [platform] <host> <command> ...
        return route.main(_route_env(), args)
    opts = parser.parse_args(args)
    if opts.command is None and not (sys.stdin.isatty() and sys.stdout.isatty()):
        parser.print_help()                    # the live view needs a terminal
        return 2
    from . import ui
    return ui.main(_route_env(), getattr(opts, "host", None), getattr(opts, "refresh", None))
