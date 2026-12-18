"""Load KEY=VALUE settings: the variables scripts get.

Order (later wins): the code's config/defaults.env, your local.env
(~/.config/h9g/local.env, or a checkout's config/local.env until it is
moved: paths.user_file), then the shell
environment, but only for keys the files define. Scripts never inherit the
whole host environment (the runtime adds a small base set). HOMELAB_* vars
from the shell (e.g. HOMELAB_ASSUME_YES) are passed through too.
"""

import os
from typing import Dict, List

from . import paths

CONFIG_FILES = ("defaults.env", "local.env")


def parse_env_file(path: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export "):]
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            elif " #" in value:
                value = value.split(" #", 1)[0].rstrip()
            values[key] = value
    return values


def files(root: str) -> List[str]:
    """defaults.env, then your local.env: later wins."""
    return [os.path.join(root, "config", "defaults.env"), paths.user_file(root, "local.env")]


def settings(root: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for path in files(root):
        if os.path.isfile(path):
            values.update(parse_env_file(path))
    for key in list(values):
        if key in os.environ:
            values[key] = os.environ[key]
    for key, value in os.environ.items():
        if key.startswith("HOMELAB_") and key not in ("HOMELAB_ROOT", "HOMELAB_LIB"):
            values[key] = value
    return values
