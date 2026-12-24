"""h9g (homelabbing): the live view of hosts and guests (ui.py), which runs
playbooks on them through route.py. `h9g` is a launcher, like k9s: startup
flags, `version` and `info` (engine.py is the same engine as a command line,
for tests and development)."""

import argparse
import os
import sys

from . import config, discovery, keeper, paths, route, runner

__version__ = "0.1.0"

ROOT = paths.code_dir()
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


def _route_env(readonly: bool = False):
    """The live view's engine. `readonly` (--readonly): only playbook runs
    that change nothing (read-only actions); anything else is refused here,
    whatever the live view offers."""
    def guard(sid, args):
        if readonly:
            script, _ = discovery.pick_action(_script(sid), list(args))
            if not script.read_only:
                raise route.RouteError(f"{script.id} changes things: this is a --readonly session", code=1)
        return _script(sid)

    def keep(run, calls):
        for sid, args, _ in calls:
            guard(sid, args)
        return keeper.start(ROOT, run, calls)

    return route.Env(
        root=ROOT,
        settings=lambda: config.settings(ROOT),
        run=lambda sid, args, settings: runner.run_script(guard(sid, args), args, settings, ROOT),
        capture=lambda sid, args, settings: runner.capture_script(guard(sid, args), args, settings, ROOT),
        stream=lambda sid, args, settings: runner.stream_script(guard(sid, args), args, settings, ROOT),
        terminal=lambda sid, args, settings, rows, cols: runner.terminal_script(guard(sid, args), args, settings,
                                                                                ROOT, rows, cols),
        keep=keep,
    )


# ------------------------------------------------------------------ main

def entry() -> None:
    """The installed `h9g` command (pyproject.toml's entry point)."""
    sys.exit(main(sys.argv[1:]))


def main(argv=None) -> int:
    """Entry point. Ctrl-C exits quietly with 130 instead of a traceback."""
    try:
        return _main(argv)
    except KeyboardInterrupt:
        print()
        return runner.INTERRUPTED


USAGE = """h9g [flags]            the live view of your hosts (needs a terminal)
       h9g version          its version
       h9g info             where its config, data, state and cache live"""


def _info() -> str:
    from . import paths
    rows = [("Code", paths.code_dir()), ("Config", paths.config_dir()), ("Data", paths.data_dir()),
            ("State", paths.state_dir()), ("Cache", paths.cache_dir()),
            ("Hosts", paths.user_file(ROOT, "local.env")), ("Packs", paths.user_file(ROOT, "packs")),
            ("Prefs", os.path.join(paths.config_dir(), "config.json"))]
    return "\n".join(f"{k + ':':<9} {v}" for k, v in rows)


def _main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="h9g", usage=USAGE,
        description="h9g (homelabbing): the live view of your homelab. Everything happens in it: "
                    "hosts (n/e/X), playbooks (a), packs (:packs), settings (,).")
    parser.add_argument("command_word", nargs="?", choices=["version", "info"], metavar="version|info",
                        help=argparse.SUPPRESS)
    parser.add_argument("-c", "--command", metavar="VIEW",
                        help="open this view, as typed at ':' (e.g. pve, \"pve guests\", packs)")
    parser.add_argument("--readonly", action="store_true",
                        help="only what changes nothing: actions with changes, host and pack edits are refused")
    parser.add_argument("--headless", action="store_true", help="no header")
    parser.add_argument("--logoless", action="store_true", help="no logo")
    parser.add_argument("--crumbsless", action="store_true", help="no breadcrumbs (messages still show)")
    parser.add_argument("--logs-full", action="store_true",
                        help="log panes open in full view, for this run (default: settings)")
    parser.add_argument("-r", "--refresh", type=int, default=None, metavar="SECONDS",
                        help="seconds between refreshes, for this run (default: settings, else 5)")
    parser.add_argument("--version", action="version",
                        version=f"h9g {__version__} (Python {sys.version.split()[0]})")
    opts = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    if opts.command_word == "version":
        print(f"h9g {__version__} (Python {sys.version.split()[0]})")
        return 0
    if opts.command_word == "info":
        print(_info())
        return 0
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        parser.print_help()                    # the live view needs a terminal
        return 2
    from . import prefs, ui
    # A read-only session: --readonly, or "readonly": true in the settings
    # (a wrong value there falls back to the default, false, and the live view reports it).
    readonly = opts.readonly or bool(prefs.load()["readonly"])
    return ui.main(_route_env(readonly), opts.command, opts.refresh, headless=opts.headless,
                   logoless=opts.logoless, readonly=readonly, crumbsless=opts.crumbsless,
                   logs_full=opts.logs_full)
