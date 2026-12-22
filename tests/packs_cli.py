#!/usr/bin/env python3
"""`h9g packs` and the live view's packs view, in a scratch copy of the repo.

A pack repository is made in a temp folder and cloned over a stand-in `ssh`
(it runs git's remote command here), since packs come only from https or ssh
URLs. Covers: add (review, refusal without --yes and a terminal), bad URLs,
refs and names, switching refs with the diff, --update, another URL, local
changes, disable/enable, a changed checkout, a trusted pack that isn't here,
remove, the live view's :packs with n/e/X, the platform packs it offers
(config/default-packs.json), and moving a checkout's files out of it. Nothing is written to this checkout's config/.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repo_copy import SYSTEM_RUNTIME, copy_repo  # noqa: E402
from hosts_cli import Screen  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=/dev/null"]
BOOK = """#!/usr/bin/env bash
set -euo pipefail
source "$HOMELAB_LIB/common.sh"
echo "${DEMO_GREETING:-hello} VERSION"
"""
BOOK_JSON = json.dumps({"name": "hello", "description": "Says hello", "for": ["linux"], "kind": "script",
                        "settings": ["DEMO_GREETING"],
                        "actions": {"run": {"run": "run.sh", "description": "Says hello"}}}, indent=1)
MANIFEST = {"schema": 1, "name": "demo", "description": "A test pack", "playbooks_dir": "playbooks",
            "env": ["TARGET_HOST", "TARGET_PORT", "TARGET_USER", "TARGET_ALIAS", "DEMO_GREETING"]}


def git(cwd, *args):
    return subprocess.run(GIT + list(args), cwd=cwd, check=True, capture_output=True, text=True).stdout


def commit(src, version, tag=True):
    folder = os.path.join(src, "playbooks", "hello")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "playbook.json"), "w") as fh:
        fh.write(BOOK_JSON)
    path = os.path.join(folder, "run.sh")
    with open(path, "w") as fh:
        fh.write(BOOK.replace("VERSION", version))
    os.chmod(path, 0o755)
    git(src, "add", "-A")
    git(src, "commit", "-qm", version)
    if tag:
        git(src, "tag", version)
    return git(src, "rev-parse", "HEAD").strip()


def main():
    tmp = tempfile.mkdtemp(prefix="homelab-packs-")
    ok = True
    only = os.environ.get("PACKS_ONLY", "")
    try:
        work = os.path.join(tmp, "r")
        copy_repo(work)
        with open(os.path.join(work, "config", "runtime.local.json"), "w") as fh:
            fh.write(SYSTEM_RUNTIME)
        with open(os.path.join(work, "config", "local.env"), "w") as fh:
            fh.write("MYBOX_HOST=192.0.2.9\n")
        fake = os.path.join(tmp, "bin")
        os.makedirs(fake)
        with open(os.path.join(fake, "ssh"), "w") as fh:
            fh.write('#!/bin/sh\n# stand-in ssh: run the remote command here\nfor a; do last=$a; done\nexec sh -c "$last"\n')
        os.chmod(os.path.join(fake, "ssh"), 0o755)
        os.environ["PATH"] = fake + os.pathsep + os.environ["PATH"]
        os.environ["H9G_HISTORY"] = ""
        src = os.path.join(tmp, "src", "demo")
        os.makedirs(os.path.join(src, "playbooks", "linux"))
        git(src, "init", "-q", "-b", "main")
        with open(os.path.join(src, "homelab-pack.json"), "w") as fh:
            json.dump(MANIFEST, fh)
        v1, v2 = commit(src, "v1"), commit(src, "v2")
        url = f"ssh://t@fake{src}"
        packs_dir = os.path.join(work, "packs")
        trust_file = os.path.join(work, "config", "trusted-packs.json")

        def trust():
            return json.load(open(trust_file))["packs"]

        def run(*args):
            return subprocess.run([os.path.join(work, "h9g-dev"), *args], cwd=work, capture_output=True,
                                  text=True, stdin=subprocess.DEVNULL)

        def staged():
            return [n for n in os.listdir(packs_dir) if n.startswith(".")]

        def check(name, fn):
            nonlocal ok
            if only and name != only:
                return
            try:
                fn()
                print(f"  ok    {name}")
            except AssertionError as exc:
                ok = False
                print(f"  FAIL  {name}: {exc}")

        def refused():
            before = open(trust_file).read()
            r = run("packs", "add", url, "--ref", "v1")
            assert r.returncode == 1, (r.returncode, r.stderr)
            for want in ("Add pack demo", f"trust commit {v1[:12]} (tag v1)", "Review what you are trusting",
                         "Settings it may ask for (manifest env): DEMO_GREETING",
                         "hello  (for linux)", "run  read-only  settings: DEMO_GREETING; mounts: none",
                         "lint: 0 error(s)", "playbooks/hello/run.sh",
                         "Nothing changed (no terminal to confirm): add --yes"):
                assert want in r.stdout, (want, r.stdout)
            assert not os.path.exists(os.path.join(packs_dir, "demo")) and not staged(), os.listdir(packs_dir)
            assert open(trust_file).read() == before
            for args, msg in ((["http://example.invalid/x.git"], "https"), (["/some/path"], ""),
                              ([url, "--ref=-x"], "a tag, branch or commit"),
                              ([url, "--ref", "a..b"], "a tag, branch or commit"),
                              ([url, "--ref", "nope"], "no tag, branch or commit 'nope'"),
                              ([url, "--name", "Bad_Name"], "pack name"),
                              ([url, "--name", "other"], "the pack calls itself 'demo'")):
                r = run("packs", "add", *args)
                assert r.returncode == 2 and msg in r.stderr, (args, r.returncode, r.stderr)
            assert not staged(), staged()

        def add():
            r = run("packs", "add", url, "--ref", "v1", "--yes")
            assert r.returncode == 0 and f"pack demo trusted at {v1[:12]}" in r.stdout, r.stdout + r.stderr
            e = trust()["demo"]
            assert e["commit"] == v1 and e["url"] == url and e["ref"] == "v1" and e["trusted_at"], e
            r = run("packs")
            assert any(line.split()[:4] == ["demo", "trusted", v1[:12], "v1"] for line in r.stdout.splitlines()), r.stdout
            r = run("mybox", "hello")
            assert r.stdout.strip() == "hello v1", r.stdout + r.stderr
            r = run("packs", "show", "demo")
            assert f"trusted    {v1}" in r.stdout and "hello  (for linux)" in r.stdout, r.stdout
            r = run("packs", "add", url, "--yes")
            assert r.returncode == 2 and "already there" in r.stderr, r.stderr
            assert subprocess.run(["git", "status", "--porcelain", "packs"], cwd=work, capture_output=True,
                                  text=True).stdout == "", "git sees packs/demo"

        def switch():
            r = run("packs", "edit", "demo", "--ref", "v2", "--yes")
            out = r.stdout
            assert r.returncode == 0, out + r.stderr
            for want in ("ref: v1 -> v2", f"was {v1[:12]}", "Commits since the trusted one (1):",
                         '-echo "${DEMO_GREETING:-hello} v1"', '+echo "${DEMO_GREETING:-hello} v2"'):
                assert want in out, (want, out)
            assert run("mybox", "hello").stdout.strip() == "hello v2"
            r = run("packs", "edit", "demo", "--ref", "v1", "--yes")
            assert "Going back to an older commit" in r.stdout, r.stdout
            assert run("packs", "edit", "demo", "--ref", "main", "--yes").returncode == 0
            assert trust()["demo"]["commit"] == v2
            v3 = commit(src, "v3", tag=False)
            r = run("packs", "edit", "demo", "--yes")                 # no change asked, no terminal
            assert r.returncode == 2 and "what should change?" in r.stderr, r.stderr
            r = run("packs", "edit", "demo", "--update", "--yes")
            assert r.returncode == 0 and f"trust commit {v3[:12]} (branch main)" in r.stdout, r.stdout + r.stderr
            assert run("mybox", "hello").stdout.strip() == "hello v3"
            r = run("packs", "edit", "demo", "--update", "--yes")
            assert r.returncode == 0 and "Nothing to change." in r.stdout and "already at" in r.stdout, r.stdout

        def other_url():
            mirror = os.path.join(tmp, "src", "mirror")
            shutil.copytree(src, mirror)
            r = run("packs", "edit", "demo", "--url", f"ssh://t@fake{mirror}", "--yes")
            assert r.returncode == 0 and "repository: " in r.stdout, r.stdout + r.stderr
            got = git(os.path.join(packs_dir, "demo"), "remote", "get-url", "origin").strip()
            assert got == f"ssh://t@fake{mirror}" and trust()["demo"]["url"] == got, got
            r = run("packs", "edit", "demo", "--url", "git://example.invalid/x", "--yes")
            assert r.returncode == 2, r.stdout
            assert run("packs", "edit", "demo", "--url", url, "--yes").returncode == 0

        def local_changes():
            junk = os.path.join(packs_dir, "demo", "junk")
            open(junk, "w").write("x")
            r = run("packs", "edit", "demo", "--ref", "v1", "--yes")
            assert r.returncode == 2 and "local changes" in r.stderr, r.stderr
            os.remove(junk)

        def disable():
            before = trust()["demo"]["commit"]
            r = run("packs", "edit", "demo", "--disable", "--yes")
            assert r.returncode == 0 and "disabled pack demo" in r.stdout, r.stdout + r.stderr
            assert trust()["demo"]["disabled"] is True and trust()["demo"]["commit"] == before
            r = run("mybox", "hello")
            assert r.returncode == 2 and "'hello' is in pack demo, which is disabled" in r.stderr, r.stderr
            assert " disabled " in run("packs").stdout
            assert run("packs", "edit", "demo", "--disable", "--yes").stdout.count("Nothing to change") == 1
            r = run("packs", "edit", "demo", "--enable", "--yes")
            assert r.returncode == 0 and "trusted at" in r.stdout and "Review what you are trusting" in r.stdout, r.stdout
            assert "disabled" not in trust()["demo"]
            assert run("mybox", "hello").returncode == 0

        def changed():
            git(os.path.join(packs_dir, "demo"), "checkout", "-q", "--detach", v1)    # moved by hand
            assert " changed " in run("packs").stdout
            assert run("mybox", "hello").returncode == 2
            r = run("packs", "edit", "demo", "--enable", "--yes")
            assert r.returncode == 0 and f"trust commit {v1[:12]} (its checkout)" in r.stdout, r.stdout + r.stderr
            assert run("mybox", "hello").stdout.strip() == "hello v1"

        def missing():
            shutil.rmtree(os.path.join(packs_dir, "demo"))
            r = run("packs")
            assert any(line.split()[:2] == ["demo", "missing"] for line in r.stdout.splitlines()), r.stdout
            r = run("packs", "edit", "demo", "--yes")                  # fetches the trusted commit again
            assert r.returncode == 0 and f"clone {url}" in r.stdout and f"trusted at {v1[:12]}" in r.stdout, \
                r.stdout + r.stderr
            assert run("mybox", "hello").stdout.strip() == "hello v1"

        def remove():
            r = run("packs", "rm", "demo")
            assert r.returncode == 1 and os.path.isdir(os.path.join(packs_dir, "demo")), r.stdout
            r = run("packs", "rm", "demo", "--yes")
            assert r.returncode == 0 and "removed pack demo" in r.stdout, r.stdout + r.stderr
            assert not os.path.exists(os.path.join(packs_dir, "demo")) and "demo" not in trust()
            # A platform pack that isn't here is offered, not removable.
            r = run("packs")
            assert r.returncode == 0, r.stdout + r.stderr
            r = run("packs", "show", "nope")
            assert r.returncode == 2 and "no pack 'nope'" in r.stderr, r.stderr

        def until(t, pattern, tries=30):
            for _ in range(tries):
                t.send("\x0c")
                try:
                    return t.expect(pattern, timeout=1.5)
                except AssertionError:
                    pass
            t.expect(pattern, timeout=1)

        def ui():
            TAB = "\t"
            t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
            until(t, r"hosts\[")
            t.send(":"); t.send("packs\r"); until(t, r"packs\[4\]"); t.expect(r"<n> add pack")
            t.send("n"); until(t, r"Add pack")
            t.send("http://example.invalid/x\r\r\r\r"); until(t, r"https")          # a bad URL stays in the form
            t.send("\x15" + url + TAB + "v1" + TAB + TAB + "\r")
            until(t, r"Add pack demo"); until(t, r"Review what you are trusting")
            t.send("\r"); until(t, r"cancelled: nothing changed")                     # Enter = Cancel
            assert not os.path.exists(os.path.join(packs_dir, "demo")) and not staged(), os.listdir(packs_dir)
            t.send("n"); until(t, r"Add pack")
            t.send(url + TAB + "v1" + TAB + TAB + "\r"); until(t, r"Review what you are trusting")
            time.sleep(0.5); t.send("y"); until(t, rf"pack demo trusted at {v1[:12]}"); until(t, r"packs\[5\]")
            assert trust()["demo"]["commit"] == v1
            t.send("g"); time.sleep(0.3)                                             # demo sorts first
            t.send("d"); until(t, r"Playbooks \(each action gets only"); t.send("q"); until(t, r"packs\[5\]")
            t.send("e"); until(t, r"Edit pack demo")
            t.send(TAB + "\x15v2" + TAB + TAB + TAB + "\r"); until(t, r"ref: v1 -> v2")
            t.send("y"); until(t, rf"pack demo trusted at {v2[:12]}")
            t.send("e"); until(t, r"Edit pack demo")
            t.send(TAB * 3 + " " + TAB + "\r"); until(t, r"disable it")
            t.send("y"); until(t, r"disabled pack demo"); until(t, r"disabled")
            assert trust()["demo"].get("disabled") is True
            t.send("\x04"); until(t, r"Remove pack demo"); t.send("y"); until(t, r"removed pack demo")
            until(t, r"packs\[4\]")
            assert "demo" not in trust()
            t.send("q"); until(t, r"hosts\[")                                    # back to the hosts table
            t.quit_ui(); assert t.wait() == 0

        def defaults():
            """A platform pack from config/default-packs.json that isn't here is
            offered: listed as available, not removable, and n adds it at its
            tested commit (after its review), following its default branch."""
            dfile = os.path.join(work, "config", "default-packs.json")
            before = open(dfile).read()
            data = json.loads(before)
            data["packs"]["demo"] = {"url": url, "commit": v1, "description": "a demo"}
            with open(dfile, "w") as fh:
                json.dump(data, fh)
            try:
                r = run("packs")
                assert any(line.split()[:3] == ["demo", "available", v1[:12]] for line in r.stdout.splitlines()), r.stdout
                r = run("packs", "show", "demo")
                assert f"tested     {v1}" in r.stdout, r.stdout
                r = run("packs", "rm", "demo", "--yes")
                assert r.returncode == 2 and "isn't added" in r.stderr, r.stdout + r.stderr
                t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "packs"], work)
                until(t, r"packs\[\d+\]"); t.send("g"); time.sleep(0.3)             # demo sorts first
                t.send("\x04"); until(t, r"isn't added yet: n adds it")
                t.send("n"); until(t, r"Review what you are trusting")
                until(t, rf"commit {v1[:12]}, the one this h9g was tested with")
                time.sleep(0.5); t.send("y"); until(t, rf"pack demo trusted at {v1[:12]}")
                t.send("q"); until(t, r"hosts\["); t.quit_ui(); assert t.wait() == 0
                e = trust()["demo"]
                assert e["commit"] == v1 and e["url"] == url and e["ref"] == "", e
                r = run("mybox", "hello")
                assert r.stdout.strip() == "hello v1", r.stdout + r.stderr
                r = run("packs", "rm", "demo", "--yes")
                assert r.returncode == 0, r.stdout + r.stderr
            finally:
                with open(dfile, "w") as fh:
                    fh.write(before)

        def index():
            """A pack index (prefs pack_indexes): https only, a size cap, a
            redirect elsewhere refused, bad entries left out, kept 0600 for a
            day; its entries are "indexed" rows (not removable), and n adds one
            through the normal review: an index never trusts anything."""
            sys.path.insert(0, work)
            from homelab_cli import packindex as X, prefs
            for bad in ("http://example.invalid/i.json", "https://u:p@example.invalid/i.json", "file:///etc/passwd",
                        "https://example.invalid/a b"):
                assert X.check_url(bad), bad
            assert prefs.check_indexes(["http://example.invalid/i.json"]), "http accepted"
            assert not prefs.check_indexes(["https://example.invalid/i.json"])
            try:                                                   # a redirect to http is refused
                X._HttpsOnly().redirect_request(None, None, 302, "", {}, "http://example.invalid/x")
                raise AssertionError("redirect to http followed")
            except X.urllib.error.URLError:
                pass
            ix = "https://index.example.invalid/packs.json"
            body = json.dumps({"packs": {
                "demo": {"url": url, "description": "a demo\x1b[2J from an index", "platforms": ["linux"],
                         "homepage": "https://example.invalid/demo", "commit": v1},
                "Bad Name": {"url": url}, "evil": {"url": "file:///etc"}, "plat": {"url": url, "platforms": ["A;B"]},
                "mybox": {"url": url}}}).encode()
            real = X._open
            try:
                class Big:                                        # the real _open, a body over the cap
                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        return False

                    def read(self, n):
                        return b" " * n

                class Opener:
                    def open(self, req, timeout):
                        assert req.full_url == ix and timeout == X.TIMEOUT
                        return Big()
                build = X.urllib.request.build_opener
                X.urllib.request.build_opener = lambda *h: Opener()
                try:
                    assert "bigger than 256 KiB" in X.refresh([ix])[0], X.refresh([ix])
                finally:
                    X.urllib.request.build_opener = build
                X._open = lambda u: b"not json"
                assert "not JSON" in X.refresh([ix])[0]
                X._open = lambda u: body
                assert X.refresh([ix]) == []
                calls = []
                X._open = lambda u: calls.append(u) or body
                assert X.refresh([ix]) == [] and calls == [], calls         # a day: kept
                assert X.refresh([ix], force=True) == [] and calls == [ix]  # Ctrl-R: again
                X._open = lambda u: (_ for _ in ()).throw(OSError("down"))
                assert "its copy from before is used" in X.refresh([ix], force=True)[0]
            finally:
                X._open = real
            kept = X._file(ix)
            assert oct(os.stat(kept).st_mode)[-3:] == "600" and oct(os.stat(os.path.dirname(kept)).st_mode)[-3:] == "700"
            got, why = X.entries([ix])
            assert [e.name for e in got] == ["demo", "mybox"] and "3 entries left out" in why[0], (got, why)
            assert "\x1b" not in got[0].description, got[0].description
            cfg = os.path.join(os.environ["XDG_CONFIG_HOME"], "h9g")
            os.makedirs(cfg, exist_ok=True)
            conf = os.path.join(cfg, "config.json")
            with open(conf, "w") as fh:
                json.dump({"pack_indexes": [ix]}, fh)
            try:
                r = run("packs")
                assert any(line.split()[:3] == ["demo", "indexed", v1[:12]] for line in r.stdout.splitlines()), r.stdout
                r = run("packs", "show", "demo")
                assert f"index      {ix}" in r.stdout and "platforms  linux" in r.stdout, r.stdout
                r = run("packs", "rm", "demo", "--yes")
                assert r.returncode == 2 and "isn't added" in r.stderr, r.stdout + r.stderr
                assert "demo" not in trust()
                t = Screen([os.path.join(work, "h9g-dev"), "ui", "-c", "packs"], work)
                until(t, r"packs\[\d+\]"); until(t, r"indexed"); t.send("g"); time.sleep(0.3)   # demo sorts first
                t.send("e"); until(t, r"isn't added yet: n adds it")
                t.send("n"); until(t, r"Review what you are trusting")
                time.sleep(0.5); t.send("y"); until(t, rf"pack demo trusted at {v1[:12]}")
                t.send("q"); until(t, r"hosts\["); t.quit_ui(); assert t.wait() == 0
                e = trust()["demo"]
                assert e["commit"] == v1 and e["url"] == url, e
                r = run("packs", "rm", "demo", "--yes")
                assert r.returncode == 0, r.stdout + r.stderr
            finally:
                os.remove(conf)

        def move():
            """The live view offers once to move a checkout's files (local.env,
            the trust file, runtime overrides, packs/) to the config and data
            folders; afterwards h9g reads them there."""
            os.environ.pop("H9G_NO_MIGRATE")
            try:
                cfg_dir = os.path.join(os.environ["XDG_CONFIG_HOME"], "h9g")
                data_dir = os.path.join(os.environ["XDG_DATA_HOME"], "h9g")
                t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
                until(t, r"Move your files"); until(t, r"config/local\.env")
                t.send("y"); until(t, r"moved \d+:")
                until(t, r"mybox")                                               # its hosts, from the new place
                t.quit_ui(); assert t.wait() == 0
                assert not os.path.exists(os.path.join(work, "config", "local.env"))
                assert open(os.path.join(cfg_dir, "local.env")).read().startswith("MYBOX_HOST=")
                assert oct(os.stat(os.path.join(cfg_dir, "local.env")).st_mode)[-3:] == "600"
                assert os.path.isfile(os.path.join(cfg_dir, "trusted-packs.json"))
                assert not os.path.exists(packs_dir) and os.path.isdir(os.path.join(data_dir, "packs"))
                r = run("packs")
                assert r.returncode == 0 and "changed" not in r.stdout and "untrusted" not in r.stdout, r.stdout
                t = Screen([os.path.join(work, "h9g-dev"), "ui"], work)
                until(t, r"hosts\["); time.sleep(1)
                assert b"Move your files" not in t.buf, "asked again"
                t.quit_ui(); assert t.wait() == 0
            finally:
                os.environ["H9G_NO_MIGRATE"] = "1"

        check("refused", refused)
        check("add", add)
        check("switch", switch)
        check("other_url", other_url)
        check("local_changes", local_changes)
        check("disable", disable)
        check("changed", changed)
        check("missing", missing)
        check("remove", remove)
        check("ui", ui)
        check("defaults", defaults)
        check("index", index)
        check("move", move)                     # last: the copy's files move out of it
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("PACKS-OK" if ok else "PACKS-FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
