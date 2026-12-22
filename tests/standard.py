#!/usr/bin/env python3
"""Tests the linter (`python3 -m homelab_cli.lint`) and the rules of
docs/STANDARD.md, on a scratch copy of the repo (this checkout's files are
never changed):

- the repo's own playbooks and every pack pass `lint --strict`, and `-o json` parses
- each rule fires on a playbook (or a pack) that breaks it, and an allow comment keeps it away
- the playbook template and the pack template pass
- every playbook's actions: --help exits 0 and an unknown flag exits 2, before anything runs

Usage: tests/standard.py
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from repo_copy import copy_repo  # noqa: E402

LIB = '# shellcheck shell=bash\nsource "$HOMELAB_LIB/common.sh"\nsource "$HOMELAB_LIB/h9g.sh"\n'
OK_SH = '#!/usr/bin/env bash\nset -euo pipefail\nsource "$(dirname "$0")/_lib.sh"\necho hi\n'
PLAN_SH = OK_SH + 'if h9g_planning; then h9g_plan "true"; exit 0; fi\ntrue\n'


def book(name, actions, files=None, **top):
    """A playbook folder's files: its manifest, _lib.sh and one script per action."""
    m = {"name": name, "description": f"{name} (a lint test)", "for": ["linux"], **top, "actions": actions}
    out = {"playbook.json": json.dumps(m, indent=1), "_lib.sh": LIB}
    for a in actions.values():
        if "run" in a:
            out.setdefault(a["run"], PLAN_SH if a.get("changes") else OK_SH)
    out.update(files or {})
    return out


RO = {"run": "a.sh", "description": "reads"}
# (folder under playbooks/, its files, the code it must produce)
BAD = [
    ("badkind", book("badkind", {"a": RO}, kind="deploy"), "manifest"),
    ("nameclash", book("other", {"a": RO}), "manifest"),
    ("nokind", book("nokind", {"a": dict(RO, on="nosuch")}), "unknown-kind"),
    ("asks", book("asks", {"a": RO}, {"a.sh": OK_SH + 'confirm "sure?"\n'}), "v3-prompt"),
    ("noplan", book("noplan", {"a": dict(RO, changes=True)}, {"a.sh": OK_SH}), "v3-plan"),
    ("dbgdef", book("dbgdef", {"overview": dict(RO, run="o.sh"), "other": RO}, kind="debug", default="other"),
     "debug-default"),
    ("dbgch", book("dbgch", {"overview": dict(RO, run="o.sh"), "fix": {"run": "f.sh", "changes": True}},
                   kind="debug", default="overview"), "debug-writes"),
    ("dbgw", book("dbgw", {"overview": dict(RO, run="o.sh")}, {"_lib.sh": LIB + "systemctl restart x\n"},
                  kind="debug", default="overview"), "debug-writes"),
    ("trap", book("trap", {"a": RO}, {"a.sh": OK_SH + "trap '' INT\n"}), "int-trap"),
    ("sh", book("sh", {"open": RO}, kind="shell"), "shell-interrupt"),
    ("keyup", book("keyup", {"a": dict(RO, key="X")}), "bad-key"),          # Shift+letter sorts
    ("keyown", book("keyown", {"a": dict(RO, key="d")}), "bad-key"),         # describe is the live view's
    ("keytwice", book("keytwice", {"a": dict(RO, key="ctrl-d", on="item"), "b": dict(RO, key="ctrl-d", on=None)},
                      resources={"item": {"title": "items", "list": "l", "columns": ["NAME"]}}), "bad-key"),
    ("rec", book("rec", {"go": {"recipe": [{"action": "nope/none"}], "description": "steps"}}), "recipe"),
]


def lint(work, *args):
    return subprocess.run([sys.executable, "-m", "homelab_cli.lint", *args], cwd=work,
                          capture_output=True, text=True)


def write(path, text, mode=0o755):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, mode)


def put(folder, files):
    for name, text in files.items():
        write(os.path.join(folder, name), text, 0o755 if name.endswith(".sh") and not name.startswith("_") else 0o644)


def findings(work, *args):
    r = lint(work, "-o", "json", *args)
    try:
        return [(f["code"], f["level"], f["path"], f["message"]) for f in json.loads(r.stdout)["findings"]], r
    except ValueError:
        return [("unparsable", "error", "", r.stdout + r.stderr)], r


GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=/dev/null",
       "-c", "commit.gpgsign=false"]


def commit(pack, msg):
    for cmd in (["add", "-A"], ["commit", "-qm", msg]):
        subprocess.run(GIT + cmd, cwd=pack, check=True, capture_output=True)


