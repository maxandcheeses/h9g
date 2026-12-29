# The h9g standard

Version 3: every playbook is a v3 playbook (§15). This is the contract that playbooks, platforms and packs follow,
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
| **platform** | What runs on a host: `proxmox`, `unraid`, `haos`, `linux` (`hosts.PLATFORMS`). Its capabilities (`hosts.CAPS`) pick the playbooks the host gets. |
| **playbook** | A folder with a `playbook.json` (§15) under `playbooks/` or a pack's playbooks folder: one command, with one or more **actions** (`images` with `list`, `pull`...). Its `for` says which hosts get it. |
| **action** | One thing a playbook does, run by one script: ids are `[pack:]playbook/action` (§2.1). |
| **pack** | A git repository of playbooks, cloned into your packs folder (never part of h9g's repo), trusted at one commit (§13, [PACKS.md](PACKS.md)). The platforms' playbooks come as packs: `proxmox`, `unraid`, `docker`, `home-assistant`. |
| **command** | The word after the host: a built-in or a playbook. |
| **verb** | The word after a command that picks what it does: an action (`debug dmesg`). |
| **guest** | A VM or container on a host. Its **guest kind** is `ct`, `vm` or `docker`. |
| **kind** | A playbook's role (`kind`), which fixes what it must provide (§6). |

## 2. Command grammar

`h9g` is a launcher, like k9s: `h9g [-c VIEW] [--readonly] [--headless]
[--logoless] [--crumbsless] [--logs-full] [-r SECONDS]` opens the live view, `h9g version` and `h9g info`
print; it takes nothing else (`homelab_cli/__init__.py`). `-c` goes where
`:` would (one that goes nowhere exits 2 before the screen opens);
`--headless`, `--logoless` and `--crumbsless` hide the header, the logo and
the breadcrumbs (messages still show); `--logs-full` opens log panes in full
view for the run; `--readonly` offers and runs only read-only actions (the engine
refuses the rest) and refuses host and pack changes; the `readonly`
setting (`,` Read-only, `"readonly": true` in the prefs) makes every
session so, and the header's Runtime line ends `· READ-ONLY`. New features go in
the live view, never on the command line.

The grammar below is the **engine's** (`route.py`): how the live view names
a run, and how the tests drive it (`python3 -m homelab_cli.engine`, never
part of `h9g`):

```
[platform] <host> <command> [args]
```

- The **command** is a built-in (`info`, `logs`, `guests`, `help`: `route.HOST_BUILTINS`; and `--`), a playbook, or, on a host with guests, a **guest**: `h9g <host> <kind>/<name> [verb] [flags]` (§7.1). A word with a `/`, or on Proxmox all digits (a VMID), is always a guest; any other word is only ever a command. Command names (playbook names and `aliases`) match `^[a-z][a-z0-9_-]*$` (lint `manifest`), so the two never clash. A bare word that isn't a command but names a guest is an error that spells the guest form; it is never run as the guest. A host gets the playbooks whose `for` matches its capabilities (`hosts.CAPS`, §7.10), in the core and in every usable pack, by `name` or `aliases`. Every host is `linux`, so a platform only adds or overrides. The core comes before packs and packs come in name order; a pack playbook that loses a name to another is `<pack>:<name>`, and every pack playbook also answers to `<pack>:<name>`. `shell` and `command` only ever come from the core (`route.CORE_ONLY`). `hidden` playbooks are never commands.
- After the command the first word picks the action (§2.1); the rest are its inputs as `--flags` (§15), and on an action `on` a kind, the row it acts on.
- `h9g <host> -- COMMAND` runs the core's `command` playbook.
- Host commands and the live view MUST NOT ssh from Python: they run a playbook (the core's or a pack's) with `TARGET_*` settings (`route.py`). New remote behaviour goes in a playbook.
- Pack playbooks are host commands like the core's, and run as packs (§13): checked again before every run, sandboxed, with only the settings and mounts their manifest grants each action, within the pack's `env`.
- A playbook `config/access.local.json` denies (§13.1) isn't a command: `help` leaves it out (and says how many it hid), and naming it says why it won't run.
- The CLI exits 2 for a usage error (unknown host, command or option: `route.RouteError`, argparse) and 1 when something fails along the way.
- The CLI's only guest grammar is §7.1: a guest id, then one of the guest verbs, which `route.run_guest_action` maps onto the guests resource's actions. `help` is made from the manifests (`clihelp.py`).

### 2.1 Actions

A command that can do several related things is one playbook with several
actions. Each action is its own script, with its own inputs, grants (§13)
and access rule (§13.1).

```
packs/docker/playbooks/images/
  playbook.json   name, description, for, kind, default, resources, actions (§15)
  _lib.sh         code its actions share (sourced; never runs)
  list.sh         an action's script: docker:images/list
  pull.sh         another
```

- **Grammar.** `h9g <host> <playbook> [action] [args]`. The first word, if it names an action, picks it; `--action ID` does too (the live view, recipes and the guest verbs use that); `--list` alone picks a `list` action. Otherwise the playbook's `default` runs, which MUST be read-only (lint `manifest`). `h9g <host> <playbook> help` lists the actions, each with what it changes and, for a pack's, the settings and mounts it gets (`route.group_help`). `discovery.pick_action` is the one place this is decided, and the runner applies it, so every way of starting a playbook agrees.
- **One level.** A playbook is one folder right under its playbooks folder; its scripts are in that folder. Folders and files starting with `_` or `.` are never playbooks or actions.
- **Actions** are read-only unless they say `changes` (§15). One that changes things plans first and runs its change only after a confirm or `--yes` (§5).
- **`_lib.sh`** holds what the actions share: sourcing `lib/` and the connection. Each script sources it (`source "$(dirname "$0")/_lib.sh"`), then does its one thing. h9g has checked its inputs before it starts (§15), so there is no flag loop.
- **Reserved names.** `shell`, `command`, `debug` and `guests` (§6).

## 3. Playbook folder

- **Location and id.** A playbook lives at `playbooks/<name>/` (the core's) or `<pack>/playbooks/<name>/`, with a `playbook.json` whose `name` is the folder's. Its actions' ids are `<name>/<action>`, a pack's `<pack>:<name>/<action>`. Anything else executable under a playbooks folder is never run (lint `old-format`).
- **Scripts** MUST be executable (a pack's committed `100755`) and start with a `#!` line. Shell scripts are bash 3.2 compatible.
- **The manifest** is the whole header: every key is §15's. h9g reads nothing from a script's comments.
- **Reserved names**: `shell`, `command`, `debug` and `guests`. Their kinds are in §6. `shell` and `command` are the core's alone (§2).

## 4. Runtime

- **Environment.** The keys of `config/defaults.env` then `config/local.env`, with the shell overriding only those keys. Also every `HOMELAB_*` variable from the shell, and always `HOMELAB_ROOT`, `HOMELAB_LIB` and `HOMELAB_SCRIPT_ID`. Packs get only the keys their manifest lists ([PACKS.md](PACKS.md)).
- **Working directory**: the repo root. The repo is read-only in container mode, so playbooks MUST NOT write to it. Changes to `config/` are made by the CLI (`hostedit.py`: `h9g hosts ...`, the live view's `n`/`e`/`X` and `,`).
- **Exit codes.** `0` success (including `--help`), `1` failure (`die`) or a change that was declined, `2` usage error (an unknown flag or action, an input that fails its type, both caught by h9g before the script runs; or `usage_error` in the script: a value it refuses), `3` a plan with nothing to change (§15), and `130` interrupted (the INT trap in `lib/common.sh`).
- **Ctrl-C.** Shell scripts MUST source `lib/common.sh` and keep its INT trap (lint `int-trap`). Overriding it needs a reason written next to it (`# homelab-lint: allow int-trap (reason)`). The CLI kills a playbook 3 seconds after Ctrl-C anyway (`supervise.py`).

## 5. Interaction

- **Ask, don't assume.** Anything an action can't know for sure is an input (§15), with the configured value as its default (`{"setting": "X"}`). h9g asks for it: the live view in a form, the engine at a terminal for a required one. Scripts MUST NOT prompt (lint `v3-prompt`).
- **One input per question**, so every run can be unattended.
- **Without a terminal**, inputs take their defaults, and a required one nobody gave is a usage error (exit 2).
- **State changes** plan first, then ask (§15 Phases). Only `--yes` skips the confirm. The live view passes `--yes` only after the user picks Run, or Save on an edit's form (§5.1).
- **Typed values** are checked by their input's `type` and `pattern` before the script runs; a script still checks a value against a strict pattern before it reaches a remote command when its type allows more (`dbg_valid_unit`, `hosts.GUEST_RE`). The only exception is the `command` kind, whose whole job is to run the command given after `--`.
- **`--help`** is made from the manifest and runs nothing (`clihelp.py`).
- **Several actions** are one playbook (§2.1), with a read-only `default`. Don't build a menu or a dispatcher inside one script.

### 5.1 In the live view

The live view runs a playbook in popups and never leaves the screen to do it
(`homelab_cli/playform.py`). It needs nothing beyond the rules above, and
works from each action's `inputs`, `values` and `terminal` (§15).
The action menu (`a`, `homelab_cli/uimenu.py`) lists every action as its
own row: one per action that
`config/access.local.json` allows (§13.1), the playbook's `default` first, so there is
no action list to pick from first. The rows are in tabs: what the live view does itself (and a playbook with one
action) first, a guest's power verbs, then one tab per playbook. A row that changes something says `changes`; under the
list the selected one says `read-only` or `changes, asks first`, with up to two lines of its description. `d` there describes the action from its manifest
alone (never running it):

1. **Action.** Picked in the action menu, by its `key` on a table, or with `:`. An action `on` a kind gets the selected row (`H9G_TARGET`). A guest's action menu also lists the host's actions that name a guest of its kind (a required `ref` input `of` the guests' resource, like the proxmox pack's `snapshots create --guest`): they run on the host with that input given, and the form asks the rest. An input the run's arguments already give is never asked.
2. **Questions.** The action's `inputs`, in order, by type (`homelab_cli/inputs.py`):
   - a `choice` is a choice, with "(default)" sending nothing;
   - a `bool` is yes/no;
   - a `ref` is picked from the rows of the resource it names (Enter opens
     them as a list; `/` filters); the other types are typed, and a `secret`
     shows as dots;
   - a `list` is a list field. Enter opens its items in a popup
     (`uiform.ListEdit`): `n` adds, Enter edits, `X` removes, Esc is done;
     each item is checked like any other answer.
   - An edit (an action with `values`) fills the form from what is there
     now: the live view runs its values action (read-only, `kv`) and starts
     each field at its line, then sends every field and every item (an
     emptied list as one empty value), so what the form shows is what the
     action gets. It changes only what differs, and says so when nothing does.
   A form taller than the screen scrolls.
3. **Run.** A read-only action (every playbook's `default`) runs as it is,
   its output in a pane. An action with `changes` runs its plan phase first
   and shows the plan under "It will run:" with Run/Cancel, Cancel
   focused; only Run (or `y`) applies it with `--yes`, its output streamed
   into a pane. An edit applies on Save. Errors (a usage error or a refusal)
   show in that pane.
4. **Recipe** (an action with `recipe`, §7.9): a row of the action menu
   like any action. Its plan is its list of steps, in the same Run/Cancel;
   Run runs the steps in one pane, each with its own plan in the output.

So a state change MUST plan before it runs (§7.7), and MUST NOT need a
terminal once its inputs are given. Actions that do need one (an
`$EDITOR`) say `"terminal": true`. Only those and the `shell` and `command`
kinds leave the screen; every other action asks in popups
(`Spec.runs_inside`). A terminal action (in the live view, a pane) first
asks its required inputs in a form; picked from `a` it asks every input
(`compose edit`'s `--file`, a guest's shell as). The guest power verbs (§7.1) take the same plan →
Run path. `e` edits the selected row on every table (§7.8): on a guest it
is the `edit` guest verb, on a resource its `edit` action, on hosts
`hosts edit`. `:<host> <guest> edit` does the same.

### 5.2 Keys

The live view's keys follow k9s: Shift+letter only sorts, what deletes or
kills is on Ctrl, and everything else is a lowercase key or a row of the
`a` menu.

| Key | On rows |
| --- | --- |
| Enter, `o` | open (a context: §7.10) / open inside: enter and open its first view |
| `d` / `h` | describe / help |
| `l` / `s` / `e` | logs / shell / edit |
| `u` / `x` / `r` | start (up) / shutdown / reboot (compose: up / - / restart) |
| Ctrl-K | hard stop (kill) |
| Ctrl-D | remove, delete, down (packs, networks, volumes, images, compose; a host: Remove host in `e`'s popup) |
| `n` | new, add, pull |
| `a` | every action (reset, update, prune, connect, pull, roll back...) |
| Space / Ctrl-Space | mark the row / clear the marks |
| `[` `]` `-` | the view before / after / the last one |
| Ctrl-A | aliases: every `:` word here, its other names (`aliases`, a resource's kind) and key |
| `0` | every host's guests |
| `1`-`9` | only the hosts with that tag (rule 13) |
| Ctrl-G | switch host, keeping the kind of view (rule 13) |
| Shift+letter | sort by the column with that letter (underlined in its header; again: reversed) |
| `/` | filter: words ANDed, each a regex (plain text when it isn't one); `!word` inverts; `col=value`, `col!=value` one column |
| Ctrl-Z / Ctrl-W | only bad rows (stopped, unhealthy, failing) / wide columns (guests: `TREND`, rule 15) |
| Ctrl-F | port-forward a port of the host, guest or row (rule 10; `:pf` lists them) |
| `c` / Ctrl-Y | copy the row as you'd type it (`ct/105`, `container/plex`, a host; marked rows: all of them) / the whole row, tab-separated (rule 11) |
| Ctrl-S | save the rows in view (CSV or JSON; rule 11) |
| Ctrl-R / Ctrl-P | reload now / freeze: no reloads until Ctrl-P again (rule 11) |
| `y` | view: the row's definition (rule 14) |
| Ctrl-T | attach: a guest's console or main process, in a pane (§7.1) |

The header shows the main keys only, in two groups, each under its name:
first h9g's own, the same five in the same order in every view (`esc a : /
?`; in a pane the ones that don't work there greyed out, never left out),
then the context's (the view in view, `guests(pve)`, with a table's own
action keys): ten at most (`HEADER_KEYS`), and on top of those your own
hotkeys and the host tags. `?` lists every key, so a key the header leaves
out (marks, `y`, `0`, Ctrl-F, `[` `]`...) must be there. A view always lists
the same keys in the same order: a key that doesn't apply to the selected row
is greyed out, not dropped, and labels don't change with the row, so the
header never shifts as you move. Whether the logo shows depends on the width
alone. So does a narrow header: when h9g's keys would leave the context's
less than two columns, the info values get less room, in every view alike.
`?` shows the same two parts, the
context's first; when they don't fit it scrolls (j/k, PgDn/PgUp, g/G) and any
other key closes it.

1. **Manifest keys.** An action's `key` (§15) is a lowercase letter or
   `ctrl-<letter>` (Shift+letter sorts and digits pick hosts), never one of
   the live view's own (`manifest.TAKEN_KEYS`: `a b c d f g h j k o q s y`,
   Ctrl-A/C/E/F/G/H/I/J/L/M/P/R/S/T/W/Y/Z; Ctrl-G is the host switcher and
   Ctrl-T attaches), and unique on its table (an action on the
   kind and one on nothing share it). `u x r n e l` Ctrl-K and Ctrl-D are
   for actions, in the meanings above. Lint `bad-key`.
2. **The terminal.** While the screen is open, h9g keeps cbreak mode (so
   Ctrl-C stays an interrupt) and turns off, through termios, `IXON` (so
   Ctrl-S/Ctrl-Q arrive), `VSUSP` (Ctrl-Z), `VDSUSP` (Ctrl-Y, BSD/macOS),
   `VSTATUS` (Ctrl-T, BSD/macOS) and `IEXTEN` (Ctrl-V/Ctrl-O). They come
   back on exit and while it leaves the screen for a terminal action
   (`ui.own_keys`). Ctrl-Space arrives as NUL.
3. **Sort letters.** A header's letter is the first letter of its name no
   header before it took, never `G` (the last row).
4. **Marked rows.** With rows marked (on guests and resource tables), an
   action key or a row of `a` runs on all of them (`bulk.py`): `a` offers
   only what every marked row has; inputs are asked once; every row's plan
   phase runs (nothing changes) and the combined plan is one confirm; then
   the rows with something to change run with `--yes`, four at a time, in
   one pane, each line prefixed with its row and a line as each ends; the
   summary says ok or failed per row, and the failed rows stay marked. Each
   row's run is its own (access, sandbox, the runs history). An action with
   `marked` (§15) instead gets every marked id at once. Edits and terminal
   actions go one row at a time.
5. **Wide columns.** A resource column written `{"name": "ID", "wide":
   true}` (§15) shows only in wide mode (Ctrl-W), kept per table kind for
   the session; filters look at it either way. The `id` column can't be
   wide.
6. **Logs panes.** In a logs pane `0`-`9` pick a time range (`0` the last
   lines, `1` 1m, `2` 5m, `3` 15m, `4` 30m, `5` 1h, `6` 3h, `7` 6h, `8` 24h,
   `9` all), `t` toggles timestamps and `p` the previous run: each starts
   the stream again with the logs inputs (§7.1); one the action doesn't
   declare keeps the stream it had and says why. `m` puts a dim marker line
   with the time in, Ctrl-S saves the text to
   `~/.local/state/h9g/logs/<subject>-<time>.log` (0600), `c` copies the
   lines in view (or the match) to the clipboard with OSC 52. `l` with
   guests marked follows all of their logs in one pane, each line
   `[name] ` in a colour of its own (a compose project's `logs` already
   merges its services).
7. **Hotkeys.** `~/.config/h9g/hotkeys.json` (`homelab_cli/hotkeys.py`,
   `docs/hotkeys.example.json`) binds your own keys:
   `{"<kind>": {"<key>": "<playbook>/<action>"}}`, a resource kind or
   `host` (the hosts table). The playbook (its name, an alias or
   `<pack>:<name>`) declares the kind and the action is `on` it. A hotkey
   runs like the action from `a`: its form, its plan and confirm, its sandbox
   and the access rules (a denied one is refused and says so). There are no
   free-form commands. A key follows rule 1 and can't be one of the view's
   own keys for that kind (the hosts table's `n l s`, a guests table's
   `u x ^K r e l s`) or one an action on the kind already has. Lint
   `bad-hotkey` (`python3 -m homelab_cli.lint --hotkeys [FILE]`) checks the
   file; the live view reports a broken binding when it starts (and in `?`)
   and leaves it out.
8. **`:xray`.** Every host as one tree (`homelab_cli/xray.py`): a host opens
   into its guests and its tables, a guest or row that can be entered
   (§7.10, its probes) into the tables inside it, a table into its rows.
   Each level loads when it is first opened, in the background (`…` while it
   loads), with the same list actions the views run; an error shows on its
   node. Enter, `→` or `+` open; `←` or `-` close, or go to the parent;
   `*` opens a node and three levels under it; Ctrl-R loads it again; `d`
   describes, `o` opens the node's own view (where all its keys are), `l`
   `s` and the power keys work on hosts and guests. The tree keeps its
   order (Shift+letter doesn't sort it); `/` filters the open rows.
9. **`:pulse`.** A row per host (`homelab_cli/pulse.py`): reachable or
   not, CPU (the 1-minute load per CPU), memory and disk in use with a
   sparkline of the last 30 samples, the load, uptime, its guests
   running/all, its watch findings (§7.11) and its open forwards. The
   numbers come from the host's `debug` playbook's hidden read-only `pulse`
   action (`kv` lines `cpus load cpu mem disk uptime`: `dbg_pulse` in
   `lib/debug.sh`, `/proc` and `df` in one ssh), run on every refresh, six
   hosts at a time; an unreachable host isn't asked, and a debug without
   `pulse` leaves its numbers out. Enter opens the host's guests.
10. **Port-forwards.** Ctrl-F (or the `port-forward` row of `a`, `:<host>
    [kind/name] port-forward`) on a host, a guest with an address, or a row
    with a `PORTS` column asks for the port (the row's published ports, or
    typed) and a local one (empty: the same, or the next free), then the
    live view runs, on your machine, `ssh -N -o ExitOnForwardFailure=yes
    -o BatchMode=yes -L 127.0.0.1:LOCAL:TO:PORT [-J JUMP] [-p P] -- DEST`
    (`homelab_cli/forward.py`). This is the one ssh h9g starts itself, and
    the only exception to "h9g never connects to a host itself, a playbook
    does": it is built
    only from the `TARGET_*` settings a playbook there would get (the
    host's, or a VM's entered over ssh with its `TARGET_JUMP`), every value
    checked, never a remote command, bound to 127.0.0.1. TO is `127.0.0.1`
    on the host or in a VM entered over ssh, a guest's address through its
    host, or for a row inside a container (one level in) that container's
    address. `:pf` lists the forwards (`d` the ssh command, Ctrl-D stops
    one); quitting, SIGTERM or SIGHUP stops them all; a refused forward
    says why; a `--readonly` session refuses them. Lint `own-ssh` keeps any
    other ssh out of h9g's Python (`ssh -G`, which only prints the config,
    is allowed).
11. **Copy, save, freeze.** On every table `c` copies the selected row as
    you'd type it after a host (a guest's `kind/id`, a resource row's
    `kind/id`, a host's name, a run's title; with rows marked, every marked
    one, space-separated) and Ctrl-Y the row's cells, tab-separated, both
    with OSC 52 (the terminal does it, over ssh too). Ctrl-S saves the rows
    in view (after the filter and sort, the columns shown) as CSV or JSON in
    `~/.local/state/h9g/tables/<view>-<time>.csv|json`, mode 0600. Every
    text pane (describe, logs, a run's output) has `c` (the lines in view,
    or the match) and Ctrl-S (`~/.local/state/h9g/<pane>/`). Ctrl-P freezes
    a view: nothing reloads it, the timer or events (§7.12), and
    its title says `FROZEN`; Ctrl-R still reloads it once.
12. **Skins and column views.** Settings (`,`) has a Skin row: `dark` (the
    default), `light`, `solarized`, `mono` (no colour: bold, reverse and
    dim only), or a file `~/.config/h9g/skins/<name>.json`
    (`docs/skin.example.json`): `base` (a built-in skin) and `colors`, each
    slot of `uidraw.Theme.SPEC` (`logo`, `border`, `title`, `sel`, `ok`,
    `warn`, `bad`, `dim`, `filter`, `match`...) an object of `fg`, `bg` (-1
    or `"default"`, 0-255, or a colour name) and `attrs` (`bold`,
    `underline`, `dim`, `reverse`). On an 8-colour terminal a number becomes
    the nearest of the 8. The list repaints the screen as it moves; the pick
    is saved as `"skin"` in the prefs. An unknown skin, slot or colour is
    reported (at start and in `:doctor`) and falls back: the slot to its
    base's, the skin to `dark` (`homelab_cli/skins.py`). Settings' Columns
    row (`:columns`; on a resource table, that table's) picks a resource
    table (§15 `resources`, named `<playbook id>/<kind>`), then orders its
    columns and makes each shown, wide-only (rule 5) or hidden; the `id`
    column always shows. It is saved as `"columns"`: `{"docker:images/image":
    ["IMAGE", "SIZE", "ID:wide", "USED-BY:hidden"]}`, the shortest list that
    gives the layout; columns it doesn't name keep the playbook's order and
    state after it, and names the table doesn't have are ignored. Filters
    still look at hidden columns; Ctrl-S saves the columns shown.
13. **Host tags and the switcher.** A host's tags are `<PREFIX>_TAGS`
    (`prod,lab`: a-z, 0-9, `_`, `-`; never a host's name, since `:hosts
    WORD` means either; the host form's Tags field, the engine's `hosts
    add|edit --tags`). The hosts table gets a TAGS column when any host has
    one, and `/tag=prod` filters by it. `1`-`9` show only the hosts with the
    first nine tags, in the Tag order setting (`"tag_order"`; the rest
    alphabetically), listed first in the hosts' header keys; the same digit
    again shows every host. On every host's guests (`0`, which keeps the
    hosts' tag) a digit keeps that view. `:hosts TAG` does the same when no
    host is called TAG; `:hosts` shows every host. Ctrl-G (`:switch host`)
    lists the hosts (`/` filters by name, platform or tag); the one picked
    opens in the view of the same kind (its guests, a resource table by
    title, an action domain) when it has it, else its guests or describe,
    and says so.
14. **The view pane.** `y` on a row of a resource table (or a guest whose
    resource has one) runs the resource's `view` action (§15: read-only,
    `on` the kind, `output: text`, no inputs, no terminal) and shows what
    it prints in a pane like describe's (search, full view, ←/→, `c`,
    Ctrl-S, Ctrl-R), coloured by the action's `lang` (`json`, `yaml`,
    `ini`, `xml`, `sh`, or `text`: keys, strings, numbers, comments and
    tags, one line at a time; `homelab_cli/syntax.py`). `e` in it opens the
    row's edit (its `edit` action) when it has one. A table without a
    `view` shows no `y`. The platform packs' views: Docker's `inspect` on
    containers and `json` on networks, volumes and images (`docker ...
    inspect`: json), compose's `show` (the compose and override files:
    yaml), Proxmox's `config` (`pct`/`qm config`: ini), Unraid's `xml`
    (`virsh dumpxml`: xml). The action is a row of the row's action menu
    (`a`) too.
15. **Metrics.** A guest's list row carries its CPU and memory (`CPU`,
    `MEM` of `MAXMEM`: docker stats, Proxmox's cluster resources), so there
    is no separate stats action: each refresh of a view that lists a guest
    (its host's guests, `0`, a guests table in a context) keeps a sample,
    the last 30 per guest, only while such a view is open, in memory only
    (`homelab_cli/metrics.py`; never written, gone when h9g quits). Only a
    source that reports CPU gives samples (live use; an Unraid VM's memory
    is its size). `d` shows them first as sparklines (`▁▂▃▄▅▆▇█`, ASCII in
    ASCII mode) with the last value; Ctrl-W on the guests table adds a
    `TREND` column (the last CPU samples) that sorts by the last one.
    Every table sorts numbers with units (`12.5%`, `129MB`, `544MiB`, a
    `used/limit` pair by its first part) as numbers. `:pulse` draws its
    host tiles' sparklines the same way.

## 6. Playbook kinds

| `kind` | Reserved names | MUST |
| --- | --- | --- |
| `shell` | `shell` | an action with `"interrupt": "passthrough"` (lint `shell-interrupt`); open a login shell with `ssh_shell` |
| `command` | `command` | hidden, `"interrupt": "passthrough"`; run exactly the command after `--` (the `--` built-in), never ask for one (a session is `shell`) |
| `debug` | `debug` | actions that stay read-only: no `changes`, no restarts, writes, free-form commands, or anything that wakes sleeping disks (lint `debug-writes`). An `overview` action, which is the `default` (lint `debug-default`). Fixes go in separate confirmed actions elsewhere (§8) |
| `guests` | `guests` | hidden, with a resource that has `"guests": [kinds]`: the backend of the live view's guests table and the guest verbs (§7.1) |
| `actions` | (none) | several related actions with a read-only `default` (snapshots, backups and updates, §7.3 to §7.5, are these) |
| `stack` | (none) | §7.2: one action per stack verb |
| `create` | (none) | §7.6: a `ct` or `vm` action that changes something, and a read-only default (`templates`) |
| `script` | (none) | anything else: the general rules only |

## 7. Verb sets

A verb set is shared by every platform that has it: a new platform reuses it,
and doesn't invent synonyms.

### 7.1 Guest verbs

`h9g <host> <kind>/<name> start|shutdown|stop|reboot|reset|info|shell|logs|edit`,
and the live view's guest keys (`u x` Ctrl-K `r`, describe, `s`, `l`; reset and update in `a`: §5.2). The kinds per platform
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
| `shell` | a shell inside (container) or the serial console (VM); `--shell bash\|sh\|ash\|zsh\|PATH` and `--user NAME` where it takes them | no |
| `attach` | its console or main process: the pane's first line says how to detach | no |
| `logs` | its log: `-f` follows, `--lines N`; `--since 5m\|1h\|all`, `-t` timestamps, `-p` the run (boot) before, where the action declares them | no |
| `edit` | its settings, from what it has now (§7.8); `edit --raw` opens its definition in an editor, `edit --rollback` puts back the kept container | yes |

`shell` and `attach` are `terminal` actions without `changes` (lint
`manifest`). `shell`'s only inputs are the optional `shell` and `user`:
without them it is the platform's usual shell (bash, else sh); the live
view's `shell as` (a row of `a` and a `:` word) asks them, and `s` on that
guest uses what you picked until h9g quits. `attach` is Ctrl-T; it reaches
the guest's own console (`docker attach --sig-proxy=false`, Ctrl-P Ctrl-Q;
`pct console`, Ctrl-A Q; `qm terminal` and `virsh -e '^O' console`, Ctrl-O),
never with Ctrl-], which closes h9g's pane.

`stop` and `reset` are the hard versions of `shutdown` and `reboot`.
`--force` only means "hard-stop if a clean shutdown times out", never "skip
the question" (that is `--yes`). A kind may offer a subset (an Unraid VM has
no `logs` or `shell`).

A logs action (a guest's, or a `debug` playbook's `logs` for the host's
system log) may declare the optional inputs `since` (`"pattern":
"[1-9][0-9]*[mh]|all"`: from this long ago, or every line), `timestamps`
and `previous` (bools: each line's time; the logs of the run or boot
before this one). The engine passes `--since`, `-t` and `-p` only to an
action that declares them; to one that doesn't, it refuses (exit 2,
"`<what>` can't do `--previous`") before anything runs. A platform that
can't (docker keeps one log per container: no `previous`) leaves the input
out. `lib/common.sh`'s `log_journal_args` maps them to `journalctl`
(`-S -5min`, `-o short-iso-precise`, `-b -1`); with `since`, every line from
then on, not the last `--lines`.

| Verb | proxmox ct / vm | unraid docker / vm | docker host | k3s (Draft) |
| --- | --- | --- | --- | --- |
| start | `pct/qm start` | `docker start` / `virsh start` | `docker start` | scale to the last replica count |
| shutdown | `pct/qm shutdown` | `docker stop -t` / `virsh shutdown` | `docker stop -t` | scale to 0, wait |
| stop | `pct/qm stop` | `docker kill` / `virsh destroy` | `docker kill` | delete pods `--grace-period=0` |
| reboot | `pct/qm reboot` | `docker restart` / `virsh reboot` | `docker restart` | `rollout restart` |
| reset | stop + start | kill + start / `virsh reset` | kill + start | delete pods |
| info | `config`, `pending` | `inspect` / `dumpxml` | `inspect` | `describe` |
| shell | `pct enter` / `qm terminal` | `docker exec` / (none) | `docker exec` | `kubectl exec` |
| attach | `pct console` / `qm terminal` | `docker attach` / `virsh console` | `docker attach` | `kubectl attach` |
| logs | journal | `docker logs` / (none) | `docker logs` | `kubectl logs` |
| edit | `pct/qm set`, `resize` | `docker update` or re-create / `virsh define` | `docker update` or re-create | (Draft) |

On k3s the guest is a deployment (kind `ct`).

### 7.2 Stacks

`h9g <host> stack <verb> [STACK]`, a compose project on a host
(the `docker/stack/` group, on every Docker platform: one playbook per verb).

`list status plan pull up down restart logs edit new rollback`

- `list` is the `default` and read-only. Stacks are the projects `docker compose ls -a` knows, plus directories under `<PREFIX>_STACKS_DIR` (for the host's setting: `UNRAID_HOST` → `UNRAID_STACKS_DIR`; `TARGET_KEY` names it) or `--dir` with a compose file that isn't up yet. Never guessed.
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
| `compose` (aliases `stacks`, `stack`) | `project` (PROJECT), entered: its services (§7.2.5) | `list status show plan up pull restart down logs edit new rollback` (§7.2) |
| `services` (`for: ["compose-project"]`) | `service` (SERVICE), inside a project (§7.2.5) | `list status config logs restart scale pull recreate`, `events` (hidden) |
| `image-updates` (alias `outdated`) | `image-update` (IMAGE) | `list update`, `watch` (hidden) (§7.2.6) |
| `containers` (hidden) | `container` (ID), `"guests": ["docker"]`: the host's guests (§7.1, §15) | the guest verbs `info logs shell attach start shutdown stop reboot reset edit raw rollback update`, and `inspect compose`, `values` (hidden) |

- `rm` refuses what is in use and Docker's own networks; `prune` lists exactly what it would remove and removes those names, never `docker ... prune`.
- A container's `edit` (the guest verb, `h9g nas docker/plex edit`) changes every setting, in place where Docker can (name, restart policy, limits, networks) and by a re-create otherwise (§7.8); a compose container's change goes into its compose file and an Unraid template container's into its template. `raw` edits a compose container's file; `update` pulls its image (a compose container: the one its compose file names; `--then-restart`: Unraid's `update_container` re-creates a template container on it), and `recreate` re-creates it with the same settings on the image there now. A container joins or leaves a network with `networks connect`/`disconnect`.
- The name comes after the verb (`h9g nas networks inspect lan`) or as its flag (`--network lan`).

### 7.2.2 Writing compose files

Playbooks that write a stack's files from a form, not an editor (so they
run in the live view's popups and in recipes): the docker pack's `compose`
actions `create`, and `tunnel`, `tunnel-add` and `tunnel-remove` on a stack
(v3, §15: the plan is shown, then applied).

1. **Made locally, checked on the host.** The docker pack's `lib/compose.py` (python3 3.9+, standard library, run locally) turns flags into YAML; every value is checked against a strict pattern first and a refusal exits 2 naming the `--flag`. The file is then checked with `docker compose config` on the host (a temporary file, removed after) before the plan is shown; nothing is written when that fails.
2. **Show, confirm, keep.** The plan prints the commands and the whole file; a file that is replaced is kept as `<file>.homelab-bak`. Nothing is deployed: `stack up` does that (and shows its own plan).
3. **Not someone else's file.** `compose create` refuses a project folder that already has a compose file unless `--replace`; `tunnel-add` refuses an override it didn't write (its first line names it) unless `--replace`, and `tunnel-remove` only moves aside one it wrote.
4. **Secrets** (rule 9 of §7.8). A token goes only into the stack's `.env` (written mode 600, through a mode-600 local copy that is removed), and the compose file refers to it (`${TUNNEL_TOKEN:?...}`). It is never printed, in the plan (`TUNNEL_TOKEN=••••••`), an error or a `result`, and it is a `secret` input (§15). Leaving the flag out keeps the token already in `.env`. `status` says whether one is set, never what it is.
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

### 7.2.5 A project's services

A compose project is a context (§7.10): its row is entered without a new
connection (`"enter": {"*": {"is": ["compose-project"], "open":
"service"}}`), so Enter on a project in the live view opens its overview
and `o` its services; the engine takes the path (`h9g nas project/web
services`, `h9g pve ct/105 project/web services restart db --yes`). Inside
it only playbooks `for: ["compose-project"]` apply: the docker pack's
`services`, which reads the project's name from `H9G_CONTEXT`'s last
`project/NAME` (the part before it, if any, is where Docker is: `ct/105`).

1. **The table** (`service`, id `SERVICE`): `SERVICE IMAGE REPLICAS PORTS
   STATUS`, every service in the compose file (`docker compose config`)
   with its containers (`docker compose ps -a`): `REPLICAS` is running of
   all (`1/2`), `PORTS` what is published, `STATUS` `running`, `partial`,
   `exited` or `not created`.
2. **Read-only**: `status` (`d`: its containers), `config` (`y`: its part
   of the compose file, `lang: yaml`), `logs` (`l`; the inputs of §7.1's
   `logs`).
3. **Changes**, each one service (`--no-deps`), planned and confirmed:
   `restart` (`r`), `scale` (`--replicas N`, 0-100: `docker compose up -d
   --no-deps --no-recreate --scale SERVICE=N SERVICE`), `pull`, `recreate`
   (`up -d --no-deps --force-recreate`). Nothing else in the project
   changes, and the compose file isn't edited: the next `compose up` goes
   back to what it says (scale included).
4. **Events** (§7.12): its `events` follows `docker events` for the
   project's containers (`label=com.docker.compose.project=NAME`), as `KIND`
   `service`, so the table reloads when one of them changes.

### 7.2.6 Image updates

The docker pack's `image-updates` (alias `outdated`; not `updates`, which
is the core's package updates on every Linux host) checks each image a
container runs against its registry.

1. **The table** (`image-update`, id `IMAGE`): `IMAGE CONTAINERS STATUS
   LOCAL REMOTE CHECKED` (`age`: when it was checked). `STATUS` is `up to
   date`, `update available` (the registry's digest for the tag is none of
   the image's here), `pulled, not running` (a container runs an older
   image than its tag: it wasn't re-created), `pinned` (named by digest),
   `local` (never pulled: built here) or `unknown: why`. The registry's
   digest comes from `docker buildx imagetools inspect` on the host (20 s
   at most per image where it has `timeout`); without buildx, Unraid's own
   update check (`unraid-update-status.json`) answers.
2. **Asked seldom.** `list` has `"cache": "6h"` (§15): the registries are
   asked at most every 6 hours per host; Ctrl-R on the table asks now. Its
   hidden `watch` (6h, cached too) warns for each image with an update or
   pulled and not running, so `:checks` and notifications show them.
3. **`update`** (`u`; the marked rows, or `--image` once per image): one
   plan for all: `docker pull` each image, then re-create what runs it:
   compose services through their project (`docker compose -p P -f F... up
   -d --no-deps SERVICE...`, one line per project, from the containers'
   compose labels), Unraid template containers with Unraid's
   `update_container`. Any other container is named in the plan: it keeps
   its image until it is re-created (`e` on it, §7.8). Names and paths from
   the labels are checked; an unusual one is refused (exit 2). Its run
   forgets the cached list.
4. The guests table keeps what it showed before: Unraid's `[update
   available]` and `[new image pulled]` in a container's INFO. It reloads
   every few seconds, so the registry check lives here, not there.

### 7.3 Snapshots

A platform with snapshots has a `snapshots` playbook (kind `actions`) with
a `snapshot` resource; the proxmox pack's is the first. Its table, one row
per snapshot of each of the host's containers and VMs (`pct/qm
listsnapshot`, cached 5 minutes: §15 `cache`), is `ID GUEST NAME TAKEN
CURRENT DESCRIPTION`. `ID` is `VMID@NAME`, `TAKEN` is the age, and
`CURRENT` marks the snapshot each guest runs from now.

1. **`create`** (`n`; and the guest's action menu, §5.1 rule 1): `--guest`
   (a `ref` of the guests), `--name` (none: `h9g-YYYYMMDD-HHMM`; a letter,
   then letters, digits, `_` or `-`), `--description`, and `--vmstate`
   (a running VM's memory too; refused on a container). A name the guest
   already has is refused. It reports `snapshot` (§7.9).
2. **`rollback`** (`r`, on a row) says what is lost: everything the guest
   changed since then. A running guest is shut down cleanly first
   (`--force`: a hard stop if that times out), then rolled back, then
   started again as `--after` says (`as-before`, `start` or `stopped`).
   This is the snapshot's `rollback`, not the guest verb `rollback`
   (§7.8: undo the last edit): it acts on snapshot rows, which aren't
   guests.
3. **`remove`** (Ctrl-D): `pct/qm delsnapshot`; the guest stays as it is.
4. Other platforms (**Draft**): Unraid has none, unless a VM's disk is on a
   filesystem that has them.

### 7.4 Backups

A platform with backups has a `backups` playbook (kind `actions`) with a
`backup` resource; the proxmox pack's is the first. Its table lists every
archive on the host's backup storages (`pvesm status --content backup`,
then `pvesm list`; cached 5 minutes), `ID GUEST STORAGE TAKEN SIZE
FORMAT`. `ID` is the volume id: `local:backup/vzdump-lxc-105-….tar.zst`,
or a Proxmox Backup Server's `pbs:backup/ct/105/2026-12-20T14:00:00Z`.

1. **`create`** (`n`; and the guest's action menu): `vzdump` of `--guest`
   to `--storage` (the `PVE_BACKUP_STORAGE` setting first; a storage that
   holds no backups is refused, naming those that do), `--mode` (`snapshot`,
   `suspend`, `stop`) and `--compress`.
2. **`restore`** (`r`, on a row) goes to a new guest by default: `--vmid`,
   or the next free id (`pvesh get /cluster/nextid`). An id that is a guest
   there is refused unless `--replace` is given, and then that guest must be
   of the same kind and stopped. The plan says everything in it now is
   lost. `--storage` puts its disks elsewhere, and `--start` starts it once
   restored. It reports `guest` (§7.9).
3. **`remove`** (Ctrl-D): `pvesm free`.
4. **Its watch** (6 hours, §7.11): a failure for each backup job that
   failed in the last two days, and a warning for each guest whose newest
   backup is older than `PVE_BACKUP_MAX_AGE` days (default 7; 0 turns that
   off) or that has none.
5. Other platforms (**Draft**): Proxmox Backup Server as a context of its
   own.

### 7.5 Updates

What a host (or a guest entered from it) can update, as a table with an
`update` (or `upgrade`) action that plans every command first and never
reboots. Rebooting confirms on its own.

1. **The core's `updates`** (every Linux host and context with apt, dnf
   or apk; its `check` leaves out the others, and Home Assistant's SSH
   add-on): `PACKAGE CURRENT AVAILABLE SOURCE REBOOT`, read from the package
   lists the host already has. `REBOOT` is `yes` for packages that count
   only after a reboot (kernels, firmware and microcode, systemd, the C
   library, dbus). `refresh` fetches the lists. `upgrade` (`u`; the marked
   rows, or all) is one plan; it offers a safety snapshot (§7.7 rule 3).
   `reboot` restarts it after its own confirm. The watch (12 hours) warns
   when security updates are pending (apt: from a `-security` suite; dnf:
   `updateinfo --security`). A pending reboot is `debug health`'s. On
   Proxmox VE (`pveversion` is there) `upgrade` is `apt-get dist-upgrade`,
   as Proxmox requires, and the list and `refresh` name an enterprise
   repository that is on without an active subscription (fetching it fails).
2. **Unraid** (the unraid pack's `plugins`, alias `os-updates`): each plugin
   in `/boot/config/plugins`, and the OS itself (`unRAIDServer.plg`,
   `REBOOT yes`): `PLUGIN INSTALLED AVAILABLE STATUS REBOOT`, from Unraid's
   `plugin version` and `plugin check` (which asks the internet, so the list
   is cached 6 hours: Ctrl-R asks now). `update` (`u`) runs `plugin update`
   for each, the OS last: it takes effect at the next reboot. Its watch
   warns about OS and plugin updates.
3. **Home Assistant** (the home-assistant pack's `ha-updates`, alias
   `system-updates`, through the SSH add-on's `ha` command): Core, the OS,
   the Supervisor and each add-on (`addon:SLUG`), installed and newest.
   `update` (`u`) runs add-ons, then Core, the Supervisor and the OS (last:
   it restarts the machine). Core and add-ons get Home Assistant's own
   backup first (`--backup`, on by default). Its watch warns for each update.
4. Docker images: §7.2.6 (the docker pack's `image-updates`).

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
3. **Safety snapshots.** An action with changes to a guest's data or config says `"snapshot": "offer"` (or `"always"`) (§15): the core's `updates upgrade`, the proxmox pack's guest `edit`. When the live view runs it on a guest (a guest row, or a context entered from one, §7.10) of a host with a snapshots playbook (§7.3: a `snapshot` resource with `create`, `rollback` and `remove`, allowed by the access rules), the plan's confirm gets `[ ] Snapshot ct/105 first (h9g-auto-YYYYMMDD-HHMMSS)`, ticked at first for `always`. Space flips it, and while it is ticked the snapshot's own plan is shown first. Apply takes the snapshot (its `create` with `--guest`, `--name` and `--description "before TITLE (h9g)"`, reporting `snapshot`), then runs the action. If the snapshot fails, nothing else runs. The run in `:runs` keeps the snapshot (its `UNDO` column is `u`). There, `u` undoes the run: one confirm shows both plans, the snapshot's `rollback` and then its `remove`, and the snapshot is kept if the rollback fails. The engine takes none (`--yes` runs only the action). The snapshots playbook's watch warns when a guest has more than `PVE_SAFETY_SNAPSHOTS` (3) of them, since they hold disk space until removed. Power actions (§7.1), creates and restores don't offer one: there is nothing, or nothing worth keeping, to snapshot.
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
`lib/edit.sh` is the bash side (`edit3_values`, `edit3_apply`, `edit_flag`,
`edit_text` for raw; §15 Edits). Every field a playbook doesn't recognise is refused,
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

1. **Starts from what is there.** The action names its `values` action, which prints every field as `kv` (§15 Edits), so the form opens on the current value. Every field is an input. List settings (ports, environment, mounts, networks, tags, devices) are `list` inputs: the items given replace the list, and the live view sends every item.
2. **Only what differs.** Fields given with their current value change nothing. When nothing differs, say so and exit 0.
3. **In place first.** A change Docker, `pct set`/`qm set` or `virsh` can make on the running thing is made that way. Anything else is a re-create, and the plan MUST say "re-create", list what is interrupted (downtime, the container's IP when it isn't fixed, anonymous volumes, which are kept and re-attached), and show every command.
4. **A way back.** Before a re-create or a write to a definition file, the old definition is kept: a file as `<file>.homelab-bak` (as `stack edit`; raw Proxmox configs and VM XML in `~/.homelab/` on the host), a container as `<name>-homelab-old` (stopped, restart policy `no`, until its next re-create). If any step fails, the edit restores the old one and says so. `container rollback NAME` (the `edit --rollback` guest verb) puts the kept container back, after a confirm. Networks and volumes have no rollback verb: a failed step re-creates the old network and reconnects its containers, and a volume edited under the same name keeps the old data as `<name>-homelab-old`.
5. **The owner's file wins.** When a definition file owns the thing, the edit changes that file, so the next deploy keeps the change: a compose service is edited in its compose file (validated, diffed, backed up as in §7.2) and then `docker compose up -d <service>` re-creates only that service; an Unraid template container is edited in its template (`/boot/config/plugins/dockerMan/templates-user/my-<name>.xml`) and re-created from it, so the web UI shows the same settings. Changes Docker makes in place are still applied in place, and also written to the file.
6. **Raw.** Where the definition is text the user owns (a compose container: its compose file, which `stack edit` opens: `raw` says so rather than running it; an Unraid VM's libvirt XML; a Proxmox config), the playbook also has a `raw` action (`"terminal": true`; `edit --raw` on the command line and the guest verb) that opens it in `$VISUAL`/`$EDITOR`, then validates, diffs and confirms like `stack edit`. A VM's XML must keep its name and UUID. Unraid templates have no raw (the web UI is their editor); plain containers have none (there is no file). The live view offers it in the action menu (`a`).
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
   `when` doesn't hold can't be entered, and says why. An entry with
   neither `exec` nor `ssh` is a part of the place it is in (the docker
   pack's compose `project`: `{"*": {"is": ["compose-project"], "open":
   "service"}}`): the connection stays the context's own, only the
   capabilities change, and its playbooks learn which row from the last
   `kind/id` of `H9G_CONTEXT` (§7.2.5).
3. **Probes** (`probe` on a resource): `{"docker": {"run": "command -v
   docker >/dev/null", "when": {"STATUS": "running"}}}`. The command is a
   constant from the manifest and MUST only read. It runs through the
   row's entry, at most four at a time, only on rows whose `when` holds;
   exit 0 adds the word to the row's capabilities. The engine runs one only
   when the word it was given needs it, for that command. The live view runs
   a guest's probes in the background when its guests table shows it, keeps
   the answers five minutes (Ctrl-R asks again), marks them in the INSIDE
   column (`✓ docker`), uses them when the guest is entered, and leaves out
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
   new prefix, and that target carries on into the rows entered inside it.
   `H9G_CONTEXT` names the path (`ct/105/container/plex`) for messages.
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
   guests table has an INSIDE column (✓ and what its probes found, `✓ docker`, or no). A table of a guests
   resource inside a context keeps the guest verbs' keys (`l`, `s`, `u`,
   `r`...). `:` takes the path: `:pve ct/103 container/web describe`. Runs
   from a context view get its arguments, so forms, plans and Apply happen
   inside it.
9. **Safety.** `enter` and `probe` come from trusted manifests and show in
   the pack review. Values from list output reach a command only after
   `id_pattern` and quoting. Access rules (§13.1) match playbook ids,
   which contexts don't change. A probe never runs on a row whose `when`
   fails. `ssh` steps never ask for a password.
10. **Lint** (`manifest`): `enter`/`probe` shapes (`exec` or `ssh`, not
    both), `{COLUMN}`s and `when` columns the resource has, an `ssh` step's
    column, `tty` only with `exec`, `open` a kind name. `o` is one of the live view's own keys.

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
   context, `:checks` is that host's. A host's describe (`d`) starts with
   its findings: each one's state, check, target, text and when it ran,
   worst first (or that watches are off, or none ran yet).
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

### 7.12 Events

An action with `"events": true` (§15) is an events source: read-only, on
the host (or, like any playbook, inside a context), `output: rows`, no
required inputs, no terminal, no `watch` (lint `manifest`); usually
`hidden`. It prints the recent past first (about the last ten minutes),
then follows new events until it is stopped (SIGTERM, like a followed
log). It exits 255 when it can't reach the host (ssh's own), so h9g
tries again; exit 0 at once means there is nothing to follow there. Each
row is one event:

| Column | Meaning |
| --- | --- |
| `TIME` | when, in epoch seconds |
| `KIND` | the resource kind it is about (`container`, `network`, `guest`), or `host` |
| `OBJECT` | that kind's row: its id column's value (or its name) |
| `EVENT` | a short word: `start`, `die`, `oom`, `qmstart`, the logging program |
| `LEVEL` | `info`, `warn` or `error` |
| `MESSAGE` | free text |

The platform sources: the core `debug` playbook's `events` (`journalctl -p
warning -f`; a host without a journal has none, and says so), the docker
pack's `containers events` (`docker events`: containers, networks,
volumes, images; an `oom`, a non-zero exit or `unhealthy` is a warning or
error) and the proxmox pack's `guests events` (the cluster's task log,
`pvesh get /cluster/tasks`, every few seconds over one ssh connection; a
task that failed is an error; `--once` prints the log once and stops).
Remote commands that follow go through `ssh_follow` (`lib/common.sh`): it
ends when the command does, and a heartbeat ends the command when h9g has
gone.

**`:events`** (`homelab_cli/events.py`) is a table, newest first: `TIME
HOST CONTEXT KIND OBJECT EVENT LEVEL MESSAGE`, warnings and errors coloured as
bad rows (Ctrl-Z: only those). It runs every source of every host (under a
host, `:events` or `:<host> events`, only that host's) while it is open,
and keeps the last 1000 events in memory only. `/` filters, `d` describes
an event, Enter opens its object's row (the guest, or its table with the
row selected). A source that stops is started again after 30 s, then less
often (up to 5 minutes); one that ends at once with exit 0 (nothing to
follow here) is left alone; why a source isn't running shows as the
table's error line.

**Event-driven refresh.** A source in a playbook with resources (the
docker and proxmox ones) also runs while a view of its host or context is
open (one per source and context, stopped 30 s after the last such view
closes). An event reloads only the open views of that host or context that
list its `KIND` (that table, or the guests table when the kind's resource
is the guests' source), at most once every 0.5 s; polling at the refresh
interval stays as the fallback, and a frozen view (Ctrl-P) still waits.
Settings → Live events (`"events": false` in the prefs) turns these
background sources off; `:events` still runs its own while open.

### 7.13 File transfer

The core `files` playbook (`for: ["linux"]`) copies files and folders
between this machine and a host, or anything entered on it (§7.10: a
Proxmox container, a Docker container, a VM), so it is in every host's and
guest's action menu (`a`) and runs from the engine as `h9g <host>
[kind/name] files push|pull ...`. Its default, `list`, is read-only (`ls
-la` of a folder there).

1. **Two actions, one per direction**, each with `changes` (plan, then
   confirm): `push` (`--from` here, `--to` there, `--owner user[:group]`
   there) and `pull` (`--from` there, `--to` here). A `--to` that is an
   existing folder takes the copy under its own name; any other `--to` is
   the copy's new path, whose folder must exist.
2. **The plan names exact paths**: the remote command and the local path it
   reads or writes, the size, and either `(new)` or the file it replaces
   (`replacing the file there (6 B)`). A folder is never merged into one
   that is there, and a file never replaces a folder: both are refused
   (exit 2). Writes go through a `.h9g-part` file or folder beside the
   target, renamed into place when complete, and removed when the copy fails.
3. **Through the context chain only.** The bytes go over the run's own
   connection, `ssh_pipe` up and `ssh_run` down, as `cat` for a file and
   `tar` for a folder. Inside a context that is the entry's exec words
   (`pct exec`, `docker exec -i`) or a VM's ssh, so no platform needs code
   of its own. A folder needs `tar` there; a container without `sh` and
   `cat` can't be copied to.
4. **Local paths** (an input's `local`: `read` for `push`'s `--from`,
   `write` for `pull`'s `--to`). The path must be absolute, or start with
   `~/`. Before anything runs, h9g checks that a path to read exists, and
   that a path to write is a folder or a new name in one (exit 2).
   In container mode it mounts that path alone for the run, under
   `/run/h9g-local/` (read: the file or folder, read-only; write: the
   folder), and the input names the mounted path. `H9G_LOCAL_<NAME>` keeps
   the path as given, for messages, and `H9G_LOCAL_OWNER` (uid:gid) owns
   what is written there. This machine's side is `lib/xfer.py`. It sends a
   tar with owner root, so the copy belongs to the remote user. When it
   reads a tar, it refuses absolute names, `..`, links that lead out of
   the folder, and devices. Only the core's playbooks get local paths:
   lint `pack-grant` refuses `local` in a pack, and the runner refuses to
   run a pack's action that has one.
5. **Progress.** The copy reports `::h9g progress` in KiB as it goes
   (`lib/xfer.py` writes to fd 3, the playbook's stdout, while stdout
   carries the bytes).

## 8. Debugging

- Debug playbooks are a v3 playbook named `debug` (kind `debug`, §15): one read-only action per check, `overview` the default. Shared checks live in `lib/debug.sh` (`dbg_*`): `overview`, `dmesg`, `logs` (errors since boot, one unit, recent, follow until Ctrl-C), `top`, `network`, `failed`. The playbook's `_lib.sh` sets the `DBG_*` values from its inputs (`H9G_IN_LINES`, `H9G_IN_UNIT`, `H9G_IN_MODE`, `H9G_IN_DMESG`) and connects (`dbg_connect`); each check's script is then `dbg_<check>` or its own read-only commands.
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
- **Current values**: an edit's `values` action prints `::h9g kv` lines, one per field and one per list item (§15 Edits).
- **Draft rows**, same rules:
  - `snapshot<TAB>guest<TAB>name<TAB>created(epoch)<TAB>parent<TAB>description`
  - `update<TAB>package<TAB>current<TAB>available<TAB>source`
  - `reboot<TAB>yes|no`
- Human-readable tables come from the CLI (`hosts.py`: `-o table|wide|json|name`), not from playbooks.

## 10. Platforms

A platform is complete when it has:

1. Entries in `hosts.PLATFORMS`, `PLATFORM_WORDS` (its words on the command line), `PAGE` and `PLATFORM_DEFAULTS` (its ssh port and user setting names).
2. A settings prefix: hosts whose setting starts with it get the platform, and `<PREFIX>_PLATFORM` overrides it (`hosts.py`). New keys go in `config/local.env.example`.
3. A v3 `debug` playbook for the platform (`for: ["<platform>"]`, §8), shipped in a pack named after the platform (`packs/proxmox`). `shell` and `command` come from the core and can't be overridden; a generic `debug` is there too, and the platform's overrides it when it can do better. Keep the pack small: what the live view and the guest verbs do needs no playbook of its own, and the platform's own tools are reached with `h9g <host> -- <tool> ...`.
4. If it has guests: an entry in `hosts.GUEST_PLATFORMS` and a hidden v3 playbook whose resource has `"guests": [kinds]` (§15), with an action per guest verb it can do (§7.1).
5. If it runs Docker: either it is the `docker` platform or `hosts.CAPS` gives it `docker` (as Unraid has), which brings the docker pack's v3 playbooks (`for: ["docker"]`). Its own platform's playbooks win on a name clash. Docker container handling is the docker pack's (`lib/docker.sh`, `lib/dkedit.py`). Unraid's VMs are the unraid pack's v3 `vms` (resource `vm`, `guests: ["vm"]`).

Lint checks that a platform with a guests resource has a `debug` in the same source (the core or its pack), and that the resource has the power verbs (`platform-missing`, `platform-verbs`; `lint --all` for every pack).

**Docker hosts** (platform `docker`, word `docker`): settings named
`DOCKER_<NAME>_HOST` (host `docker-<name>`), or any host with
`<PREFIX>_PLATFORM=docker`. A bare `DOCKER_HOST` is the docker CLI's own
variable and never a host (`hosts.NOT_HOSTS`). Guests are its containers
(kind `docker`, the docker pack's `containers`); its playbooks are `debug` and §7.2/§7.2.1.

**Draft platforms:**

| Platform | Words | Prefix | Guests | Tool | Verb sets beyond guests |
| --- | --- | --- | --- | --- | --- |
| k3s | `k3s`, `k8s` | `K3S_*` | deployments (kind `ct`) | `kubectl` | update |

The guest verb mapping for it is in §7.1.

## 11. Settings and config

- Real hosts, IPs, users, domains, tokens and keys live only in gitignored files: `config/local.env`, `config/*.local.json`, `config/*.local.toml`.
- Committed config holds generic defaults or `.example` templates with placeholders. Placeholder IPs come from `192.0.2.0/24`, `198.51.100.0/24` and `203.0.113.0/24`.
- Names: `<PREFIX>_HOST`, `<PREFIX>_SSH_PORT`, `<PREFIX>_SSH_USER`, `<PREFIX>_PLATFORM`; other keys use `<PREFIX>_<WHAT>` (`PVE_SHUTDOWN_TIMEOUT`). The one exception is Home Assistant, which has two SSH endpoints and an HTTP port. The host's own ssh (shell, info, logs, `--`) is the SSH add-on: `HA_SSH_PORT`/`HA_SSH_USER`, or the ssh config alias in `HA_HOST`. `HA_OS_SSH_PORT`/`HA_OS_SSH_USER` are the HAOS host shell, used only by the home-assistant pack's `recovery`, and MUST NOT be taken as the host's ssh port or user (`sshimport.OTHER_ENDPOINT`). `HA_HTTP_PORT` is the web UI. The names are kept as they are so existing `local.env` files keep working. A platform's port and user setting names are in `hosts.PLATFORM_DEFAULTS`.
- A playbook MUST handle its keys being unset: ask, or stop naming the key when nobody can answer.
- Host commands and the live view give a playbook `TARGET_KEY`, the host's setting (`NAS_HOST`), so it can read that host's own keys (`NAS_STACKS_DIR`), and `TARGET_PLATFORM`. A pack's action gets only the manifest keys its `settings` name (§13), so it never sees a host's own keys: a platform-wide key (`UNRAID_STACKS_DIR`, `DOCKER_STACKS_DIR`) is what reaches it.
- Hosts are added, changed and removed with `h9g hosts add|edit|rm|import` (`hostedit.py`; also the live view's `n` on the hosts table, which can start from a `~/.ssh/config` Host, and a host's `edit host` in its action menu or `:<host> edit host`, whose popup also removes it). A host named NAME is `<NAME>_HOST`, with `<NAME>_PLATFORM` when the name doesn't imply the platform, and `<NAME>_SSH_PORT`/`<NAME>_SSH_USER`. Host names match `^[a-z][a-z0-9-]*$` and are never a h9g word. These commands only write `config/local.env`, never `defaults.env`, keep settings other hosts fall back on, show the change and confirm (`--yes`). `edit --name` renames: the host's own settings move to the new prefix in place; settings another host falls back on, and settings playbooks (the core's or a pack's) and `lib/` expand by name (`hostedit.read_by_name`), are never moved or purged.
- Credentials don't go in settings: playbooks authenticate with SSH keys, and an API connection (§16) with a token from a mode-0600 file or an environment variable named in a setting, never the token itself.

## 12. (Removed)

Header plugins (`header.d/`) went with the menu that showed them. The number
is kept so references to §13 and §14 stay valid.

## 13. Packs

Pack playbooks follow this standard. They are host commands and live view
rows on the hosts their `for` names, as the core's are (§2). They can't use
`interrupt`, and a pack can't have
`shell` or `command` (lint `pack-reserved`). They run only at the trusted
commit, checked again before each run, in the container with their own
checkout and `lib/` read-only; never in system mode unless
`allow_packs_on_system` is set.

**Per-playbook grants.** A pack's manifest (`homelab-pack.json` `env`) is
the most its playbooks can get, and each gets only what it asks for:

- **Settings**: the manifest keys its action's `settings` name (the
  playbook's and the action's own), plus the host's `TARGET_*` and
  `HOMELAB_*` (`packs.pack_settings`). Lint `pack-grant`: every manifest key
  the script or the playbook's `_lib.sh` reads is granted (an error
  otherwise, since it would find the key unset), and grants name only
  manifest keys.
- **Mounts**: a runtime mount (`config/runtime.json` `mounts`, named by
  `name`, else its source's last part without the dot: `~/.ssh` is `ssh`)
  reaches a pack playbook only when the config says `"packs": true` **and**
  the action's `mounts` name it. A read-only check that talks to
  nothing needs no `ssh`.
- `help` on a playbook (§2.1) shows what each of its actions gets.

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
  action's id (`<pack>:<playbook>/<action>`, the core's
  `<playbook>/<action>`, which also answers to `core:<playbook>/...`), or on
  its playbook's id, which so covers every action in it.
- `allow` is `all`, `read-only` (only actions without `changes`) or `none`. The **first** rule that matches decides; no rule
  matching, or no file: allowed.
- A denied action isn't offered: not in `help` (which says how many it
  hid), a playbook's `help` or the live view's action menu. A playbook is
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

`python3 -m homelab_cli.lint [FOLDER...] [--pack NAME | --all] [--strict] [-o text|json]` (`homelab_cli/lint.py`)

- With no folder it checks every core playbook and the platform rules (§10); `--all` adds every pack in `packs/`, read at its committed HEAD. A FOLDER is one playbook (it holds a playbook.json); only its findings are shown.
- It reads manifests and scripts; it never runs a playbook.
- Errors exit 1. Warnings exit 1 only with `--strict`, which is what the repo's own checks use.
- A script accepts one finding with a comment naming its code and a reason: `# homelab-lint: allow int-trap (why)`.

| Code | Level | Rule |
| --- | --- | --- |
| `manifest` | error | a playbook.json problem (§15, `manifest.py`): keys, types, names, inputs, resources, watches |
| `own-ssh` | error | a command line starting with `ssh` in `homelab_cli/` other than `ssh -G` or in `forward.py` (§5.2 rule 10): remote behaviour belongs in a playbook |
| `bad-hotkey` | error | a binding in your hotkeys file (§5.2 rule 7): a bad key, one already taken on that kind, or an action that isn't `on` the kind (`lint --hotkeys`) |
| `bad-key` | error | an action's `key` (§5.2): not a lowercase letter or `ctrl-x`, one of the live view's own, or used twice on one table |
| `old-format` | error | an executable under a playbooks folder that is not in a playbook folder: h9g never runs it (§15) |
| `unknown-kind` | error | an `on` or `ref` kind no playbook declares (§15) |
| `v3-prompt` | error | a script that prompts (§15): h9g asks, from the inputs |
| `v3-plan` | warning | a `changes` action whose script never plans (§15, §5.1) |
| `recipe` | error | a recipe's steps (§7.9): no such action (or not in the recipe's source), a recipe or terminal step, an unknown input, `target` or `guest` missing or not needed, a `{key}` nothing before it provides, a changing step in a recipe without `changes` |
| `debug-default` | error | a `debug` playbook: an `overview` action, its `default` (§6) |
| `debug-writes` | error, warning | `debug` stays read-only: a `changes` action is an error; a command that looks like a change is a warning (a pattern match) |
| `shell-interrupt` | error | the `shell` and `command` kinds pass Ctrl-C through (§6) |
| `int-trap` | warning | a script replacing lib/common.sh's INT trap (§4) |
| `pack-grant` | error, warning | a pack's script (or its `_lib.sh`) reading a manifest setting its `settings` don't name, or naming one the manifest lacks, or an input with `local` (§7.13), or an action that `uses` api when the pack's `connections` don't name it (§16); an unknown `mounts` name is a warning (§13) |
| `api-uses` | error | an action's script calling `api_*` (lib/api.sh) when its `uses` doesn't name `api`; a `_lib.sh` calling it when none of its playbook's actions do (§16) |
| `pack-reserved` | error | a pack's `shell` or `command`: only the core's run (§2, §13) |
| `platform-missing` | error | §10: the core's `shell`, `command` and `debug`; a `debug` beside each platform's guests |
| `platform-verbs` | error | §7.1: a guests resource without the power verbs `start shutdown stop reboot reset info` |

`tests/standard.py` runs the linter over the repo and checks that each rule
fires on a bad example and that the templates pass. It also checks that
every action of every playbook (the core's and the packs') answers `--help`
with exit 0 and an unknown flag with exit 2, before anything runs (h9g makes
both from the manifest).

## 15. v3 playbooks (manifests)

A v3 playbook is a folder with a `playbook.json` and the scripts it runs:
`playbooks/<name>/` in the core or a pack's playbooks folder. It replaces
the header comments, pages, groups and flag loops of v1 and v2, which are gone
(lint `old-format`). The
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
  `checks`), `changes`, `key` (a lowercase letter or `ctrl-x`, not
  one of the live view's own, unique on its table: §5.2), `inputs`, `values` (the
  read-only `kv` action an edit's form starts from), `terminal`,
  `marked` (one of its list inputs: in the live view, with rows marked, it gets their ids and goes straight to the plan; only on an action `on` nothing), `settings`/`mounts` (added to the playbook's), `watch` (an interval on a
  read-only `checks` action), `hidden`, `order`, `interrupt`
  (`passthrough`, the core's only), `events` (an events source, §7.12), `cache` and `snapshot` (below), `results` (keys it reports for
  recipes, §7.9) and `lang` (only with `output: text`: how the live view's
  view pane colours it, §5.2 rule 14).
- **`cache`** (`"6h"`, 1m to 7d; a read-only action without a terminal,
  not an events source): h9g keeps the action's output when it exits 0 and,
  while it is younger than that, prints it instead of running the action,
  for the same arguments, row, context and target (`homelab_cli/actcache.py`):
  for checks that are slow or rate limited, such as a registry's. It is
  h9g's (`~/.cache/h9g/actions/<playbook>/`, folders 0700, files 0600),
  written by h9g's own process around the run, so a sandbox gains nothing.
  The live view's Ctrl-R on its table, and Ctrl-R in `:checks` for a watch,
  run it anyway (the internal `--h9g-fresh 1`; the engine refuses `--h9g-*`
  words from you). Any run of one of the playbook's `changes` actions
  forgets all of its kept outputs, except the live view's plan step alone.
- **`snapshot`** (`offer` or `always`, on an action with changes; lint
  `manifest`): a change worth a safety snapshot of its guest first (§7.7
  rule 3).
- **`uses`** (the playbook's, or an action's own; default `["ssh"]`; lint
  `manifest`): the connections an action may run over, first preferred:
  `["ssh"]`, `["api"]` or `["api", "ssh"]` (§16). h9g picks one and says
  which in `H9G_VIA`.
- **Resources.** `resources.<kind>`: `title`, `list` (a read-only `rows`
  action), `columns` (names, or `{"name", "wide": true}`: only in the live view's wide mode, §5.2), `id` (the column naming a row; default the first) and
  `describe` (a read-only action `on` that kind), `view` (a read-only
  `text` action `on` that kind with no inputs: `y`, §5.2 rule 14),
  `guests` (below), and
  `enter`, `probe`, `id_pattern` (contexts, §7.10), and `age` (a column
  holding a created or started time, epoch seconds or ISO 8601: the live
  view shows it as `AGE`, how long ago (`45s 3m 5h 2d 5w 2y`), and sorts it
  by the time; the rows themselves keep the time; lint `manifest`: one of
  its columns, not the id). An action `on` a kind gets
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
  reboot reset info shell logs edit raw rollback update attach`) must be `on` it
  (lint `manifest`); they are what the verbs, the guest keys and the action
  menu run, and its other actions on the kind are rows of a guest's action
  menu.
- **Inputs** (`homelab_cli/inputs.py`). `name` (`--name` on the command
  line; `yes`, `help`, `target`, `row`, `phase`, `list`, `values`,
  `action`, `h9g*` and `no-*` are h9g's), `type` (`text`, `name`, `int`
  with `min`/`max`, `port`, `ip`, `cidr`, `bool`, `choice` with `choices`,
  `list` with an `item` type, `ref` with `of`, `secret`, `path`), `pattern`,
  `default` (a value, or `{"setting": "X"}` with X among the action's
  settings), `required`, `label`, `help`, and on a `path` only, `local`:
  `read` or `write`, a path on this machine (§7.13; the core's playbooks
  only, lint `pack-grant`). h9g checks every value before the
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

## 16. Connections

Today a host is an ssh destination: its `TARGET_*` settings, `lib/common.sh`'s
`ssh_run`/`ssh_script`/`ssh_shell`, the `ssh` mount. This section adds a
second kind of connection, a platform's HTTP API with a token, beside ssh.
It never replaces ssh: shells, `pct exec` (everything inside a context,
§7.10), file edits (§7.8), compose, journal logs and port-forwards stay on
ssh. What it is for: least privilege (a Proxmox token can be limited to
roles, a read-only one makes `--readonly`, `:pulse` and watches safe on the
server's side, not only in h9g), structured answers (JSON, a whole cluster
from one address), and platforms where ssh is awkward or discouraged
(Home Assistant, Unraid's API).

1. **A host's connections.** Every host has `ssh`, as today. A host may
   also have `api`, from its settings:

   | Setting | Meaning |
   | --- | --- |
   | `<PREFIX>_API_URL` | the API's base URL: `https://203.0.113.10:8006` |
   | `<PREFIX>_API_TOKEN_FILE` | a file (mode 0600, yours) holding the token, or |
   | `<PREFIX>_API_TOKEN_ENV` | the name of an environment variable holding it |
   | `<PREFIX>_API_PIN` | the server's public key pin, `sha256//BASE64` (curl's `--pinnedpubkey`), or |
   | `<PREFIX>_API_CA` | a CA file that signs its certificate, or `system` (the system's trust store: a certificate from a public CA) |
   | `<PREFIX>_API_PLAIN` | `yes` to allow plain `http://` (refused otherwise; `:doctor` warns) |

   The token itself never goes in `local.env` (§11), the same rule as
   `notify.json`'s secrets: only `*_TOKEN_FILE` (refused unless mode 0600
   and yours) or `*_TOKEN_ENV`. An `https://` URL is verified by the pin or
   the CA (`system`: the system's store), never skipped. The file holds what the platform's API calls a
   token (Proxmox `user@realm!id=uuid`, a Home Assistant long-lived token,
   an Unraid API key); the pack turns it into the header.
2. **What an action uses.** A manifest's `uses` (playbook or action level,
   §15) lists connections in order of preference: `["ssh"]` (the default:
   every action today), `["api"]`, or `["api", "ssh"]` (either; the first
   the host has). h9g picks one and tells the script in `H9G_VIA` (`api`
   or `ssh`). An action whose connections the host has none of isn't offered
   there (its action menu, its watches) and is refused when named. Inside a
   context (§7.10) only `ssh` exists. Lint `manifest`: `uses` names only
   `ssh` and `api`.
3. **What the script gets.** With `H9G_VIA=api`: `TARGET_API_URL`,
   `TARGET_API_PIN` or `TARGET_API_CA`, and `TARGET_API_TOKEN_FILE`, a path
   to a mode-0600 copy of the token made for this run only (in the
   container: a read-only file mount, as is a CA file), removed when the run
   ends (and, after a crash, by the next run). No run gets the
   `*_API_TOKEN_FILE` or `*_API_TOKEN_ENV` settings themselves, and a pack's
   `env` can't name them. The token is never in the environment, on a
   command line, in a file the script writes or in output. `lib/api.sh` does
   the calls: `api_header 'Authorization: PVEAPIToken=%s'` once (the pack's
   lib: how the token becomes its header), then `api_get PATH`, `api_post
   PATH [JSON]`, `api_delete PATH`, with curl (`--pinnedpubkey`, which is
   the whole check, or `--cacert`; `--proto` held to the URL's scheme, a
   timeout). Each call gets its header through a pipe (`-H @<(...)`). A
   status that isn't 2xx says `api: METHOD PATH answered CODE: ...` on
   stderr and returns 1.
   Answers are JSON on stdout; the playbook prints `::h9g` lines as usual.
   h9g itself still never connects to a host (CLAUDE.md, §5.2 rule 10's
   one exception aside): playbooks make every call.
4. **Packs** (§13). A pack's `homelab-pack.json` says which connections
   its playbooks may use (`"connections": ["ssh", "api"]`; default
   `["ssh"]`), and an action gets the token file only when its `uses` names
   `api` and h9g picked it. Lint `pack-grant`: an action that uses `api`
   when its pack's `connections` don't name it. Lint `api-uses` (every
   playbook): an action's script that calls `api_*` without `api` in its
   `uses`, or a `_lib.sh` that calls it when none of the playbook's actions
   use `api`. docs/PACKS.md lists the token as a grant like settings and
   mounts.
5. **Checks.** The hosts table's STATUS stays the ssh port (an unreachable host adds when it last answered, `unreachable, seen 3h ago`: `homelab_cli/seen.py`, `~/.local/state/h9g/seen.json`, 0600). `:<host> doctor`
   adds, for a host with `api` (after its ssh steps, and even when they
   failed): its API settings, the URL's DNS and port, the TLS pin (h9g's
   only TLS of its own: a handshake, nothing sent; on a mismatch or with no
   pin and no CA it shows the pin the server has, with how to check it on
   the server before copying it into `<PREFIX>_API_PIN`), then the
   platform's `api-check` action (a hidden read-only action of its `debug`,
   or of the playbook that uses the API where the pack has no debug,
   `uses: ["api"]`, calling a version endpoint, `output: checks`): the
   token (rejected, or allowed but without a privilege the actions need).
   `:doctor` checks every host's API settings: `*_TOKEN_FILE` modes, a pin
   or CA, and warns about plain http.
6. **Hosts.** `e` on a host gets API URL, token file or variable, pin or
   CA, and plain http (a toggle), when a usable pack's `connections` name
   `api` or the host has an API URL (`hostedit.API_FIELDS`). It writes
   settings only (never a token) and shows the change before it writes
   (§11). The settings are checked together (`connect.problems`): a token
   file that isn't 0600 and yours, a pin and a CA both, a bad pin or plain
   http without the toggle are refused; an https URL with no pin or CA yet
   is a note (`:<host> doctor` shows the server's pin). Emptying API URL
   removes every `<PREFIX>_API_*`. A rename moves them with the host.
7. **The live view.** Nothing new to learn: an action runs over whichever
   connection it got, and `describe` on a run (`:runs`) says which (`via:`,
   `route.via`: the runner's pick, from the action's `uses`, the host's and
   its pack's connections).
   Watches and `:pulse` use a platform's `["api", "ssh"]` actions where the
   pack has them.
8. **First: Proxmox.** `PVE_API_*` (the proxmox pack's `env`). Over the API,
   when the host has it: the guests list (`/cluster/resources`), `pulse`
   and the health watch, and the power verbs (`/nodes/{node}/{type}/{id}/
   status/...`, waiting on each call's task), each `["api", "ssh"]`. The
   health watch is the core's debug `health` (disks, failed units), which
   the API doesn't show: it stays ssh. Edits, `create`, shells, logs and
   everything in a CT stay ssh. A token with `PVEAuditor` alone gives a host
   whose lists and checks work and whose power verbs are refused by Proxmox.
   Then Home Assistant (built): `ha-updates` (list, update, watch) is
   `["api", "ssh"]` over its REST API (`Authorization: Bearer`, an admin
   user's long-lived token): `/api/states`' `update.*` entities, which
   include integrations' and devices' updates (ids `update:<object id>`
   beside `core`, `os`, `supervisor`), and `update.install` per entity,
   `backup` where the entity offers it; when Core, the Supervisor or the OS
   restarts what answers the API, the rest stop and are named. `recovery`
   stays ssh. Unraid was checked and isn't used (7.4.1, its API 4.37: a
   GraphQL API at `/graphql`, key in `x-api-key`): its VM type has only an
   id, name, state and UUID, so its list would lose the memory, uptime and
   addresses (and with them entering a VM, §7.10); its `vm.stop` is a
   shutdown that hard-stops after 10 seconds, which the `shutdown` verb must
   never do, and `vm.reboot` gives up after the same 10 seconds. Only
   `start`, `stop` (its `forceStop`) and `reset` would map, and ssh already
   does those. Look again when its VM type carries addresses and its
   shutdown takes a timeout.
9. **Tests.** A local fake API server (as `tests/notify.py` runs one): plain
   HTTP with `<PREFIX>_API_PLAIN=yes` for most cases, and one TLS case with
   a certificate made in the test (`openssl`) and its pin (`tests/connections.py`).
   Pack test kit fixtures get an `api` key: canned answers per method and
   path glob, and the calls made (`expect.api_calls`, `api_calls_contain`,
   `no_api_calls`), like `tools` (docs/PACKS.md).

## Changelog

- **v3, one format** (2026-12): every playbook is a v3 playbook, and the old format is gone: header comments, pages, `_group` files, flag loops, `@args`, and the lint codes that checked them (`no-shebang`, `missing-name`, `missing-description`, `bad-*`, `kind-mismatch`, `deep-folder`, `needs-group`, `group-default`, `group-key`, `guests-v3`, `guests-flag`, `stack-flags`, `create-flags`, `missing-kind`, `draft-kind`, `unknown-key`, `usage-and-flags`, `not-executable`, `no-common`, `no-help`, `help-range`, `usage-exit`). An executable outside a playbook folder is lint `old-format` and is never run. `debug-default`, `debug-writes`, `int-trap`, `shell-interrupt`, `pack-grant` (now reading `_lib.sh` too), `pack-reserved` and `platform-missing` check manifests; new `platform-verbs` (§7.1). §2–§6 describe playbook folders; the templates are v3 (`templates/playbook/`, the pack template's `playbooks/example/`). A pack's review lists each playbook's actions from its manifest, with what its resources run to enter and probe rows. The old format's shell helpers went with it: `show_help`, `flag_ok`, `need_value`, `need_arg`, `require_var`, `result` (`h9g_result`), `dbg_flags`, `edit_ask`/`edit_apply`/`edit_values`/`edit_rollback` (the v3 `edit3_*`), and the docker pack's `dk_edit`, `dk_raw`, `dk_change` and their kin.
- **v1** (2026-12): first written version. Adds `@kind:` and `h9g lint`. Drafts: stacks, snapshots, backups, host updates, create, doctor; docker host, k3s and TrueNAS platforms. The core playbooks were then brought in line: usage errors exit 2 (`usage_error`, `need_value`). `--dry-run` is on every state change. New flags answer every question: `--dmesg`, `--unit` (Proxmox `services`), and recovery's `--lines`, `--share` and `--mount`. Help comes from `show_help`. `--list` meta line `#node` → `#host`. Home Assistant's host ssh is the SSH add-on (`HA_SSH_PORT`/`HA_SSH_USER` or the alias in `HA_HOST`); `HA_OS_SSH_*` is recovery's only. `@guests` takes several kinds; such playbooks take the guest as `--vmid`/`--guest` (`guests-flag`), and the live view's `p` runs them on a guest. The proxmox and unraid pages were cut to `debug` plus a hidden `guests`: the `ct`/`vm` verbs, the raw `pct`/`qm`/`docker`/`virsh` playbooks, their `guest-verbs`/`tool` kinds and `lib/guestcli.sh` are gone. The guest verbs moved to `h9g <host> <guest> <verb>` (route.py, over `guests.sh`), and `@hidden` was added. Docker: the `docker` platform (Draft → real), the docker page (networks, volumes, images, stack, container, debug) shared with Unraid through `hosts.EXTRA_PAGES`, guest field 11 (addresses), Docker `--list` rows, `TARGET_KEY`, and the `stack` kind (Draft → §7.2, with `edit`, `new` and the deployed/previous rollback). Guests are named `kind/name` (`vm/101`, `docker/plex`; a bare Proxmox VMID still works); a bare word is only a command (`bad-name` keeps command names from looking like guests). `h9g hosts add|edit|rm|import` manage hosts; `import` asks the platform. The live view runs playbooks in popups (§5.1): `@asks` and `@terminal` (lint `bad-asks`); the guest power verbs use the same dry run → Run path. Later in v1: `@values` and `--values` rows, so an edit form starts from what is there now; `container edit` and the live view's `e` on a guest. Draft §7.8: everything is editable (guests of every kind, networks, volumes, image tags, stack `.env`), re-creating what can't change in place, with the `edit` guest verb, list flags and list fields, and `e` on every the live view table. §7.8 was then built (Draft → real) with these changes to the draft: `lib/edit.py` makes the plans; the container port, user and network flags are `--publish`, `--run-as` and `--net` (`--port`/`--user` are ssh's); the restart answer is `--then-restart`; Proxmox lists are `N:SPEC` and have no ssh keys field; compose containers have no network field; Unraid templates are edited as XML and have no raw; networks and volumes restore themselves on failure instead of a rollback verb; `--values` adds `field` and `option` rows; `need_arg` takes empty values; lint `guests-edit`. Proxmox `--tags`/`--description` became the list flag `--tag` and `--notes` (multi-line, `\n`). §7.2.1's in-place-only rule for `container` is gone.
- **v1, later** (2026-12): `create` (§7.6) is built for containers (Draft → real for `ct`; `vm` stays Draft): `proxmox/create.sh`, the `create` kind (lint `create-flags`) and the `PVE_CT_*` settings, with the newest Alpine as the default template. Chains (§7.9): `@kind: chain`, `lib/chain.sh`, `result KEY VALUE` and its `result` rows (§9), `[--then STEP]...`, lint `chain-flags` and `chain-step`; `proxmox/ct-docker` (Docker and sshd in a container, through `pct exec`). Then the live view's chain popup (§5.1, `c` in a playbooks view) with the hidden `linux/chain` runner (`--step`/`--arg`/`--set`), `@results` (lint `bad-results`), `chain_set` and the context keys; every playbook but `shell`/`command`, `@terminal` actions and raw `@usage` runs in the live view's popups, a playbook without `ACTIONS` as one form (a bare `@asks` list, or all of `@flags`); the live view's `--vmid` picker offers ids, and guest pickers offer only the playbook's `@guests` kinds. `--dry-run` is gone from playbooks, `lib/`, the guest verbs and `hosts add|edit|rm`; the live view asks Run/Cancel and runs with `--yes` (§5.1). The CLI keeps only the menu, host commands, `hosts` and the live view: `list`, `info`, `open`, `status`, `config`, `run`, `new`, `image`, `packs`, `lint` and `completion` are gone; lint runs as `python3 -m homelab_cli.lint`. Then `proxmox/docker-ct` is gone (the live view's chain popup does that); writing compose files (§7.2.2): `docker/compose` (`create` a `docker-compose.yaml` from flags) and `docker/tunnel` (a Cloudflare Tunnel as the stack's override file, its token only in `.env`), `lib/compose.py`, and `@secrets` (§3); `stack` deploys and rolls back a stack's override file with it (§7.2). Then Docker inside a Proxmox container (§7.2.3): `hosts.GUEST_PAGES`, `SSH_INNER`/`ssh_pipe`, `--vmid` on `stack`, `compose` and `tunnel`, `PVE_CT_STACKS_DIR`. Then the interactive command is gone (shell does it): the live view's `x`, the host menu's "run a command" and the menu entry; `linux/command` is hidden and only runs `h9g <host> -- COMMAND`.
- **v1, renamed** (2026-12): the project is h9g (homelabbing), and `h9g` with no command is the live view (also `h9g ui`). The terminal menu is gone, and with it the settings page (Show settings, Edit header), the header and its plugins (`header.d/`, `config/header.toml`, `HEADER_HOSTS`, §12), pack running from the menu, `h9g <host>` asking what to do (it prints the host's `help`), asking which host when a platform word matches several (it names them), and `@confirm` (lint `bad-confirm`). `@tags` now feeds the live view's `/` filter. Adding a host from `~/.ssh/config` is the first field of the live view's Add host; its settings (`,`) hold the refresh rate, `H9G_REFRESH`.
- **v1, packs** (2026-12): the platforms' playbooks moved into packs, each its own git repository added as a submodule and trusted at a commit: `proxmox`, `unraid`, `docker` and `home-assistant`; the core keeps `playbooks/linux/` and `lib/`. A pack's folders are pages, so its playbooks are host commands and live view rows (ids `<pack>:<page>/<name>`, `<pack>:<name>` on the command line), run sandboxed with only their manifest's settings (§2, §13). The core comes first on a page, and `shell`/`command` are the core's alone (lint `pack-reserved`). `TARGET_PLATFORM` joins the `TARGET_*` keys, and `lib/docker.sh` falls back on `UNRAID_STACKS_DIR`/`DOCKER_STACKS_DIR`. The live view's chains run each step through h9g (`chain.ChainRun`), so a chain can mix packs; `linux/chain` is gone, and chain playbooks run steps from their own playbooks folder (`HOMELAB_PLAYBOOKS`), so packs can have them. Pack header plugins (`header_dir`, `allow_header`) are gone. `lint --all` checks every pack.
- **v2** (2026-12): **one playbook per action.** A command that does several things is a group (§2.1): a folder with `_group` (its header, a read-only `@default`), `_lib.sh` and one playbook per action; `h9g <host> <group> [action]` and `<group> help`. `ACTIONS`/`action_menu` are gone, and so are the terminal "What do you want to do?" menu and lint `no-actions`/`no-action-menu`. `@asks` is a bare list; `@values` and `@terminal` are `true`/`false`. `debug`, `guests`, `stack`, `create` and `actions` are group kinds (lint `needs-group`); `guests` is one playbook per guest verb, and a guest without a verb runs `describe`. New header keys `@settings` and `@mounts`: a pack's playbook gets only those, within its manifest (§13, lint `pack-grant`). New `config/access.local.json` allows or denies playbooks (§13.1). New lint codes `deep-folder`, `group-default`, `group-key`, `needs-group`, `pack-grant`. `container raw` on a compose container names the `stack edit` command instead of running it.
- **v2, live view** (2026-12): actions go where they act. `a` opens the action menu on the selected row (guest verbs, then the playbooks for that host or guest kind, one row per group action, each marked `read-only` or `changes`; `d` describes a playbook from its header, `h` shows its `--help`); the playbooks view and its `p` key are gone, and a group's action popup with them (§5.1). `:` only goes places. `0` shows every host's guests. The live view's own settings (refresh, logs in full view, mouse, playbook order) live in `~/.config/h9g/config.json` (`homelab_cli/prefs.py`), not `config/local.env`; `help` and the action menu follow the playbook order. Panes have a full view (`f`) and scroll sideways, tables scroll sideways with the first column kept, and the mouse works.
- **v3, k9s keys** (2026-12): §5.2. Filters are regex words ANDed, with `!word` and `col=value`/`col!=value`; Shift+letter sorts (the header's underlined letter); Ctrl-Z only bad rows; Ctrl-W wide columns; Ctrl-A the aliases view (`:aliases`); marked rows run an action on all of them with one combined plan (`bulk.py`) (`columns` entries `{"name", "wide": true}`). Guests: `u` start, `x` shutdown, Ctrl-K stop, `r` reboot (reset and update in `a`); hosts and packs: Ctrl-D removes; Space / Ctrl-Space mark / clear marks (Ctrl-A no longer marks all); `[` `]` `-` view history and `:runs`. Manifest keys are lowercase or `ctrl-x` (no uppercase, digits or `shift-x`), lint `bad-key`; the docker pack's `U P R X B C T` became `u`, `r`, Ctrl-D or `a` only. The live view turns off IXON, VSUSP, VDSUSP, VSTATUS and IEXTEN while it draws. The header and `?` divide the keys: the context's, then h9g's. Logs (§7.1, §5.2 rule 6): logs actions may declare `since`, `timestamps`, `previous` (the core's, docker's and proxmox's do; `log_journal_args`); a logs pane picks a range with `0`-`9`, `t`, `p`, marks with `m`, saves with Ctrl-S, copies with `c` (OSC 52); `l` on marked guests merges their logs. Hotkeys (§5.2 rule 7, lint `bad-hotkey`). The header's groups: h9g's first and fixed, then the context's, the same keys per view (greyed, never dropped). `:xray` the tree, `:pulse` hosts at a glance (debug's hidden `pulse` action, `dbg_pulse`), Ctrl-F port-forwards and `:pf` (§5.2 rules 8-10; Ctrl-F reserved in `TAKEN_KEYS`; lint `own-ssh`).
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
- **Connections (Draft)** (2026-12): §16. A host may have an `api` connection beside ssh (`<PREFIX>_API_URL`, a token only from a 0600 file or an environment variable, a pinned key or CA); actions say what they use (`uses`, `H9G_VIA`), `lib/api.sh` makes the calls, packs grant it per action; Proxmox first.
- **v3, M6 tables** (2026-12): §5.2 rule 11: `c` / Ctrl-Y copy, Ctrl-S saves a table, Ctrl-P freezes; every text pane has `c` and Ctrl-S. `c`, `y` and Ctrl-G/P/S/T/Y join `TAKEN_KEYS` (a hotkeys file using one now reports it and leaves it out); the docker pack's compose form-create moved from `c` to `n` and networks' connect to `a` only. Resources may declare `age` (§15; the docker pack's images do). A host's describe starts with its watch findings (§7.11).
- **v3, M6 views** (2026-12): §5.2 rule 12: skins (`dark`, `light`, `solarized`, `mono`, or `~/.config/h9g/skins/<name>.json`; prefs `skin`) and column views (Settings → Columns or `:columns`; prefs `columns`: per resource table, order and shown/wide/hidden). §2: `--crumbsless`, `--logs-full`; a `-c` that goes nowhere exits 2.
- **v3, M6 tags** (2026-12): §5.2 rule 13: host tags (`<PREFIX>_TAGS`, the TAGS column, `/tag=`), `1`-`9` and `:hosts TAG`, prefs `tag_order`, Ctrl-G (`:switch host`) the host switcher. `<PREFIX>_PACKS` with several packs can be written now (comma lists were refused).
- **v3, M6 view** (2026-12): §5.2 rule 14: `y` shows a row's definition: resources name a `view` action and actions may say `lang` (§15; lint `manifest`; `homelab_cli/syntax.py` colours it); `e` there edits. The packs: docker `inspect` (containers), `json` (networks, volumes, images) and compose `show`; proxmox `config`; unraid `xml`.
- **v3, M6 attach** (2026-12): the `attach` guest verb (§7.1, Ctrl-T: docker `attach`, proxmox `pct console`/`qm terminal`, unraid `virsh -e '^O' console`), `shell`'s optional `shell` and `user` inputs and the live view's `shell as` (remembered per guest for the session); `shell` and `attach` are read-only terminal actions (lint `manifest`). A terminal action asks its required inputs in a form first, every input from `a` (§5.1). The live view no longer skips inputs named `host`, `port`, `user` or `ssh-alias` (pre-v3 connection flags).
- **v3, M6 metrics** (2026-12): §5.2 rule 15: the last 30 CPU and memory samples per guest from each refresh of a view that lists it (memory only, `metrics.py`), sparklines first in `d`, Ctrl-W's `TREND` column on guests, numbers with units sort as numbers in every table. The plan's `stats` action and per-column `metric` key were dropped: the guest lists already carry the numbers.
- **v3, M6 events** (2026-12): §7.12: an action with `"events": true` is an events source (lint `manifest`): the core debug playbook's journal, the docker pack's `containers events`, the proxmox pack's `guests events`. `:events` (and `:<host> events`) lists them, newest first; sources in playbooks with resources also run while their host's or context's views are open, and an event reloads the views that list its kind (Settings → Live events). `lib/common.sh` gains `ssh_follow`.
- **v3, M6 services** (2026-12): §7.10 rule 2: an entry with neither `exec` nor `ssh` is a part of the place it is in (same connection, its own capabilities); a VM's ssh target now carries on into rows entered inside it. §7.2.5: the docker pack's compose `project` is entered that way, and its `services` playbook (`for: ["compose-project"]`) lists the project's services and restarts, scales, pulls or re-creates one at a time, with an events source of its own.
- **v3, M6 image updates** (2026-12): §15 action key `cache`: h9g keeps a read-only action's output (actcache.py), Ctrl-R (`--h9g-fresh 1`) runs it anyway, a playbook's changes forget it. §7.2.6: the docker pack's `image-updates` (registry digests, 6-hour cache, a watch) and its combined `update` plan. Planned as `:updates` and an UPDATE column on containers: `updates` is the core's package table, and the guests table reloads too often for registry checks.
- **v3, M6 file transfer** (2026-12): §7.13: the core `files` playbook (`list`, `push`, `pull`; on every host and context, through `ssh_pipe`/`ssh_run`), `lib/xfer.py`, and the input key `local` (§15: a path on this machine, mounted alone for the run; lint `pack-grant` refuses it in a pack).
- **v3, M7 snapshots and backups** (2026-12): §7.3 and §7.4 are no longer Draft: the proxmox pack's `snapshots` (list, create, rollback, remove) and `backups` (list, create, restore, remove, a watch); settings `PVE_BACKUP_STORAGE`, `PVE_BACKUP_MAX_AGE`. §5.1 rule 1: a guest's action menu lists the host's actions with a required `ref` of its kind, that input given; an input the run's arguments give isn't asked. §6: the Draft kinds `snapshot` and `backup` are gone.
- **v3, M7 safety snapshots** (2026-12): §7.7 rule 3 is built: action key `snapshot` (`offer`, `always`; §15), the confirm's "Snapshot first" toggle, `:runs`' UNDO column and `u` (rollback, then remove). The core's `updates upgrade` and the proxmox pack's guest `edit` offer one; its snapshots watch counts them (`PVE_SAFETY_SNAPSHOTS`).
- **v3, M7 updates** (2026-12): §7.5 is no longer Draft: the core's `updates` gets `REBOOT`, `check` (apt, dnf or apk, not Home Assistant's SSH add-on), `reboot`, a security watch and Proxmox's dist-upgrade; the unraid pack's `plugins` (the OS and plugins) and the home-assistant pack's `ha-updates` (Core, OS, Supervisor, add-ons). The Draft kinds `snapshot`, `backup` and `update` are gone (§6).
- **v3, M7 pack index** (2026-12): prefs `pack_indexes` (https URLs). An index is shaped like `config/default-packs.json` and its entries are `indexed` rows in `:packs`, where `n` starts the normal add (docs/PACKS.md "Pack indexes"). It is fetched over https only, with a 256 KiB cap, kept a day (0600), and never makes anything trusted.
- **TrueNAS dropped** (2026-12): its Draft platform, verb mappings, snapshots and replication are gone from this document; k3s stays Draft.
- **v3, M8 connections, Home Assistant** (2026-12): the home-assistant pack's `ha-updates` over its REST API (§16 rule 8), with a hidden `api-check`; rule 5 allows `api-check` in the playbook that uses the API where a pack has no debug. Unraid's API was checked on a 7.4.1 server and isn't used (rule 8 says why); TrueNAS left the plan.
- **v3, M8 connections, stage 3** (2026-12): §16 is no longer Draft. `e` on a host asks for its API settings (rule 6; the engine's `hosts edit --api-url`, `--api-token-file`, `--api-token-env`, `--api-pin`, `--api-ca`, `--api-plain`); `:runs` describe says the connection a run used (rule 7). Changed from the draft: emptying API URL removes every API setting.
- **v3, M8 connections, stage 2** (2026-12): §16 rules 5, 8 and 9 are built. The test kit's `api` fixtures (a fake API, its calls checked). The proxmox pack (`connections: ["ssh", "api"]`, `lib/pveapi.sh`): the guests list, the power verbs (each call's task waited for) and `pulse` are `["api", "ssh"]`, and its debug has a hidden `api-check`. `:<host> doctor` checks the API (the server's pin computed and shown), `:doctor` every host's API settings. Changed from the draft: the health watch stays ssh (the core's, about disks and units).
- **v3, M8 connections, stage 1** (2026-12): §16 rules 1 to 4 are built. They are `connect.py`, `lib/api.sh`, `uses` (§15), `H9G_VIA`, the run's token copy, and the pack manifest's `connections`. Lint gains `api-uses`, and `pack-grant` gains `connections`. Changes from the draft: `<PREFIX>_API_CA=system` (the system's trust store); the header goes to curl through a pipe, never a file; no run gets `*_API_TOKEN_FILE`/`*_API_TOKEN_ENV`; the `_lib.sh` rule allows ssh-only actions beside api ones.
- **Hosts: remove in edit** (2026-12): the hosts table has no Ctrl-D. `e`'s popup ends with Remove host, and Space marks hosts: with several marked, `e` offers to remove them all in one plan (`hostedit.plan_remove_many`; a default only they share goes with them). `:<host> remove host` stays.
- **Hosts: no e or marks** (2026-12): the hosts table has no `e` and no Space marks. A host is edited (and removed, in that popup) from its action menu's `edit host` or `:<host> edit host`; `:<host> remove host` stays. Several hosts are no longer removed in one plan from the live view. `e` is free for hotkeys on hosts (rule 7).
- **Runs keep going** (2026-12): closing the output pane of a run that changes things (Run or Apply, `--yes`) no longer stops it. `:runs` lists it first (EXIT `running`), Enter opens its output live, and Ctrl-K in that pane stops it. ^R doesn't restart it while it runs. Quitting stops it, and the quit confirm names it. The core's `updates refresh` and `upgrade` no longer pass `-q`, so their pane shows apt's, dnf's or apk's own output.
- **Runs outlive h9g** (2026-12): a run that changes things (Run or Apply, a guest verb, a marked row, an undo) runs in a small process of its own (`homelab_cli/keeper.py`), so quitting, SIGHUP, SIGTERM or a crash of the live view leaves it running; this replaces "Quitting stops it" above. Any h9g's `:runs` lists it, Enter follows its output, Ctrl-K there stops it (refused with `--readonly`). It still goes through `runner.prepare`; its settings and arguments reach the process over stdin only, never its command line or a file. Its stdin is empty: a playbook that asks something fails. The quit confirm names what goes on, and the marked rows not started yet, which are skipped. Closing the pane of marked rows leaves them running too. With `H9G_RUNS=0` there are no files to follow, so quitting stops the run, as before.
- **Action menu tabs** (2026-12): the action menu has a tab per playbook (`uimenu.arrange`) after the row's own; ↓ or j past a tab's last row goes to the next one, Tab and ←/→ turn them. Rows drop the playbook's name and the `read-only` mark, and up to two lines of the selected row's description are under the list. A host's domain rows (`proxmox`, `debug`) are gone from it: their views stay, as `:<host> debug`. Leaving what an action opened, or cancelling it, goes back to the menu on the same tab, row and filter (`App.run_from`, `leave`), unless the action removed the row the menu is for.
- **A shorter header** (2026-12): the header shows h9g's five main keys and at most ten of the view's (`HEADER_KEYS`; your hotkeys and the host tags come on top); `?` has every key, now also the tags' digits and Ctrl-G (§5.2).
- **Last seen** (2026-12): the hosts table's STATUS says when an unreachable host last answered (`unreachable, seen 3h ago`). The live view notes each host its status check finds up (the hosts table, `:xray`, `:pulse`) in `~/.local/state/h9g/seen.json` (0600, written at most once a minute), so it outlives the session.
