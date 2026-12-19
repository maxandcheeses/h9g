# The h9g standard

Version 1, with v3 playbooks (§15) arriving alongside. This is the contract that playbooks, platforms and packs follow,
so a command reads the same on every host and new pieces fit without changes
to the CLI. `python3 -m homelab_cli.lint` checks the parts that can be checked statically
(see [Checking](#14-checking)).

The words MUST, MUST NOT, SHOULD and MAY are used as in RFC 2119. Sections
marked **Draft** describe things that aren't built yet. They fix the shape
in advance, so the first implementation and every later one agree, and they
may change until a playbook implements them.

Where a rule is implemented in code, the file is named next to it: if the
code and this document disagree, that is a bug in one of them.

## 1. Terms

| Term | Meaning |
| --- | --- |
| **host** | A machine you manage, defined by a `*_HOST` setting (`PVE_HA_HOST` is host `pve-ha`). Say "host", never "node", in names, docs and output. |
| **platform** | What runs on a host: `proxmox`, `unraid`, `haos`, `linux` (`hosts.PLATFORMS`). It picks the host's page. |
| **page** | A folder of playbooks, under `playbooks/` or a pack's playbooks folder: a platform's (`hosts.PAGE[platform]`), or `linux/` for every host. |
| **playbook** | An executable file on a page, or in a group on a page. The core's are under `playbooks/`; a pack's id is `<pack>:<page>/<name>`. Each playbook does one thing. |
| **group** | A folder on a page whose playbooks are the **actions** of one command (`images/` with `list.sh`, `pull.sh`...): §2.1. |
| **pack** | A git repository of playbooks, cloned into your packs folder (never part of h9g's repo), trusted at one commit (§13, [PACKS.md](PACKS.md)). The platforms' playbooks come as packs: `proxmox`, `unraid`, `docker`, `home-assistant`. |
| **command** | The word after the host: a built-in or a playbook. |
| **verb** | The word after a command that picks what it does: a group's action (`debug dmesg`), or a word the playbook parses (`@args`). |
| **guest** | A VM or container on a host. Its **guest kind** is `ct`, `vm` or `docker`. |
| **kind** | A playbook's role (`@kind:`), which fixes what it must provide (§6). |

## 2. Command grammar

`h9g` is a launcher, like k9s: `h9g [-c VIEW] [--readonly] [--headless]
[--logoless] [-r SECONDS]` opens the live view, `h9g version` and `h9g info`
print; it takes nothing else (`homelab_cli/__init__.py`). `-c` goes where
`:` would; `--readonly` offers and runs only read-only actions (the engine
refuses the rest) and refuses host and pack changes. New features go in
the live view, never on the command line.

The grammar below is the **engine's** (`route.py`): how the live view names
a run, and how the tests drive it (`python3 -m homelab_cli.engine`, never
part of `h9g`):

```
[platform] <host> <command> [args]
```

- The **command** is a built-in (`info`, `logs`, `guests`, `help`: `route.HOST_BUILTINS`; and `--`), a playbook, or, on a host with guests, a **guest**: `h9g <host> <kind>/<name> [verb] [flags]` (§7.1). A word with a `/`, or on Proxmox all digits (a VMID), is always a guest; any other word is only ever a command. Command names (file stems and `@aliases`) match `^[a-z][a-z0-9_-]*$` (lint `bad-name`), so the two never clash. A bare word that isn't a command but names a guest is an error that spells the guest form; it is never run as the guest. Playbooks are looked up on the host's pages in order (its platform's page, then extra pages, then `linux/`), in the core and in every usable pack, by file name (`shell.sh` is `shell`), group folder (`debug/` is `debug`) or by `@aliases:`. A platform page therefore only adds or overrides. On one page the core comes before packs and packs come in name order; a pack playbook that loses a name to another is `<pack>:<name>`, and every pack playbook also answers to `<pack>:<name>`. `shell` and `command` only ever come from the core's `linux/` (`route.CORE_ONLY`). `@hidden` playbooks are never commands.
- Everything after the command belongs to the playbook and is passed unchanged. A playbook with `@args:` parses its own words. For a group (§2.1) the first word picks the action, and the rest goes to it.
- `h9g <host> -- COMMAND` runs `playbooks/linux/command.sh`.
- Host commands and the live view MUST NOT ssh from Python: they run a playbook (the core's or a pack's) with `TARGET_*` settings (`route.py`). New remote behaviour goes in a playbook.
- Pack playbooks are host commands like the core's, and run as packs (§13): checked again before every run, sandboxed, with only the settings and mounts their own header asks for, within the manifest.
- A playbook `config/access.local.json` denies (§13.1) isn't a command: `help` leaves it out (and says how many it hid), and naming it says why it won't run.
- The CLI exits 2 for a usage error (unknown host, command or option: `route.RouteError`, argparse) and 1 when something fails along the way.
- The CLI's only guest grammar is §7.1: a guest id, then one of the guest verbs, which `route.run_guest_action` maps onto the hidden `guests` playbook. Other verbs belong to playbooks: `help` reads `@args`, `@aliases` and `@guests`.

### 2.1 Groups

A command that can do several related things is a **group**: a folder on a
page with one playbook per action. Each action is its own playbook, so it
has its own flags, form, grants (§13) and access rule (§13.1).

```
packs/docker/playbooks/docker/images/
  _group          the group's header: @name, @description, @kind, @default, @tags, @hidden, @aliases
  _lib.sh         code its actions share (sourced; never runs)
  list.sh         an action: docker:docker/images/list
  pull.sh         another
```

- **Grammar.** `h9g <host> <group> [action] [args]`. The first word, if it names an action, picks it; `--action ID` does too (the live view, recipes and the guest verbs use that); `--list` alone picks a `list` action. Otherwise the group's `@default` runs, which MUST be read-only (lint `group-default`). A first word that is neither an action nor a word the default's `@args` takes is a usage error naming the actions. `h9g <host> <group> help` lists the actions, each with what it changes and, for a pack's, the settings and mounts it gets (`route.group_help`). `discovery.pick_action` is the one place this is decided, and the runner applies it, so every way of starting a group agrees.
- **One level.** Playbooks are at most one folder below a page: `<page>/<name>` or `<page>/<group>/<action>` (lint `deep-folder`; discovery skips deeper ones).
- **`_group`** is required (lint `group-default`) and holds only the header, in the same `@key:` lines as §3, and the help text below it. `@name`, `@description` and `@kind` are required; its `@kind` is every action's (an action MAY repeat it, never differ: lint `kind-mismatch`). `@hidden` and `@aliases` belong here, not on an action (lint `group-key`).
- **Actions** are ordinary playbooks (§3): each has its own `@name`, `@description`, `@flags`, `@asks`, `@order`, and `--help`. An action is **read-only** when `--yes` isn't in its `@flags`; one that changes things confirms first and takes `--yes` (§5).
- **`_lib.sh`** holds what the actions share: sourcing `lib/`, the flag loop, the connection. Each action sets `ACTION`, sources it (`source "$(dirname "$0")/_lib.sh"`), then does its one thing. A shared flag loop accepts only the flags the running action's own `@flags` lists: `flag_ok "$1" || usage_error ...` (`lib/common.sh`).
- **Reserved groups.** `debug` and `guests` are groups (§6). A single playbook can't use a group's kind (`debug`, `guests`, `actions`, `stack`, `create`; lint `needs-group`).

## 3. Playbook file

- **Location and id.** A playbook lives at `playbooks/<page>/<name>`, or in a group at `playbooks/<page>/<group>/<action>` (§2.1). Its id is the path without the extension (`proxmox/ct`, `linux/debug/dmesg`). Files and folders starting with `_` or `.` are never playbooks (`discovery.py`).
- It MUST be executable and MUST start with a `#!` line. Shell playbooks are bash 3.2 compatible.
- **Header.** `@key: value` comment lines (`#`, `//` or `--`) in the first 40 lines:

| Key | Value | Meaning |
| --- | --- | --- |
| `name` | text, **required** | its label in `help` and the live view's playbooks |
| `description` | text, **required** | one line next to the label |
| `kind` | one of §6, SHOULD be set | the playbook's role; a playbook with a reserved file name MUST use the matching kind |
| `flags` | `[--flag VALUE] ...` | every flag, shown by `info` and the live view's describe; the live view's forms are built from them. `[--flag VALUE]...` (three dots after the bracket) is a list flag, given once per item; the items given replace the whole list, and a single empty value (`--flag ''`) empties it (§7.8). Edit fields take an empty value to clear a setting (`need_arg` instead of `need_value`) |
| `usage` | text | an argument hint: the live view then leaves the screen to ask for raw arguments. SHOULD NOT be used together with `flags` |
| `args` | `[word\|word\|WORD] [WORD] <WORD...>` | positional words after `h9g <host> <name>`. Lowercase words are shown by `help`; `VMID`, `NAME` and `GUEST` stand for guest ids |
| `aliases` | comma-separated words | other names after a host |
| `guests` | `ct`, `vm`, `docker`, or several comma-separated | the guest kinds the playbook runs on. The live view's action menu offers the playbook for them. The playbook MUST take the guest as `--vmid ID` (Proxmox) or `--guest NAME` (other platforms), the flags the `guests` group uses (`route.guest_args`) |
| `order` | integer (default 100) | position on its page, lower first |
| `interrupt` | `passthrough` | Ctrl-C goes to the playbook as a keystroke (interactive shells). Core only |
| `hidden` | `true` or `false` (default) | a backend playbook: it runs by id (the live view, host commands) but `help` and the live view's action menu don't show it. `guests` playbooks MUST be hidden |
| `tags` | comma-separated words | extra words the live view's `/` filter matches on playbooks |
| `asks` | `flag:new flag ...` | the flags its form asks, in order, for the live view's popups (§5.1). `:new` marks a name that is typed rather than picked. Present but empty: it asks nothing. Absent: every `@flags` flag the live view doesn't fill itself |
| `terminal` | `true` or `false` (default) | it needs the terminal (an editor, an interactive shell): the live view leaves the screen for it (§5.1) |
| `results` | comma-separated keys | what the playbook reports with `result KEY VALUE` (§7.9), for a recipe's later steps; lint `bad-results` checks the keys and that the playbook reports something |
| `secrets` | comma-separated flag names | flags whose values are secrets (a token): the live view shows their field as dots, and the "It will run" line shows `••••••`. The value is still passed as it is. Each MUST be in `@flags` (lint `bad-asks`). The playbook itself never prints one (§7.2.2) |
| `values` | `true` or `false` (default) | an edit whose form in the live view starts from what is there now: the playbook MUST take `--values` (in `@flags`) and then print `value` rows instead of changing anything (§5.1, §9) |
| `settings` | space- or comma-separated setting names | in a pack, the manifest settings this playbook gets (§13); it gets no others. Lint `pack-grant` checks it names every one it (or its `_lib.sh`) reads, and only manifest ones |
| `mounts` | mount names (`ssh`, `kube`) | in a pack, the runtime mounts (`config/runtime.json` `mounts`, by `name`) this playbook gets, of those the config allows packs (`"packs": true`). None by default (§13) |
| `default` | an action's file name | in a group's `_group` only: the read-only action run when no action is named (§2.1) |

Other keys are kept, but lint warns about them,
because they are usually typos. A new key belongs in this table first.

- **Reserved names**: the files `shell` and `command`, and the groups `debug` and `guests`. Their kinds are in §6. `shell` and `command` are the core's alone (§2).

## 4. Runtime

- **Environment.** The keys of `config/defaults.env` then `config/local.env`, with the shell overriding only those keys. Also every `HOMELAB_*` variable from the shell, and always `HOMELAB_ROOT`, `HOMELAB_LIB` and `HOMELAB_SCRIPT_ID`. Packs get only the keys their manifest lists ([PACKS.md](PACKS.md)).
- **Working directory**: the repo root. The repo is read-only in container mode, so playbooks MUST NOT write to it. Changes to `config/` are made by the CLI (`hostedit.py`: `h9g hosts ...`, the live view's `n`/`e`/`X` and `,`).
- **Exit codes.** `0` success (including `--help`), `1` failure (`die`) or a change that was declined, `2` usage error (`usage_error`: an unknown flag or action, a flag without its value via `need_value`, a value that fails validation, or a question nobody can answer without a terminal), and `130` interrupted (the INT trap in `lib/common.sh`). Don't use `${1:?}` for flag values: bash exits 127 there.
- **Ctrl-C.** Shell playbooks MUST source `lib/common.sh` and keep its INT trap. Overriding it needs a reason written next to it (`# homelab-lint: allow int-trap (reason)`). The CLI kills a playbook 3 seconds after Ctrl-C anyway (`supervise.py`).

## 5. Interaction

- **Ask, don't assume.** Anything the playbook can't know for sure is asked, with the configured value as the default: `ask`, `choose`, `confirm`, `choose_ssh_target` (`lib/common.sh`). For a remote host, offer the configured host, a typed host or IP, or an ssh config alias.
- **One flag per question**, so every run can be unattended.
- **Without a terminal** (`is_interactive` false), prompts take their defaults, the default action MUST be read-only, and the playbook stops when a question has no default.
- **State changes** ask first (`confirm`, default no). Only `--yes` (or `HOMELAB_ASSUME_YES=1`) skips that. The live view passes `--yes` only after the user picks Run, or Save on an edit's form (§5.1).
- **Prompts** use `choose` (a number or a name). A free-form `read` MUST NOT go straight into a remote command. The only exception is the `command` kind, whose whole job is to run the command given after `--`. Typed values that reach a remote command are checked against a strict pattern first (`dbg_valid_unit`, `hosts.GUEST_RE`).
- **`-h` / `--help`** prints help and exits 0 without contacting a host. Shell playbooks print the comment block after their header with `show_help "$0"` (`lib/common.sh`); guest-verb and tool playbooks use `gc_help`.
- **Several actions** are a group (§2.1): one playbook per action, a read-only `@default`. Don't build a menu or a dispatcher inside one playbook.

### 5.1 In the live view

The live view runs a playbook in popups and never leaves the screen to do it
(`homelab_cli/playform.py`). It needs nothing beyond the rules above, and
works from each playbook's `@flags`, `@asks`, `@values` and `@terminal`.
The action menu (`a`, `homelab_cli/uimenu.py`) lists every action as its
own row: a single playbook is one, a group gives one row per action that
`config/access.local.json` allows (§13.1), its `@default` first, so there is
no action list to pick from first. Each row shows `read-only` (no `--yes` in
`@flags`) or `changes`, and `d` there describes the playbook from its header
alone (never running it):

1. **Action.** Picked in the action menu (or by a key that maps to one, like `n` on a Docker view). An action that names the row's kind in its first name question (`--network` on a network) gets the selected row's name.
2. **Questions.** The action's `@asks` flags (without `@asks`, every `@flags`
   flag except the target, `--action`, `--list` and `--yes`):
   - `--flag a|b` is a choice, with "(default)" sending nothing;
   - `--flag` alone is yes/no;
   - `--flag VALUE` is typed, except that the action's first name question
     is picked from the playbook's own `--list` rows (§9, column 2), and
     `--guest`, `--vmid` and `--container` are picked from the host's guests.
     Picked names open as a list (Enter; `/` filters).
     A `:new` name is always typed.
   - a list flag (`[--publish SPEC]...`) is a list field. Enter opens its
     items in a popup (`uiform.ListEdit`): `n` adds, Enter edits, `X`
     removes, Esc is done; each item is checked by the playbook when it runs,
     like any other answer. For an action in `@values` the live view sends every field
     and every item (an emptied list as one empty value), so what the form
     shows is what the playbook gets. A form taller than the screen scrolls.
   - An action in `@values` (an edit) fills the form from what is there now:
     The live view runs it with `<the name> --values` (read-only) and starts each
     field at its `value` row; `note` rows show above the form. When it
     prints `field` rows, the form asks only those, in that order (a compose
     container has no networks field, a VM no ports), plus the `option`
     rows' flags. A choice whose current value is one of its options loses
     its "(default)" entry. A name that
     is picked (the guest, when it isn't the row the key was pressed on) is
     asked first, on its own. The action itself changes only what differs
     from what is there, and when nothing does it says so and exits 0.
3. **Run.** Playbooks without `--yes` in `@flags` (read-only, like
   debug, and every group's `@default`) and anything with
   `--follow` or `--mode follow` run as they are, without a terminal, their
   output in a pane. Any other action shows the command under "It will run:"
   with Run/Cancel, Cancel focused, and only Run (or `y`) runs it with
   `--yes`, its output streamed into a pane. An action in `@values` runs with
   `--yes` on Save: the playbook prints its plan and the result in the pane.
   Errors (a usage error or a refusal) show in that pane.

4. **Recipe** (a v3 action with `recipe`, §7.9): a row of the action menu
   like any action. Its plan is its list of steps, in the same Run/Cancel;
   Run runs the steps in one pane, each with its own plan in the output.

So a state change MUST print its plan before it runs (§7.7), and MUST NOT
need a terminal once its flags are given.
Actions that do need one (an `$EDITOR`) say `@terminal: true`. Only
those, the `shell` and `command` kinds, and a playbook that takes raw
arguments (`@usage` without `@flags`) leave the screen; every other
playbook, a group's action or not, asks in popups (`Spec.runs_inside`). The guest power verbs
(§7.1) take the same y/n → Run path through the `guests` group. `e` edits the
selected row on every table (§7.8): on a guest it is the `edit` guest verb
(`guests/edit`, any kind), on networks, volumes, images and
stacks that playbook's `edit`, on hosts `hosts edit`. `:<host> <guest> edit`
does the same.

## 6. Playbook kinds

| `@kind` | Reserved names | MUST |
| --- | --- | --- |
| `shell` | `shell` | `@interrupt: passthrough`; open a login shell with `ssh_shell` |
| `command` | `command` | `@hidden: true`, `@interrupt: passthrough`; run exactly the command after `--` (the `--` built-in), never ask for one (a session is `shell`) |
| `debug` | `debug` | a v3 playbook (§8, §15; or an old-format group, §2.1) whose actions stay read-only: no `--yes`, no restarts, writes, free-form commands, or anything that wakes sleeping disks (lint `debug-writes`). An `overview` action, which is the `@default` (lint `debug-default`). Fixes go in separate confirmed actions elsewhere |
| `guests` | a v3 playbook (§15) | hidden, with a resource that has `"guests": [kinds]`: the backend of the live view's guests table and the guest verbs (§7.1). An old-format `guests` group is never run (lint `guests-v3`) |
| `actions` | (none) | a group: several related actions with a read-only `@default` |
| `script` | (none) | anything else: the general rules only |
| `stack` | (none) | a group, §7.2: one action per stack verb, one of them with `--list` (§9) (lint `stack-flags`) |
| `create` | (none) | §7.6: a `ct` or `vm` action that changes something and a read-only default (`templates`); an old-format group also needs an action with `--list` (§9) (lint `create-flags`) |
| `snapshot`, `backup`, `update` | (none) | **Draft**: §7.3 to §7.5 |

## 7. Verb sets

A verb set is shared by every platform that has it: a new platform reuses it,
and doesn't invent synonyms.

### 7.1 Guest verbs

`h9g <host> <kind>/<name> start|shutdown|stop|reboot|reset|info|shell|logs|edit`,
and the live view's guest keys (`S D K R E`, describe, `s`, `l`). The kinds per platform
are `hosts.GUEST_KINDS` (Proxmox `ct`/`vm`, where a bare VMID also works;
Unraid `docker`/`vm`; Docker `docker`). A kind comes from a v3 resource with
`"guests"` (§15) when a playbook for the host declares one (Docker
containers: the docker pack's `containers`, on Docker hosts and Unraid;
Unraid VMs: the unraid pack's `vms`; Proxmox: the proxmox pack's `guests`).
The verb is its action of that name, on the row (`--h9g-target`, and the
kind as `H9G_ROW_KIND`); without a verb it runs `info`. A bare Proxmox VMID
has no kind: it goes to the source every kind of the host comes from, which
finds the kind itself. The name is a VMID on Proxmox and a name elsewhere.
`shutdown` and `reboot` take `--timeout` and `--force` where the source has
them. Listing is `h9g <host> guests`: every source's `list` rows; a `host`
kv line names the host itself, so a cluster's table shows its own guests.
A kind no source has (its pack missing or disabled) says which pack to add.

| Verb | Meaning | Changes state |
| --- | --- | --- |
| `start` | start it | yes |
| `shutdown` | clean shutdown, waiting `--timeout S`; on a timeout, ask whether to hard-stop | yes |
| `stop` | hard stop now | yes |
| `reboot` | clean reboot | yes |
| `reset` | hard stop, then start | yes |
| `info` | state and config | no |
| `shell` | a shell inside (container) or the serial console (VM) | no |
| `logs` | its log: `-f` follows, `--lines N` | no |
| `edit` | its settings, from what it has now (§7.8); `edit --raw` opens its definition in an editor, `edit --rollback` puts back the kept container | yes |

`stop` and `reset` are the hard versions of `shutdown` and `reboot`.
`--force` only means "hard-stop if a clean shutdown times out", never "skip
the question" (that is `--yes`). A kind may offer a subset (an Unraid VM has
no `logs` or `shell`).

| Verb | proxmox ct / vm | unraid docker / vm | docker host (Draft) | k3s (Draft) | truenas (Draft) |
| --- | --- | --- | --- | --- | --- |
| start | `pct/qm start` | `docker start` / `virsh start` | `docker start` | scale to the last replica count | `app.start` / `vm.start` |
| shutdown | `pct/qm shutdown` | `docker stop -t` / `virsh shutdown` | `docker stop -t` | scale to 0, wait | `app.stop` / `vm.stop` |
| stop | `pct/qm stop` | `docker kill` / `virsh destroy` | `docker kill` | delete pods `--grace-period=0` | `vm.poweroff` |
| reboot | `pct/qm reboot` | `docker restart` / `virsh reboot` | `docker restart` | `rollout restart` | `app.redeploy` / `vm.restart` |
| reset | stop + start | kill + start / `virsh reset` | kill + start | delete pods | poweroff + start |
| info | `config`, `pending` | `inspect` / `dumpxml` | `inspect` | `describe` | `app.get_instance` / `vm.get_instance` |
| shell | `pct enter` / `qm terminal` | `docker exec` / (none) | `docker exec` | `kubectl exec` | app shell / (none) |
| logs | journal | `docker logs` / (none) | `docker logs` | `kubectl logs` | app logs / (none) |
| edit | `pct/qm set`, `resize` | `docker update` or re-create / `virsh define` | `docker update` or re-create | (Draft) | (Draft) |

On k3s the guest is a deployment (kind `ct`). On TrueNAS, apps are kind `ct`
and VMs kind `vm`, through `midclt call`.

### 7.2 Stacks

`h9g <host> stack <verb> [STACK]`, a compose project on a host
(the `docker/stack/` group, on every Docker platform: one playbook per verb).

`list status plan pull up down restart logs edit new rollback`

- `list` is the `@default` and read-only. Stacks are the projects `docker compose ls -a` knows, plus directories under `<PREFIX>_STACKS_DIR` (for the host's setting: `UNRAID_HOST` → `UNRAID_STACKS_DIR`; `TARGET_KEY` names it) or `--dir` with a compose file that isn't up yet. Never guessed.
- `plan` is read-only: `docker compose config` must pass, then the images and what `up --dry-run` would do.
- **Override file.** A stack whose compose file has an override beside it (`docker-compose.yaml` → `docker-compose.override.yaml`, `compose.yml` → `compose.override.yml`) is planned, deployed and rolled back with both (`-f FILE -f OVERRIDE`), as plain `docker compose` would; every verb says so (`plan` names it).
- `up` shows the plan and confirms. After a successful `up` the deployed compose file, its override and `.env` are kept in `<stack dir>/.homelab/deployed`, and the ones deployed before move to `.homelab/previous`.
- `rollback` confirms, restores `.homelab/previous` (an override that wasn't deployed then is moved aside as `.homelab-bak`) and deploys it. Images named by tag resolve to what the tag points to now; pin digests for exact rollbacks.
- `edit` and `new` need a terminal. `edit` asks which file, the compose file or the stack's `.env` (`--file compose|env`; `.env` is checked with `docker compose --env-file`). The file is edited locally in `$VISUAL`/`$EDITOR` (vi when that isn't available), checked with `docker compose config` on the host, shown as a diff and confirmed before it is written (the old one kept as `.homelab-bak`). Then they offer `up`. `new` writes `<STACKS_DIR>/<NAME>/compose.yaml`.
- `pull` changes nothing that is running and needs no confirmation. `down` (volumes are kept) and `restart` confirm. `logs` takes `--lines N` and `--follow`.
- Every change shows the exact commands before it asks.

### 7.2.1 Docker resources

On Docker platforms (docker, and unraid, whose capabilities include `docker`: §7.10) the docker
pack has these playbooks. The first four are v3 (§15): a resource each, so
a table in the live view, with the read-only `list` as the default; `compose`
(Docker Compose projects: Docker calls a set of containers defined in one
compose file a project; `stacks` is its old name and an alias) runs in any
context with Docker, a Proxmox container included (§7.2.3). Each has a hidden `check` (§15), so
the live view offers it only where `docker` (`docker compose`) answers.
Which hosts get the pack at all is theirs to choose (§7.2.4):

| Playbook | Resource | Actions |
| --- | --- | --- |
| `networks` | `network` (NAME) | `list inspect create edit rm connect disconnect`, `values` (hidden: what `edit`'s form starts from) |
| `volumes` | `volume` (NAME) | `list inspect create edit rm prune values` |
| `images` | `image` (IMAGE; untagged: ID) | `list inspect pull edit rm prune values` (`prune --all`: every unused image, not only dangling ones; `edit`: its tags) |
| `compose` (aliases `stacks`, `stack`) | `project` (PROJECT) | `list status show plan up pull restart down logs edit new rollback` (§7.2) |
| `containers` (hidden) | `container` (ID), `"guests": ["docker"]`: the host's guests (§7.1, §15) | the guest verbs `info logs shell start shutdown stop reboot reset edit raw rollback update`, and `inspect compose`, `values` (hidden) |

- `rm` refuses what is in use and Docker's own networks; `prune` lists exactly what it would remove and removes those names, never `docker ... prune`.
- A container's `edit` (the guest verb, `h9g nas docker/plex edit`) changes every setting, in place where Docker can (name, restart policy, limits, networks) and by a re-create otherwise (§7.8); a compose container's change goes into its compose file and an Unraid template container's into its template. `raw` edits a compose container's file; `update` pulls its image (`--then-restart`: Unraid's `update_container` re-creates a template container on it). A container joins or leaves a network with `networks connect`/`disconnect`.
- The name comes after the verb (`h9g nas networks inspect lan`) or as its flag (`--network lan`).

### 7.2.2 Writing compose files

Playbooks that write a stack's files from a form, not an editor (so they
run in the live view's popups and in recipes): the docker pack's `compose`
actions `create`, and `tunnel`, `tunnel-add` and `tunnel-remove` on a stack
(v3, §15: the plan is shown, then applied).

1. **Made locally, checked on the host.** The docker pack's `lib/compose.py` (python3 3.9+, standard library, run locally) turns flags into YAML; every value is checked against a strict pattern first and a refusal exits 2 naming the `--flag`. The file is then checked with `docker compose config` on the host (a temporary file, removed after) before the plan is shown; nothing is written when that fails.
2. **Show, confirm, keep.** The plan prints the commands and the whole file; a file that is replaced is kept as `<file>.homelab-bak`. Nothing is deployed: `stack up` does that (and shows its own plan).
3. **Not someone else's file.** `compose create` refuses a project folder that already has a compose file unless `--replace`; `tunnel-add` refuses an override it didn't write (its first line names it) unless `--replace`, and `tunnel-remove` only moves aside one it wrote.
4. **Secrets** (rule 9 of §7.8). A token goes only into the stack's `.env` (written mode 600, through a mode-600 local copy that is removed), and the compose file refers to it (`${TUNNEL_TOKEN:?...}`). It is never printed, in the plan (`TUNNEL_TOKEN=••••••`), an error or a `result`, and it is a `secret` input (§15; an old-format playbook lists its flag in `@secrets`, §3). Leaving the flag out keeps the token already in `.env`. `status` says whether one is set, never what it is.
5. **Cloudflare Tunnel.** `tunnel-add` writes the stack's override with one service (`cloudflared`, `cloudflare/cloudflared:latest` by default; `--service`, `--image`) running `tunnel --no-autoupdate run` with `TUNNEL_TOKEN` from `.env`, `restart: unless-stopped`, and `depends_on` for each `--after SERVICE` (which must be services of the stack). It shares the stack's default network, so the tunnel's public hostnames point at `http://<service>:<port>`; those are set in the Cloudflare dashboard, not here.
6. **Results** for recipes: `compose create` reports `project`, `service`, `compose-file`; `tunnel-add` reports `project`, `tunnel-service`, `override-file`. A recipe can write a stack, add its tunnel and deploy it: `compose/create` with `--name web --image nginx:1.27`, then `compose/tunnel-add` on `{project}`, then `compose/up` on `{project}`.

### 7.2.3 Docker inside a Proxmox container

A running Proxmox container is a context (§7.10): the proxmox pack's `guests`
resource enters a `ct` with `pct exec ID --` and probes it for `docker`. One
with Docker (the proxmox pack's `ct-docker install`, a v3 playbook `for:
guest:ct`) so gets the docker pack's playbooks (`for: ["docker"]`): `h9g pve
ct/105 compose list`, `h9g pve ct/105 container/plex logs`. They are never
offered for the Proxmox host itself, which isn't `docker`.

1. **The connection.** The runner passes the context's prefix as `H9G_INNER`, which `lib/common.sh` takes as `SSH_INNER`: `ssh_run`, `ssh_script`, `ssh_pipe` and `ssh_shell` then run every remote command inside it, so a playbook needs nothing else. Messages name the place as `ct/ID on HOST` (`H9G_CONTEXT`).
2. **Stacks directory**: `<PREFIX>_CT_STACKS_DIR`, else `PVE_CT_STACKS_DIR` (default `/opt/stacks`), or `--dir`.
3. On the Proxmox host itself, without Docker, the docker playbooks aren't offered; run with a `docker` capability they say to enter a container.
4. Another Docker playbook joins by saying `for: ["docker"]` and connecting with `dk3_connect` (no `ssh` of its own).

### 7.2.4 A host's packs

A host gets the packs whose playbooks are `for` its capabilities (§7.10,
`hosts.CAPS`: Unraid is `unraid docker linux`) and, for its guests, those
`for: guest:<kind>` of their kinds. A host's own
`<PREFIX>_PACKS` setting (comma-separated pack names, `none` for none)
replaces that choice for the host itself: it gets exactly those packs, each
named pack's name becoming one of its capabilities (`PBS_PACKS=docker`: a Linux host
with Docker gets the docker pack; `UNRAID_PACKS=unraid`: an Unraid server
without it). Its guests keep theirs (Docker in Proxmox CTs). The core's
playbooks are always there. The live view's host form has a toggle per
usable pack (`e`/`n` on a host); choosing the platform's own packs removes
the setting.

A host that is a guest of another host says so in `<PREFIX>_GUEST_OF`
(`HOST:KIND/ID`: `HA_GUEST_OF=pve:vm/100`). A shell on that guest
(`route.shell_call`: the guest verb `shell`, the live view's `s`) runs the
host's own `shell` instead of the guest's (no serial console or
`pct enter`); everything else about the guest is unchanged. The host form's
"Guest of" field writes it.

### 7.3 Snapshots (**Draft**)

`h9g <host> snapshot <verb> [GUEST] [SNAPSHOT]`

`list create rollback delete`

- `create` asks for a name, defaulting to `homelab-YYYYMMDD-HHMM`, and confirms.
- `rollback` and `delete` confirm and say what is lost. `rollback` stops a running guest first, only after asking.
- Proxmox: `pct/qm snapshot|rollback|delsnapshot|listsnapshot`. TrueNAS: ZFS snapshots of the dataset. Unraid: not offered unless the VM disk is on a filesystem that supports it.

### 7.4 Backups (**Draft**)

`h9g <host> backup <verb> [GUEST]`

`list create restore`

- Proxmox: `vzdump` and `pvesm list --content backup`. `restore` to an existing id MUST ask, and offers a new id first.
- `create` asks for the storage (the configured default first) and the mode (`snapshot`, `suspend`, `stop`).

### 7.5 Host updates (**Draft**)

`h9g <host> update <verb>`

`check plan apply reboot`

- `check` is the default and read-only: pending updates, and whether a reboot is already needed.
- `plan` lists exactly what `apply` will run. `apply` confirms, runs it, and then reports whether a reboot is needed. `reboot` confirms separately: an update never reboots on its own.
- Per platform: apt, dnf or apk (linux by distribution); `apt dist-upgrade` with the Proxmox repositories checked first (proxmox); OS and plugin updates (unraid); `ha os update`, `ha core update` and `ha supervisor update` (haos).
- When the platform has snapshots, `apply` offers `--snapshot` of affected guests first.

### 7.6 Create a guest

`h9g <host> create [templates|ct|docker|vm]` (the proxmox pack's v3 `create`; `vm` is still **Draft**)

- `templates` is the read-only default: the next free id, downloaded templates, templates to download, storages and bridges.
- `ct` has an input for every field; one not given (empty in the live view's form) takes its default from settings (`PVE_CT_*`, a host's own `<PREFIX>_CT_*` first): `--template` (`alpine`, the newest Alpine in the host's index, is the default), `--vmid` (next free), `--hostname`, `--storage`, `--disk`, `--cores`, `--memory`, `--swap`, `--bridge`, `--vlan`, `--ip dhcp|CIDR`, `--gateway`, `--unprivileged`, `--features`, `--onboot`, `--start` (bools: `--no-start`), and `--template-storage` when a template is downloaded first. `vm` (Draft) adds an ISO or cloud image in place of the template.
- Its plan is the exact commands (`pveam download` when the template isn't there yet, `pct create`, `pct start`), then the confirm (§7.7, §15 phases). No password is set: the guest's `shell` verb gets in.
- Templates, storages and bridges are listed from the host (`pveam`, `pvesm`, `ip link`): a value that isn't there is a usage error, and every value passes a strict pattern before it reaches a remote command.
- Snapshots (§7.7 rule 3) don't apply: nothing exists yet to snapshot.
- Once created it reports results (§7.9): `vmid`, `guest` (`ct/<id>`), `hostname` and, once it has one, `address`.
- `docker` is a recipe (§7.9): `ct` (nesting and keyctl on), then `ct-docker install`, `ssh` and `status` in `{vmid}`: a new container with Docker and ssh for your key.

### 7.7 Rules for every state change

1. Show the exact command or the list of changes first.
2. Confirm, default no; `--yes` skips that; without a terminal and without `--yes`, do nothing and say so.
3. Where the platform has snapshots, offer `--snapshot` before a change to data or config (updates, `stack up`/`rollback`, `create`, restores). Power actions (§7.1) don't take snapshots.
4. Report the result in a form a script can check (exit status, plus `--list` where it applies). A change that makes or finds something a next step needs (an id, an address) also reports it with `result KEY VALUE` (§7.9).

### 7.8 Editing

Everything h9g lists can be edited: every setting a thing has that its
platform lets you set, not only the ones that change in place. What can't be
changed in place is changed by re-creating it, and the plan says so.

**Where.** `h9g <host> <kind>/<name> edit` for a guest (a guest verb,
§7.1: `route.guest_edit_call` runs its source's `edit` action, `raw` for
`--raw` and `rollback` for `--rollback`, where the source has them), `edit` in each resource playbook for
the rest, and `e` on every the live view table.

**How.** The plans come from `lib/edit.py` (python3 3.9+, standard library;
playbooks run it locally, never on the host): the shared part (`Spec`,
`Plan`, `run()`). The plans are the packs': each has a module that imports
it, registers its kinds with `run()` and declares its own options, and
points `EDIT_PY` at it for `lib/edit.sh` (the docker pack's `lib/dkedit.py`:
containers, compose files, Unraid templates, networks, volumes, images;
the proxmox pack's `lib/pveedit.py`: `ct`, `vm`; the unraid pack's
`lib/vmedit.py`: `libvirt`). Without `EDIT_PY` an edit stops. The playbook fetches the
current state over ssh (`docker inspect`, `pct config`, `virsh dumpxml
--inactive`, the template or compose file) and writes the wanted fields; `edit.py`
prints the plan and writes one sh script, which runs on the host after the
confirm. Exit 0 is a plan, 3 nothing to change, 2 a refusal (its message
names the `--flag`, so the live view focuses it), 1 state it couldn't read.
`lib/edit.sh` is the bash side (`edit_flag`, `edit_ask`, `edit_apply`,
`edit_text` for raw). Every field a playbook doesn't recognise is refused,
and so is a container setting a re-create couldn't carry (a re-create is
then refused, in-place changes still work).

| Object | Command | The live view |
| --- | --- | --- |
| host | `h9g hosts edit` (§11, implemented) | `e` on hosts |
| guest (every kind) | `h9g <host> <kind>/<name> edit` | `e` on guests |
| network | `networks edit NAME` | `e` on networks |
| volume | `volumes edit NAME` | `e` on volumes |
| image | `images edit REF` (its tags) | `e` on images |
| stack | `stack edit NAME [--file compose|env]` (§7.2) | `e` on compose |
| the live view's settings (`~/.config/h9g/config.json`) | (none) | `,` |

**Rules for every edit**, on top of §7.7:

1. **Starts from what is there.** The action has `@values: true`, and `--values` prints every field (§9), so the form and the terminal prompts open on the current value. Every field has a flag. List settings (ports, environment, mounts, networks, tags, devices) are list flags (§3): the items given replace the list, and the live view sends every item. Without any field flag and with a terminal, the playbook asks each field in turn, offering the current value.
2. **Only what differs.** Fields given with their current value change nothing. When nothing differs, say so and exit 0.
3. **In place first.** A change Docker, `pct set`/`qm set` or `virsh` can make on the running thing is made that way. Anything else is a re-create, and the plan MUST say "re-create", list what is interrupted (downtime, the container's IP when it isn't fixed, anonymous volumes, which are kept and re-attached), and show every command.
4. **A way back.** Before a re-create or a write to a definition file, the old definition is kept: a file as `<file>.homelab-bak` (as `stack edit`; raw Proxmox configs and VM XML in `~/.homelab/` on the host), a container as `<name>-homelab-old` (stopped, restart policy `no`, until its next re-create). If any step fails, the edit restores the old one and says so. `container rollback NAME` (the `edit --rollback` guest verb) puts the kept container back, after a confirm. Networks and volumes have no rollback verb: a failed step re-creates the old network and reconnects its containers, and a volume edited under the same name keeps the old data as `<name>-homelab-old`.
5. **The owner's file wins.** When a definition file owns the thing, the edit changes that file, so the next deploy keeps the change: a compose service is edited in its compose file (validated, diffed, backed up as in §7.2) and then `docker compose up -d <service>` re-creates only that service; an Unraid template container is edited in its template (`/boot/config/plugins/dockerMan/templates-user/my-<name>.xml`) and re-created from it, so the web UI shows the same settings. Changes Docker makes in place are still applied in place, and also written to the file.
6. **Raw.** Where the definition is text the user owns (a compose container: its compose file, which `stack edit` opens: `raw` says so rather than running it; an Unraid VM's libvirt XML; a Proxmox config), the group also has a `raw` action (`@terminal: true`; `edit --raw` on the command line and the guest verb) that opens it in `$VISUAL`/`$EDITOR`, then validates, diffs and confirms like `stack edit`. A VM's XML must keep its name and UUID. Unraid templates have no raw (the web UI is their editor); plain containers have none (there is no file). The live view offers it in the action menu (`a`).
7. **Never lose data silently.** A disk is grown, never shrunk. A change that would drop data (a removed volume mount, a smaller disk, a network whose new subnet leaves out a fixed IP) is refused unless asked for with its own flag, and the plan names what goes.
8. **Restarts are asked for.** A change that only applies after a restart (Proxmox pending changes, a defined but running VM) is left pending and said so; the edit then offers the restart (a clean shutdown, then start), default no, and `--then-restart` answers it (not `--restart`, which is the container field).
9. **Secrets.** Environment values are shown in the form and in the plan as they are, but MUST NOT be written anywhere other than where they belong (the container, its compose file or `.env`, its template), never to a log or a `.homelab` copy outside the stack folder.

**Fields per object:**

- **Docker container**: `--name`, `--image`, `--command`, `--entrypoint`, `--restart`, `--cpus`, `--memory`, ports (`--publish [IP:]HOST:CONTAINER[/udp]...`), environment (`--env KEY=VALUE...`), mounts (`--mount SRC:DST[:ro]...`, SRC a volume name or an absolute path), networks with an optional fixed IP each (`--net NAME[:IP]...`), `--label K=V...`, `--hostname`, `--run-as` (the container user), `--device...`, `--cap-add...`, `--cap-drop...`, `--privileged`, `--log-driver`, `--log-opt...`, `--health-cmd`. (`--port` and `--user` are the ssh flags, so ports and the user have other names.) In place: name, restart, limits, networks. Everything else re-creates (`docker create` under `<name>-homelab-new` with every setting carried over from `docker inspect` plus the change, then stop, rename the old to `<name>-homelab-old`, rename the new, start; a stopped container stays stopped). A removed mount needs `--drop`. A compose container has no network field (its networks are edited in the file); an Unraid template container's changes go into the template's `Config` entries, `ExtraParams`, `Network`/`MyIP`, `Privileged`, `PostArgs`, `Repository` and `Name`, and a rename also renames the template and its autostart entry.
- **Proxmox ct**: `--hostname --cores --cpulimit --memory --swap --onboot --startup --notes --protection --features`, tags `--tag NAME...`, network interfaces `--net N:SPEC...` and mount points `--mp N:SPEC...` (the index, then Proxmox's own option string, checked against a strict character set), disk sizes `--resize DISK=SIZE...` (grow only). A removed mount point needs `--drop`. Unprivileged isn't a field (changing it is a restore, §7.4). `pct set`, `pct resize`; pending changes per rule 8.
- **Proxmox vm**: `--name --sockets --cores --cpu --memory --balloon --onboot --startup --notes --protection --boot --agent --ciuser`, `--tag NAME...`, `--net N:SPEC...`, `--ipconfig N:SPEC...`, `--resize DISK=SIZE...` (grow only). No ssh keys field (their encoding doesn't survive a form; `edit --raw` changes them). `qm set`, `qm resize`; pending changes per rule 8.
- **Proxmox notes and tags** (ct and vm): `--notes` is the Notes panel (Proxmox's `description`, decoded from the `%XX` that `pct/qm config` print), one line in forms and `--values` rows, with `\n` for a line break and `\\` for a backslash; at most 8192 bytes. `--tag` is a list flag (one tag per item, Proxmox's tag pattern `[A-Za-z0-9_][A-Za-z0-9_+.-]*`); the order doesn't count, and it is written as `--tags a;b` (`--delete tags` for none).
- **Unraid VM**: `--name` (only while it is shut off), `--vcpus` (the topology's cores follow; a count that doesn't fit it is refused, pinning is left alone and noted), `--memory` (current and max), `--autostart`, interfaces `--nic bridge=BR[,mac=..][,model=..]...` (matched by MAC), disk sizes `--resize DEV=SIZE...` (grow, `qemu-img resize`, only while it is off). The XML from `virsh dumpxml --inactive` with the change, `virsh define`; rule 8 for a running VM.
- **Network**: `--name --driver --subnet --gateway --ip-range --parent --internal --attachable --label... --opt...`. Docker changes none in place, so it is a re-create: record each container's IP and aliases, disconnect them, remove, create, reconnect with the same IPs (`--drop` when a fixed IP no longer fits the new subnet; any container that can't be reconnected is named and the edit fails). Docker's own networks (`bridge`, `host`, `none`) are refused, and so are compose-owned networks (edit them in the compose file) and renaming a container's first network (Docker only changes that by re-creating the container).
- **Volume**: `--name --label... --opt...`. A re-create: the containers using it are stopped and removed, the data copied with a throwaway container (`--copy-image`, default `alpine:3.20`), and the containers re-created on the new volume with every other setting carried over. Under the same name the old data is first copied to `<name>-homelab-old`; under a new name the old volume stays. A failed copy restores the old volume and containers.
- **Image**: its tags only (images can't change): `--tag REF...` adds with `docker tag` and removes with `docker rmi` of that tag only; removing the last tag needs `--drop` and is refused while the image is in use.
- **Stack**: the compose file or `.env` (§7.2).

### 7.9 Recipes

A recipe runs actions in order, each step using what the earlier ones
made: create a container, install Docker in it, set up ssh. It is a v3
action (§15) with `recipe` instead of `run`: no script of its own, only
steps (`homelab_cli/recipe.py`).

```json
"deploy": {"label": "Deploy", "changes": true, "description": "Write a stack, add its tunnel, start it",
  "inputs": [{"name": "name", "type": "name", "required": true}, {"name": "token", "type": "secret"}],
  "recipe": [
    {"action": "create", "with": {"name": "{name}", "image": "nginx:1.27"}},
    {"action": "tunnel-add", "target": "{project}", "with": {"token": "{token}"}},
    {"action": "up", "target": "{project}"}]}
```

- **Steps.** `action` is an action of the same playbook (`create`) or of
  another playbook from the same source (`compose/create`): a pack's recipe
  names only its own pack's actions and the core's only the core's, so a
  recipe never gives a step more than its source has. `target` is the row
  for a step `on` a kind (required there, refused elsewhere); `guest` the
  guest a step's playbook `for: guest:<kind>` runs inside (`"guest":
  "{vmid}"`; required there unless the recipe itself runs in a guest, which
  it then defaults to; refused elsewhere); `with` gives
  inputs (a string, `true`/`false` for a bool, a list for a list input).
  A step can't be a recipe or a `terminal` action (an edit step plans only
  the inputs it gives).
- **Keys.** `{key}` in a `target`, `guest` or `with` value is one of the recipe's
  inputs, `{target}` (the row the recipe runs on), `{guest}`, or a result
  an earlier step reports (`::h9g result KEY VALUE`; the step's action lists
  it in `results`). A word stays one word. Lint `recipe`: a step naming no
  action, an unknown input, a missing or extra `target` or `guest`, a `{key}` nothing
  before it provides, and steps that change something in a recipe without
  `changes`.
- **Running.** h9g runs every step itself, through the runner (§13.1:
  access is checked per step; a pack's step runs in its sandbox with its
  own settings). A step that changes something gets `--yes`: the recipe's
  own confirm was its yes. The recipe's plan (`--h9g-phase plan`, the live
  view's Run/Cancel) lists its steps; each step plans and applies as it
  always does. Without `--yes` nothing runs (exit 1): there is no y/N.
- **Stopping.** A step that fails, is refused or is interrupted stops the
  recipe with its exit code (130 for Ctrl-C). It names the failed step,
  lists the steps that ran (they aren't undone), and says the rest didn't run.
- **Results.** A v3 script reports with `h9g_result KEY VALUE`; an
  old-format playbook with `result KEY VALUE` (`lib/common.sh`, which prints
  the same `::h9g result` line when stdout isn't a terminal). Keys
  `^[a-z][a-z0-9-]*$`. Shared keys: `vmid`, `guest` (`kind/name`),
  `hostname`, `address` (an IPv4 address h9g can reach), `ssh-user`. A step
  with nothing to change still reports what is there, so a re-run recipe
  carries on. The recipe ends listing every key reported.
- **Secrets.** A `with` value from a `secret` input, or to a step's
  `secret` input, shows as `••••••` in the recipe's plan; it is passed as it is.

### 7.10 Contexts

A **context** is a place playbooks run: a host, or a row entered from one
(a Proxmox container or VM, an Unraid VM, a Docker container), nested as
deep as entries go (`pve › ct/105 › container/plex`). Packs add nesting
with manifest keys alone; the core keeps no list of what can be entered.

1. **Capabilities.** A context has words, and a v3 playbook applies there
   when its `for` names one of them (then its `check`, if any, §15).
   - A host's come from its platform (`hosts.CAPS`): proxmox `proxmox
     linux`, unraid `unraid docker linux`, docker `docker linux`, haos
     `haos linux`, linux `linux`. `<PREFIX>_PACKS` (§7.2.4) still picks the
     packs. This replaces `hosts.EXTRA_PAGES` and `hosts.GUEST_PAGES`.
   - An entered row's are its entry's `is` words plus the words its probes
     found (rule 3).
2. **Entering** (`enter` on a resource, §15), per value of its `KIND`
   column (`*`: a resource without one):
   ```json
   "enter": {"ct": {"exec": ["pct", "exec", "{ID}", "--"], "is": ["linux"], "when": {"STATUS": "running"},
                    "open": "container"},
             "vm": {"ssh": "{ADDRESSES}", "is": ["linux"], "when": {"STATUS": "running"}}}
   ```
   The docker pack's `container`: `{"*": {"exec": ["docker", "exec", "-i",
   "{ID}"], "tty": ["docker", "exec", "-it", "{ID}"], "is": ["linux"],
   "when": {"STATUS": "running"}}}` (`tty`: the words for a `terminal`
   action; default `exec`; `open`: the resource kind the live view's `o`
   opens inside). `{COLUMN}` is the row's value, which MUST
   match the resource's `id_pattern` (default
   `^[A-Za-z0-9][A-Za-z0-9_.:@-]*$`) and is shell-quoted. A row whose
   `when` doesn't hold can't be entered, and says why.
3. **Probes** (`probe` on a resource): `{"docker": {"run": "command -v
   docker >/dev/null", "when": {"STATUS": "running"}}}`. The command is a
   constant from the manifest and MUST only read. It runs through the
   row's entry, at most four at a time, only on rows whose `when` holds;
   exit 0 adds the word to the row's capabilities. The engine runs one only
   when the word it was given needs it, for that command. The live view runs
   a guest's probes in the background when its guests table shows it, keeps
   the answers five minutes (Ctrl-R asks again), marks them in the ENTER
   column (`✓ +docker`), uses them when the guest is entered, and leaves out
   of the guest's action menu what a "no" rules out (its menu waits a few
   seconds for probes still running; unanswered, a playbook is offered).
4. **How commands get there.** The runner builds the connection from the
   context chain and gives it to the script; a script never knows its
   depth. Each `exec` step is a prefix, its words joined shell-quoted
   (host → `pct exec 105 --` → `docker exec -i plex`), passed as
   `H9G_INNER`, which `lib/common.sh` takes as `SSH_INNER`, so
   `ssh_run`/`ssh_script`/`ssh_pipe`/`ssh_shell` already go there. An `ssh`
   step makes the row the target (`TARGET_*`, rule 5) with `ProxyJump`
   through the context before it, keys only (`BatchMode`), and starts a
   new prefix. `H9G_CONTEXT` names the path (`ct/105/container/plex`) for
   messages.
5. **Entering a VM** (an `ssh` step) uses the first of:
   1. **a linked ssh config entry**: `<PREFIX>_GUEST_<KIND>_<ID>_SSH=<alias>`
      in `config/local.env` (`PVE_GUEST_VM_101_SSH=web`), so the entry's own
      `User`, `Port`, `IdentityFile` and `ProxyJump` apply. The live view's
      `a` menu on a VM has "link ssh entry": it lists `~/.ssh/config` Hosts
      (`sshimport.py`), those whose `HostName` matches the VM's address or
      name first, or unlinks; the change is a hostedit Plan
      (`hostedit.plan_link`), shown, then written. A match is offered,
      never linked silently;
   2. **an h9g host** whose address is the VM's, or whose `<PREFIX>_GUEST_OF`
      names this VM (§7.2.4);
   3. **its address** (the `{ADDRESSES}` column's first, from the guest
      agent or the platform), through `ProxyJump` via the host, as
      `<PLATFORM>_VM_SSH_USER` (`PVE_VM_SSH_USER`, `UNRAID_VM_SSH_USER`;
      default `root`): the runner's `TARGET_JUMP`, which `lib/common.sh`
      turns into `-J HOST -o BatchMode=yes` on every ssh.
   The VM's context then has its own `TARGET_*` (`TARGET_PLATFORM` is
   `linux`) and no exec prefix; an `ssh` entry is only taken from a host,
   not from inside another context. With none (no address, nothing linked)
   it can't be entered, and the error names the setting and the live view's
   "link ssh entry". A linked entry shows in the VM's describe. The proxmox
   pack's ADDRESSES come from the guest agent (`qm guest cmd`, 3 seconds at
   most per running VM on the host listed), the unraid pack's from `virsh
   domifaddr` (agent, then leases, then ARP).
6. **`guest:<kind>` stays** what it is (§15): a playbook *about* a guest,
   run on its host with `H9G_GUEST` (`ct-docker install` runs `pct` on the
   host). A playbook that runs *inside* names capabilities instead: the
   docker pack's `compose` is `for: ["docker"]` and loses `guest:ct` and
   `dk_in_ct`, so it runs in any context with Docker (a CT, a VM, a host).
7. **The engine's words**: a path of `kind/id` words, then a playbook or a
   guest verb: `h9g pve ct/105 container/plex logs`, `h9g pve ct/105
   networks`, `h9g pve vm/101 debug`. Each word is a row of a resource with
   `enter` in the context so far; a guest verb acts on the last word,
   through its source in the context before it. A bare Proxmox VMID still
   works as the first word.
8. **The live view.** Enter on a row that can be entered (a guest, or a
   row of a resource table) enters it behind a Wait popup (its probes run
   there) and opens its overview: its tables, a shell, its playbooks'
   actions. Tab goes through its tables: the entry's `open` kind first,
   then those its probes made possible, then the rest. `o` enters and opens
   the first table directly (a CT's containers). `d` still describes. The
   breadcrumbs show the path (`pve › guests › ct/103 › containers`) and Esc
   goes up. A row that can't be entered describes on Enter, as before. The
   guests table has an ENTER column (✓, or no). A table of a guests
   resource inside a context keeps the guest verbs' keys (`l`, `s`, `S`,
   `R`...). `:` takes the path: `:pve ct/103 container/web describe`. Runs
   from a context view get its arguments, so forms, plans and Apply happen
   inside it.
9. **Safety.** `enter` and `probe` come from trusted manifests and show in
   the pack review. Values from list output reach a command only after
   `id_pattern` and quoting. Access rules (§13.1) match playbook ids,
   which contexts don't change. A probe never runs on a row whose `when`
   fails. `ssh` steps never ask for a password.
10. **Lint** (`manifest`): `enter`/`probe` shapes, `{COLUMN}`s and `when`
    columns the resource has, an `ssh` step's column, `tty` only with
    `exec`, `open` a kind name. `o` is one of the live view's own keys.

It was built in stages: (1) host capabilities, `enter` with `exec`, the engine's
paths and the runner's chain, `compose` on capabilities (`EXTRA_PAGES`,
`GUEST_PAGES` and `dk_in_ct` go); (2) the live view's context view,
breadcrumbs and `o`; (3) probes; (4) `ssh` entries and linking.

### 7.11 Watches

A watch is an action that keeps checking a host while the live view is
open: `"watch": "10m"` on a read-only action with `"output": "checks"`, on
the host (§15; lint `manifest`). It prints one `::h9g check` line per
finding (`h9g_check ok|warn|fail TEXT [TARGET]`, §15), so a clean run says
`ok` once rather than nothing. The core's `debug` playbook has one, `health`
(`lib/debug.sh`'s `dbg_watch`: disks filling up, memory, failed services, a
pending reboot), so every host is watched.

1. **When.** The live view starts every host's watches in the background a
   few seconds after it opens, then each again on its interval (at least
   one minute). At most two run at once, and a watch never overlaps
   itself. `--readonly` keeps them (they change nothing); the `watches`
   setting (`,`, `"watches": false` in the prefs) turns them off. Access
   rules (§13.1) apply as to any run: a denied watch doesn't run. The
   engine never runs watches: `debug health` runs like any action. (Not `check`: that
   action name is a playbook's own test of whether it applies, §15.)
2. **A result** is each run's checks, kept for this run of the live view.
   Its state is the worst of them (`fail` > `warn` > `ok`). A run that
   exits non-zero with no `fail` adds `fail` with its last error line; one
   that prints no check and exits 0 is `ok`.
3. **Shown.** The header's `Checks` line counts them (`1 fail, 2 warn, 14
   ok`; `off`; `waiting` before the first result). The hosts table gets a
   `CHECKS` column: the host's worst state and how many (`fail 1`), `-`
   while none ran. `:checks` lists every finding: `HOST CHECK STATE TEXT
   TARGET AGE` (`CHECK` is `playbook/action`), failures first; Enter or `d`
   shows that run's whole output, Ctrl-R runs every watch now. In a host's
   context, `:checks` is that host's.
4. **Writing one.** Keep it quick (a few seconds) and cheap: it runs every
   interval on every host it is for. It is read-only like `debug` (§8): no
   writes, restarts, or waking disks. Name the thing in `TARGET` (a mount, a
   unit, a guest) so findings are distinct. `"hidden": true` keeps it out
   of the action menu when it says nothing a person would run by hand.
5. **Notifications** (`homelab_cli/notify.py`) go to the channels in
   `notify.json` in the config folder (`docs/notify.example.json`): `ntfy`,
   `gotify`, `webhook` (a JSON POST), `email` (SMTP, STARTTLS required) and
   `desktop` (`osascript`, `notify-send`). A finding (host, watch, target)
   notifies when its state changes: to `fail` always, to `warn` only with
   `"send": "warn"`, back to `ok` as a recovery (`"recoveries": false`
   turns those off). A finding seen first as `ok` says nothing; one that
   goes away after a clean run has recovered. Each run's changes are one
   message. In `"quiet"` hours (`{"from": "22:00", "to": "07:00"}`) only
   failures go out; the rest wait for one digest when the hours end.
   Secrets never sit in the file: `token_env`/`password_env` name an
   environment variable, `token_file`/`password_file` a file only you can
   read (mode 0600, else refused). A send that fails shows in `:checks`;
   nothing retries it. `t` in `:checks` (`:checks test`) sends a test
   message after a confirm.

## 8. Debugging

- Debug playbooks are a v3 playbook named `debug` (kind `debug`, §15): one read-only action per check, `overview` the default. Shared checks live in `lib/debug.sh` (`dbg_*`): `overview`, `dmesg`, `logs` (errors since boot, one unit, recent, follow until Ctrl-C), `top`, `network`, `failed`. The playbook's `_lib.sh` sets the `DBG_*` values from its inputs (`H9G_IN_LINES`, `H9G_IN_UNIT`, `H9G_IN_MODE`, `H9G_IN_DMESG`) and connects (`dbg_connect`); each check's script is then `dbg_<check>` or its own read-only commands. (An old-format `debug` group parses flags with `dbg_flags "NAMES" "$@"`.)
- A platform's debug playbook adds checks under names that say what they read (`storage`, `cluster`, `array`, `smart`), and MUST NOT wake disks in standby (`smartctl -n standby`).
- Every question in `lib/debug.sh` has an input: `--lines N`, `--unit NAME`, `--mode errors|unit|recent|follow`, `--dmesg errors|all`. A platform action reuses them (Proxmox `services` takes `--unit`, a choice of the PVE services).
- Following a log uses `on_interrupt_return`, so Ctrl-C returns to the playbook (its next question) instead of ending it.
- **`:doctor`** (a live view table, not a command; `homelab_cli/doctor.py`) lists what might keep h9g from working, one finding per check (`CHECK STATE DETAIL FIX`; `ok`, `warn`, `fail`), each with what to do about it: this machine's Python, the runtime (the container engine and its image), your files (hosts, settings, access rules, files left in the checkout), the packs' states, notifications (§7.11: the file and each channel's secret), ssh, and the terminal. `:<host> doctor` (`:doctor` under a host) goes through one host step by step, ending at the first that fails: its address (from its setting, or its `~/.ssh/config` Host), DNS, the TCP port, ssh (the core's `command` playbook running `true`: the host key, then a key login; h9g never asks for a password), and its guests where it has them. DNS and the port are plain socket calls, like the hosts table's STATUS; nothing in the doctor connects to a host itself. It runs when opened and on ^R, never on a timer. It only reads: every fix is for you to do.

## 9. Machine-readable output

- Machine modes (`--list`) are read-only, print tab-separated rows starting with a kind word, and MAY print `#key<TAB>value` meta lines. A reader ignores every other line, so status messages can't break it.
- **Guests** are a v3 resource's rows (§15: `"guests": [kinds]`), read by column name: `KIND ID STATUS NAME HOST CPU MEM MAXMEM UPTIME INFO ADDRESSES` (`route.GuestSource`). A new guest kind (`app` and similar) needs `hosts.GUEST_KINDS` and `Guest.kind` extended first.
- **Docker rows** (the docker pack's `lib/docker.sh`, read by the live view's resource views), lists inside a field comma-separated:
  - `stack<TAB>name<TAB>status (running|stopped|down)<TAB>services<TAB>running<TAB>compose file`
  - `network<TAB>name<TAB>id<TAB>driver<TAB>scope<TAB>subnets<TAB>gateways<TAB>containers`
  - `volume<TAB>name<TAB>driver<TAB>mountpoint<TAB>used-by`
  - `image<TAB>ref<TAB>id<TAB>size<TAB>created<TAB>used-by`
- **Results** (`result KEY VALUE`, §7.9): `::h9g result<TAB>key<TAB>value` (§15's protocol line), printed only when stdout isn't a terminal. A script reads them after a run: `h9g pve create ct --yes | awk -F'\t' '$1 == "::h9g result" && $2 == "vmid" { print $3 }'`.
- **Current values** (`--values`, for an action with `@values: true`, §5.1): `value<TAB>flag<TAB>current` per field (flag without `--`, current empty when unset), and `note<TAB>text` lines shown above the form. A list flag gets one `value` row per item, in order, and none when the list is empty. Before the values, `field<TAB>flag<TAB>one|list` rows name the fields this object has (the live view asks only those) and `option<TAB>flag` rows the flags that aren't fields but apply (`drop`, `then-restart`).
- **Draft rows**, same rules:
  - `snapshot<TAB>guest<TAB>name<TAB>created(epoch)<TAB>parent<TAB>description`
  - `update<TAB>package<TAB>current<TAB>available<TAB>source`
  - `reboot<TAB>yes|no`
- Human-readable tables come from the CLI (`hosts.py`: `-o table|wide|json|name`), not from playbooks.

## 10. Platforms

A platform is complete when it has:

1. Entries in `hosts.PLATFORMS`, `PLATFORM_WORDS` (its words on the command line), `PAGE` and `PLATFORM_DEFAULTS` (its ssh port and user setting names).
2. A settings prefix: hosts whose setting starts with it get the platform, and `<PREFIX>_PLATFORM` overrides it (`hosts.py`). New keys go in `config/local.env.example`.
3. A v3 `debug` playbook for the platform (`for: ["<platform>"]`, §8), shipped in a pack named after the platform (`packs/proxmox`). `shell` and `command` come from the core's `playbooks/linux/` and can't be overridden; a generic `debug` is there too, and the page overrides it when it can do better. Keep the page small: what the live view and the guest verbs do needs no playbook of its own, and the platform's own tools are reached with `h9g <host> -- <tool> ...`.
4. If it has guests: an entry in `hosts.GUEST_PLATFORMS` and a hidden v3 playbook whose resource has `"guests": [kinds]` (§15), with an action per guest verb it can do (§7.1).
5. If it runs Docker: either it is the `docker` platform or `hosts.CAPS` gives it `docker` (as Unraid has), which brings the docker pack's v3 playbooks (`for: ["docker"]`). Its own platform's playbooks win on a name clash. Docker container handling is the docker pack's (`lib/docker.sh`, `lib/dkedit.py`). Unraid's VMs are the unraid pack's v3 `vms` (resource `vm`, `guests: ["vm"]`).

Lint checks that a guest platform's page, wherever it is (the core or a pack), has `guests` and `debug` (`lint --all` for every pack).

**Docker hosts** (platform `docker`, word `docker`): settings named
`DOCKER_<NAME>_HOST` (host `docker-<name>`), or any host with
`<PREFIX>_PLATFORM=docker`. A bare `DOCKER_HOST` is the docker CLI's own
variable and never a host (`hosts.NOT_HOSTS`). Guests are its containers
(kind `docker`, the docker pack's `containers`); the page has `debug`, and §7.2/§7.2.1.

**Draft platforms:**

| Platform | Words | Prefix | Guests | Tool | Verb sets beyond guests |
| --- | --- | --- | --- | --- | --- |
| k3s | `k3s`, `k8s` | `K3S_*` | deployments (kind `ct`) | `kubectl` | update |
| truenas | `truenas` | `TRUENAS_*` | apps (kind `ct`), VMs | `midclt` | snapshot (ZFS), update |

The guest verb mapping for these is in §7.1.

## 11. Settings and config

- Real hosts, IPs, users, domains, tokens and keys live only in gitignored files: `config/local.env`, `config/*.local.json`, `config/*.local.toml`.
- Committed config holds generic defaults or `.example` templates with placeholders. Placeholder IPs come from `192.0.2.0/24`, `198.51.100.0/24` and `203.0.113.0/24`.
- Names: `<PREFIX>_HOST`, `<PREFIX>_SSH_PORT`, `<PREFIX>_SSH_USER`, `<PREFIX>_PLATFORM`; other keys use `<PREFIX>_<WHAT>` (`PVE_SHUTDOWN_TIMEOUT`). The one exception is Home Assistant, which has two SSH endpoints and an HTTP port. The host's own ssh (shell, info, logs, `--`) is the SSH add-on: `HA_SSH_PORT`/`HA_SSH_USER`, or the ssh config alias in `HA_HOST`. `HA_OS_SSH_PORT`/`HA_OS_SSH_USER` are the HAOS host shell, used only by the home-assistant pack's `recovery`, and MUST NOT be taken as the host's ssh port or user (`sshimport.OTHER_ENDPOINT`). `HA_HTTP_PORT` is the web UI. The names are kept as they are so existing `local.env` files keep working. A platform's port and user setting names are in `hosts.PLATFORM_DEFAULTS`.
- A playbook MUST handle its keys being unset: ask, or stop naming the key when nobody can answer.
- Host commands and the live view give a playbook `TARGET_KEY`, the host's setting (`NAS_HOST`), so it can read that host's own keys (`NAS_STACKS_DIR`), and `TARGET_PLATFORM`. A pack's playbook gets only the manifest keys its `@settings` names (§13), so it never sees a host's own keys: a platform-wide key (`UNRAID_STACKS_DIR`, `DOCKER_STACKS_DIR`) is what reaches it.
- Hosts are added, changed and removed with `h9g hosts add|edit|rm|import` (`hostedit.py`; also the live view's `n`/`e`/`X`, where `n` can start from a `~/.ssh/config` Host). A host named NAME is `<NAME>_HOST`, with `<NAME>_PLATFORM` when the name doesn't imply the platform, and `<NAME>_SSH_PORT`/`<NAME>_SSH_USER`. Host names match `^[a-z][a-z0-9-]*$` and are never a h9g word. These commands only write `config/local.env`, never `defaults.env`, keep settings other hosts fall back on, show the change and confirm (`--yes`). `edit --name` renames: the host's own settings move to the new prefix in place; settings another host falls back on, and settings playbooks (the core's or a pack's) and `lib/` expand by name (`hostedit.read_by_name`), are never moved or purged.
- Credentials don't go in settings: playbooks authenticate with SSH keys.

## 12. (Removed)

Header plugins (`header.d/`) went with the menu that showed them. The number
is kept so references to §13 and §14 stay valid.

## 13. Packs

Pack playbooks follow this standard. Their folders are pages, as in
`playbooks/`, so they are host commands and live view rows on the hosts those
pages are for (§2). Their `@interrupt` is ignored, and a pack can't have
`shell` or `command` (lint `pack-reserved`). They run only at the trusted
commit, checked again before each run, in the container with their own
checkout and `lib/` read-only; never in system mode unless
`allow_packs_on_system` is set.

**Per-playbook grants.** A pack's manifest (`homelab-pack.json` `env`) is
the most its playbooks can get, and each gets only what it asks for:

- **Settings**: the manifest keys its `@settings` names, plus the host's
  `TARGET_*` and `HOMELAB_*` (`packs.pack_settings`). Lint `pack-grant`:
  every manifest key the playbook or its group's `_lib.sh` reads is in its
  `@settings` (an error otherwise, since it would find the key unset), and
  `@settings` names only manifest keys.
- **Mounts**: a runtime mount (`config/runtime.json` `mounts`, named by
  `name`, else its source's last part without the dot: `~/.ssh` is `ssh`)
  reaches a pack playbook only when the config says `"packs": true` **and**
  the playbook's `@mounts` names it. A read-only check that talks to
  nothing needs no `ssh`.
- `help` on a group (§2.1) shows what each of its pack playbooks gets.

**Managing packs.** `h9g packs [list|show|add|edit|rm]` and the live
view's `:packs` (n/e/X, `homelab_cli/packedit.py`) add a pack (a plain
clone in your packs folder), switch its ref (tag, branch or
commit) or repository, update it to its ref's newest commit, disable or
enable it, and remove it. Each trust entry in your `trusted-packs.json`
holds `commit` (what runs), `trusted_at`, `url`, `ref` and `disabled`. A
change that would trust a commit first shows the review (commit, manifest
settings, each playbook's read-only/changes and grants, lint for a new
pack, the diff from the commit trusted before) and needs a confirm, or
`--yes`; nothing is checked out or trusted otherwise. Pack states:
`trusted`, `untrusted`, `disabled`, `changed`, `dirty`, `invalid`, and
in listings `missing` (trusted, not checked out here).

### 13.1 Access

`config/access.local.json` (gitignored; `config/access.local.json.example`)
says which playbooks, the core's or packs', may run on this machine:

```json
{"rules": [
  {"match": "home-assistant:recovery/restart-core", "allow": "none"},
  {"match": "home-assistant:*", "allow": "read-only"}
]}
```

- `match` is a shell pattern (`*`, `?`, `[...]`; `*` crosses `/`) on a
  playbook's id (`<pack>:<page>/<group>/<action>`, the core's
  `<page>/...`, which also answers to `core:<page>/...`), or on its group's
  id, which so covers every action in it.
- `allow` is `all`, `read-only` (only playbooks without `--yes` in
  `@flags`) or `none`. The **first** rule that matches decides; no rule
  matching, or no file: allowed.
- A denied playbook isn't offered: not in `help` (which says how many it
  hid), a group's `help` or the live view's action menu. A group is
  hidden when all its actions are.
- It never runs, however it is started: `runner.prepare` refuses it (exit
  126, naming the rule) for host commands, the live view, guest verbs and
  every step of a recipe (§7.9).
- A file h9g can't read, or a rule other than `match` + `allow` (and
  `_comment`), stops every command with exit 2: guessing could run what
  you meant to deny.
- It narrows what runs; it is not a sandbox. A pack's sandbox and grants
  (above, [PACKS.md](PACKS.md)) still apply to what it allows. The security model is in
[PACKS.md](PACKS.md) and is not repeated here. Check a pack with
`python3 -m homelab_cli.lint --pack <name>`, or the core and every pack with
`--all`: it reads committed executables and never runs them.

## 14. Checking

`python3 -m homelab_cli.lint [PATH...] [--pack NAME | --all] [--strict] [-o text|json]` (`homelab_cli/lint.py`)

- With no path it checks every core playbook and the platform rules (§10); `--all` adds every pack in `packs/`.
- Errors exit 1. Warnings exit 1 only with `--strict`, which is what the repo's own checks use.
- A file accepts one finding with a comment naming its code and a reason: `# homelab-lint: allow int-trap (why)`.

| Code | Level | Rule |
| --- | --- | --- |
| `no-shebang`, `missing-name`, `missing-description` | error | §3 |
| `bad-order`, `bad-interrupt`, `bad-guests`, `bad-args`, `bad-kind`, `bad-hidden` | error | §3 table |
| `kind-mismatch` | error | reserved names (§3, §6); an action whose `@kind` isn't its group's (§2.1) |
| `deep-folder` | error | more than one folder below a page (§2.1) |
| `needs-group` | error | a single playbook with a group's kind (`debug`, `guests`, `actions`, `stack`, `create`; §2.1) |
| `group-default` | error | a group without `_group`, `@name`/`@description`/`@kind` in it, or a `@default` that is missing, not one of its actions, or not read-only (§2.1) |
| `group-key` | error | `@hidden` or `@aliases` on a group's action instead of its `_group` (§2.1) |
| `pack-grant` | error | a pack playbook reading a manifest setting its `@settings` doesn't name, or naming one the manifest lacks; an unknown `@mounts` name is a warning (§13) |
| `debug-default` | error | `debug`: an `overview` action, the `@default` |
| `shell-interrupt` | error | `shell` and `command` kinds |
| `manifest` | error | a v3 playbook.json problem (§15, `manifest.py`) |
| `unknown-kind` | error | a v3 `on` or `ref` kind no playbook declares (§15) |
| `v3-prompt` | error | a v3 script that prompts (§15) |
| `v3-plan` | warning | a v3 changes action whose script never plans (§15) |
| `guests-v3` | error | an old-format `guests` group: guests are a v3 resource (§7.1, §15) |
| `guests-flag` | error | §3 `@guests`: takes the guest as `--vmid` or `--guest` |
| `stack-flags` | error | `stack` group: an action with `--list` (§6, §7.2) |
| `create-flags` | error | `create` group: a `ct` or `vm` action, and one with `--list` (§6, §7.6) |
| `bad-results` | error | §3 `@results`: keys `^[a-z][a-z0-9-]*$`, and the playbook calls `result` |
| `recipe` | error | a v3 recipe's steps (§7.9): no such action (or not in the recipe's source), a recipe or terminal step, an unknown input, `target` or `guest` missing or not needed, a `{key}` nothing before it provides, a changing step in a recipe without `changes` |
| `pack-reserved` | error | a pack's `shell` or `command`: only the core's run (§2, §13) |
| `bad-name` | error | command names: `^[a-z][a-z0-9_-]*$` (§2) |
| `bad-asks` | error | §3 `@asks` (a bare list of flags that are in `@flags`), `@terminal`/`@values` (`true` or `false`; `@values` needs `--values`), `@secrets` |
| `platform-missing` | error | §10 |
| `missing-kind`, `draft-kind`, `unknown-key`, `usage-and-flags` | warning | §3, §6 |
| `not-executable`, `no-common`, `int-trap`, `no-help`, `help-range` | warning | §3 to §5 (`help-range`: a `sed -n 'A,Bp' "$0"` help that no longer covers only help comments; use `show_help`) |
| `usage-exit` | warning | §4: `${1:?}` or `die "unknown ..."` where `need_value`/`usage_error` belong |
| `debug-writes` | error, warning | `debug` stays read-only: `--yes` in a debug action's `@flags` is an error; a command that looks like a change is a warning (a pattern match) |

`tests/standard.py` runs the linter over the repo and checks that each rule
fires on a bad example. With an `ssh` that fails if it is called, it also
checks that every playbook's `--help` (each action of each group, the core's
and the packs') exits 0, and that an unknown flag or a missing flag value
exits 2.

## 15. v3 playbooks (manifests)

A v3 playbook is a folder with a `playbook.json` and the scripts it runs:
`playbooks/<name>/` in the core or a pack's playbooks folder. It replaces
the header comments, pages, groups and flag loops of §2–§5; both formats
work side by side until every playbook is ported, then §2–§5 go. The
schema is `docs/playbook.schema.json` (give it as `"$schema"`); the loader
is `homelab_cli/manifest.py`, which refuses a manifest with any problem
(lint shows them, code `manifest`).

- **Keys.** `name` (its folder's name), `description`, `for` (platforms,
  `linux` = every host, or `guest:<kind>`), `actions`; optional `kind`
  (§6), `settings` and `mounts` (grants every action gets), `resources`,
  `tags`, `aliases`, `hidden`, `order` and `default` (the read-only action
  a run without one gets; otherwise `list`, else the only read-only action
  without inputs, else help), and `check`: a read-only action on the host,
  without inputs, that exits 0 when the playbook applies there (the docker
  pack's: `docker` answers, for compose `docker compose`). The live view
  runs it in the background, at most once per host (or guest) every five
  minutes, and offers the playbook (its menu rows, its table) only where it
  exited 0; until it answers the playbook is offered. Help and the engine
  don't run checks. A check action is usually `hidden`. Unknown keys are errors.
- **Ids.** `[pack:]playbook/action`; access rules (§13.1) match them, and
  `read-only` allows only actions without `changes`.
- **Actions.** `run` (a script in the folder: executable; a pack's
  committed `100755`) or `recipe` (steps, §7.9: no `run`, `output`,
  `terminal`, `values`, `watch`, `marked`, `interrupt` or `results`), `label`, `description`, `on` (`host`, the default; a
  resource kind; or `null` for nothing), `output` (`text`, `rows`, `kv`,
  `checks`), `changes`, `key` (a letter, digit, `ctrl-x` or `shift-x`, not
  one of the live view's own, unique per `on` kind), `inputs`, `values` (the
  read-only `kv` action an edit's form starts from), `terminal`,
  `marked` (one of its list inputs: in the live view, with rows marked, it gets their ids and goes straight to the plan; only on an action `on` nothing), `settings`/`mounts` (added to the playbook's), `watch` (an interval on a
  read-only `checks` action), `hidden`, `order`, `interrupt`
  (`passthrough`, the core's only) and `results` (keys it reports for
  recipes, §7.9).
- **Resources.** `resources.<kind>`: `title`, `list` (a read-only `rows`
  action), `columns`, `id` (the column naming a row; default the first) and
  `describe` (a read-only action `on` that kind), `guests` (below), and
  `enter`, `probe`, `id_pattern` (contexts, §7.10). An action `on` a kind gets
  the row as `H9G_TARGET` and `H9G_ROW_<COLUMN>`; on the engine's command
  line the row is a word after the action (`networks inspect lab` or
  `network/lab`). Lint `unknown-kind`: an
  `on` or `ref` kind nobody declares (`host` and `guest` are built in).
  In the live view (`homelab_cli/uires.py`) a resource is a table on every
  host the playbook is for, named by its `title` (`:<host> updates`, Tab,
  a row in the host's action menu; running its `list` action opens it).
  Its actions `on` the kind or on nothing get their `key` there and rows in
  its action menu; Enter and `d` run `describe` on the row (without one, the
  row's cells); Enter on a row its `enter` allows enters it instead (§7.10). A title the live view already uses (`guests`, the Docker
  views) or an earlier playbook took is skipped.
- **Guest resources.** `"guests": ["docker"]`: the resource's rows are
  the host's guests of those kinds (§7.1): they fill the guests table, not
  a table of their own, on hosts of a platform with guests
  (`hosts.GUEST_KINDS`). Its columns are read by name: `KIND` (needed with
  several kinds; else every row is the one), its `id` column, `STATUS`
  (needed), and `NAME HOST CPU MEM MAXMEM UPTIME INFO ADDRESSES` where it
  has them (MEM and MAXMEM in bytes, UPTIME in seconds, ADDRESSES
  comma-separated). Its actions named by a guest verb (`start shutdown stop
  reboot reset info shell logs edit raw rollback update`) must be `on` it
  (lint `manifest`); they are what the verbs, the guest keys and the action
  menu run, and its other actions on the kind are rows of a guest's action
  menu.
- **Inputs** (`homelab_cli/inputs.py`). `name` (`--name` on the command
  line; `yes`, `help`, `target`, `row`, `phase`, `list`, `values`,
  `action`, `h9g*` and `no-*` are h9g's), `type` (`text`, `name`, `int`
  with `min`/`max`, `port`, `ip`, `cidr`, `bool`, `choice` with `choices`,
  `list` with an `item` type, `ref` with `of`, `secret`, `path`), `pattern`,
  `default` (a value, or `{"setting": "X"}` with X among the action's
  settings), `required`, `label`, `help`. h9g checks every value before the
  script starts; a usage error exits 2. A value given empty is set and
  empty (an edit clears that field; `${H9G_IN_X+set}` tells it from one not
  given), and gets no default. The script gets `H9G_IN_<NAME>`
  (a list one item per line, a bool `1`/`0`); settings named `H9G_*` in your
  config are dropped. A terminal asks for missing required inputs; without
  one they are a usage error. Scripts MUST NOT prompt (lint `v3-prompt`).
- **Phases** (`lib/h9g-run.sh`). An action without `changes` runs once,
  `H9G_PHASE=run`. One with `changes` runs `H9G_PHASE=plan` first: it
  prints the exact commands (`h9g_plan`) and exits 0 (a plan), 3 (nothing
  to change: `h9g_nothing`) or 2 (refused: `h9g_refuse`). Then the confirm:
  `--yes` skips it, a terminal asks y/N, and with neither nothing is applied
  (exit 1). Then `H9G_PHASE=apply`. The live view shows the plan in a
  confirm and applies with `--yes` (which plans again first). Lint
  `v3-plan`: a changes action whose script never plans.
- **Output** (`homelab_cli/protocol.py`, helpers in `lib/h9g.sh`). Plain
  lines are the log. `::h9g KIND<TAB>field...` lines are structured: `row`,
  `kv`, `progress N OF TEXT`, `plan`, `result KEY VALUE`, `check
  ok|warn|fail TEXT [TARGET]`. Fields hold no tabs or newlines. An unknown
  kind or a malformed line is shown as log.
- **Edits.** An edit action has `changes`, `"values": "<action>"` (a
  read-only `kv` action `on` the same kind, often hidden) and an input per
  field. The live view's form starts from the values action's kv lines (a
  list input's key once per item) and sends every field, so unchanged ones
  plan nothing. `lib/edit.sh` has the v3 side of §7.8: `edit3_values KIND
  ARGS` ($EDIT_PY's values as kv), `edit3_want FIELD...` (the inputs
  given), `edit3_apply KIND DESC ARGS` (plans, or applies) and
  `edit3_rollback DESC ARGS` (a container's rollback). A list field is a kv
  line with an empty value even when it has no items, so the form offers it.
- **One command** (`lib/h9g.sh`): `h9g_change DESC CMD [RUN]` prints DESC
  and CMD as the plan and ends the plan phase; in the apply phase it runs
  CMD (with `ssh_run`). Check and refuse before it: that part runs in both.
- **Guests.** A playbook `for: guest:<kind>` runs inside a guest: the
  live view's action menu on that guest, or `h9g <host> <kind/id>
  <playbook> ...` on the engine's command line. It gets the guest as
  `H9G_GUEST` (from `--h9g-guest`, h9g's own). Its resources are tables
  only on hosts its other `for` platforms name.
- **Help** (`homelab_cli/clihelp.py`). `h9g <host> <playbook> help` and
  `... <action> --help` are made from the manifest and run nothing.
- **Packs.** A pack's manifest is read from git at its trusted commit
  (cached by commit in `~/.cache/h9g/manifests`), never from the working
  tree. Its grants MUST be within its `homelab-pack.json` `env`, and a
  script MUST NOT read a pack setting its action isn't granted (lint
  `pack-grant`).

## Changelog

- **v1** (2026-12): first written version. Adds `@kind:` and `h9g lint`. Drafts: stacks, snapshots, backups, host updates, create, doctor; docker host, k3s and TrueNAS platforms. The core playbooks were then brought in line: usage errors exit 2 (`usage_error`, `need_value`). `--dry-run` is on every state change. New flags answer every question: `--dmesg`, `--unit` (Proxmox `services`), and recovery's `--lines`, `--share` and `--mount`. Help comes from `show_help`. `--list` meta line `#node` → `#host`. Home Assistant's host ssh is the SSH add-on (`HA_SSH_PORT`/`HA_SSH_USER` or the alias in `HA_HOST`); `HA_OS_SSH_*` is recovery's only. `@guests` takes several kinds; such playbooks take the guest as `--vmid`/`--guest` (`guests-flag`), and the live view's `p` runs them on a guest. The proxmox and unraid pages were cut to `debug` plus a hidden `guests`: the `ct`/`vm` verbs, the raw `pct`/`qm`/`docker`/`virsh` playbooks, their `guest-verbs`/`tool` kinds and `lib/guestcli.sh` are gone. The guest verbs moved to `h9g <host> <guest> <verb>` (route.py, over `guests.sh`), and `@hidden` was added. Docker: the `docker` platform (Draft → real), the docker page (networks, volumes, images, stack, container, debug) shared with Unraid through `hosts.EXTRA_PAGES`, guest field 11 (addresses), Docker `--list` rows, `TARGET_KEY`, and the `stack` kind (Draft → §7.2, with `edit`, `new` and the deployed/previous rollback). Guests are named `kind/name` (`vm/101`, `docker/plex`; a bare Proxmox VMID still works); a bare word is only a command (`bad-name` keeps command names from looking like guests). `h9g hosts add|edit|rm|import` manage hosts; `import` asks the platform. The live view runs playbooks in popups (§5.1): `@asks` and `@terminal` (lint `bad-asks`); the guest power verbs use the same dry run → Run path. Later in v1: `@values` and `--values` rows, so an edit form starts from what is there now; `container edit` and the live view's `e` on a guest. Draft §7.8: everything is editable (guests of every kind, networks, volumes, image tags, stack `.env`), re-creating what can't change in place, with the `edit` guest verb, list flags and list fields, and `e` on every the live view table. §7.8 was then built (Draft → real) with these changes to the draft: `lib/edit.py` makes the plans; the container port, user and network flags are `--publish`, `--run-as` and `--net` (`--port`/`--user` are ssh's); the restart answer is `--then-restart`; Proxmox lists are `N:SPEC` and have no ssh keys field; compose containers have no network field; Unraid templates are edited as XML and have no raw; networks and volumes restore themselves on failure instead of a rollback verb; `--values` adds `field` and `option` rows; `need_arg` takes empty values; lint `guests-edit`. Proxmox `--tags`/`--description` became the list flag `--tag` and `--notes` (multi-line, `\n`). §7.2.1's in-place-only rule for `container` is gone.
- **v1, later** (2026-12): `create` (§7.6) is built for containers (Draft → real for `ct`; `vm` stays Draft): `proxmox/create.sh`, the `create` kind (lint `create-flags`) and the `PVE_CT_*` settings, with the newest Alpine as the default template. Chains (§7.9): `@kind: chain`, `lib/chain.sh`, `result KEY VALUE` and its `result` rows (§9), `[--then STEP]...`, lint `chain-flags` and `chain-step`; `proxmox/ct-docker` (Docker and sshd in a container, through `pct exec`). Then the live view's chain popup (§5.1, `c` in a playbooks view) with the hidden `linux/chain` runner (`--step`/`--arg`/`--set`), `@results` (lint `bad-results`), `chain_set` and the context keys; every playbook but `shell`/`command`, `@terminal` actions and raw `@usage` runs in the live view's popups, a playbook without `ACTIONS` as one form (a bare `@asks` list, or all of `@flags`); the live view's `--vmid` picker offers ids, and guest pickers offer only the playbook's `@guests` kinds. `--dry-run` is gone from playbooks, `lib/`, the guest verbs and `hosts add|edit|rm`; the live view asks Run/Cancel and runs with `--yes` (§5.1). The CLI keeps only the menu, host commands, `hosts` and the live view: `list`, `info`, `open`, `status`, `config`, `run`, `new`, `image`, `packs`, `lint` and `completion` are gone; lint runs as `python3 -m homelab_cli.lint`. Then `proxmox/docker-ct` is gone (the live view's chain popup does that); writing compose files (§7.2.2): `docker/compose` (`create` a `docker-compose.yaml` from flags) and `docker/tunnel` (a Cloudflare Tunnel as the stack's override file, its token only in `.env`), `lib/compose.py`, and `@secrets` (§3); `stack` deploys and rolls back a stack's override file with it (§7.2). Then Docker inside a Proxmox container (§7.2.3): `hosts.GUEST_PAGES`, `SSH_INNER`/`ssh_pipe`, `--vmid` on `stack`, `compose` and `tunnel`, `PVE_CT_STACKS_DIR`. Then the interactive command is gone (shell does it): the live view's `x`, the host menu's "run a command" and the menu entry; `linux/command` is hidden and only runs `h9g <host> -- COMMAND`.
- **v1, renamed** (2026-12): the project is h9g (homelabbing), and `h9g` with no command is the live view (also `h9g ui`). The terminal menu is gone, and with it the settings page (Show settings, Edit header), the header and its plugins (`header.d/`, `config/header.toml`, `HEADER_HOSTS`, §12), pack running from the menu, `h9g <host>` asking what to do (it prints the host's `help`), asking which host when a platform word matches several (it names them), and `@confirm` (lint `bad-confirm`). `@tags` now feeds the live view's `/` filter. Adding a host from `~/.ssh/config` is the first field of the live view's Add host; its settings (`,`) hold the refresh rate, `H9G_REFRESH`.
- **v1, packs** (2026-12): the platforms' playbooks moved into packs, each its own git repository added as a submodule and trusted at a commit: `proxmox`, `unraid`, `docker` and `home-assistant`; the core keeps `playbooks/linux/` and `lib/`. A pack's folders are pages, so its playbooks are host commands and live view rows (ids `<pack>:<page>/<name>`, `<pack>:<name>` on the command line), run sandboxed with only their manifest's settings (§2, §13). The core comes first on a page, and `shell`/`command` are the core's alone (lint `pack-reserved`). `TARGET_PLATFORM` joins the `TARGET_*` keys, and `lib/docker.sh` falls back on `UNRAID_STACKS_DIR`/`DOCKER_STACKS_DIR`. The live view's chains run each step through h9g (`chain.ChainRun`), so a chain can mix packs; `linux/chain` is gone, and chain playbooks run steps from their own playbooks folder (`HOMELAB_PLAYBOOKS`), so packs can have them. Pack header plugins (`header_dir`, `allow_header`) are gone. `lint --all` checks every pack.
- **v2** (2026-12): **one playbook per action.** A command that does several things is a group (§2.1): a folder with `_group` (its header, a read-only `@default`), `_lib.sh` and one playbook per action; `h9g <host> <group> [action]` and `<group> help`. `ACTIONS`/`action_menu` are gone, and so are the terminal "What do you want to do?" menu and lint `no-actions`/`no-action-menu`. `@asks` is a bare list; `@values` and `@terminal` are `true`/`false`. `debug`, `guests`, `stack`, `create` and `actions` are group kinds (lint `needs-group`); `guests` is one playbook per guest verb, and a guest without a verb runs `describe`. New header keys `@settings` and `@mounts`: a pack's playbook gets only those, within its manifest (§13, lint `pack-grant`). New `config/access.local.json` allows or denies playbooks (§13.1). New lint codes `deep-folder`, `group-default`, `group-key`, `needs-group`, `pack-grant`. `container raw` on a compose container names the `stack edit` command instead of running it.
- **v2, live view** (2026-12): actions go where they act. `a` opens the action menu on the selected row (guest verbs, then the playbooks for that host or guest kind, one row per group action, each marked `read-only` or `changes`; `d` describes a playbook from its header, `h` shows its `--help`); the playbooks view and its `p` key are gone, and a group's action popup with them (§5.1). `:` only goes places. `0` shows every host's guests. The live view's own settings (refresh, logs in full view, mouse, playbook order) live in `~/.config/h9g/config.json` (`homelab_cli/prefs.py`), not `config/local.env`; `help` and the action menu follow the playbook order. Panes have a full view (`f`) and scroll sideways, tables scroll sideways with the first column kept, and the mouse works.
- **v3, guest of** (2026-12): `<PREFIX>_GUEST_OF=HOST:KIND/ID` (§7.2.4): a guest that is a host of its own gets that host's shell.
- **v3, live view `:`** (2026-12): `:` does anything a key or the action menu can (`:pve-ha logs`, `:pbs describe`, `:unraid actions`, `:unraid docker/plex update`, `:unraid compose web up`), not only goes places; what changes something asks first, as its key does. `a` on a host lists its action domains (`native`, `debug`, one per other pack), each its own view; the action menu is a list (j/k), `/` filters.
- **v3, compose** (2026-12): the docker pack's `stacks` is `compose` (resource `project`, results `project`; `stacks`/`stack` stay aliases). §15 gains `check` (the live view offers a playbook only where its check exits 0); §7.2.4 `<PREFIX>_PACKS`, a host's own packs; a playbook a host gets only for its guests is no host action, and has one name.
- **v3, docker** (2026-12): the docker pack's `networks`, `volumes`, `images` and `stacks` are v3 playbooks (§7.2.1), so their tables come from `resources` and the live view's hard-wired Docker views (`ui.RESOURCES`) and `hosts.DOCKER_PLATFORMS` are gone. §15 gains edits (`values` fills the form; `edit3_*` in `lib/edit.sh`), `h9g_change`, rows named by a word on the engine's command line, empty inputs that clear, and `guest:<kind>` playbooks run inside a guest (`H9G_GUEST`). `c` is free for playbook keys; `ctrl-a` is the live view's. Tables have marks (Space, Ctrl-A) and actions `marked` (updates' `upgrade`). Then the old `compose` and `tunnel` groups became `stacks` actions (`create`, `tunnel`, `tunnel-add`, `tunnel-remove`), the docker `debug` group a v3 playbook, recipes read `::h9g result` lines, and lint counts a platform's v3 `debug`.
- **v3, guests** (2026-12): a v3 resource can hold a host's guests (`"guests": [kinds]`, §15), so the guest verbs, keys and table come from its manifest; the old `guests` group answers only for the kinds no v3 resource has. The docker pack's `containers` (resource `container`, kind `docker`) replaces its `docker/guests` and `docker/container` groups, on Docker hosts and Unraid: `container info|edit|rollback|raw|compose|inspect` are guest verbs or actions on `docker/NAME` (`rename` and `update --restart/--cpus/--memory` are `edit`; `connect`/`disconnect` are `networks`'), and `update` (pull, `--then-restart` on Unraid templates) moved from Unraid's guests. Unraid's `guests` group is VMs only. `edit3_rollback`; list fields' empty kv line.
- **v3, recipes** (2026-12): chains are gone. A multi-step flow is a v3 action with `recipe` (§7.9), checked by lint `recipe` and run step by step through the runner; a pack's recipe names only its own actions. `@kind: chain`, `lib/chain.sh`, `chain_step`, `--then`, `HOMELAB_DENIED`, `HOMELAB_RESULT_FILE` and the live view's `r` builder are removed, and `result KEY VALUE` prints `::h9g result` lines (§9).
- **v3, Unraid VMs** (2026-12): Unraid's VMs are the unraid pack's v3 `vms` playbook (resource `vm`, `guests: ["vm"]`; start, shutdown, stop, reboot, reset, info, edit, raw), with its VM code in the pack's `lib/vm.sh`. The old `unraid/guests` group and the core's `lib/dockerguests.sh` are gone.
- **v3, Proxmox guests** (2026-12): the proxmox pack's guests are a v3 `guests` playbook (resource `guest`, kinds `ct` and `vm`; a bare VMID goes to it and it finds the kind), and every guest platform is v3 now: `route.POWER`'s mapping onto old `guests` groups, `ref_args`, `hosts.parse_guests` and the `--list` guest rows are gone; lint `guests-v3` replaces `guests-flags`, `guests-hidden` and `guests-edit`. `reboot --force` is a clean shutdown (a hard stop if it times out), then start.
- **v3, Proxmox create** (2026-12): the proxmox pack's `create` (`templates`, `ct`, and the `docker` recipe: a new container with Docker and ssh) and `ct-docker` (`for: guest:ct`: `status`, `install`, `ssh`) are v3; their `--list` template rows and prompts are gone. A recipe step can run inside a guest an earlier step made (`"guest": "{vmid}"`, §7.9).
- **v3, platform debug** (2026-12): the proxmox and unraid packs' `debug` groups are v3 `debug` playbooks (§8), so no pack has an old-format group or a page folder left. A pack's v3 playbook help says what it gets (`gets:`, and `also gets:` for an action granted more), as the old group help did.
- **v3, Docker code in its pack** (2026-12): `lib/docker.sh`, `lib/compose.py` and the Docker part of `lib/edit.py` (containers, compose files, Unraid templates, networks, volumes, images) moved into the docker pack's `lib/` (`docker.sh`, `compose.py`, `dkedit.py`). `lib/edit.py` keeps the shared part (`run()` takes a pack's handlers) and the Proxmox and libvirt plans; `lib/edit.sh` runs `$EDIT_PY`.
- **v3, edit plans in the packs** (2026-12): the Proxmox and libvirt plans moved into the proxmox pack's `lib/pveedit.py` and the unraid pack's `lib/vmedit.py`, so `lib/edit.py` is only the shared part; `run()` takes each module's options, and `lib/edit.sh` needs `EDIT_PY`. `tests/edit.py` runs with the packs.
- **v3, contexts stage 1** (2026-12): §7.10's first stage. A host's playbooks are those `for` its capabilities (`hosts.CAPS`, replacing `EXTRA_PAGES` and `GUEST_PAGES`); resources may declare `enter` (`exec`, `tty`, `is`, `when`; `ssh` is parsed and waits for stage 4), `probe` and `id_pattern`; the engine takes `kind/id` paths (`h9g pve ct/105 container/plex logs`), running a waiting probe only when the word needs its capability; the runner passes `H9G_CONTEXT`, `H9G_INNER` and `H9G_INNER_TTY` (`--h9g-context`, `--h9g-inner`, `--h9g-inner-tty`), which `lib/common.sh` takes as `SSH_INNER`/`SSH_INNER_TTY`. The proxmox pack's `guests` enters a `ct` and probes it for `docker`; the docker pack's `container` is entered with `docker exec`; `compose` is `for: ["docker"]` only and `dk_in_ct` is gone. The live view's action menu on a guest lists what runs inside it and runs it there.
- **v3, contexts stage 2** (2026-12): the live view enters a row (Enter; `o` for its first table), with an overview, Tab through its tables (an entry's new `open` key ranks first), breadcrumbs, the guests table's ENTER column, the guest verbs' keys on a guests table inside, and `:` paths (`:pve ct/103 container/web describe`); every run from a context view gets its arguments. `o` is now one of the live view's own keys (manifest `key`).
- **v3, contexts stage 3** (2026-12): the live view probes guests in the background (four at a time, daemon threads; answers kept five minutes, Ctrl-R clears them), shows what they found in the ENTER column (`✓ +docker`), reuses the answers when entering, and leaves out of a guest's action menu the playbooks a "no" rules out. `route.inside` builds a context from a row already listed and `route.knew` fills in answers already had.
- **v3, contexts stage 4** (2026-12): VMs are entered over ssh (§7.10 rule 5): a linked ssh config entry (`<PREFIX>_GUEST_<KIND>_<ID>_SSH`, written by the live view's "link ssh entry"), else an h9g host with the VM's address or `GUEST_OF`, else its address through the host (`TARGET_JUMP`, `<PLATFORM>_VM_SSH_USER`). The proxmox `guests` and unraid `vms` resources gain an ADDRESSES column and an `ssh` entry (and unraid a `docker` probe). §7.10 is no longer a Draft.
- **v3, notifications** (2026-12): §7.11 rule 5: `notify.json` channels (ntfy, Gotify, webhook, email, desktop), once per state change, quiet hours and a digest, secrets from the environment or a 0600 file, `t` in `:checks`.
- **v3, watches** (2026-12): §7.11. The live view runs every host's `watch` actions in the background (two at a time, each on its interval), shows the `Checks` count in its header, a `CHECKS` column on the hosts and `:checks`; the core's `debug health` (`dbg_watch`) watches every host; the `watches` setting turns them off.
- **v3, doctor** (2026-12): §8's `:doctor` (this machine) and `:<host> doctor` (address, DNS, port, ssh, guests) replace the Draft's `h9g <host> doctor` command (the CLI is a launcher).
