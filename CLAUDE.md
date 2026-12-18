# h9g: agent rules

h9g (homelabbing) runs playbooks (under `playbooks/` and in trusted packs under `packs/`) on your hosts: `./h9g`
opens the live view (k9s-style) and is only a launcher (startup flags, `version`, `info`; like k9s):
everything is done in the live view. The tests drive its engine with `python3 -m homelab_cli.engine`. See README.md for usage and docs/PACKS.md for third-party packs.
**docs/STANDARD.md is the contract** (grammar, header keys, `@kind`, verb
sets, `--list` rows, the platform checklist, and Draft sections for stacks,
snapshots, backups, updates, create, docker host, k3s and TrueNAS). Follow it
for new work. When a rule changes, change the document and `lint.py` together,
and implement a Draft section as written or update it first.

## Layout

```
pyproject.toml          pip/pipx install: homelab_cli, with lib/ playbooks/ container/ templates/ config defaults as homelab_cli/share
h9g                     POSIX sh launcher (h9g = homelabbing): checks python3 is 3.9+, runs homelab_cli: the live view,
                        flags -c VIEW --readonly --headless --logoless -r N, and `version`/`info`; nothing else
  engine.py             the engine as a command line (host commands, hosts, packs): tests and development only
homelab_cli/            h9g itself, Python standard library only
  discovery.py          finds playbooks and groups (the core's and trusted packs'), parses @key headers; pick_action
  paths.py              where things live: code, ~/.config/h9g, ~/.local/share|state/h9g, ~/.cache/h9g (H9G_HOME: all
                        under one folder); a checkout's config/local.env etc. are used until moved (user_file)
  access.py             config/access.local.json: allow/deny playbooks (STANDARD.md §13.1)
  runner.py, runtime.py how a playbook runs (container or system mode)
  supervise.py          runs a playbook on its own pty; Ctrl-C stop/kill logic
  packs.py              pack trust, verification, sandbox settings
  packedit.py           the live view's `:packs` (n/e/X) (and the engine's `packs ...`): clone, review, trust a commit
  sshimport.py          `hosts import` (writes config/local.env)
  hostedit.py           `hosts add|edit|rm|import`, the live view's n/e/X (n imports from ~/.ssh/config too) (writes config/local.env);
                        plan_* build the change without prompting, so the CLI and the live view's popups share it
  hostcheck.py          a host's name from its setting, and the address/port to reach it
  hosts.py              hosts (from *_HOST settings), platforms, guests, table/json output
  route.py              the engine: `[platform] <host> <command> [args]` -> a playbook run (the live view and tests)
  ui.py                 the live view (`h9g`): k9s-style, curses (built on route.py); mouse, sideways scrolling
  uires.py              its tables for v3 resources (`resources` in playbook.json): rows, keys, describe
  uimenu.py             its action menu's rows (`a`): guest verbs, playbooks, one row per group action; describe from the header
  prefs.py              the live view's own settings, ~/.config/h9g/config.json (refresh, logs_full, mouse, sort, playbook_order)
  uidraw.py, uipane.py  its drawing (theme, header, framed table, breadcrumbs) and text panes (describe, logs)
  uiterm.py, vterm.py   its shell pane: a playbook on its own pty (runner.Terminal) drawn through a small xterm
                        emulator; every key but Ctrl-] goes to the shell, the live view stays
  uiform.py             its k9s-style popups (Form, ListEdit, Confirm, Wait, Pick, ChainEdit, ActionMenu, Reorder): the live view asks questions in these, never by leaving the screen
  playform.py           runs a playbook in those popups: a group's actions, @flags, @asks, @terminal, @values -> form, Run/Cancel, --yes
  chain.py              the live view's chains: runs each step through the runner (a pack's in its sandbox), {key}s from result rows
  lint.py               `python3 -m homelab_cli.lint`: static checks of docs/STANDARD.md (never runs playbooks)
  manifest.py, inputs.py  v3 playbooks (STANDARD.md §15): playbook.json, its inputs as --flags and H9G_IN_*
  protocol.py, clihelp.py  v3 output (::h9g lines, lib/h9g.sh writes them) and help made from manifests
playbooks/linux/        the core's old-format playbooks: shell, command (every host gets them)
playbooks/debug/        the core's v3 debug playbook (playbook.json; every host gets it)
config/default-packs.json  the platform packs `:packs` offers (URL, tested commit); packs are never part of this repo
packs/<name>/           a checkout's packs until moved (gitignored; else ~/.local/share/h9g/packs), trusted at a commit in your trusted-packs.json; their
                        playbooks/<page>/ are pages too. The platforms: packs/proxmox, unraid, docker, home-assistant
lib/h9g.sh, h9g-run.sh  v3: the ::h9g output helpers, and the driver that runs an action's plan/apply phases
lib/common.sh           shell helpers playbooks source (prompts, ssh target, flag_ok for groups' shared flag loops)
lib/debug.sh            read-only debugging checks shared by the debug/ groups (dbg_flags, dbg_connect, dbg_*)
lib/docker.sh           docker helpers: validators, --list scripts, describe, dk_change, dk_edit (the docker and unraid packs)
lib/edit.py             every edit's plan and remote script (docs/STANDARD.md §7.8); python3 3.9+, stdlib, run locally
lib/edit.sh             the bash side of edits: edit_flag, edit_ask, edit_apply, edit_text (raw)
lib/compose.py          compose files from flags (the docker pack's compose create, tunnel-add; STANDARD.md §7.2.2); python3 3.9+, stdlib, run locally
lib/chain.sh            chain playbooks (STANDARD.md §7.9): chain_step from their own playbooks folder, {key} results, --then
lib/dockerguests.sh     the old-format guest verbs for Unraid VMs (unraid/guests/ sets DG_*, calls dg_*); containers are the docker pack's v3 `containers`
config/                 committed defaults + *.example; *.local.* and local.env are gitignored (access.local.json: allow/deny)
container/              image playbooks run in by default
templates/              playbook template (playbook.sh), group template (group/), pack template; copied by hand
docs/STANDARD.md        the standard; docs/PACKS.md packs and their security model
tests/                  smoke.sh, interrupts.py, import_ssh.py, proxmox_guests.py, hosts_cli.py, hosts_edit.py, packs_cli.py, docker_cli.py, shell.py, standard.py, edit.py, distros.sh;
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
a built-in (`info`, `logs`, `guests`, `help`, `--`), a playbook on one of the
host's pages, in the core or a pack (named by file, group folder, `@aliases:` or
`<pack>:<name>`), or on a
host with guests a guest written `kind/name`: `h9g pve vm/101 reboot`,
`h9g unraid docker/plex logs` (on Proxmox a bare VMID works too). A word
with a slash is always a guest and a bare word only ever a command, so the two
never clash; keep command names to `^[a-z][a-z0-9_-]*$` (lint `bad-name`).
Everything after a playbook's name belongs to the playbook; after a group's,
the first word picks the action (`h9g ha recovery unblock`; alone: `@default`).

- One playbook does one thing (STANDARD.md §2.1). Several related actions are
  a group: `<page>/<group>/` with `_group` (its header: name, description,
  kind, `@default` (read-only), tags, hidden, aliases), `_lib.sh` (shared
  code: lib/, a flag loop using `flag_ok`, the connection) and one
  `<action>.sh` per action, each with its own `@flags`/`@asks`. One folder
  level only (lint `deep-folder`). Never a menu or dispatcher inside one
  playbook (`ACTIONS`/`action_menu` are gone). Read-only = no `--yes` in
  `@flags`. Start from `templates/group/`.
- Access is per playbook. A pack's playbook gets only the manifest settings its
  `@settings` names and the mounts its `@mounts` names (`ssh`; lint
  `pack-grant`). `config/access.local.json` (gitignored) allows `all`,
  `read-only` or `none` per id pattern, first match wins: denied playbooks
  are hidden and `runner.prepare` refuses them (chain playbooks get
  `HOMELAB_DENIED`). Keep every run path going through `runner.prepare`.

- Host commands (`route.py`) and the live view never ssh themselves: they run a
  playbook with `TARGET_*` settings. New remote behaviour goes in a
  playbook, not in route.py. Pack playbooks are commands too, run as packs
  (sandboxed, only the settings and mounts they name); on a page the core's comes
  first, and `shell`/`command` are the core's alone (`route.CORE_ONLY`).
- The playbook owns its words: give it an `@args:` header (e.g.
  `[start|stop|LIST] [VMID] [force]`) and parse positionals yourself.
  route.py passes them unchanged; `help` reads `@args`, `@aliases` and
  `@guests`. The only guest grammar in route.py
  is the `kind/name` guest word and the guest verb set below; don't add more
  there. A
  playbook with `@guests: ct, vm` takes the guest as `--vmid ID` /
  `--guest NAME`; the live view's action menu (`a`) lists it for guests of those kinds.
  A group's action is picked by `discovery.pick_action` only (`--action ID`
  or the first word), in the runner.
- Platforms map to pages in `hosts.PAGE`; every host also gets `playbooks/linux/`
  (shell, debug, command), so a platform page only adds or overrides. A
  platform's page lives in its pack (`packs/<page>/playbooks/<page>/`, its own
  repo), never in the core. Keep platform pages small: a `debug` group plus, with guests, a hidden
  `guests` group. Don't add playbooks for what the live view or the guest verbs already
  do, or wrappers around the platform's tools (`h9g <host> -- pct list`
  reaches them). Say "host", not "node".
- A platform with guests has a `<page>/guests/` group (`@hidden: true` in
  `_group`, `@default: describe`): one playbook per verb (`list` with
  `--list`/`--kind`, describe, logs, shell, start, stop, force-stop, restart,
  force-restart, stop-start, edit, and raw/rollback/update where they exist; update: the live view's `U`, not an engine verb), each
  taking `--kind` and the guest. `route.POWER` maps the shared guest
  verbs `start shutdown stop reboot reset info shell logs` onto them (and
  `route.guest_edit_call` maps `edit [--raw|--rollback]`), for
  `h9g <host> <kind/name> <verb>` and the live view's keys. `stop`/`reset` are the
  hard versions of `shutdown`/`reboot`; `--force` only means "hard-stop if a
  clean shutdown times out". Keep the verbs identical across platforms; a new
  platform reuses them. A new or ported platform declares its guests as a v3
  resource with `"guests": [kinds]` instead (STANDARD.md §15): actions named
  by the verbs, `on` it (`route.guest_sources`; the docker pack's
  `containers`); the old group answers only for kinds no v3 resource has.
- Docker platforms (unraid, docker) share the docker pack: its v3
  playbooks (`networks`, `volumes`, `images`, `compose`, `debug`: `for:
  ["docker"]`, their tables in the live view; `containers`, hidden, the
  guests of kind `docker`; on unraid via `hosts.EXTRA_PAGES`). Its v3
  scripts source the pack's `lib/dk.sh`. Container code goes in
  `lib/docker.sh`, not copied per platform. Proxmox containers get the
  docker playbooks with `guest:ct` (v3: H9G_GUEST from `--h9g-guest`) or
  `@guests: ct` (`--vmid`), run through `pct exec` via `SSH_INNER`
  (STANDARD.md §7.2.3; `hosts.GUEST_PAGES`): remote commands go through
  `ssh_run`/`ssh_script`/`ssh_pipe`, never a bare `ssh`.
- Everything is editable (STANDARD.md §7.8): an edit action has `@values: true`,
  its plan comes from `lib/edit.py` (state files + wanted fields in, plan +
  one remote sh script out; exit 0 plan, 3 nothing to change, 2 refused
  naming the `--flag`), and `lib/edit.sh` does the asking and confirming.
  New editable settings go into edit.py's field lists, never a hand-built
  remote command. In place where the platform can, else a re-create that
  keeps the old one; owner files (compose, Unraid templates) are edited so
  the next deploy agrees. Settings a re-create can't carry are refused.
  List settings are list flags (`[--flag X]...`); edit fields use
  `need_arg` (an empty value clears).
- `@hidden: true` playbooks run by id (route, the live view) but aren't listed in the
  host's `help` or the live view's action menu.
- Chains (STANDARD.md §7.9): the live view's `r` (recipe; on a host or guest) builds one in
  popups and `chain.ChainRun` runs each step through the runner, so every
  step keeps its own sandbox and settings (never run a pack's playbook from
  inside another playbook). Chain playbooks (`@kind: chain`) run steps from
  their own playbooks folder with `chain_step` from `lib/chain.sh`, never
  through a shell or route.py, and take `[--then STEP]...`. A playbook that
  makes something the next step needs reports it with `result KEY VALUE`
  (`vmid`, `guest`, `address`...) and lists the keys in `@results:`; steps
  keep their own confirms. A playbook joins a chain by working in popups
  (`@asks`), nothing chain-specific.
- Machine-readable modes (`--list`) are read-only and print tab-separated
  rows; `hosts.parse_guests` ignores any other line.
- State changes keep the playbook's own y/n confirmation. Only an explicit
  `--yes` skips it; the live view passes `--yes` only after the user picks Run (or
  Save on an edit's form; STANDARD.md §5.1). The live view runs playbooks in popups
  (`playform.py`), so a playbook must work without a terminal once its flags
  are given, keep a group's `@default` read-only (the live view runs it without
  asking), print its plan before changing anything, say which flags its form
  asks in `@asks:` (a bare `flag:new flag ...` list; absent: every `@flags`
  flag), and say `@terminal: true` when it needs a terminal (an editor). The
  live view leaves the screen only for those, the `command` kind and raw
  `@usage` (a shell runs in a pane: uiterm.py). An edit action whose form should start from what is there now
  says `@values: true` and prints
  `value<TAB>flag<TAB>current` rows on `--values` (the live view's `e` on a guest).

## Writing playbooks: ask, don't assume

- Debug playbooks (`*/debug/`, `lib/debug.sh`) stay read-only (no `--yes`): no restarts,
  writes, free-form commands, or anything that wakes sleeping disks. Fixes
  belong in separate actions that confirm first (like recovery's `unblock`).
- Playbooks that change state (e.g. `proxmox/guests/stop.sh`) list what's there,
  offer only what fits, confirm every change, and need explicit flags plus
  `--yes` to run unattended.
- Prompts use `choose` (number or name answers); never `read` a free-form
  value straight into a remote command.
- Several actions: a group (`templates/group/`), one playbook per action, not
  a menu or a hand-rolled loop.
- Values typed at a prompt that end up in a remote command are validated
  against a strict pattern first (see `dbg_valid_unit`).

- Ask about anything the playbook can't know for sure, offering the configured
  value as the default: `ask`, `choose`, `confirm`, `choose_ssh_target` from
  `lib/common.sh`. For a remote host, offer the configured host, a typed
  host/IP, or an ssh config alias.
- A command that can do several related things is one playbook with several
  actions (see `packs/home-assistant/playbooks/recovery/`: `playbook.json`,
  `_lib.sh` and one script per action) instead of hard-wiring one.
- Every question gets a flag so the playbook runs unattended. Without a
  terminal, prompts take their defaults, the default action is read-only, and
  the playbook stops if a question has no default.
- Ask before anything that changes state (`confirm`, default no).
- Every playbook (or its group's `_group`) has `@kind:`; the reserved names
  (`shell`, `command` files; `debug`, `guests` groups) have fixed kinds. A deliberate exception to a lint rule carries
  `# homelab-lint: allow <code> (reason)`.