def main():
    tmp = tempfile.mkdtemp(prefix="homelab-standard-")
    failures = []

    def check(ok, what, detail=""):
        print(("ok    " if ok else "FAIL  ") + what)
        if not ok:
            failures.append(what)
            if detail:
                print("      " + detail.replace("\n", "\n      "))

    try:
        work = os.path.join(tmp, "r")
        copy_repo(work, symlinks=True)
        books = os.path.join(work, "playbooks")

        r = lint(work, "--strict")
        check(r.returncode == 0, "repo playbooks pass lint --strict", r.stdout + r.stderr)
        r = lint(work, "--strict", "--all")
        check(r.returncode == 0, "repo playbooks and every pack pass lint --strict --all", r.stdout + r.stderr)
        r = lint(work, "-o", "json")
        try:
            data = json.loads(r.stdout)
            check(data["errors"] == 0 and data["files"] > 0, "lint -o json parses and counts playbooks")
        except ValueError:
            check(False, "lint -o json parses", r.stdout)

        # Each rule fires, on that playbook alone.
        for rel, files, code in BAD:
            folder = os.path.join(books, rel)
            put(folder, files)
            got, _ = findings(work, folder)
            check(code in {g[0] for g in got}, f"{code} fires ({rel})", f"got: {got}")
            shutil.rmtree(folder)

        # Warnings alone: exit 0, but 1 with --strict; an allow comment keeps one away.
        trap = os.path.join(books, "trap")
        put(trap, book("trap", {"a": RO}, {"a.sh": OK_SH + "trap '' INT\n"}))
        check(lint(work, trap).returncode == 0, "warnings alone exit 0 without --strict")
        check(lint(work, "--strict", trap).returncode == 1, "warnings exit 1 with --strict")
        write(os.path.join(trap, "a.sh"), OK_SH + "# homelab-lint: allow int-trap (a test)\ntrap '' INT\n")
        got, r = findings(work, trap)
        check(not got and r.returncode == 0, "an allow comment keeps a finding away", str(got))
        write(os.path.join(trap, "a.sh"), OK_SH + "# homelab-lint: allow nothing (a test)\ntrap '' INT\n")
        got, _ = findings(work, trap)
        check("int-trap" in {g[0] for g in got}, "another code's allow comment doesn't")
        shutil.rmtree(trap)
        check(lint(work, os.path.join(work, "lib")).returncode == 2, "a folder that isn't a playbook exits 2")

        # The old format: an executable outside a playbook folder is never run.
        write(os.path.join(books, "old", "hello.sh"), "#!/bin/sh\n# @name: Hello\necho hi\n")
        got, r = findings(work)
        check(("old-format", "error", "playbooks/old/hello.sh") in {g[:3] for g in got} and r.returncode == 1,
              "old-format fires (a script outside a playbook folder)", str(got))
        shutil.rmtree(os.path.join(books, "old"))

        # What every host gets: the core's shell, command and debug.
        shutil.move(os.path.join(books, "debug"), os.path.join(tmp, "debug"))
        got, _ = findings(work)
        check(any(g[0] == "platform-missing" and "debug" in g[3] for g in got), "platform-missing fires (no core debug)",
              str(got))
        shutil.move(os.path.join(tmp, "debug"), os.path.join(books, "debug"))

        # The playbook template, copied as it says.
        new = os.path.join(books, "demo-thing")
        shutil.copytree(os.path.join(work, "templates", "playbook"), new)
        mf = os.path.join(new, "playbook.json")
        write(mf, open(mf, encoding="utf-8").read().replace('"name": "example"', '"name": "demo-thing"'), 0o644)
        r = lint(work, "--strict", new)
        check(r.returncode == 0 and "1 playbook(s)" in r.stdout, "the playbook template passes lint --strict",
              r.stdout + r.stderr)
        shutil.rmtree(new)

        # A pack: copied from templates/pack/, committed, linted without trusting it.
        pack = os.path.join(work, "packs", "demo")
        shutil.copytree(os.path.join(work, "templates", "pack"), pack)
        man = os.path.join(pack, "homelab-pack.json")
        write(man, open(man, encoding="utf-8").read().replace('"my-pack"', '"demo"'), 0o644)
        subprocess.run(GIT + ["init", "-q"], cwd=pack, check=True, capture_output=True)
        commit(pack, "pack")
        r = lint(work, "--strict", "--pack", "demo")
        check(r.returncode == 0 and "1 playbook(s)" in r.stdout, "lint --pack reads the template pack", r.stdout)

        pb = os.path.join(pack, "playbooks")
        put(os.path.join(pb, "shell"), book("shell", {"open": dict(RO, interrupt="passthrough")}, kind="shell"))
        mtext = json.load(open(man, encoding="utf-8"))
        mtext["env"] = mtext["env"] + ["DEMO_TOKEN_FILE"]
        write(man, json.dumps(mtext, indent=1), 0o644)
        put(os.path.join(pb, "reads"), book("reads", {"a": RO}, {"_lib.sh": LIB + 'echo "${DEMO_TOKEN_FILE:-}"\n'}))
        put(os.path.join(pb, "grants"), book("grants", {"a": dict(RO, settings=["NOPE_X"])}))
        guests = {"title": "things", "list": "list", "id": "ID", "columns": ["KIND", "ID", "STATUS"], "guests": ["ct"]}
        put(os.path.join(pb, "things"), book("things", {"list": {"run": "l.sh", "output": "rows", "description": "l"},
                                                       "start": {"run": "s.sh", "on": "thing", "changes": True,
                                                                 "description": "s"}},
                                             resources={"thing": guests}, hidden=True, **{"for": ["proxmox"]}))
        put(os.path.join(pb, "local"), book("local", {"a": dict(RO, inputs=[{"name": "file", "type": "path",
                                                                           "local": "read"}])}))
        put(os.path.join(pb, "apigrant"), book("apigrant", {"a": dict(RO, uses=["api"])}))      # no "connections"
        put(os.path.join(pb, "apicall"), book("apicall", {"a": RO}, {"_lib.sh": LIB + "api_get /x\n"}))
        put(os.path.join(pb, "apibad"), book("apibad", {"a": dict(RO, uses=["telnet"])}))
        write(os.path.join(pb, "stray.sh"), "#!/bin/sh\necho old\n")
        commit(pack, "rules")
        got, _ = findings(work, "--pack", "demo")
        codes = {(g[0], g[2].split("/")[3]) for g in got if g[2].startswith("packs/demo/")}
        for code, where, what in (("pack-reserved", "shell", "a pack's shell"),
                                  ("pack-grant", "reads", "a _lib.sh reads a setting it isn't granted"),
                                  ("pack-grant", "grants", "settings outside the manifest's env"),
                                  ("pack-grant", "local", "a path on this machine (local: STANDARD.md §7.13)"),
                                  ("pack-grant", "apigrant", "uses api without the pack's api connection (§16)"),
                                  ("api-uses", "apicall", "a _lib.sh calls api_* with no action using api"),
                                  ("manifest", "apibad", "uses names a connection h9g doesn't have"),
                                  ("platform-verbs", "things", "guests without every power verb"),
                                  ("platform-missing", "things", "a guest platform without its debug"),
                                  ("old-format", "stray.sh", "an executable outside a playbook folder")):
            check((code, where) in codes, f"{code} fires ({what})", str(sorted(codes)))
        r = lint(work, "--pack", "nope")
        check(r.returncode == 2, "lint --pack with an unknown pack exits 2", r.stdout)
        shutil.rmtree(pack)

        # bad-hotkey: your hotkeys file against the playbooks (STANDARD.md §5.2 rule 7).
        hk = os.path.join(tmp, "hotkeys.json")
        write(hk, json.dumps({"host": {"n": "debug/overview", "ctrl-o": "debug/overview"},
                              "_comment": "ignored", "bogus kind": {}, "nokind": {"z": "debug/overview"}}), 0o644)
        r = lint(work, "--hotkeys", hk)
        for bad in ("host.n: 'n' is the hosts table's own key", "'bogus kind': a resource kind",
                    "nokind.z -> debug/overview: debug has no 'nokind' resource"):
            check(r.returncode == 1 and bad in r.stdout, f"bad-hotkey: {bad}", r.stdout)
        check("ctrl-o" not in r.stdout, "bad-hotkey: a good binding passes", r.stdout)
        write(hk, json.dumps({"host": {"ctrl-o": "debug/overview"}}), 0o644)
        r = lint(work, "--hotkeys", hk)
        check(r.returncode == 0 and "0 error(s)" in r.stdout, "bad-hotkey: a clean file exits 0", r.stdout)

        # own-ssh: h9g's Python starts ssh only in forward.py (STANDARD.md §5.2 rule 10); ssh -G anywhere.
        sneak = os.path.join(work, "homelab_cli", "sneak.py")
        write(sneak, 'import subprocess\nHOST = "x"\nsubprocess.run(["ssh", "-o", "BatchMode=yes", HOST, "reboot"])\n'
                     'subprocess.run(["ssh", "-G", HOST])\nNAMES = ["ssh", "kube"]\n'
                     'subprocess.run(["ssh", HOST])  # homelab-lint: allow own-ssh (a test)\n', 0o644)
        r = lint(work)
        check(r.returncode == 1 and "homelab_cli/sneak.py:3: error [own-ssh]" in r.stdout
              and r.stdout.count("[own-ssh]") == 1, "own-ssh fires (ssh outside forward.py; -G, names, allow pass)",
              r.stdout)
        os.remove(sneak)
        r = lint(work)
        check("[own-ssh]" not in r.stdout, "own-ssh: forward.py's own ssh passes", r.stdout)

        # Every playbook's actions: --help (made from the manifest) and an unknown flag, before anything runs.
        sys.path.insert(0, work)
        from homelab_cli import discovery, runner
        scripts, _ = discovery.discover_all(work)
        groups = [s for s in scripts if s.is_group and s.v3 is not None]
        check(len(groups) >= 4, "every playbook is offered", str([g.id for g in groups]))
        for group in groups:
            for act, s in group.actions.items():
                if s.v3.recipe:
                    continue
                for args, code, what in ((["--help"], 0, "--help exits 0"),
                                         (["--no-such-flag"], 2, "an unknown flag exits 2")):
                    try:
                        runner.prepare(group, [act, *args], {}, work, tty=False)
                        got_code = "ran"
                    except runner.PrepareError as exc:
                        got_code = exc.code
                    check(got_code == code, f"{s.id}: {what} without running it", f"got {got_code}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(tmp + "-home", ignore_errors=True)

    print(f"\n{len(failures)} failure(s)" if failures else "\nall standard checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
