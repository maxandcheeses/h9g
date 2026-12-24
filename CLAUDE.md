# h9g: agent rules

h9g (homelabbing) runs playbooks (under `playbooks/` and in trusted packs under `packs/`) on your hosts: `./h9g`
opens the live view (k9s-style) and is only a launcher (startup flags, `version`, `info`; like k9s):
everything is done in the live view. The tests drive its engine with `python3 -m homelab_cli.engine`. See README.md for usage and docs/PACKS.md for third-party packs.
**docs/STANDARD.md is the contract** (grammar, playbook.json (§15), kinds, verb
sets, `::h9g` output, the platform checklist, API connections (§16), and Draft sections for other
platforms' snapshots and backups, `create vm`, and the k3s platform). Follow it
for new work. When a rule changes, change the document and `lint.py` together,
and implement a Draft section as written or update it first.

## Layout

```
pyproject.toml          pip/pipx install: homelab_cli, with lib/ playbooks/ container/ templates/ config defaults as homelab_cli/share
h9g                     POSIX sh launcher (h9g = homelabbing): checks python3 is 3.9+, runs homelab_cli: the live view,
                        flags -c VIEW --readonly --headless --logoless -r N, and `version`/`info`; nothing else
  engine.py             the engine as a command line (host commands, hosts, packs): tests and development only
homelab_cli/            h9g itself, Python standard library only
  discovery.py          finds v3 playbooks (the core's and trusted packs'), offers each as a Group of its actions; pick_action
  paths.py              where things live: code, ~/.config/h9g, ~/.local/share|state/h9g, ~/.cache/h9g (H9G_HOME: all
                        under one folder); a checkout's config/local.env etc. are used until moved (user_file)
  access.py             config/access.local.json: allow/deny playbooks (STANDARD.md §13.1)
  runner.py, runtime.py how a playbook runs (container or system mode)
  connect.py            a host's connections (STANDARD.md §16): ssh, and api from <PREFIX>_API_*; picks an action's
                        (`uses`, H9G_VIA), checks the settings, copies the token for one run (0600; removed after)
  actcache.py           an action's "cache" (STANDARD.md §15): its output kept and replayed while fresh, h9g's own
                        wrapper around the run (~/.cache/h9g/actions, 0600); --h9g-fresh 1, changes forget it
  supervise.py          runs a playbook on its own pty; Ctrl-C stop/kill logic
  packs.py              pack trust, verification, sandbox settings
  packedit.py           the live view's `:packs` (n/e/X) (and the engine's `packs ...`): clone, review, trust a commit
  packindex.py          pack indexes (prefs pack_indexes, docs/PACKS.md): https only, size cap, kept a day; their
                        entries are `indexed` rows in :packs (n: the normal add); an index never trusts anything
  sshimport.py          `hosts import` (writes config/local.env)
  hostedit.py           `hosts add|edit|rm|import`, the live view's n/e (n imports from ~/.ssh/config too; e removes, the marked hosts too) (writes config/local.env);
                        plan_* build the change without prompting, so the CLI and the live view's popups share it
  hostcheck.py          a host's name from its setting, and the address/port to reach it
  hosts.py              hosts (from *_HOST settings), platforms, guests, table/json output
  route.py              the engine: `[platform] <host> <command> [args]` -> a playbook run (the live view and tests)
  ui.py                 the live view (`h9g`): k9s-style, curses (built on route.py); mouse, sideways scrolling;
                        contexts (Enter/o on a row that can be entered, STANDARD.md §7.10: route.Context)
  uires.py              its tables for v3 resources (`resources` in playbook.json): rows, keys, describe
  uimenu.py             its action menu's rows (`a`): guest verbs, one row per action; describe from the manifest
  bulk.py               an action on every marked row: plans per row, one confirm, a few at a time
  runs.py               :runs: the actions you ran from the live view (~/.local/state/h9g/runs, last 200, 0600)
  keeper.py             a run that changes things in a process of its own: it outlives the live view (<id>.lock held while it
                        lives, its call over stdin only); runs.py's files are how :runs follows and stops it
  hotkeys.py            your own keys: ~/.config/h9g/hotkeys.json, a key on a kind -> an action on it (STANDARD.md §5.2
                        rule 7; lint --hotkeys, bad-hotkey); run like any action (form, plan, confirm, access rules)
  xray.py               :xray: hosts, guests, contexts, tables and rows as one tree, each level loaded when opened
  pulse.py              :pulse: a row per host (debug's hidden `pulse` action: CPU, memory, disk, sparklines), guests, checks
  seen.py               when each host last answered (the hosts table's STATUS: "unreachable, seen 3h ago"),
                        ~/.local/state/h9g/seen.json (0600)
  metrics.py            numbers in tables (12.5%, 544MiB) and each guest's last 30 CPU/memory samples (memory only): d's sparklines, ^W TREND
  events.py             :events and event-driven refresh (STANDARD.md §7.12): `"events": true` sources (debug's journal, docker
                        events, Proxmox tasks) run while their views are open; an event reloads the views listing its kind
  forward.py            Ctrl-F port-forwards and :pf: the one ssh h9g starts itself (`ssh -N -L`, from TARGET_* only)
  prefs.py              the live view's own settings, ~/.config/h9g/config.json (refresh, logs_full, mouse, sort, playbook_order,
                        watches, skin, columns: STANDARD.md §5.2 rule 12, pack_indexes)
  skins.py              skins: dark, light, solarized, mono, ~/.config/h9g/skins/<name>.json; uidraw.Theme.init(skin) paints
  watch.py              watches (STANDARD.md §7.11): every host's `watch` actions in the background; the live view's
                        header Checks line, hosts' CHECKS column and :checks draw its results
  doctor.py             :doctor (this machine) and :<host> doctor (address, DNS, port, ssh via the command
                        playbook, guests; an API's port, TLS pin and its pack's api-check): findings with fixes; never
                        logs in or sends a request itself (a port check, a TLS handshake for the pin)
  notify.py             watch notifications: ~/.config/h9g/notify.json channels (ntfy, gotify, webhook, email,
                        desktop), once per state change, quiet hours; secrets only from *_env or 0600 *_file
  uidraw.py, uipane.py  its drawing (theme, header, framed table, breadcrumbs) and text panes (describe, logs)
  syntax.py             the view pane's (y) colouring: keys, strings, numbers, comments per `lang` (json yaml ini xml sh)
  uiterm.py, vterm.py   its shell pane: a playbook on its own pty (runner.Terminal) drawn through a small xterm
                        emulator; every key but Ctrl-] goes to the shell, the live view stays
  uiform.py             its k9s-style popups (Form, ListEdit, Confirm, Wait, Pick, ActionMenu, Reorder): the live view asks questions in these, never by leaving the screen
  playform.py           runs an action in those popups: its inputs -> form, values, terminal, the plan, Run/Cancel, --yes
  recipe.py             recipes (v3 `recipe` actions): checks their steps, runs each through the runner, {key}s from ::h9g result
  lint.py               `python3 -m homelab_cli.lint`: static checks of docs/STANDARD.md (never runs playbooks)
  manifest.py, inputs.py  v3 playbooks (STANDARD.md §15): playbook.json, its inputs as --flags and H9G_IN_*
  protocol.py, clihelp.py  v3 output (::h9g lines, lib/h9g.sh writes them) and help made from manifests
  testkit/              the pack test kit: `python3 -m homelab_cli.testkit PACK_DIR|--all` runs a pack's
                        tests/fixtures/*.json through the engine against fake tools and a fake API (docs/PACKS.md)
playbooks/shell/, command/  the core's shell and command (every host gets them)
playbooks/debug/        the core's v3 debug playbook (playbook.json; every host gets it)
playbooks/files/        the core's file transfer (STANDARD.md §7.13): list, push, pull, on hosts and in every
                        context; local paths are `local` inputs (core only), mounted alone per run
config/default-packs.json  the platform packs `:packs` offers (URL, tested commit); packs are never part of this repo
packs/<name>/           a checkout's packs until moved (gitignored; else ~/.local/share/h9g/packs), trusted at a commit in your trusted-packs.json; their
                        playbooks/<name>/ are playbooks too. The platforms: packs/proxmox, unraid, docker, home-assistant
lib/h9g.sh, h9g-run.sh  v3: the ::h9g output helpers, and the driver that runs an action's plan/apply phases
lib/common.sh           shell helpers playbooks source (output, ssh target, ssh_run/ssh_script/ssh_shell)
lib/api.sh              API calls over a host's api connection (§16): api_header, api_get/post/delete (curl, pin or CA)
lib/xfer.py             files' local side: a path's kind/size, send/receive bytes or a checked tar, progress on fd 3
lib/debug.sh            read-only debugging checks shared by the debug playbooks (dbg_connect, dbg_watch, dbg_*)
lib/edit.py             edit plans' shared part (Spec, Plan, run(); docs/STANDARD.md §7.8); the plans are the packs' modules
                        built on it ($EDIT_PY: docker's lib/dkedit.py, proxmox's pveedit.py, unraid's vmedit.py); python3 3.9+, stdlib
lib/edit.sh             the bash side of edits: edit3_values, edit3_apply, edit3_rollback, edit_text (raw)
config/                 committed defaults + *.example; *.local.* and local.env are gitignored (access.local.json: allow/deny)
container/              image playbooks run in by default
templates/              playbook template (playbook/), pack template (pack/); copied by hand
docs/STANDARD.md        the standard; docs/PACKS.md packs and their security model
tests/                  smoke.sh, interrupts.py, import_ssh.py, proxmox_guests.py, hosts_cli.py, hosts_edit.py, packs_cli.py, docker_cli.py, unraid_vms.py, shell.py, standard.py, edit.py, distros.sh;
                        repo_copy.py copies the repo for them (packs cloned at their committed HEAD)
```

## Never commit real values, only templates

- Real hosts, IPs, usernames, domains, tokens and keys live only in gitignored
  files: `config/local.env`, `config/*.local.json`, `config/*.local.toml`.
- Committed config holds generic defaults (`config/defaults.env`,
  `config/runtime.json`) or templates ending in
  `.example` with placeholder values. Placeholder IPs come from the
  documentation ranges `192.0.2.0/24`, `198.51.100.0/24` and `203.0.113.0/24`.
- New settings: add the key to `config/local.env.example` with a placeholder
  (and a generic default to `defaults.env` only if one makes sense). Playbooks
  must handle the key being unset: they ask for it, or stop when nobody can
  answer.
- Docs, comments and examples use placeholders too, never values from the
  user's network.
- Before committing, check `git diff --cached` for real values. The
  `.githooks/pre-commit` guard (enable with `git config core.hooksPath .githooks`)
  blocks local config files, private IPs and credential-looking lines. Never
  bypass it with `--no-verify`.
- Tests write config into scratch copies of the repo, never into this
  checkout's `config/`, and never touch your `~/.config/h9g` or
  `~/.local/state/h9g` (`tests/repo_copy.py` points `XDG_CONFIG_HOME` and
  `XDG_STATE_HOME` at scratch folders).

## Commands and the live view

`h9g` takes no commands (see the top). The engine's grammar (route.py, what the
live view runs and the tests drive) is `[platform] <host> <command> [args]`. The command is
a built-in (`info`, `logs`, `guests`, `help`, `--`), a playbook whose `for`
matches the host, in the core or a pack (named by `name`, `aliases` or
`<pack>:<name>`), or on a
host with guests a guest written `kind/name`: `h9g pve vm/101 reboot`,
`h9g unraid docker/plex logs` (on Proxmox a bare VMID works too). A word
with a slash is always a guest and a bare word only ever a command, so the two
never clash; keep command names to `^[a-z][a-z0-9_-]*$` (lint `manifest`).
After a playbook's name the first word picks the action (`h9g ha recovery
unblock`; alone: its `default`), and the rest are its inputs as `--flags`.

- Every playbook is v3 (STANDARD.md §15): a folder `playbooks/<name>/` (the
  core's or a pack's) with `playbook.json`, `_lib.sh` (shared code: lib/, the
  connection) and one script per action. Several related actions are one
  playbook; never a menu or dispatcher inside one script. The manifest is the
  whole header (inputs, `changes`, `on`, `key`, `terminal`, `values`,
  resources); scripts never parse flags or prompt (h9g checks the inputs and
  passes `H9G_IN_*`). Read-only = no `changes`; the `default` must be
  read-only. Anything else executable under a playbooks folder is never run
  (lint `old-format`). Start from `templates/playbook/`.
- Access is per action. A pack's action gets only the manifest settings its
  `settings` name and the mounts its `mounts` name (`ssh`; lint
  `pack-grant`). `config/access.local.json` (gitignored) allows `all`,
  `read-only` or `none` per id pattern, first match wins: denied playbooks
  are hidden and `runner.prepare` refuses them (a recipe's steps too).
  Keep every run path going through `runner.prepare`.

- Host commands (`route.py`) and the live view never ssh themselves: they run a
  playbook with `TARGET_*` settings. New remote behaviour goes in a
  playbook, not in route.py. The one exception is the live view's
  port-forwards (`forward.py`, STANDARD.md §5.2 rule 10): `ssh -N -L` to
  127.0.0.1, built only from `TARGET_*` (and `TARGET_JUMP`), values checked,
  no remote command. Lint `own-ssh` refuses any other ssh command line in
  `homelab_cli/` (`ssh -G` only prints config); don't add one. Pack playbooks are commands too, run as packs
  (sandboxed, only the settings and mounts they name); the core's comes
  first, and `shell`/`command` are the core's alone (`route.CORE_ONLY`).
- The only guest grammar in route.py is the `kind/name` guest word and the
  guest verb set below; don't add more there. An action `on` a resource kind
  gets the row (`H9G_TARGET`, `H9G_ROW_*`); a playbook `for: guest:<kind>`
  runs inside a guest (`H9G_GUEST`). An action is picked by
  `discovery.pick_action` only (`--action ID` or the first word), in the runner.
- Platforms map to capabilities in `hosts.CAPS` (a v3 `for` matches them;
  STANDARD.md §7.10); every host is `linux` and gets the core's shell, debug,
  updates, files and command, so a platform only adds or overrides. A
  platform's playbooks live in its pack (v3, `for: ["<platform>"]`, in
  `packs/<name>/playbooks/`, its own repo), never in the core. Keep them
  few: a v3 `debug` playbook plus, with guests, a hidden v3 guests playbook. Don't add playbooks for what the live view or the guest verbs already
  do, or wrappers around the platform's tools (`h9g <host> -- pct list`
  reaches them). Say "host", not "node".
- A platform with guests declares them as a v3 resource with `"guests":
  [kinds]` (STANDARD.md §7.1, §15) in a hidden playbook: the docker pack's
  `containers`, the unraid pack's `vms`, the proxmox pack's `guests`
  (`route.guest_sources`, `GuestSource`). The guest verbs `start shutdown
  stop reboot reset info shell logs edit` (and `raw rollback update attach` where
  they exist; update: in the live view's action menu, not an engine verb) are its
  actions of those names, `on` the resource, for `h9g <host> <kind/name>
  <verb>` and the live view's keys; `route.guest_edit_call` maps `edit
  [--raw|--rollback]`. `stop`/`reset` are the hard versions of
  `shutdown`/`reboot`; `--force` only means "hard-stop if a clean shutdown
  times out". Keep the verbs identical across platforms; a new platform
  reuses them (lint `platform-verbs`: the power verbs and `info`).
- Docker platforms (unraid, docker) share the docker pack: its v3
  playbooks (`networks`, `volumes`, `images`, `compose`, `debug`: `for:
  ["docker"]`, their tables in the live view; `containers`, hidden, the
  guests of kind `docker`; unraid is `docker` too, `hosts.CAPS`; `services`,
  `for: ["compose-project"]`, inside an entered compose project: an entry with
  no exec or ssh, STANDARD.md §7.2.5). Its v3
  scripts source the pack's `lib/dk.sh`. Docker code lives in that pack's
  `lib/` (`docker.sh` helpers, `dkedit.py` edit plans, `compose.py`
  compose files), never in the core or copied per platform. A running Proxmox
  container is a context (STANDARD.md §7.10, §7.2.3; `route.Context`): its
  resource's `enter` and `probe` give it `docker`, so the docker playbooks run
  there (`h9g pve ct/105 compose list`) through `pct exec` via `H9G_INNER` /
  `SSH_INNER`: remote commands go through `ssh_run`/`ssh_script`/`ssh_pipe`/
  `ssh_shell`, never a bare `ssh`. A running VM is entered over ssh (its
  linked ssh config entry, an h9g host, or its address via the host:
  `route.ssh_target`, `TARGET_JUMP`). `for: guest:<kind>` stays for playbooks
  *about* a guest that run on its host (`ct-docker`, with `H9G_GUEST`).
- Everything is editable (STANDARD.md §7.8): an edit action names its `values` action,
  its plan comes from its pack's module built on `lib/edit.py` (`$EDIT_PY`:
  `dkedit.py`, `pveedit.py`, `vmedit.py` in the packs' `lib/`) (state files + wanted fields in, plan +
  one remote sh script out; exit 0 plan, 3 nothing to change, 2 refused
  naming the `--flag`), and `lib/edit.sh` does the asking and confirming.
  New editable settings go into those field lists, never a hand-built
  remote command. In place where the platform can, else a re-create that
  keeps the old one; owner files (compose, Unraid templates) are edited so
  the next deploy agrees. Settings a re-create can't carry are refused.
  List settings are `list` inputs; an input given empty clears the field.
- `"hidden": true` playbooks run by id (route, the live view) but aren't listed in the
  host's `help` or the live view's action menu.
- Recipes (STANDARD.md §7.9): a multi-step flow is a v3 action with
  `recipe` steps (`{"action": "compose/create", "target": "{project}",
  "with": {...}}`), never a script that runs other playbooks. `recipe.py`
  runs each step through the runner, so every step keeps its own sandbox,
  settings and access check; a pack's recipe names only its own pack's
  actions (the core's only the core's). An action that makes something a
  later step needs reports it (`h9g_result KEY VALUE`) and lists the keys in
  `results`. Lint `recipe` checks
  the steps. There are no chains, `lib/chain.sh` or `r` builder.
- Machine-readable output is `::h9g` lines (`lib/h9g.sh`: row, kv, plan,
  check, result); readers ignore any other line.
- A `changes` action plans first (`H9G_PHASE=plan`: `h9g_plan` the exact
  commands; exit 3 nothing to change, 2 refused), then h9g confirms, then it
  runs `H9G_PHASE=apply`. Only an explicit `--yes` skips the confirm; the live
  view passes `--yes` only after the user picks Run (or Save on an edit's
  form; STANDARD.md §5.1). The live view runs actions in popups
  (`playform.py`), so an action must work without a terminal once its inputs
  are given, and says `"terminal": true` when it needs one (an editor). The
  live view leaves the screen only for those and the `command` kind (a shell
  runs in a pane: uiterm.py). An edit names its `values` action (read-only,
  `kv` lines) so its form starts from what is there now.

## Writing playbooks: ask, don't assume

- Debug playbooks (`kind: debug`, `lib/debug.sh`) stay read-only (no
  `changes`): no restarts, writes, free-form commands, or anything that wakes
  sleeping disks. Fixes belong in separate actions that confirm first (like
  recovery's `unblock`).
- Playbooks that change state (e.g. the proxmox pack's `create ct`) list what's
  there, offer only what fits (`choice` and `ref` inputs), plan every change,
  and need explicit inputs plus `--yes` to run unattended.
- Ask about anything the playbook can't know for sure: an input, with the
  configured value as its default (`{"setting": "X"}`). Scripts never prompt
  (lint `v3-prompt`); h9g asks (the live view's form, or a terminal), and
  without one a required input nobody gave is a usage error.
- Inputs that end up in a remote command get a strict `type`/`pattern`, and
  the script checks again where the type allows more (see `dbg_valid_unit`).
- A command that can do several related things is one playbook with several
  actions (see `packs/home-assistant/playbooks/recovery/`) instead of
  hard-wiring one.
- Every playbook has a `kind`; the reserved names (`shell`, `command`,
  `debug`, `guests`) have fixed kinds. A deliberate exception to a lint rule
  carries `# homelab-lint: allow <code> (reason)`.