- `--help` prints help and exits 0 without touching a host: use
  `show_help "$0"` (the comment block after the header), not a
  `sed -n 'A,Bp'` range that breaks when the header changes.
- Flag loops use `need_value "$@"; shift; VAR=$1` and `usage_error` for wrong
  arguments: usage errors exit 2 (not `${1:?}`, which exits 127).
- Every state change shows the exact commands before its confirm. When
  nothing changed, say so. There is no `--dry-run`: don't add one.
- List flags with `@flags:`, not `@usage:` (which makes the live view leave the
  screen to ask for raw arguments). Positional words for host commands go in `@args:`.
- Source `lib/common.sh`: its INT trap makes the playbook exit 130 on Ctrl-C.
  Don't override that trap without a reason; the CLI kills a playbook that
  ignores Ctrl-C after 3 seconds anyway.

## Changing config/

Things that must change `config/` (playbooks can't: the repo is read-only in
the container) live in Python: `hostedit.py` builds a Plan (no prompts), and
the live view shows it in a popup (`n`/`e`/`X` on hosts, `,` settings,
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
settings (and per playbook only its `@settings`/`@mounts`), hardened git
invocations, pack playbooks never run inside another playbook (chains go
through `chain.py`; no playbook execs another), every run checked against
config/access.local.json in `runner.prepare`, and a pack never replaces the
core's `shell` or `command`. Don't weaken one without the user's explicit request.

Changing a pack's playbooks: edit them in its clone (your packs folder:
`h9g info`; `tests/fetch_packs.py DIR` clones them all), run the checks,
commit there (with `git config core.hooksPath` pointing at this repo's
`.githooks`), then trust the new commit (`:packs` e, or the engine's `packs
edit`) and record it in `config/default-packs.json` so h9g offers it. Until
trusted, the pack is disabled (`changed`/`dirty`). The tests copy packs at
their committed HEAD from your packs folder (or `H9G_TEST_PACKS`). Push a
pack only when the user asks; CI clones the commits default-packs.json names,
so they must be pushed for CI to pass. A pack gets only the settings in its
`homelab-pack.json` `env`, and each playbook only those of them in its
`@settings`: a new setting a pack playbook reads goes in both.

## Checks before calling a change done

```bash
shellcheck -x -e SC1091 $(find playbooks packs/*/playbooks lib templates tests -name '*.sh') h9g
python3 -m homelab_cli.lint --strict --all  # docs/STANDARD.md rules, the core and every pack
python3 tests/standard.py                # lint rules fire; --help never touches a host
sh tests/smoke.sh                        # copies the repo to a temp folder first
python3 tests/interrupts.py              # Ctrl-C behaviour, system + container
python3 tests/import_ssh.py              # hosts import: ssh config Hosts into config/local.env
python3 tests/proxmox_guests.py          # the proxmox pack and chains against a fake Proxmox host
python3 tests/hosts_cli.py               # host commands, guest verbs, the live view (fake host)
python3 tests/hosts_edit.py              # hosts add/edit/rm/import, the live view's n/e/X and settings
python3 tests/packs_cli.py               # h9g packs and :packs: add/review/trust, refs, URL, disable, remove (fake ssh remote)
python3 tests/docker_cli.py              # the docker pack + the live view's Docker tables against local docker (hlt-* resources only)
python3 tests/edit.py                    # lib/edit.py plans: Unraid templates, libvirt VMs (no host)
python3 tests/paths.py                   # paths.py: config/data/state folders, a checkout's old files until moved
python3 tests/install.py                 # pyproject.toml: pip installs a copy into a venv; it runs from there
python3 tests/v3.py                      # v3 playbooks: manifests, inputs, protocol, phases, packs, the live view
python3 tests/shell.py                   # Shell playbooks: Ctrl-C reaches the remote shell
tests/distros.sh                         # Debian, Alpine, Fedora (needs docker)
```

`.github/workflows/check.yml` runs the same checks on macOS (its own python3
and the latest) and in the three distros. The packs are private: without the
`PACKS_TOKEN` secret it runs only the checks that don't need them. Add a new
check to both lists.
