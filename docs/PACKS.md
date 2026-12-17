# Playbook packs

A **pack** is a git repository of playbooks checked out in `packs/<name>/`:
one you add with `h9g packs add` (a plain clone, which git ignores) or a git
submodule (the platform packs). Its folders are pages, as in h9g's own
`playbooks/`: a pack's `playbooks/proxmox/backup.sh` is the command
`h9g <host> backup` on every Proxmox host, and a row in the live view's
playbooks (the action menu, `a`), marked with its pack. Its id is `<pack>:<page>/<name>`
(`netbox:linux/dns-check`).

h9g's platforms come as packs too: `proxmox`, `unraid`, `docker` and
`home-assistant` (`.gitmodules`). The core keeps only `playbooks/linux/`
(shell, debug and the `--` command, which every host gets) and `lib/`.

Packs are code written by someone else that runs with access to your homelab,
so the rules below put security first. **Nothing in a pack runs until you have
reviewed it and trusted one specific commit.**

## Using packs

`h9g packs` adds, shows, changes and removes packs; the live view's `:packs`
does the same in popups (`n` add, `e` edit, `X` remove, Enter/`d` describe).
Every change that would run new code shows you a **review** first and
trusts nothing until you confirm it (`--yes` confirms on the command line;
without a terminal, nothing changes unless you give it).

```bash
h9g packs                                            # each pack: state, trusted commit, ref, repository
h9g packs show netbox                                # its repository, ref, commits, playbooks and what they get
h9g packs add https://github.com/someone/homelab-netbox.git --ref v1.2
h9g packs edit netbox --ref v1.3                     # another tag, branch or commit
h9g packs edit netbox --update                       # the newest commit of its ref (a branch)
h9g packs edit netbox --url https://example.org/mirror/netbox.git
h9g packs edit netbox --disable                      # hide its playbooks, keep it; --enable trusts it again
h9g packs rm netbox                                  # delete the clone and its trust entry
```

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

Trust is one entry per pack in `config/trusted-packs.json`, which `h9g packs`
writes:

```json
{"packs": {"netbox": {"commit": "<full 40-character SHA>", "trusted_at": "2026-01-01T00:00:00Z",
                      "url": "https://github.com/someone/homelab-netbox.git", "ref": "v1.2"}}}
```

`commit` is what runs; `url` and `ref` say where it came from, so
`h9g packs edit NAME` fetches a trusted pack that isn't checked out (on
another machine, from a committed trust file) at that same commit.
`"disabled": true` hides its playbooks. A command that needs a pack that
can't be used says why (`no command 'netbox' on pve; 'netbox' is in pack
netbox, which is disabled (...)`).

Without h9g: clone (or `git submodule add`) the repository into
`packs/<name>`, review it (`git -C packs/<name> log -p`,
`python3 -m homelab_cli.lint --pack <name>`), and write its
`git rev-parse HEAD` into the trust file.

Pack playbooks reach your hosts over ssh only with your keys, which packs
don't get by default: set `"packs": true` on the `~/.ssh` mount in
`config/runtime.local.json` (see Security model). Even then only the pack
playbooks whose `@mounts` names `ssh` get it.

To allow only some of a pack's playbooks (or only its read-only ones), or to
switch one off, use `config/access.local.json` ([STANDARD.md §13.1](STANDARD.md#131-access)):

```json
{"rules": [{"match": "home-assistant:*/recovery/restart-core", "allow": "none"},
           {"match": "home-assistant:*", "allow": "read-only"}]}
```

`h9g <host> <group> help` shows each playbook's id, whether it changes
anything, and the settings and mounts it gets.

When you clone this repo elsewhere, run `git submodule update --init` to check
the platform packs out, and `h9g packs edit <name>` for the others the trust
file lists (`h9g packs` shows them as `missing`). Packs stay disabled unless
their checkout matches the commit recorded in `config/trusted-packs.json`.

`h9g packs rm` deletes a pack you added. A submodule pack keeps its files
(`h9g packs rm` only drops its trust entry); to remove one completely:

```bash
git submodule deinit -f packs/<name>
git rm -f packs/<name>
rm -rf .git/modules/packs/<name>
```

## Security model

| Rule | Why |
| --- | --- |
| **Explicit trust, pinned to a commit.** `h9g packs` (or `:packs`) shows you the pack (its commit, manifest settings, every playbook with what it changes and gets, and the diff since the last trusted commit) and records its full commit SHA in `config/trusted-packs.json` only after you confirm; a tag or branch is resolved to one commit first, and moving it later changes nothing until you review again. | Upstream changes never run without review. Commit the trust file so trust decisions are versioned. |
| **The checkout must match exactly.** A pack loads only if `HEAD` equals the trusted SHA and `git status` shows no modified or untracked files. Anything else disables it, and any command that needs it says why. | A `git pull`, a submodule bump or a local edit can't slip new code in. |
| **Only committed executables run.** Playbooks come from `git ls-tree` at the trusted commit, and only files committed with mode `100755` count. Packs containing symlinks, nested submodules or unusual filenames are refused, and every path must resolve inside the pack. | What runs is what you reviewed: no generated, ignored or symlinked files. |
| **Re-checked at run time.** The pack is inspected again immediately before each playbook runs, however it runs (a command, the live view, a chain step). | Closes the gap between the playbooks being listed and one running. |
| **Sandboxed in the container** (default runtime). A pack playbook sees its own checkout read-only at `/pack` and `lib/` read-only, but **not** the rest of this repo (no `config/local.env`). Host mounts from `config/runtime.json` reach packs only if that mount sets `"packs": true`. | Limits what a misbehaving pack can read or change. |
| **System mode refuses packs** unless `config/runtime.local.json` sets `"allow_packs_on_system": true`. | Without the container a pack runs unsandboxed as you. |
| **Least-privilege settings and mounts, per playbook.** The manifest's `env` is the most a pack can get; each playbook receives only the keys of it that its own `@settings` names (plus the host's `TARGET_*`), and a `"packs": true` mount only if its `@mounts` names it (`@mounts: ssh`). Lint `pack-grant` checks the playbook names what it reads. Review the manifest, and each playbook's `@settings`/`@mounts` (`<group> help` lists them), before trusting. | Unrelated settings and your keys don't reach third-party code that doesn't need them, even inside a trusted pack: a read-only check can't use what only its sibling that changes things was given. |
| **Your allow/deny list.** `config/access.local.json` can deny any playbook, group or pack, or allow only read-only ones (no `--yes`). A denied playbook isn't listed and the runner refuses it however it is started, including as a chain step. | Trusting a pack's commit doesn't have to mean running everything in it. |
| **Runs only when you ask.** A pack playbook runs when you type its command or pick it in the live view, never by itself (no header plugins, nothing at start-up). The live view runs the guests and Docker views' backends when you open those views. | No code runs just because you opened h9g. |
| **Can't shadow the core.** On a page the core's playbook comes before a pack's, a pack's `shell` and `command` are never used (lint `pack-reserved`), and between packs the first by name wins; the other stays reachable as `<pack>:<name>`. `help` and the live view show which pack each command comes from. | A pack can't stand in for your shell or the `--` command, or hide another pack's playbook. |
| **Chains keep each step in its own sandbox.** The live view's chains run every step through h9g (`homelab_cli/chain.py`), so a step from one pack never runs with another's settings or the core's. A pack's own `@kind: chain` playbook runs only that pack's playbooks. | Mixing packs in a chain doesn't widen any step's access. |
| **Hardened git.** The CLI runs git with hooks and fsmonitor disabled, external diff drivers and textconv off, and only the `https` and `ssh` transports allowed. Add packs from `https://` or `ssh://` URLs. | Inspecting a pack can't run code from it. |

