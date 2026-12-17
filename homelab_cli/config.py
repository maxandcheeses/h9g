"""Load KEY=VALUE settings from config/*.env: the variables scripts get.

Order (later wins): config/defaults.env, config/local.env, then the shell
environment, but only for keys the files define. Scripts never inherit the
whole host environment (the runtime adds a small base set). HOMELAB_* vars
from the shell (e.g. HOMELAB_ASSUME_YES) are passed through too.
"""

import os
from typing import Dict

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


def settings(root: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for name in CONFIG_FILES:
        path = os.path.join(root, "config", name)
        if os.path.isfile(path):
            values.update(parse_env_file(path))
    for key in list(values):
        if key in os.environ:
            values[key] = os.environ[key]
    for key, value in os.environ.items():
        if key.startswith("HOMELAB_") and key not in ("HOMELAB_ROOT", "HOMELAB_LIB"):
            values[key] = value
    return values
