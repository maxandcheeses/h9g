#!/usr/bin/env python3
"""The pack test kit (homelab_cli/testkit, docs/PACKS.md "Testing a pack"):
a small pack made here (so it needs none of the private packs) with
fixtures that pass, fail in each way the kit reports, and are refused; and
the kit never writes outside its scratch folder."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from repo_copy import copy_repo  # noqa: E402

MANIFEST = {
    "name": "svc",
    "description": "Services on a Linux host (the kit's test pack)",
    "for": ["linux"],
    "kind": "actions",
    "mounts": ["ssh"],
    "default": "list",
    "resources": {"service": {"title": "services", "list": "list", "id": "NAME", "columns": ["NAME", "STATE"]}},
    "actions": {
        "list": {"run": "list.sh", "output": "rows", "description": "The services"},
        "restart": {"run": "restart.sh", "changes": True, "description": "Restarts one",
                    "inputs": [{"name": "name", "pattern": "[a-z][a-z0-9-]*", "required": True}]},
    },
}
LIB = '''# shellcheck shell=bash
LIB=${HOMELAB_LIB:?h9g sets HOMELAB_LIB}
source "$LIB/common.sh"
source "$LIB/h9g.sh"
choose_ssh_target "host" "" 22 root
'''
LIST = '''#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/_lib.sh"
ssh_run "svcctl list" | while read -r n s; do h9g_row "$n" "$s"; done
'''
RESTART = '''#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/_lib.sh"
n=$H9G_IN_NAME
if [ "$(h9g_phase)" = plan ]; then h9g_plan "svcctl restart $n"; exit 0; fi
ssh_run "svcctl restart $n"
echo "restarted $n on $(ssh_run hostname)"
'''
PACK = {"schema": 1, "name": "kitdemo", "description": "the kit's test pack", "playbooks_dir": "playbooks",
        "env": ["TARGET_HOST", "TARGET_PORT", "TARGET_USER", "TARGET_ALIAS", "TARGET_PLATFORM"]}

SVC = {"svcctl": [{"args": "list", "stdout": "web running\ndb stopped\n"},
                  {"args": "restart web", "stdout": ""}]}
FIXTURES = {
    "list": {"description": "the services", "platform": "linux", "run": ["svc", "list"], "tools": SVC,
             "expect": {"exit": 0, "rows": [["web", "running"], ["db", "stopped"]], "calls": ["svcctl list"]}},
    "restart": {"platform": "linux", "run": ["svc", "restart", "--name", "web", "--yes"], "tools": SVC,
                "expect": {"exit": 0, "plan": ["svcctl restart web"], "stdout": ["restarted web on kit"],
                           "calls_contain": ["svcctl restart web"]}},
    "restart-plan": {"platform": "linux", "run": ["svc", "restart", "--name", "web"], "tools": SVC,
                     "expect": {"plan_contain": ["restart web"], "no_calls": ["svcctl restart *"]}},
}


def write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    os.chmod(path, mode)


def make_pack(root, fixtures):
    write(os.path.join(root, "homelab-pack.json"), json.dumps(PACK, indent=2))
    pb = os.path.join(root, "playbooks", "svc")
    write(os.path.join(pb, "playbook.json"), json.dumps(MANIFEST, indent=2))
    write(os.path.join(pb, "_lib.sh"), LIB)
    write(os.path.join(pb, "list.sh"), LIST, 0o755)
    write(os.path.join(pb, "restart.sh"), RESTART, 0o755)
    for name, fx in fixtures.items():
        write(os.path.join(root, "tests", "fixtures", name + ".json"), json.dumps(fx, indent=2))
    return root


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="h9g-testkit-test-")
    try:
        work = copy_repo(os.path.join(tmp, "repo"))
        sys.path.insert(0, work)
        from homelab_cli import testkit
        before = {k: os.environ[k] for k in os.environ if k.startswith("XDG_")}
        scratch = [os.path.join(work + "-home", d) for d in ("config", "state", "data", "cache")]

        # passing fixtures
        pack = make_pack(os.path.join(tmp, "packs", "kitdemo"), FIXTURES)
        out = io.StringIO()
        res = testkit.run_pack(pack, out=out)
        assert [r.ok for r in res] == [True] * 3, out.getvalue()
        assert "ok    list: the services" in out.getvalue(), out.getvalue()
        assert not any(os.path.exists(p) and os.listdir(p) for p in scratch), "the kit wrote outside its home"

        # failing: each difference is reported
        bad = dict(FIXTURES["list"], expect={
            "exit": 3, "rows": [["web", "stopped"]], "calls": ["svcctl status"], "no_calls": ["svcctl list"],
            "stdout": ["nope"]})
        bad_tools = dict(FIXTURES["list"], tools={"svcctl": [{"args": "status", "stdout": ""}]},
                         expect={"exit": 0})
        refused = {"platform": "nowhere", "run": "svc", "tools": {"ssh": []}, "expect": {}, "extra": 1}
        pack2 = make_pack(os.path.join(tmp, "packs2", "kitdemo"),
                          {"bad": bad, "unmatched": bad_tools, "refused": refused})
        out = io.StringIO()
        res = {r.fixture.name: r for r in testkit.run_pack(pack2, out=out)}
        text = out.getvalue()
        assert not any(r.ok for r in res.values()), text
        p = "\n".join(res["bad"].problems)
        for want in ("exit: expected 3, got 0", "rows:", '+  "running"', "calls:", "no_calls: 'svcctl list' was called",
                     "stdout: no 'nope'"):
            assert want in p, (want, p)
        p = "\n".join(res["unmatched"].problems)
        assert "calls with no canned reply:\n    svcctl list" in p and "exit: expected 0, got" in p, p
        p = "\n".join(res["refused"].problems)
        assert "lint" not in res, text                      # the pack itself is fine
        for want in ("extra: unknown key", "platform: 'nowhere' isn't one", "run: required", "tools.ssh: a command name",
                     "expect: required"):
            assert want in p, (want, p)

        # a broken manifest: the lint errors, before any fixture
        pack3 = make_pack(os.path.join(tmp, "packs3", "kitdemo"), {"list": FIXTURES["list"]})
        mf = os.path.join(pack3, "playbooks", "svc", "playbook.json")
        broken = dict(MANIFEST, kind="inspect")
        write(mf, json.dumps(broken))
        out = io.StringIO()
        res = {r.fixture.name: r for r in testkit.run_pack(pack3, out=out)}
        assert not res["lint"].ok and "kind: one of" in "\n".join(res["lint"].problems), out.getvalue()

        # the command line: exit codes, -k, usage
        cli = [sys.executable, "-m", "homelab_cli.testkit"]
        r = subprocess.run(cli + [pack], cwd=work, capture_output=True, text=True)
        assert r.returncode == 0 and "3 passed, 0 failed" in r.stdout, r.stdout + r.stderr
        r = subprocess.run(cli + [pack, "-k", "plan"], cwd=work, capture_output=True, text=True)
        assert r.returncode == 0 and "1 passed" in r.stdout and "restart-plan" in r.stdout, r.stdout + r.stderr
        r = subprocess.run(cli + [pack2], cwd=work, capture_output=True, text=True)
        assert r.returncode == 1 and "0 passed, 3 failed" in r.stdout, r.stdout + r.stderr
        r = subprocess.run(cli + [tmp], cwd=work, capture_output=True, text=True)
        assert r.returncode == 2 and "not a pack" in r.stderr, r.stdout + r.stderr
        r = subprocess.run(cli, cwd=work, capture_output=True, text=True)
        assert r.returncode == 2, r.stdout + r.stderr

        # nothing of the user's: the env the tests set is unchanged, the scratch folders stay empty
        assert before == {k: os.environ[k] for k in os.environ if k.startswith("XDG_")}
        assert not any(os.path.exists(p) and os.listdir(p) for p in scratch), "the kit wrote outside its home"
        print("TESTKIT-OK")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(tmp + "-home", ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
