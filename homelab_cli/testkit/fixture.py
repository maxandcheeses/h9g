"""A pack's fixture (tests/fixtures/NAME.json): what to run, what the fake
host's tools answer, and what must come out.

    {
      "description": "rebooting a running VM",
      "platform": "proxmox",                      # the fake host's platform
      "settings": {"PVE_VM_SSH_USER": "admin"},   # more config (placeholders only)
      "needs": ["docker"],                        # other packs, beside this one
      "run": ["vm/101", "reboot", "--yes"],       # the engine's words after the host
      "playbook": "proxmox:guests",               # or: run this playbook by id (a hidden one),
                                                  #   with run as its arguments (--action list)
      "tools": {                                  # canned replies, first match wins
        "qm": [{"args": "status 101", "stdout": "status: running\\n"},
               {"args": "reboot 101"}],
        "pct": [{"args": "exec 105 -- *", "exec": true}]   # run what follows --
      },
      "expect": {
        "exit": 0,
        "rows": [["vm", "101", "running"]],        # ::h9g row lines, whole
        "rows_contain": [["vm", "101"]],           # rows starting with these cells
        "kv": {"host": "pve"}, "results": {"vmid": "101"},
        "plan": ["qm reboot 101"], "plan_contain": ["qm reboot"],
        "stdout": ["is now running"], "stderr": [],   # substrings
        "calls": ["qm status 101", "qm reboot 101"],  # every tool call, in order
        "calls_contain": ["qm reboot 101"], "no_calls": ["qm stop *"],  # globs
        "api_calls": ["GET /api2/json/version"],   # every API call, in order ("METHOD PATH[ BODY]")
        "api_calls_contain": ["POST */status/start*"], "no_api_calls": ["POST *"]   # globs
      },
      "api": [                                    # the host's API (STANDARD.md §16): canned answers,
        {"method": "GET", "path": "/api2/json/version",   # first match wins; path: a glob (with ?query)
         "status": 200, "body": {"data": {"version": "8.2"}}}
      ]
    }

`args` is a glob (fnmatch) over the tool's arguments joined by spaces. A
call nothing matches fails the fixture (exit 127, and it is reported).

With `api`, the fake host has an API connection (KIT_API_URL, plain http on
127.0.0.1, a token file): actions whose `uses` name api run over it. A
request without the kit's token is answered 401; one no reply matches,
501, and it fails the fixture. Without `api` the host has none (ssh only).
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List

KEYS = {"description", "platform", "settings", "needs", "run", "playbook", "tools", "expect", "api"}
EXPECT_KEYS = {"exit", "rows", "rows_contain", "kv", "results", "plan", "plan_contain", "stdout", "stderr",
               "calls", "calls_contain", "no_calls", "api_calls", "api_calls_contain", "no_api_calls"}
API_KEYS = {"method", "path", "status", "body"}
METHODS = ("GET", "POST", "PUT", "DELETE")
REPLY_KEYS = {"args", "stdout", "stderr", "exit", "exec"}
TOOL_RE = re.compile(r"^[a-z][a-z0-9_.-]*$")
SETTING_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
OWN_TOOLS = {"ssh"}                       # the kit's own stand-in


class FixtureError(Exception):
    pass


@dataclass
class Fixture:
    name: str
    path: str
    platform: str
    run: List[str]
    description: str = ""
    playbook: str = ""
    settings: Dict[str, str] = field(default_factory=dict)
    needs: List[str] = field(default_factory=list)
    tools: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    expect: Dict[str, Any] = field(default_factory=dict)
    api: List[Dict[str, Any]] = field(default_factory=list)


def _strs(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def check(data, platforms=None) -> List[str]:
    """What is wrong with a fixture's JSON (empty: nothing). platforms: the
    platform names h9g knows (None: not checked)."""
    p: List[str] = []
    if not isinstance(data, dict):
        return ["a fixture is a JSON object"]
    for k in sorted(set(data) - KEYS):
        p.append(f"{k}: unknown key")
    plat = data.get("platform")
    if not isinstance(plat, str) or not plat:
        p.append("platform: required (proxmox, unraid, docker, haos, linux)")
    elif platforms is not None and plat not in platforms:
        p.append(f"platform: '{plat}' isn't one h9g knows ({', '.join(sorted(platforms))})")
    run = data.get("run")
    if not _strs(run) or not run:
        p.append("run: required, the engine's words after the host (a list of strings)")
    if "playbook" in data and not (isinstance(data["playbook"], str)
                                   and re.match(r"^([a-z][a-z0-9_-]*:)?[a-z][a-z0-9_-]*(/[a-z][a-z0-9_-]*)?$",
                                                data["playbook"])):
        p.append("playbook: a playbook id (proxmox:guests)")
    settings = data.get("settings", {})
    if not isinstance(settings, dict) or not all(isinstance(k, str) and SETTING_RE.match(k) and isinstance(v, str)
                                                  for k, v in settings.items()):
        p.append("settings: an object of SETTING: \"value\"")
    elif any(k.endswith("_HOST") or k.startswith(("TARGET_", "H9G_", "HOMELAB_")) for k in settings):
        p.append("settings: the kit sets the host and h9g's own keys (no *_HOST, TARGET_*, H9G_*, HOMELAB_*)")
    needs = data.get("needs", [])
    if not _strs(needs) or not all(NAME_RE.match(n) for n in needs):
        p.append("needs: a list of pack names")
    tools = data.get("tools", {})
    if not isinstance(tools, dict):
        p.append("tools: an object of tool name: [replies]")
        tools = {}
    for name, replies in tools.items():
        at = f"tools.{name}"
        if not TOOL_RE.match(name) or name in OWN_TOOLS:
            p.append(f"{at}: a command name (not {', '.join(sorted(OWN_TOOLS))}: the kit's own)")
        if not isinstance(replies, list) or not replies:
            p.append(f"{at}: a list of replies")
            continue
        for i, r in enumerate(replies):
            if not isinstance(r, dict):
                p.append(f"{at}[{i}]: an object")
                continue
            for k in sorted(set(r) - REPLY_KEYS):
                p.append(f"{at}[{i}].{k}: unknown key")
            if not isinstance(r.get("args"), str):
                p.append(f"{at}[{i}].args: required, a glob over its arguments")
            for k in ("stdout", "stderr"):
                if k in r and not isinstance(r[k], str):
                    p.append(f"{at}[{i}].{k}: a string")
            if "exit" in r and (not isinstance(r["exit"], int) or isinstance(r["exit"], bool) or not 0 <= r["exit"] < 256):
                p.append(f"{at}[{i}].exit: 0-255")
            if "exec" in r and not isinstance(r["exec"], bool):
                p.append(f"{at}[{i}].exec: true or false")
    api = data.get("api", [])
    if not isinstance(api, list):
        p.append("api: a list of canned answers")
        api = []
    for i, r in enumerate(api):
        at = f"api[{i}]"
        if not isinstance(r, dict):
            p.append(f"{at}: an object")
            continue
        for k in sorted(set(r) - API_KEYS):
            p.append(f"{at}.{k}: unknown key")
        if r.get("method") not in METHODS:
            p.append(f"{at}.method: one of {', '.join(METHODS)}")
        if not isinstance(r.get("path"), str) or not r["path"].startswith(("/", "*")):
            p.append(f"{at}.path: required, a glob over the path (and ?query), starting with /")
        st = r.get("status", 200)
        if not isinstance(st, int) or isinstance(st, bool) or not 100 <= st < 600:
            p.append(f"{at}.status: an HTTP status")
    if any(k.startswith("KIT_API_") for k in settings if isinstance(settings, dict)):
        p.append("settings: the kit sets KIT_API_* itself (with \"api\")")
    exp = data.get("expect")
    if not isinstance(exp, dict) or not exp:
        p.append("expect: required, what must come out (exit, rows, plan, stdout, calls...)")
        exp = {}
    for k in sorted(set(exp) - EXPECT_KEYS):
        p.append(f"expect.{k}: unknown key")
    if "exit" in exp and (not isinstance(exp["exit"], int) or isinstance(exp["exit"], bool)):
        p.append("expect.exit: a number")
    for k in ("rows", "rows_contain"):
        if k in exp and not (isinstance(exp[k], list) and all(_strs(r) for r in exp[k])):
            p.append(f"expect.{k}: a list of rows (lists of strings)")
    for k in ("kv", "results"):
        if k in exp and not (isinstance(exp[k], dict) and all(isinstance(v, str) for v in exp[k].values())):
            p.append(f"expect.{k}: an object of strings")
    for k in ("plan", "plan_contain", "stdout", "stderr", "calls", "calls_contain", "no_calls",
              "api_calls", "api_calls_contain", "no_api_calls"):
        if k in exp and not _strs(exp[k]):
            p.append(f"expect.{k}: a list of strings")
    return p


def load(path: str, platforms=None) -> Fixture:
    """A fixture file, checked; FixtureError says what is wrong."""
    import os
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise FixtureError(f"{path}: not JSON ({exc})")
    problems = check(data, platforms)
    if problems:
        raise FixtureError(f"{path}: " + "; ".join(problems))
    return Fixture(name=os.path.splitext(os.path.basename(path))[0], path=path, platform=data["platform"],
                   run=list(data["run"]), description=data.get("description", ""), playbook=data.get("playbook", ""),
                   settings=dict(data.get("settings", {})), needs=list(data.get("needs", [])),
                   tools={k: list(v) for k, v in data.get("tools", {}).items()}, expect=dict(data["expect"]),
                   api=list(data.get("api", [])))