- `--help` is made from the manifest and never touches a host.
- Every state change shows the exact commands before its confirm. When
  nothing changed, say so (`h9g_nothing`). There is no `--dry-run`: don't add one.
- Source `lib/common.sh`: its INT trap makes the script exit 130 on Ctrl-C.
  Don't override that trap without a reason (lint `int-trap`); the CLI kills
  a playbook that ignores Ctrl-C after 3 seconds anyway.

## Changing config/

Things that must change `config/` (playbooks can't: the repo is read-only in
the container) live in Python: `hostedit.py` builds a Plan (no prompts), and
the live view shows it in a popup (`n`/`e` on hosts (remove: in `e`'s popup), `,` settings,
`:packs` with packedit.py: it never trusts a commit without showing the
review and a confirm). There is no menu, and `h9g` gets no commands or
flags beyond the launcher's (decided like k9s): a new feature is a view, a
key or an action-menu row. The engine (`homelab_cli/engine.py`) keeps
`hosts ...` and `packs ...` for the tests only. Follow the ask-don't-assume
rules: confirm before writing, nothing guessed.

## Compatibility

Supported platforms: **macOS, Debian, Alpine, Fedora**. Don't add code or
tests for other systems unless asked.

- Python 3.9+ (macOS's system python3), standard library only (no `tomllib`).
- Shell: bash 3.2 (macOS). No associative arrays or `mapfile`; use
  `${arr[@]+"${arr[@]}"}` for possibly-empty arrays under `set -u`. The launcher
  and `tests/smoke.sh` are POSIX `sh`.
- GNU and BSD tools both: no `sed -i` without a suffix argument in shipped
  code, no GNU-only flags.

## Packs are a security boundary

Keep the guarantees in docs/PACKS.md intact when changing `packs.py`,
`runtime.py` or `runner.py`: trust pinned to a commit, only committed `100755`
files run, re-verify at run time, sandboxed mounts, only manifest-declared
settings (and per action only its `settings`/`mounts`), hardened git
invocations, pack playbooks never run inside another playbook (recipes go
through `recipe.py`; no playbook execs another), every run checked against
config/access.local.json in `runner.prepare`, a pack never replaces the
core's `shell` or `command`, and a pack never gets a path on your machine
(`local` inputs are the core's: lint `pack-grant`, `runner.local_paths`), and a pack gets a host's API token
only with `"connections": ["api"]` and an action whose `uses` names it, as a copy for that run (`connect.py`;
no run sees `*_API_TOKEN_FILE`/`*_API_TOKEN_ENV`). Don't weaken one without the user's explicit request.

Changing a pack's playbooks: edit them in its clone (your packs folder:
`h9g info`; `tests/fetch_packs.py DIR` clones them all), run the checks,
commit there (with `git config core.hooksPath` pointing at this repo's
`.githooks`), then trust the new commit (`:packs` e, or the engine's `packs
edit`) and record it in `config/default-packs.json` so h9g offers it. Until
trusted, the pack is disabled (`changed`/`dirty`). The tests copy packs at
their committed HEAD from your packs folder (or `H9G_TEST_PACKS`). Push a
pack only when the user asks; CI clones the commits default-packs.json names,
so they must be pushed for CI to pass. A pack gets only the settings in its
`homelab-pack.json` `env`, and each action only those of them in its
`settings`: a new setting a pack script reads goes in both.

## Checks before calling a change done

```bash
shellcheck -x -e SC1091 $(find playbooks packs/*/playbooks lib templates tests -name '*.sh') h9g
python3 -m homelab_cli.lint --strict --all  # docs/STANDARD.md rules, the core and every pack
python3 tests/standard.py                # lint rules fire; --help never touches a host
sh tests/smoke.sh                        # copies the repo to a temp folder first
python3 tests/interrupts.py              # Ctrl-C behaviour, system + container
python3 tests/import_ssh.py              # hosts import: ssh config Hosts into config/local.env
python3 tests/proxmox_guests.py          # the proxmox pack and recipe runs against a fake Proxmox host
python3 tests/hosts_cli.py               # host commands, guest verbs, the live view (fake host)
python3 tests/hosts_edit.py              # hosts add/edit/rm/import, the live view's n/e/X and settings
python3 tests/packs_cli.py               # h9g packs and :packs: add/review/trust, refs, URL, disable, remove, indexes (fake ssh remote)
python3 tests/docker_cli.py              # the docker pack + the live view's Docker tables against local docker (hlt-* resources only)
python3 tests/unraid_vms.py              # the unraid pack's VMs (v3 vms) against a fake Unraid server (fake virsh)
python3 tests/edit.py                    # edit plans: Unraid templates (docker's dkedit.py), libvirt VMs (unraid's vmedit.py)
python3 tests/paths.py                   # paths.py: config/data/state folders, a checkout's old files until moved
python3 tests/install.py                 # pyproject.toml: pip installs a copy into a venv; it runs from there
python3 tests/v3.py                      # v3 playbooks: manifests, inputs, protocol, phases, packs, the live view
python3 tests/shell.py                   # Shell playbooks: Ctrl-C reaches the remote shell
python3 tests/watches.py                 # watches: the scheduler, debug health (fake df), the live view's :checks
python3 tests/notify.py                  # notifications: state changes, quiet hours, sends to a local server
python3 tests/doctor.py                  # :doctor: broken files found, a host's steps (local sockets, fake ssh)
python3 tests/files.py                   # files push/pull (fake ssh, pct exec), local paths' mounts, lint of `local`
python3 tests/connections.py             # API connections: a fake API server, the token copy, refused settings, TLS pin
python3 tests/testkit.py                 # the pack test kit itself (a pack made in the test)
python3 -m homelab_cli.testkit --all     # every pack's tests/fixtures/*.json (docs/PACKS.md)
tests/distros.sh                         # Debian, Alpine, Fedora (needs docker)
```

`.github/workflows/check.yml` runs the same checks in the three distros; its macOS job (its own
python3 and the latest) is commented out for now (its runners didn't start), so run them
locally on macOS. The packs are public repositories; CI clones them
(`tests/fetch_packs.py`) at the commits `config/default-packs.json` names and runs every check. Add a new
check to both lists. A pack's playbook change comes with a fixture (`tests/fixtures/` in
the pack) where a fake host can show it.
