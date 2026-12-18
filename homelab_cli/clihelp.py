"""Help made from a v3 manifest: `h9g <host> <playbook> help` and
`... <action> --help`. Nothing here runs a playbook or touches a host."""

from typing import List

from .discovery import Script


def _input_line(inp) -> str:
    if inp.type == "bool":
        flag = f"{inp.flag} / --no-{inp.name}"
    elif inp.type == "list":
        flag = f"{inp.flag} {inp.placeholder()}..."
    else:
        flag = f"{inp.flag} {inp.placeholder()}"
    notes = []
    if inp.required:
        notes.append("required")
    if inp.default_setting:
        notes.append(f"default: setting {inp.default_setting}")
    elif inp.default not in (None, "", []):
        notes.append(f"default: {inp.default}")
    if inp.type == "ref":
        notes.append(f"a {inp.of}")
    if inp.pattern:
        notes.append(f"matches {inp.pattern}")
    text = inp.help or inp.title
    return f"  {flag:<28} {text}" + (f" ({'; '.join(notes)})" if notes else "")


def action_help(script: Script, host_name: str = "<host>") -> str:
    """One action: what it does, its inputs as flags, whether it changes
    anything, and what it gets (settings, mounts)."""
    a = script.v3
    book = script.group or script.id.split("/")[0]
    target = f" {a.on}/ID" if a.on and a.on != "host" else ""
    flags = " ".join(f"[{i.flag}]" if i.type == "bool" else f"[{i.flag} {i.placeholder()}]"
                     for i in a.inputs)
    lines = [f"h9g {host_name}{target} {book} {a.name}" + (f" {flags}" if flags else "")
             + (" [--yes]" if a.changes else ""), "", script.description]
    if a.inputs:
        lines += ["", "Inputs:"] + [_input_line(i) for i in a.inputs]
    lines.append("")
    if a.changes:
        lines.append("Changes things: it shows its plan (the exact commands) and asks first; --yes skips the "
                     "question (unattended runs need it).")
    else:
        lines.append("Read-only.")
    if a.terminal:
        lines.append("Needs a terminal.")
    if a.watch:
        lines.append(f"A watch: every {a.watch}.")
    if script.pack is not None or a.settings or a.mounts:
        lines.append(f"Gets: {', '.join(a.settings) or 'no settings'}"
                     + (f"; mounts: {', '.join(a.mounts)}" if a.mounts else ""))
    lines.append(f"Id: {script.id}")
    return "\n".join(lines)


def playbook_help(group: Script, host_name: str = "<host>", name: str = "") -> str:
    """A v3 playbook: its actions (those the access rules allow), what each
    acts on, read-only or changes, its resources, and what a pack's gets
    (settings, mounts)."""
    m = group.v3
    name = name or m.name
    lines = [f"h9g {host_name} {name} [action] [--input VALUE]...   {m.description}", ""]
    acts = group.allowed_actions()                         # type: ignore[attr-defined]
    for an, s in acts.items():
        a = s.v3
        marks: List[str] = []
        if an == m.default:
            marks.append("default")
        if a.on and a.on != "host":
            marks.append(f"on a {a.on}")
        if a.key:
            marks.append(f"key {a.key}")
        lines.append(f"  {an:<14} {s.description}" + ("   [changes]" if a.changes else "")
                     + (f" ({', '.join(marks)})" if marks else ""))
        more = [x for x in s.settings if x not in m.settings] if group.pack is not None else []
        more_m = [x for x in s.mounts if x not in m.mounts] if group.pack is not None else []
        if more or more_m:                                 # a pack's action granted more than the playbook
            lines.append(f"  {'':<14}   also gets: {', '.join(more) or 'no more settings'}"
                         + (f"; mounts: {', '.join(more_m)}" if more_m else ""))
    if group.pack is not None:                             # what a pack's playbook gets (§13)
        lines += ["", f"gets: {', '.join(m.settings) or 'no settings'}"
                  + (f"; mounts: {', '.join(m.mounts)}" if m.mounts else "")]
    for r in m.resources.values():
        lines += ["", f"{r.title}: {', '.join(r.columns)} (listed by {r.list}"
                  + (f", described by {r.describe}" if r.describe else "") + ")"]
    hidden = len(m.actions) - len(acts)
    lines += ["", f"h9g {host_name} {name} <action> --help   shows an action's inputs"]
    if hidden:
        lines.append(f"({hidden} action(s) hidden by config/access.local.json)")
    return "\n".join(lines)
