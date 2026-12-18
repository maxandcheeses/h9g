#!/usr/bin/env python3
"""paths.py: where your files are read and written (no host, no repo writes).

A fresh setup uses the config folder; a checkout's not-yet-moved
config/local.env is used where it is; once the new one exists it wins.
H9G_HOME puts every folder under one directory."""

import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from homelab_cli import config, paths  # noqa: E402


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="homelab-paths-")
    try:
        for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "H9G_CONFIG_DIR"):
            os.environ.pop(var, None)
        os.environ["H9G_HOME"] = home = os.path.join(tmp, "home")
        root = os.path.join(tmp, "repo")
        os.makedirs(os.path.join(root, "config"))
        for kind, fn in (("config", paths.config_dir), ("data", paths.data_dir), ("state", paths.state_dir),
                         ("cache", paths.cache_dir)):
            assert fn() == os.path.join(home, kind), (kind, fn())
        new = os.path.join(home, "config", "local.env")
        old = os.path.join(root, "config", "local.env")
        assert paths.user_file(root, "local.env") == new          # fresh: never into the code
        with open(old, "w") as fh:
            fh.write("A_HOST=old\n")
        assert paths.user_file(root, "local.env") == old          # a checkout's, until moved
        assert [f.legacy for f in paths.legacy_files(root)] == [old]
        assert config.settings(root)["A_HOST"] == "old"
        os.makedirs(os.path.dirname(new))
        with open(new, "w") as fh:
            fh.write("A_HOST=new\n")
        assert paths.user_file(root, "local.env") == new and not paths.legacy_files(root)
        assert config.settings(root)["A_HOST"] == "new"
        assert paths.user_file(root, "packs") == os.path.join(home, "data", "packs")
        os.environ["H9G_CONFIG_DIR"] = os.path.join(tmp, "cfg")
        assert paths.config_dir() == os.path.join(tmp, "cfg")
        os.environ["H9G_CONFIG_DIR"] = "relative"                 # ignored, like a relative XDG path
        assert paths.config_dir() == os.path.join(home, "config")
        assert paths.shown(old, root) == os.path.join("config", "local.env")
        os.environ.pop("H9G_CONFIG_DIR")
        # Moving: a checkout's packs/ and runtime file go; a local.env already in the new place stays.
        os.makedirs(os.path.join(root, "packs", "p1"))
        with open(os.path.join(root, "config", "runtime.local.json"), "w") as fh:
            fh.write("{}\n")
        files = paths.legacy_files(root)
        assert sorted(f.name for f in files) == ["packs", "runtime overrides"], files
        done = paths.move_legacy(paths._files(root).values())
        assert len(done) == 2 and os.path.isdir(os.path.join(home, "data", "packs", "p1")), done
        assert os.path.exists(old) and open(new).read() == "A_HOST=new\n"        # never overwritten
        assert oct(os.stat(os.path.join(home, "config", "runtime.json")).st_mode)[-3:] == "600"
        assert not paths.legacy_files(root)
        print("PATHS-OK")
        return 0
    except AssertionError as exc:
        import traceback
        traceback.print_exc()
        print(f"PATHS-FAILED {exc}")
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
