# Playbook packs

A **pack** is a git repository of playbooks checked out in `packs/<name>/`:
one you add in the live view's `:packs` (a plain clone, which git ignores)
(`~/.local/share/h9g/packs/<name>`; a checkout's `packs/` until you move it).
`:packs` offers the platform packs from h9g's `config/default-packs.json`
(their URL and the commit this version was tested with), and the packs any
pack index you name lists ([Pack indexes](#pack-indexes)), added and
reviewed like any other. Its playbooks are folders with a
`playbook.json` (STANDARD.md §15): a pack's `playbooks/backup/` with `"for": ["proxmox"]` is
rows in every Proxmox host's action menu (`a`), marked with its pack. Its ids
are `<pack>:<playbook>/<action>` (`netbox:dns/check`).

h9g's platforms come as packs too: `proxmox`, `unraid`, `docker` and
`home-assistant` (`.gitmodules`). The core keeps only what every host gets
(`shell`, `debug`, `updates`, `command`) and `lib/`.

Packs are code written by someone else that runs with access to your homelab,
so the rules below put security first. **Nothing in a pack runs until you have
reviewed it and trusted one specific commit.**

## Using packs

The live view's `:packs` (also from Settings) lists each pack (state,
trusted commit, ref, repository) and changes them in popups: `n` adds one (a
repository and a tag, branch or commit), Enter/`d` describes one (its
repository, ref, commits, playbooks and what they get), `e` changes its ref
or repository, fetches the newest commit of its branch, or disables/enables
it, Ctrl-D removes it (the clone and its trust entry). Every change that would
run new code shows you a **review** first and trusts nothing until you
confirm it.

The review shows the commit (and the tag, branch or commit it came from),
the settings its manifest may ask for, every playbook with whether it
changes anything and the settings and mounts it gets, lint's findings for a
new pack, and for a change the commits and full diff from the commit you
trusted before. Read the files too: `add` lists them, and the repository's
web page at that commit shows them.

`add` clones into a hidden `packs/.new-*` folder, checks the commit out
there and moves it to `packs/<name>` only after you confirm; its name is
the one in its `homelab-pack.json`. Repositories come over https or ssh
only (no `http`, `git://`, `file://` or local paths). A pack with local
changes is never moved: commit or drop them first.

Trust is one entry per pack in your `trusted-packs.json` (`~/.config/h9g`;
a checkout's `config/` until moved), which `:packs` writes:

```json
{"packs": {"netbox": {"commit": "<full 40-character SHA>", "trusted_at": "2026-01-01T00:00:00Z",
                      "url": "https://github.com/someone/homelab-netbox.git", "ref": "v1.2"}}}
```

`commit` is what runs; `url` and `ref` say where it came from, so `e` on a
`missing` pack in `:packs` fetches a trusted pack that isn't checked out (on
another machine, from a copied trust file) at that same commit.
`"disabled": true` hides its playbooks.

Without h9g: clone the repository into your packs folder, review it (`git -C packs/<name> log -p`,
`python3 -m homelab_cli.lint --pack <name>`), and write its
`git rev-parse HEAD` into the trust file.

Pack playbooks reach your hosts over ssh only with your keys, which packs
don't get by default: set `"packs": true` on the `~/.ssh` mount in
`config/runtime.local.json` (see Security model). Even then only the pack
actions whose `mounts` name `ssh` get it.

To allow only some of a pack's playbooks (or only its read-only ones), or to
switch one off, use `config/access.local.json` ([STANDARD.md §13.1](STANDARD.md#131-access)):

```json
{"rules": [{"match": "home-assistant:*/recovery/restart-core", "allow": "none"},
           {"match": "home-assistant:*", "allow": "read-only"}]}
```

`d` on an action in a host's action menu shows its id, whether it changes
anything, and the settings and mounts it gets.

On another machine, `:packs` offers the platform packs again; with your
trust file copied over, `e` on each `missing` pack fetches the commit you
trusted. Packs stay disabled unless their checkout matches the commit in
your trust file.

Ctrl-D in `:packs` deletes a pack (its clone and its trust entry).

### Pack indexes

A pack index is a list of packs that someone publishes. Name the indexes you
want in the live view's settings file (`~/.config/h9g/config.json`):

```json
{"pack_indexes": ["https://example.invalid/h9g-packs.json"]}
```

An index has the shape of `config/default-packs.json`:

```json
{"packs": {"netbox": {"url": "https://github.com/someone/homelab-netbox.git",
                      "description": "NetBox: DNS and IP checks", "platforms": ["linux"],
                      "homepage": "https://example.invalid/netbox", "commit": "<optional 40-character SHA>"}}}
```

Each entry you haven't added is a row in `:packs` with the state `indexed`
(`/indexed` filters them). Enter shows its index, homepage and platforms,
and `n` starts the normal add: the clone, the review and your Trust. An
index never makes anything trusted. The commit it names only picks what the
review shows you, and Ctrl-D and `e` refuse a pack that isn't added yet.

- **Fetching:** over https only. A redirect to anything else is refused.
  An index has a 256 KiB cap, its first 500 entries are read, and each fetch
  times out after 10 seconds.
- **Caching:** each index is kept in `~/.cache/h9g/pack-indexes` (0600) for a
  day. `:packs` fetches it again after that, and Ctrl-R fetches it now. A
  failed fetch keeps the copy you had, and `:packs` says why it failed.
- **Bad entries:** an entry with a bad name, repository URL, commit or
  platform is left out, and its text has control characters removed.
- **Name clashes:** a pack you have, a trusted pack, or a platform pack h9g
  offers always wins over an index's entry of the same name. Between two
  indexes, the first one listed wins.

## Security model

| Rule | Why |
| --- | --- |
| **Explicit trust, pinned to a commit.** `:packs` shows you the pack (its commit, manifest settings, every playbook with what it changes and gets, and the diff since the last trusted commit) and records its full commit SHA in `config/trusted-packs.json` only after you confirm; a tag or branch is resolved to one commit first, and moving it later changes nothing until you review again. | Upstream changes never run without review. The trust file is yours (`~/.config/h9g`): copy it to another machine to trust the same commits there. |
| **The checkout must match exactly.** A pack loads only if `HEAD` equals the trusted SHA and `git status` shows no modified or untracked files. Anything else disables it, and any command that needs it says why. | A `git pull`, a submodule bump or a local edit can't slip new code in. |
| **Only committed executables run.** Playbooks come from `git ls-tree` at the trusted commit, and only files committed with mode `100755` count. Packs containing symlinks, nested submodules or unusual filenames are refused, and every path must resolve inside the pack. | What runs is what you reviewed: no generated, ignored or symlinked files. |
| **Re-checked at run time.** The pack is inspected again immediately before each playbook runs, however it runs (the live view, a recipe step). | Closes the gap between the playbooks being listed and one running. |
| **Sandboxed in the container** (default runtime). A pack playbook sees its own checkout read-only at `/pack` and `lib/` read-only, but **not** the rest of this repo (no `config/local.env`). Host mounts from `config/runtime.json` reach packs only if that mount sets `"packs": true`. | Limits what a misbehaving pack can read or change. |
| **System mode refuses packs** unless `config/runtime.local.json` sets `"allow_packs_on_system": true`. | Without the container a pack runs unsandboxed as you. |
| **Least-privilege settings and mounts, per playbook.** The manifest's `env` is the most a pack can get; each action receives only the keys of it that its `settings` name (plus the host's `TARGET_*`), and a `"packs": true` mount only if its `mounts` name it (`"mounts": ["ssh"]`). Lint `pack-grant` checks the action names what it reads. Review the manifest, and each action's settings and mounts (the review lists them, and `<playbook> help`), before trusting. | Unrelated settings and your keys don't reach third-party code that doesn't need them, even inside a trusted pack: a read-only check can't use what only its sibling that changes things was given. |
| **An API token only where granted.** A pack's action runs over a host's API (STANDARD.md §16) only when its pack's `homelab-pack.json` has `"connections": ["ssh", "api"]` and the action's `uses` names `api`. Then it gets a copy of the token made for that run (a read-only file mount, removed after), never the setting that says where your token is. A pack's `env` can't name `*_API_TOKEN_FILE` or `*_API_TOKEN_ENV`. | A pack can't read your tokens, or call a host's API, unless its manifest says so and you trusted that. |
| **No paths on your machine.** A path input with `local` (a file or folder on this machine, mounted alone for that run: STANDARD.md §7.13) is the core's alone: lint `pack-grant` refuses it in a pack, and the runner refuses to run a pack's action that has one. | A pack can't read or write your files by asking for a path. |
| **Your allow/deny list.** `config/access.local.json` can deny any playbook, group or pack, or allow only read-only ones (no `--yes`). A denied playbook isn't listed and the runner refuses it however it is started, including as a recipe step. | Trusting a pack's commit doesn't have to mean running everything in it. |
| **Runs only when you ask.** A pack playbook runs when you type its command or pick it in the live view, never by itself (no header plugins, nothing at start-up). The live view runs the guests and Docker views' backends when you open those views. | No code runs just because you opened h9g. |
| **Can't shadow the core.** The core's playbook comes before a pack's of the same name, a pack's `shell` and `command` are never used (lint `pack-reserved`), and between packs the first by name wins; the other stays reachable as `<pack>:<name>`. `help` and the live view show which pack each command comes from. | A pack can't stand in for your shell or the `--` command, or hide another pack's playbook. |
| **Recipes keep each step in its own sandbox.** A recipe (a v3 action with `recipe` steps) runs every step through h9g's runner (`homelab_cli/recipe.py`), each checked against your access rules, and a pack's recipe may name only its own pack's actions (the core's only the core's). | A pack's recipe can't reach the core's `command` or another pack's settings. |
| **No shared ssh connections.** The ssh connections a run keeps open for the next ones (system mode; `lib/common.sh`'s multiplexing) live in a socket folder of the core's or of one pack, which h9g sets for each run (`runtime.ssh_mux_dir`), never from a setting. In a container they live only inside that run. | A pack without the `ssh` mount can't ride on a connection the core or another pack opened. |
| **Hardened git.** The CLI runs git with hooks and fsmonitor disabled, external diff drivers and textconv off, and only the `https` and `ssh` transports allowed. Add packs from `https://` or `ssh://` URLs. | Inspecting a pack can't run code from it. |

**What this doesn't do:** trust is a review gate, not a guarantee. A pack you
trust can still do anything its container can: reach your network, and use any
host folders you shared with packs (such as SSH keys). Review what you trust,
keep `"packs": true` mounts to a minimum, and prefer packs from people you know.

## Writing a pack

Start from `templates/pack/`:

```
homelab-pack.json        manifest (required)
playbooks/<name>/        one folder per playbook: playbook.json, _lib.sh, a script per action
tests/fixtures/*.json    what the test kit runs ("Testing a pack")
README.md
```

### Manifest: `homelab-pack.json`

Schema: [`homelab-pack.schema.json`](homelab-pack.schema.json). Unknown keys
make the pack invalid.

```json
{
  "schema": 1,
  "name": "my-pack",
  "description": "What this pack is for",
  "playbooks_dir": "playbooks",
  "env": ["TARGET_HOST", "TARGET_PORT", "TARGET_USER", "TARGET_ALIAS", "TARGET_PLATFORM"]
}
```

| Key | Required | Meaning |
| --- | --- | --- |
| `schema` | yes | Always `1` |
| `name` | yes | `^[a-z0-9][a-z0-9-]{0,39}$`; must equal the folder name under `packs/` |
| `description` | no | Up to 200 chars |
| `playbooks_dir` | no | Default `playbooks`; relative, inside the pack |
| `env` | no | Settings from `config/*.env` your playbooks need, and the `TARGET_*` keys of the host they run on: the most any of them gets. Each action gets only those its `settings` name |

`TARGET_HOST`, `TARGET_PORT`, `TARGET_USER` and `TARGET_ALIAS` say which host
a playbook was run on, `TARGET_KEY` is that host's setting (`NAS_HOST`) and
`TARGET_PLATFORM` its platform. A host's own settings (`NAS_STACKS_DIR` for
host `nas`) can't be listed in advance, so they never reach a pack: read the
platform's (`UNRAID_STACKS_DIR`) or take a flag.

### Playbooks

Pack playbooks follow [the standard](STANDARD.md): each is a folder under
the pack's `playbooks/` with a `playbook.json` ([STANDARD.md §15](STANDARD.md#15-v3-playbooks-manifests);
start from the pack template's `playbooks/example/`). Every pack playbook
also says what its actions need, in the manifest (for all of them, or per
action):

```json
"settings": ["HA_HOST", "HA_OS_SSH_PORT", "HA_OS_SSH_USER"],
"mounts": ["ssh"]
```

Settings come from the manifest's env, and the action gets no others;
`ssh` is your ~/.ssh, if the runtime config allows packs it. `interrupt` is
the core's only: pack playbooks always stop on Ctrl-C. A pack with a guests
resource needs a `debug` for that platform; a pack can't have `shell` or `command`. Check a pack with
`python3 -m homelab_cli.lint --pack <name>` (or every pack with `--all`): it
reads the committed manifests and scripts and never runs them, so it is safe before you
trust a pack. Requirements:

- **Executable bit committed in git** (`chmod +x` then commit; check with
  `git ls-files -s`, which must show `100755`).
- **No symlinks** anywhere in the repository.
- File and folder names use only `A-Z a-z 0-9 . _ - /`. Names starting with
  `_` or `.` are never actions, so use them for helpers you source (`_lib.sh`).
- Use paths relative to `$HOMELAB_PACK_ROOT`. The pack is read-only; write to
  `/tmp` if needed.
- Tools available in the container are listed in `container/Dockerfile`.
- Ask, don't assume: every unknown is an input (h9g asks for it), with the
  configured value as its default (`{"setting": "X"}`); scripts never prompt.
  See "Ask, don't assume" in the README.

Environment a pack playbook gets:

| Variable | Value |
| --- | --- |
| keys listed in `env` **and** in the action's `settings` | from `config/defaults.env` / `local.env` / the shell |
| `HOMELAB_PACK` | the pack name |
| `HOMELAB_PACK_ROOT` | pack checkout (`/pack` in the container) |
| `HOMELAB_LIB` | shared helpers; `source "$HOMELAB_LIB/common.sh"` |
| `HOMELAB_SCRIPT_ID` | e.g. `my-pack:example/list` |
| `HOMELAB_ASSUME_YES` | `1` after `--yes`, or Run in the live view |

### Testing a pack

A pack's `tests/fixtures/*.json` each run one engine command against a fake
host, and say what must come out. Run them with:

```bash
python3 -m homelab_cli.testkit PACK_DIR     # its working tree, uncommitted changes too
python3 -m homelab_cli.testkit --pack NAME  # or --all: from your packs folder (h9g info)
python3 -m homelab_cli.testkit PACK_DIR -k reboot   # only fixtures whose name has "reboot"
```

Each run uses a scratch `H9G_HOME`, never your config, trust or packs. The
pack is copied there and trusted at a snapshot commit, then linted (lint
errors fail the run before any fixture). A host `kit` of the fixture's
platform is configured, and the command runs through the real engine and
runner in system mode. The kit's `ssh` runs the remote command on this
machine. Every tool the fixture names is a stand-in: it logs its call and
answers with the first canned reply whose `args` glob matches its arguments.
A call that nothing matches fails the fixture. `hostname` answers `kit`
unless the fixture gives it. Other commands are this machine's own, so name
every host tool your playbook calls.

```json
{
  "description": "a VM reboot with --yes: qm reboot",
  "platform": "proxmox",
  "run": ["vm/101", "reboot", "--yes"],
  "tools": {
    "qm": [{"args": "config 101", "stdout": "name: web\n"},
           {"args": "status 101", "stdout": "status: running\n"},
           {"args": "reboot 101"}]
  },
  "expect": {"exit": 0, "calls_contain": ["qm reboot 101"]}
}
```

| Key | Meaning |
| --- | --- |
| `platform` | the fake host's platform (`proxmox`, `unraid`, `docker`, `haos`, `linux`) |
| `run` | the engine's words after the host: `["vm/101", "reboot"]`, `["networks", "list"]` |
| `playbook` | run this playbook by id instead (a hidden one, as the live view does), with `run` as its arguments: `"proxmox:guests"`, `["--action", "list"]` |
| `settings` | more settings for the host (placeholders only; no `*_HOST`, `TARGET_*`, `H9G_*`) |
| `needs` | other packs the run uses (from the same folder as this one) |
| `api` | the host's API (§16 of STANDARD.md): `[{"method": "GET", "path": "/api2/json/version", "status": 200, "body": {...}}]`, first match wins, `path` a glob over the path and query. The host then has an API connection (plain http on 127.0.0.1, a token the fake API checks), so actions whose `uses` name `api` run over it; a request no answer matches gets 501 and fails the fixture |
| `tools` | `{"qm": [replies]}`. A reply has `args` (a glob), and `stdout`, `stderr` and `exit`, or `"exec": true` to run what follows `--` (`pct exec 105 -- sh -c ...`) |
| `expect.exit` | the exit code |
| `expect.rows` / `rows_contain` | every `::h9g row`, or rows that start with these cells |
| `expect.plan` / `plan_contain` | every `::h9g plan` line, or one that contains this text |
| `expect.kv` / `results` | `::h9g kv` and `result` values |
| `expect.stdout` / `stderr` | text that must appear |
| `expect.calls` / `calls_contain` / `no_calls` | every tool call in order, one that matches a glob, none that does |
| `expect.api_calls` / `api_calls_contain` / `no_api_calls` | the same for API calls, each `"METHOD PATH"` (and ` BODY` when there is one) |

On a failure, the kit prints each difference (a diff of rows, plans and
calls, and the end of the output when the exit code differs). It exits 0
when every fixture passed and 1 when one failed. Add a fixture with each
playbook change that a fake host can show: a list's rows, a plan without
`--yes`, and the call it makes with `--yes`.