**What this doesn't do:** trust is a review gate, not a guarantee. A pack you
trust can still do anything its container can: reach your network, and use any
host folders you shared with packs (such as SSH keys). Review what you trust,
keep `"packs": true` mounts to a minimum, and prefer packs from people you know.

## Writing a pack

Start from `templates/pack/`:

```
homelab-pack.json        manifest (required)
playbooks/<page>/*.sh    playbooks; the folder is the page (linux/, proxmox/, ...)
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
| `env` | no | Settings from `config/*.env` your playbooks need, and the `TARGET_*` keys of the host they run on: the most any of them gets. Each playbook gets only those its `@settings` names |

`TARGET_HOST`, `TARGET_PORT`, `TARGET_USER` and `TARGET_ALIAS` say which host
a playbook was run on, `TARGET_KEY` is that host's setting (`NAS_HOST`) and
`TARGET_PLATFORM` its platform. A host's own settings (`NAS_STACKS_DIR` for
host `nas`) can't be listed in advance, so they never reach a pack: read the
platform's (`UNRAID_STACKS_DIR`) or take a flag.

### Playbooks

Pack playbooks follow [the standard](STANDARD.md), including the header format
(`@name`, `@description`, `@kind`, `@flags`, `@tags`). One playbook does one
thing: several related actions are a group, a folder with a `_group` header
and one playbook per action ([STANDARD.md §2.1](STANDARD.md#21-groups);
`templates/group/`). Every pack playbook also says what it needs:

```bash
# @settings: HA_HOST HA_OS_SSH_PORT HA_OS_SSH_USER   # of the manifest's env; it gets no others
# @mounts: ssh                                       # your ~/.ssh, if the runtime config allows packs it
``` `@interrupt` is
ignored: pack playbooks always stop on Ctrl-C. A page that is a guest
platform's (`proxmox/`, `unraid/`, `docker/`) needs that platform's `guests`
and `debug`; a pack can't have `shell` or `command`. Check a pack with
`python3 -m homelab_cli.lint --pack <name>` (or every pack with `--all`): it
reads the committed executables and never runs them, so it is safe before you
trust a pack. Requirements:

- **Executable bit committed in git** (`chmod +x` then commit; check with
  `git ls-files -s`, which must show `100755`).
- **No symlinks** anywhere in the repository.
- File and folder names use only `A-Z a-z 0-9 . _ - /`. Names starting with
  `_` or `.` are ignored, so use them for helpers you source.
- Use paths relative to `$HOMELAB_PACK_ROOT`. The pack is read-only; write to
  `/tmp` if needed.
- Tools available in the container are listed in `container/Dockerfile`.
- Ask, don't assume: prompt for unknowns with the `lib/common.sh` helpers
  (`ask`, `choose`, `confirm`, `choose_ssh_target`), offer configured values as
  defaults, and give every prompt a flag. See "Ask, don't assume" in the README.

Environment a pack playbook gets:

| Variable | Value |
| --- | --- |
| keys listed in `env` **and** in the playbook's `@settings` | from `config/defaults.env` / `local.env` / the shell |
| `HOMELAB_PACK` | the pack name |
| `HOMELAB_PACK_ROOT` | pack checkout (`/pack` in the container) |
| `HOMELAB_PLAYBOOKS` | the pack's playbooks folder (where its chains find their steps) |
| `HOMELAB_LIB` | shared helpers; `source "$HOMELAB_LIB/common.sh"` |
| `HOMELAB_SCRIPT_ID` | e.g. `my-pack:linux/hello` |
| `HOMELAB_ASSUME_YES` | `1` after `--yes`, or Run in the live view |
