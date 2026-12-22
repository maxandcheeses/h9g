#!/usr/bin/env python3
"""The core `files` playbook (docs/STANDARD.md §7.13) in a scratch copy of the
repo (system mode), against a fake ssh that runs everything here: the
"remote" side is a scratch folder too.

- push and pull a file and a folder, into a folder (keeps its name) or to a
  new path; the plan names the exact paths, and a file it replaces;
- without --yes nothing is copied; a missing local file is refused before
  anything runs; a folder is never merged; nothing is left half-written;
- inside a context (a Proxmox container: `pct exec`), when the proxmox pack
  is there;
- local paths: the runner checks them and runtime.py mounts each alone in
  container mode (the command line it would run; no container starts);
  `local` is only for path inputs, and lint refuses it in a pack.
"""

import json
import os
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from proxmox_guests import FAKE_SSH, FAKE_TOOL  # noqa: E402
from repo_copy import SYSTEM_RUNTIME, copy_repo  # noqa: E402


def write(path: str, text: str, mode: int = 0o644) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    os.chmod(path, mode)


def read(path: str) -> str:
    with open(path) as fh:
        return fh.read()


def main() -> int:
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        work = copy_repo(os.path.join(tmp, "repo"))
        write(os.path.join(work, "config", "runtime.local.json"), SYSTEM_RUNTIME)
        write(os.path.join(work, "config", "local.env"), "MYBOX_HOST=192.0.2.9\nPVE_HOST=pve-test\n")
        bin_dir = os.path.join(tmp, "bin")
        pve = os.path.join(tmp, "pve")
        os.makedirs(pve)
        write(os.path.join(pve, "105"), "ct running web\n")
        open(os.path.join(pve, "log"), "w").close()
        for name, body in (("ssh", FAKE_SSH), ("pct", FAKE_TOOL.replace("__KIND__", "ct")),
                           ("qm", FAKE_TOOL.replace("__KIND__", "vm"))):
            write(os.path.join(bin_dir, name), body.replace("$HOMELAB_FAKE_PVE", pve), 0o755)
        os.environ["PATH"] = bin_dir + os.pathsep + os.environ["PATH"]
        os.environ["HOMELAB_SSH_CONFIG"] = os.path.join(tmp, "no-ssh-config")
        os.environ["H9G_HISTORY"] = ""
        hl = os.path.join(work, "h9g-dev")
        here, there = os.path.join(tmp, "here"), os.path.join(tmp, "there")

        def run(*args):
            return subprocess.run([hl, *args], cwd=work, capture_output=True, text=True, stdin=subprocess.DEVNULL)

        def reset():
            for d in (here, there):
                subprocess.run(["rm", "-rf", d], check=True)
                os.makedirs(d)
            write(os.path.join(here, "notes.txt"), "hello\n", 0o640)
            write(os.path.join(here, "tool.sh"), "#!/bin/sh\necho hi\n", 0o755)
            write(os.path.join(here, "site", "index.html"), "<p>hi</p>\n")
            write(os.path.join(here, "site", "css", "a.css"), "p {}\n")
            os.symlink("index.html", os.path.join(here, "site", "home.html"))
            write(os.path.join(there, "etc", "app.conf"), "old=1\n")
            write(os.path.join(there, "data", "log.txt"), "a log\n")
            write(os.path.join(there, "data", "sub", "b.txt"), "b\n")

        def check(name, fn):
            nonlocal ok
            reset()
            try:
                fn()
                print(f"  ok    {name}")
            except AssertionError as exc:
                ok = False
                print(f"  FAIL  {name}: {exc}")

        def left_over(*dirs):
            return [os.path.join(b, f) for d in dirs for b, ds, fs in os.walk(d) for f in fs + ds if "h9g-part" in f]

        # ------------------------------------------------------------ push
        def push_file():
            src, dst = os.path.join(here, "notes.txt"), os.path.join(there, "etc")
            r = run("mybox", "files", "push", "--from", src, "--to", dst)
            assert r.returncode != 0 and not os.path.exists(os.path.join(dst, "notes.txt")), \
                f"copied without --yes: {r.returncode} {r.stdout}{r.stderr}"
            assert f"{dst}/notes.txt" in r.stdout and "(new)" in r.stdout and f"< {src}" in r.stdout, r.stdout
            r = run("mybox", "files", "push", "--from", src, "--to", dst, "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            got = os.path.join(dst, "notes.txt")
            assert read(got) == "hello\n", read(got)
            assert stat.S_IMODE(os.stat(got).st_mode) == 0o640, oct(os.stat(got).st_mode)
            r = run("mybox", "files", "push", "--from", src, "--to", got)
            assert "replacing the file there (6 B)" in r.stdout, r.stdout
            assert not left_over(there), left_over(there)
        check("push a file into a folder: plan, nothing without --yes, then copied with its mode", push_file)

        def push_rename():
            src = os.path.join(here, "tool.sh")
            dst = os.path.join(there, "etc", "app.conf")
            r = run("mybox", "files", "push", "--from", src, "--to", dst, "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            assert read(dst).startswith("#!/bin/sh") and os.access(dst, os.X_OK), read(dst)
            r = run("mybox", "files", "push", "--from", src, "--to", os.path.join(there, "nope", "x"), "--yes")
            assert r.returncode == 2 and "no folder" in r.stderr + r.stdout, r.stdout + r.stderr
        check("push a file to a new path replaces what is there; a missing folder there is refused", push_rename)

        def push_dir():
            src = os.path.join(here, "site")
            r = run("mybox", "files", "push", "--from", src, "--to", there, "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            assert read(os.path.join(there, "site", "css", "a.css")) == "p {}\n"
            assert os.readlink(os.path.join(there, "site", "home.html")) == "index.html"
            r = run("mybox", "files", "push", "--from", src, "--to", there, "--yes")
            assert r.returncode == 2 and "never merged" in r.stdout + r.stderr, r.stdout + r.stderr
            r = run("mybox", "files", "push", "--from", src, "--to", os.path.join(there, "www"), "--yes")
            assert r.returncode == 0 and os.path.isfile(os.path.join(there, "www", "index.html")), r.stdout + r.stderr
            assert not left_over(there), left_over(there)
        check("push a folder (tar): into a folder or to a new name; never merged into one there", push_dir)

        def push_missing():
            open(os.path.join(pve, "ssh.log"), "w").close()
            os.environ["HOMELAB_FAKE_PVE"] = pve
            try:
                r = run("mybox", "files", "push", "--from", os.path.join(here, "gone.txt"), "--to", there, "--yes")
            finally:
                del os.environ["HOMELAB_FAKE_PVE"]
            assert r.returncode == 2 and "no such file or folder here" in r.stderr, r.stdout + r.stderr
            assert read(os.path.join(pve, "ssh.log")) == "", "it reached the host: " + read(os.path.join(pve, "ssh.log"))
            r = run("mybox", "files", "push", "--from", "notes.txt", "--to", there, "--yes")
            assert r.returncode == 2 and "absolute" in r.stderr, r.stdout + r.stderr
        check("push refuses a missing or relative local path before anything runs", push_missing)

        # ------------------------------------------------------------ pull
        def pull_file():
            src = os.path.join(there, "etc", "app.conf")
            r = run("mybox", "files", "pull", "--from", src, "--to", here)
            assert r.returncode != 0 and not os.path.exists(os.path.join(here, "app.conf")), r.stdout + r.stderr
            assert f"> {here}/app.conf" in r.stdout and "(new)" in r.stdout, r.stdout
            r = run("mybox", "files", "pull", "--from", src, "--to", here, "--yes")
            assert r.returncode == 0 and read(os.path.join(here, "app.conf")) == "old=1\n", r.stdout + r.stderr
            r = run("mybox", "files", "pull", "--from", src, "--to", os.path.join(here, "notes.txt"))
            assert "replacing the file here (6 B)" in r.stdout, r.stdout
            r = run("mybox", "files", "pull", "--from", os.path.join(there, "nothing"), "--to", here, "--yes")
            assert r.returncode == 2 and "no such file or folder" in r.stderr, r.stdout + r.stderr
            assert not left_over(here), left_over(here)
        check("pull a file into a folder here; a file it replaces is named; a missing one refused", pull_file)

        def pull_dir():
            src = os.path.join(there, "data")
            r = run("mybox", "files", "pull", "--from", src, "--to", os.path.join(here, "backup"), "--yes")
            assert r.returncode == 0, r.stdout + r.stderr
            assert read(os.path.join(here, "backup", "sub", "b.txt")) == "b\n"
            r = run("mybox", "files", "pull", "--from", src, "--to", os.path.join(here, "backup"), "--yes")
            assert r.returncode == 0 and os.path.isfile(os.path.join(here, "backup", "data", "log.txt")), \
                "into the folder now there: " + r.stdout + r.stderr
            r = run("mybox", "files", "pull", "--from", src, "--to", os.path.join(here, "backup"), "--yes")
            assert r.returncode == 2 and "never merged" in r.stderr, r.stdout + r.stderr
            r = run("mybox", "files", "pull", "--from", src, "--to", os.path.join(here, "no", "where"), "--yes")
            assert r.returncode == 2 and "no folder" in r.stderr, r.stdout + r.stderr
            assert not left_over(here), left_over(here)
        check("pull a folder (tar) to a new name, then into it; never merged; a missing folder refused", pull_dir)

        def listing():
            r = run("mybox", "files", "--path", os.path.join(there, "data"))
            assert r.returncode == 0 and "log.txt" in r.stdout and "sub" in r.stdout, r.stdout + r.stderr
        check("list (the default) shows a folder there", listing)

        # ------------------------------------------------------------ inside a context
        def in_context():
            if not os.path.isdir(os.path.join(work, "packs", "proxmox")):
                print("  skip  (no proxmox pack)", end=" ")
                return
            r = run("pve", "ct/105", "files", "push", "--from", os.path.join(here, "notes.txt"),
                    "--to", there, "--yes")
            assert r.returncode == 0 and read(os.path.join(there, "notes.txt")) == "hello\n", r.stdout + r.stderr
            assert "pct exec-in 105" in read(os.path.join(pve, "log")), read(os.path.join(pve, "log"))
            r = run("pve", "ct/105", "files", "pull", "--from", os.path.join(there, "data"),
                    "--to", os.path.join(here, "d"), "--yes")
            assert r.returncode == 0 and os.path.isfile(os.path.join(here, "d", "sub", "b.txt")), r.stdout + r.stderr
        check("inside a Proxmox container (pct exec), push and pull", in_context)

        # ------------------------------------------------------------ the runner and runtime
        sys.path.insert(0, work)
        from homelab_cli import discovery, manifest, runner, runtime  # noqa: E402

        def mounts():
            scripts, _ = discovery.discover_all(work)
            script = discovery.find(scripts, "files")
            cfg = runtime.Config(mode="container", engine="docker")
            src = os.path.join(here, "notes.txt")
            act, args = discovery.pick_action(script, ["push", "--from", src, "--to", "/srv"])
            env = runner.v3_env(act, args, {})
            local = runner.local_paths(act, env)
            inv = runtime.prepare(cfg, work, act.path, [], env, local=local)
            argv = " ".join(inv.argv)
            assert f"type=bind,source={src},target=/run/h9g-local/0/notes.txt,readonly" in argv, argv
            assert inv.env["H9G_IN_FROM"] == "/run/h9g-local/0/notes.txt" and inv.env["H9G_LOCAL_FROM"] == src, inv.env
            assert here not in argv.replace(src, ""), "more than the file was mounted: " + argv
            act, args = discovery.pick_action(script, ["pull", "--from", "/srv/x", "--to", os.path.join(here, "new.txt")])
            env = runner.v3_env(act, args, {})
            inv = runtime.prepare(cfg, work, act.path, [], env, local=runner.local_paths(act, env))
            argv = " ".join(inv.argv)
            assert f"type=bind,source={here},target=/run/h9g-local/0 " in argv + " ", argv
            assert inv.env["H9G_IN_TO"] == "/run/h9g-local/0/new.txt" and "H9G_LOCAL_OWNER" in inv.env, inv.env
            act, args = discovery.pick_action(script, ["pull", "--from", "/srv/x", "--to", os.path.join(here, "a", "b")])
            env = runner.v3_env(act, args, {})
            try:
                runner.local_paths(act, env)
                raise AssertionError("a new path in a missing folder wasn't refused")
            except runner.UsageError as exc:
                assert "no folder" in str(exc), exc
            act, args = discovery.pick_action(script, ["push", "--from", "~/x", "--to", "/srv"])
            assert runner.v3_env(act, args, {})["H9G_IN_FROM"] == os.path.expanduser("~/x")
        check("container mode mounts each local path alone; checked first; ~/ is your home", mounts)

        def manifest_rules():
            base = json.load(open(os.path.join(work, "playbooks", "files", "playbook.json")))
            bad = json.loads(json.dumps(base))
            bad["actions"]["push"]["inputs"][2]["local"] = "read"          # owner: not a path
            bad["actions"]["pull"]["inputs"][1]["local"] = "both"
            folder = os.path.join(tmp, "badbook")
            os.makedirs(folder, exist_ok=True)
            for f in os.listdir(os.path.join(work, "playbooks", "files")):
                if f.endswith(".sh"):
                    write(os.path.join(folder, f), read(os.path.join(work, "playbooks", "files", f)), 0o755)
            _, probs = manifest.load_text(json.dumps(bad), folder, lambda p: True)
            text = "\n".join(probs)
            assert "(owner).local" in text and "(to).local" in text, text
        check("manifest: local is read or write, on a path input only", manifest_rules)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
