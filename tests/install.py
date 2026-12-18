#!/usr/bin/env python3
"""Installed outside the repo (pyproject.toml): a scratch copy is pip
installed into a temporary venv, and the installed `h9g` finds its code in
the package (homelab_cli/share), writes only under H9G_HOME, and runs a core
playbook (system mode, a stand-in ssh). Needs pip to fetch setuptools: with
no network it says so and passes."""

import os
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from repo_copy import copy_repo  # noqa: E402

SSH = """#!/bin/sh
for a; do last=$a; done
case "$last" in
  *'apt list --upgradable'*grep*) echo 1 ;;
  *'apt list --upgradable'*) printf 'Listing...\\nlibc6/stable 2.36-9u15 amd64 [upgradable from: 2.36-9u14]\\n' ;;
  *'sh -s') cat >/dev/null; echo 'apt root' ;;
  *reboot-required*) exit 1 ;;
  *) exit 0 ;;
esac
"""


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="homelab-install-")
    try:
        src = os.path.join(tmp, "src")
        copy_repo(src)
        venv = os.path.join(tmp, "venv")
        subprocess.run([sys.executable, "-m", "venv", venv], check=True)
        py = os.path.join(venv, "bin", "python")
        r = subprocess.run([py, "-m", "pip", "install", "-q", "--disable-pip-version-check", src],
                           capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            if "setuptools" in r.stdout + r.stderr and ("connection" in (r.stdout + r.stderr).lower()
                                                         or "No matching distribution" in r.stdout + r.stderr):
                print("INSTALL-SKIPPED (pip can't fetch setuptools: no network)")
                return 0
            print(r.stdout + r.stderr)
            return 1
        home = os.path.join(tmp, "home")
        os.makedirs(os.path.join(home, "config"))
        with open(os.path.join(home, "config", "local.env"), "w") as fh:
            fh.write("BOX_HOST=192.0.2.9\n")
        with open(os.path.join(home, "config", "runtime.json"), "w") as fh:
            fh.write('{"mode": "system"}\n')
        bindir = os.path.join(tmp, "bin")
        os.makedirs(bindir)
        with open(os.path.join(bindir, "ssh"), "w") as fh:
            fh.write(SSH)
        os.chmod(os.path.join(bindir, "ssh"), 0o755)
        env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        env.update(H9G_HOME=home, PATH=bindir + os.pathsep + env["PATH"])
        work = os.path.join(tmp, "elsewhere")             # not the checkout, not the copy
        os.makedirs(work)
        h9g = os.path.join(venv, "bin", "h9g")

        r = subprocess.run([h9g, "info"], cwd=work, env=env, capture_output=True, text=True)
        code = next((line.split(None, 1)[1] for line in r.stdout.splitlines() if line.startswith("Code:")), "")
        assert r.returncode == 0 and code.startswith(os.path.realpath(venv)) and code.endswith(os.path.join("homelab_cli", "share")), \
            r.stdout + r.stderr
        for sub in ("lib/common.sh", "playbooks/updates/playbook.json", "container/Dockerfile"):
            assert os.path.isfile(os.path.join(code, sub)), sub
        mode = os.stat(os.path.join(code, "playbooks", "updates", "list.sh")).st_mode
        assert mode & stat.S_IXUSR, "the installed playbooks lost their x bit"
        r = subprocess.run([h9g, "version"], cwd=work, env=env, capture_output=True, text=True)
        assert r.returncode == 0 and r.stdout.startswith("h9g "), r.stdout + r.stderr
        r = subprocess.run([py, "-m", "homelab_cli.engine", "box", "updates"], cwd=work, env=env,
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0 and "::h9g row\tlibc6\t2.36-9u14\t2.36-9u15\tstable" in r.stdout, r.stdout + r.stderr
        assert os.listdir(work) == [], os.listdir(work)                    # nothing outside H9G_HOME
        print("INSTALL-OK")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(tmp + "-home", ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
