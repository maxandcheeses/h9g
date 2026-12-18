#!/usr/bin/env python3
"""Tests the linter (`python3 -m homelab_cli.lint`) and the rules of
docs/STANDARD.md, on a scratch copy of the repo (this checkout's files are
never changed):

- the repo's own playbooks pass `lint --strict`, and `-o json` parses
- each rule fires on a playbook that breaks it
- a playbook copied from templates/playbook.sh passes
- every core playbook's --help exits 0 without calling ssh

Usage: tests/standard.py
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(1, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
from repo_copy import copy_repo  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))

HEAD = "#!/usr/bin/env bash\n# @name: Bad\n# @description: A playbook that breaks a rule\n"
SOURCE = 'source "$HOMELAB_LIB/common.sh"\ncase "${1:-}" in --help) exit 0 ;; esac\n'

# (file under playbooks/, content, the code it must produce)
BAD = [
    ("x/no-shebang.sh", "# @name: X\n# @description: d\n# @kind: script\n" + SOURCE, "no-shebang"),
    ("x/no-name.sh", "#!/bin/bash\n# @description: d\n# @kind: script\n" + SOURCE, "missing-name"),
    ("x/bad-guests.sh", HEAD + "# @kind: script\n# @guests: lxc\n" + SOURCE, "bad-guests"),
    ("x/guests-flag.sh", HEAD + "# @kind: script\n# @guests: ct, vm\n" + SOURCE, "guests-flag"),
    ("x/bad-order.sh", HEAD + "# @kind: script\n# @order: first\n" + SOURCE, "bad-order"),
    ("x/bad-args.sh", HEAD + "# @kind: script\n# @args: [start|stop\n" + SOURCE, "bad-args"),
    ("x/bad-kind.sh", HEAD + "# @kind: deploy\n" + SOURCE, "bad-kind"),
    ("x/no-kind.sh", HEAD + SOURCE, "missing-kind"),
    ("x/typo.sh", HEAD + "# @kind: script\n# @descripton: oops\n" + SOURCE, "unknown-key"),
    ("x/both.sh", HEAD + "# @kind: script\n# @usage: X\n# @flags: [--y]\n" + SOURCE, "usage-and-flags"),
    ("x/asks.sh", HEAD + "# @kind: script\n# @flags: [--name N]\n# @asks: create=name size\n" + SOURCE, "bad-asks"),
    ("x/asks2.sh", HEAD + "# @kind: script\n# @flags: [--name N]\n# @asks: create name\n" + SOURCE, "bad-asks"),
    ("x/asks3.sh", HEAD + "# @kind: script\n# @flags: [--name N]\n# @values: edit\n" + SOURCE, "bad-asks"),
    ("x/secret.sh", HEAD + "# @kind: script\n# @flags: [--name N]\n# @secrets: token\n" + SOURCE, "bad-asks"),
    ("x/values.sh", HEAD + "# @kind: script\n# @flags: [--name N]\n# @values: edit\n" + SOURCE, "bad-asks"),
    ("x/draft.sh", HEAD + "# @kind: snapshot\n" + SOURCE, "draft-kind"),
    ("x/9lives.sh", HEAD + "# @kind: script\n" + SOURCE, "bad-name"),
    ("x/results.sh", HEAD + "# @kind: script\n# @results: VMID\n" + SOURCE, "bad-results"),
    ("x/results2.sh", HEAD + "# @kind: script\n# @results: vmid\n" + SOURCE, "bad-results"),
    ("x/chain.sh", HEAD + "# @kind: chain\n# @flags: [--yes]\n" + SOURCE, "chain-flags"),
    ("x/chain2.sh", HEAD + "# @kind: chain\n# @flags: [--then STEP]... [--yes]\n" + SOURCE
     + 'source "$HOMELAB_LIB/chain.sh"\nchain_step proxmox/nope\n', "chain-step"),
    ("x/no-common.sh", HEAD + "# @kind: script\necho --help\n", "no-common"),
    ("x/trap.sh", HEAD + "# @kind: script\n" + SOURCE + "trap '' INT\n", "int-trap"),
    ("x/no-help.sh", HEAD + "# @kind: script\nsource \"$HOMELAB_LIB/common.sh\"\n", "no-help"),
    ("x/help-range.sh", HEAD + "# @kind: script\n#\n# Help.\n" + SOURCE.replace(
        "exit 0", "sed -n '2,5p' \"$0\"; exit 0"), "help-range"),
    ("x/usage1.sh", HEAD + "# @kind: script\n" + SOURCE + 'X=${1:?--x needs a value}\n', "usage-exit"),
    ("x/usage2.sh", HEAD + "# @kind: script\n" + SOURCE + 'die "unknown argument: $1"\n', "usage-exit"),
    ("x/actions.sh", HEAD + "# @kind: actions\n" + SOURCE, "needs-group"),
    ("x/debug.sh", HEAD + "# @kind: debug\n" + SOURCE, "needs-group"),
    ("x/a/b/deep.sh", HEAD + "# @kind: script\n" + SOURCE, "deep-folder"),
    # reserved names on a platform page
    ("proxmox/shell.sh", HEAD + "# @kind: script\n" + SOURCE, "kind-mismatch"),
    ("x/bad-hidden.sh", HEAD + "# @kind: script\n# @hidden: maybe\n" + SOURCE, "bad-hidden"),
    ("linux/shell.sh", HEAD + "# @kind: shell\n" + SOURCE, "shell-interrupt"),
]

# Groups (§2.1): (folder under playbooks/, {file: content}, the code it must produce)
GROUP = "# @name: G\n# @description: A group that breaks a rule\n"
RO = HEAD + "# @flags: [--host H]\n" + SOURCE          # a read-only action (no --yes)
RW = HEAD + "# @flags: [--host H] [--yes]\n" + SOURCE   # one that changes things
BAD_GROUPS = [
    ("x/nogroup", {"a.sh": RO}, "group-default"),                                  # no _group
    ("x/nodefault", {"_group": GROUP + "# @kind: actions\n", "a.sh": RO}, "group-default"),
    ("x/rwdefault", {"_group": GROUP + "# @kind: actions\n# @default: fix\n", "fix.sh": RW}, "group-default"),
    ("x/missing", {"_group": GROUP + "# @kind: actions\n# @default: nope\n", "a.sh": RO}, "group-default"),
    ("x/hidden", {"_group": GROUP + "# @kind: actions\n# @default: a\n", "a.sh": RO.replace(
        "# @description", "# @hidden: true\n# @description")}, "group-key"),
    ("x/asks", {"_group": GROUP + "# @kind: actions\n# @default: a\n", "a.sh": RO.replace(
        "# @flags: [--host H]", "# @flags: [--host H]\n# @asks: a=host")}, "bad-asks"),
    ("x/kinds", {"_group": GROUP + "# @kind: actions\n# @default: a\n", "a.sh": RO.replace(
        "# @flags", "# @kind: script\n# @flags")}, "kind-mismatch"),
    ("x/stack", {"_group": GROUP + "# @kind: stack\n# @default: a\n", "a.sh": RO}, "stack-flags"),
    ("x/create", {"_group": GROUP + "# @kind: create\n# @default: a\n", "a.sh": RO}, "create-flags"),
    ("proxmox/debug", {"_group": GROUP + "# @kind: debug\n# @default: other\n", "other.sh": RO}, "debug-default"),
    ("proxmox/debug", {"_group": GROUP + "# @kind: debug\n# @default: overview\n", "overview.sh": RO,
                       "fix.sh": RW + "systemctl restart pveproxy\n"}, "debug-writes"),
    ("proxmox/guests", {"_group": GROUP + "# @kind: guests\n# @default: list\n", "list.sh": RO}, "guests-hidden"),
    ("proxmox/guests", {"_group": GROUP + "# @kind: guests\n# @hidden: true\n# @default: list\n",
                        "list.sh": RO}, "guests-flags"),
    ("proxmox/guests", {"_group": GROUP + "# @kind: guests\n# @hidden: true\n# @default: list\n",
                        "list.sh": RO, "edit.sh": RW}, "guests-edit"),
]

FAIL_SSH = "#!/bin/sh\necho \"ssh called: $*\" >&2\nexit 99\n"


def lint(work, *args):
    return subprocess.run([sys.executable, "-m", "homelab_cli.lint", *args], cwd=work,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)


def write(path, text, mode=0o755):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, mode)


def codes(work, path):
    r = lint(work, "-o", "json", path)
    return {f["code"] for f in json.loads(r.stdout)["findings"]}, r.returncode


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

        r = lint(work, "--strict")
        check(r.returncode == 0, "repo playbooks pass lint --strict", r.stdout + r.stderr)
        r = lint(work, "--strict", "--all")
        check(r.returncode == 0, "repo playbooks and every pack pass lint --strict --all", r.stdout + r.stderr)
        r = lint(work, "-o", "json")
        try:
            data = json.loads(r.stdout)
            check(data["errors"] == 0 and data["files"] > 0, "lint -o json parses and counts files")
        except ValueError:
            check(False, "lint -o json parses", r.stdout)

        # Each rule fires. Reserved-name cases replace the real file, so restore it after.
        for rel, text, code in BAD:
            path = os.path.join(work, "playbooks", rel)
            backup = open(path, encoding="utf-8").read() if os.path.exists(path) else None
            write(path, text)
            found, rc = codes(work, path)
            check(code in found, f"{code} fires ({rel})", f"got: {sorted(found)}")
            if backup is None:
                os.remove(path)
            else:
                write(path, backup)

        for rel, files, code in BAD_GROUPS:
            folder = os.path.join(work, "playbooks", rel)
            backup = os.path.join(tmp, "group-backup")
            if os.path.exists(folder):
                shutil.move(folder, backup)
            for name, text in files.items():
                write(os.path.join(folder, name), text, 0o644 if name.startswith("_") else 0o755)
            found, rc = codes(work, folder)
            check(code in found, f"{code} fires (group {rel})", f"got: {sorted(found)}")
            shutil.rmtree(folder)
            if os.path.exists(backup):
                shutil.move(backup, folder)
        shutil.rmtree(os.path.join(work, "playbooks", "x"))
        write(os.path.join(work, "playbooks/x/ok.sh"), HEAD + "# @kind: script\n" + SOURCE)

        r = lint(work, os.path.join(work, "playbooks", "x"))
        check(r.returncode == 0, "warnings alone exit 0 without --strict", r.stdout)
        write(os.path.join(work, "playbooks/x/w.sh"), HEAD + SOURCE)
        r = lint(work, "--strict", os.path.join(work, "playbooks/x/w.sh"))
        check(r.returncode == 1, "warnings exit 1 with --strict", r.stdout)
        shutil.rmtree(os.path.join(work, "playbooks/x"))

        allow = os.path.join(work, "playbooks/x/trap.sh")
        text = HEAD + "# @kind: script\n" + SOURCE + "# homelab-lint: allow int-trap (a test)\ntrap ':' INT\n"
        write(allow, text)
        found, _ = codes(work, allow)
        check("int-trap" not in found, "an allow comment keeps a finding away", str(found))
        write(allow, text.replace("homelab-lint: allow int-trap", "homelab-lint: allow nothing"))
        found, _ = codes(work, allow)
        check("int-trap" in found, "removing an allow comment brings the finding back")
        shutil.rmtree(os.path.dirname(allow))

        # Platform rules: a guest platform's page with debug but no guests playbook.
        unraid_debug = os.path.join(work, "playbooks/unraid/debug")
        os.makedirs(unraid_debug)
        write(os.path.join(unraid_debug, "_group"), "# @name: Debug\n# @description: Checks\n# @kind: debug\n"
              "# @default: overview\n")
        write(os.path.join(unraid_debug, "overview.sh"), "#!/usr/bin/env bash\n# @name: Overview\n"
              "# @description: Overview\n#\n# Overview.\nset -euo pipefail\nsource \"$HOMELAB_LIB/common.sh\"\n"
              "case \"${1:-}\" in -h|--help) show_help \"$0\"; exit 0 ;; esac\n")
        os.chmod(os.path.join(unraid_debug, "overview.sh"), 0o755)
        r = lint(work, "-o", "json")
        found = {f["code"] for f in json.loads(r.stdout)["findings"]}
        check("platform-missing" in found and r.returncode == 1, "platform-missing fires", r.stdout)
        shutil.rmtree(os.path.dirname(unraid_debug))

        # The playbook template, copied as its comment says.
        new = os.path.join(work, "playbooks/demo/check-thing.sh")
        tpl = open(os.path.join(work, "templates/playbook.sh"), encoding="utf-8").read()
        write(new, tpl.replace("{{NAME}}", "Check thing"))
        r2 = lint(work, "--strict", new)
        check(r2.returncode == 0, "the playbook template passes lint --strict", r2.stdout + r2.stderr)
        group = os.path.join(work, "playbooks/demo/check-group")
        shutil.copytree(os.path.join(work, "templates/group"), group)
        gtext = open(os.path.join(group, "_group"), encoding="utf-8").read()
        write(os.path.join(group, "_group"), gtext.replace("{{NAME}}", "Check group"), 0o644)
        r2 = lint(work, "--strict", group)
        check(r2.returncode == 0 and "2 file(s)" in r2.stdout, "the group template passes lint --strict",
              r2.stdout + r2.stderr)
        shutil.rmtree(os.path.join(work, "playbooks/demo"))

        # A pack: copied from templates/pack/, committed, linted without trusting it.
        pack = os.path.join(work, "packs", "demo")
        shutil.copytree(os.path.join(work, "templates", "pack"), pack)
        man = os.path.join(pack, "homelab-pack.json")
        write(man, open(man, encoding="utf-8").read().replace('"my-pack"', '"demo"'), 0o644)
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=/dev/null"]
        for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "pack"]):
            subprocess.run(git + cmd, cwd=pack, check=True, capture_output=True)
        r = lint(work, "--strict", "--pack", "demo")
        check(r.returncode == 0 and "1 file(s)" in r.stdout, "lint --pack reads the template pack", r.stdout)
        write(os.path.join(pack, "playbooks/linux/shell.sh"), HEAD + "# @kind: shell\n" + SOURCE)
        for cmd in (["add", "-A"], ["commit", "-qm", "shell"]):
            subprocess.run(git + cmd, cwd=pack, check=True, capture_output=True)
        r = lint(work, "--pack", "demo", "-o", "json")
        found = {f["code"] for f in json.loads(r.stdout)["findings"]}
        check("pack-reserved" in found, "pack-reserved fires (a pack's shell)", r.stdout)
        man_text = open(man, encoding="utf-8").read()
        write(man, man_text.replace('"TARGET_PLATFORM"', '"TARGET_PLATFORM", "DEMO_TOKEN_FILE"'), 0o644)
        write(os.path.join(pack, "playbooks/linux/reads.sh"), HEAD + "# @kind: script\n" + SOURCE
              + 'echo "${DEMO_TOKEN_FILE:-}"\n')
        write(os.path.join(pack, "playbooks/linux/grants.sh"), HEAD + "# @kind: script\n# @settings: NOPE_X\n"
              + "# @mounts: floppy\n" + SOURCE)
        for cmd in (["add", "-A"], ["commit", "-qm", "grants"]):
            subprocess.run(git + cmd, cwd=pack, check=True, capture_output=True)
        r = lint(work, "--pack", "demo", "-o", "json")
        got = [(f["path"].rsplit("/", 1)[-1], f["level"]) for f in json.loads(r.stdout)["findings"]
               if f["code"] == "pack-grant"]
        check(("reads.sh", "error") in got, "pack-grant fires (reads a setting @settings doesn't list)", r.stdout)
        check(("grants.sh", "error") in got and ("grants.sh", "warning") in got,
              "pack-grant fires (@settings outside the manifest; an unknown @mounts)", r.stdout)
        r = lint(work, "--pack", "nope")
        check(r.returncode == 2, "lint --pack with an unknown pack exits 2", r.stdout)

        # --help: exit 0 and never ssh.
        bindir = os.path.join(tmp, "bin")
        write(os.path.join(bindir, "ssh"), FAIL_SSH)
        env = dict(os.environ, PATH=bindir + os.pathsep + os.environ.get("PATH", ""),
                   HOMELAB_LIB=os.path.join(work, "lib"), HOMELAB_ROOT=work)
        folders = [os.path.join(work, "playbooks")] + sorted(
            os.path.join(work, "packs", n, "playbooks") for n in os.listdir(os.path.join(work, "packs"))
            if n != "demo" and os.path.isdir(os.path.join(work, "packs", n, "playbooks")))
        for books, page in [(b, p) for b in folders for p in sorted(os.listdir(b))]:
            if page.startswith((".", "_")) or not os.path.isdir(os.path.join(books, page)):
                continue
            if os.path.isfile(os.path.join(books, page, "playbook.json")):
                v3_help(work, books, page, check)          # v3: h9g makes --help; scripts take no flags
                continue
            names = []                          # page files, and each group's action files
            for name in sorted(os.listdir(os.path.join(books, page))):
                if os.path.isdir(os.path.join(books, page, name)) and not name.startswith(("_", ".")):
                    names += [f"{name}/{a}" for a in sorted(os.listdir(os.path.join(books, page, name)))
                              if not a.startswith(("_", "."))]
                else:
                    names.append(name)
            for name in names:
                path = os.path.join(books, page, name)
                if os.path.basename(name).startswith(("_", ".")) or not os.stat(path).st_mode & stat.S_IXUSR:
                    continue
                p = subprocess.run([path, "--help"], cwd=work, env=env, stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=30)
                check(p.returncode == 0 and "ssh called" not in p.stderr and p.stdout.strip(),
                      f"{page}/{name} --help exits 0 without ssh", p.stdout + p.stderr)
                for args, what in ((["--no-such-flag"], "an unknown flag"), (["--host"], "a flag without its value")):
                    p = subprocess.run([path, *args], cwd=work, env=env, stdin=subprocess.DEVNULL,
                                       capture_output=True, text=True, timeout=30)
                    check(p.returncode == 2 and "ssh called" not in p.stderr,
                          f"{page}/{name}: {what} exits 2 without ssh", f"exit {p.returncode}: {p.stderr}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{len(failures)} failure(s)" if failures else "\nall standard checks passed")
    return 1 if failures else 0


def v3_help(work, books, name, check):
    """A v3 playbook's actions: --help (made from the manifest) exits 0, an
    unknown flag exits 2, both before anything runs."""
    from homelab_cli import discovery, runner
    scripts, _ = discovery.discover_all(work)
    folder = os.path.realpath(os.path.join(books, name))
    group = next((s for s in scripts if s.is_group and s.v3 is not None
                  and os.path.realpath(s.path) == folder), None)
    check(group is not None, f"{name}: its playbook.json is offered", "")
    for act, s in (group.actions.items() if group else []):
        for args, code, what in ((["--help"], 0, "--help exits 0"), (["--no-such-flag"], 2, "an unknown flag exits 2")):
            try:
                runner.prepare(group, [act, *args], {}, work, tty=False)
                got = "ran"
            except runner.PrepareError as exc:
                got = exc.code
            check(got == code, f"{s.id}: {what} without running it", f"got {got}")


if __name__ == "__main__":
    sys.exit(main())
