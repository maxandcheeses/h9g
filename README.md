# h9g

**h9g** is short for *homelabbing* (h, nine letters, g; like k8s).

An interactive CLI for running homelab playbooks: maintenance and recovery
tasks. Drop an executable into a page folder (`playbooks/linux/` for every
host, or a pack's `playbooks/<page>/`) with a short comment header and it
becomes a command on the hosts that page is for, and a row in the live view's
playbooks (`a`, the action menu). No registry or config file to update. Playbooks run in a
Linux container by default, or directly on your machine if you prefer.

The core has only what every host gets (`playbooks/linux/`: shell, debug,
the `--` command). Each platform's playbooks are a **pack**: a git
repository added as a submodule under `packs/` (`proxmox`, `unraid`,
`docker`, `home-assistant`), behind a review-and-pin trust gate and run
sandboxed ([packs](docs/PACKS.md)). Others' playbook collections plug in the
same way. The rules
every playbook, platform and pack follows are in
[docs/STANDARD.md](docs/STANDARD.md), and `python3 -m homelab_cli.lint` checks them.

Supported platforms: **macOS, Debian, Alpine and Fedora**. It needs only
`python3` (3.9+, standard library only); set `HOMELAB_PYTHON` to use a
different interpreter. Container mode also needs Docker or Podman (picked
automatically).

## Setup

```bash
git submodule update --init                   # check out the platform packs
cp config/local.env.example config/local.env  # then fill in your hosts,
./h9g hosts import                            # or import them from ~/.ssh/config
git config core.hooksPath .githooks           # enable the secrets guard
```

Pack playbooks reach your hosts with your ssh keys only once you allow it:
in `config/runtime.local.json`, give the `~/.ssh` mount `"packs": true`
(copy `config/runtime.local.json.example` and see
[Runtime](#runtime-container-or-system)); even then only the playbooks whose
`@mounts` names `ssh` get them. They run in container mode only,
unless you set `allow_packs_on_system`.

To run only some playbooks (only a pack's read-only ones, say, or none of
`restart-core`), copy `config/access.local.json.example` to
`config/access.local.json`: rules allow `all`, `read-only` or `none` by id
pattern, first match wins ([Access](#access-which-playbooks-may-run)).

Only templates and generic defaults are committed. Your real hosts and IPs
live in `config/local.env` and `config/runtime.local.json`, which git
ignores. Playbooks that need a setting you left unset stop with a message
naming it. The pre-commit hook blocks local config
files, private IPs and credential-looking lines (use `192.0.2.x` placeholders
in templates and docs).

## Usage

```bash
./h9g                           # the live view of hosts and guests (k9s-style)
./h9g hosts                     # hosts and whether they're up
./h9g hosts add|edit|rm|import  # change them (writes config/local.env)
./h9g packs [add|edit|rm|show]  # playbook packs: add one, change its ref or URL (each commit reviewed first)
./h9g pve-ha shell              # host commands: see "Host commands"
./h9g ha recovery diagnose      # a playbook on the host's page
```

To run it from anywhere:

```bash
ln -s "$PWD/h9g" ~/.local/bin/h9g
```

### Host commands

Besides the live view, every host has commands of its own. The host comes first,
then a command; everything after the command belongs to its playbook:

```
h9g [platform] <host> <command> [args]
```

```bash
./h9g hosts                                # hosts and whether they're up (-o json)
./h9g pve-ha                               # that host's commands (asks)
./h9g pve-ha help                          # list them, with each one's arguments
./h9g pve-ha shell
./h9g pve-ha info                          # overview: OS, uptime, memory, disks
./h9g pve-ha logs -f                       # -u UNIT, -e errors since boot, -n LINES
./h9g pve-ha debug cluster                 # a playbook and its check
./h9g pve-ha guests -o wide                # every guest: -o table|wide|json|name, -A, -w
./h9g pve-ha vm/101 shutdown               # a guest (kind/name), then a verb: clean shutdown (asks y/n)
./h9g pve-ha 104 reset --yes               # Proxmox: a bare VMID works too; hard stop + start, no question
./h9g pve-ha ct/103 shell                  # pct enter (a VM: its serial console)
./h9g pve-ha vm/101                        # no verb: it asks what to do
./h9g unraid docker/plex reboot            # same verbs on Unraid: docker/NAME or vm/NAME
./h9g unraid docker/plex logs -f
./h9g ha recovery diagnose                 # any playbook on the host's page
./h9g pve-ha -- uptime                     # run a command there
./h9g pve-ha -- pct set 101 --memory 2048  # the platform's own tools, the same way
./h9g proxmox                              # a platform alone: its hosts
./h9g proxmox shell                        # its only host (asks if there are several)
```

**Hosts** are your `*_HOST` settings (`PVE_HA_HOST` is host `pve-ha`). The
platform comes from the setting's name: `PVE*` → proxmox, `UNRAID*` →
unraid, `DOCKER_*` → docker, `HA_*` → haos, anything else → linux. To override
it, set `<PREFIX>_PLATFORM`, e.g. `NAS_PLATFORM=unraid`. Platform words on the
command line: `proxmox`/`pve`, `unraid`, `docker`, `haos`/`home-assistant`,
`linux`. You can
leave the platform out, except for a host named like a h9g command (say,
`config`); then write `h9g linux config shell`.

**A host's commands** are `info`, `logs`, `guests` (Proxmox/Unraid/Docker), `help`
and `--`, plus every playbook on its platform's page (from its pack) and on
`playbooks/linux/`, named by file (`shell.sh` is `shell`), by folder (a
group: `debug/`, `recovery/`) or by an `@aliases:` header; `help` shows which pack each comes from. A pack's
playbook that loses its name to another (the docker pack's `debug` on an
Unraid host) is `<pack>:<name>` (`docker:debug`).

A **group** is a folder of playbooks, one per action: `h9g ha recovery
diagnose`, `h9g pve debug storage`. The group's name alone runs its default
action, which is always read-only (`h9g ha recovery` diagnoses), and
`h9g <host> <group> help` lists its actions, which of them change anything,
and (for a pack) the settings and mounts each one gets. On Proxmox, Unraid and Docker hosts, any other word is a guest (see
below). The playbook decides what comes next: one
with an `@args:` header gets the rest of the words unchanged and parses them
itself, and the header drives `help`. So a new
playbook in the proxmox pack's `playbooks/proxmox/` is a command on every
Proxmox host as soon as you commit it and trust that commit. `h9g <host> <command> --help` shows a command's own help.

**Guests** use the same words on Proxmox, Unraid and Docker hosts: the guest
as `kind/name`, then a verb (without one: `info`), then optionally `--force`.
Kinds: `ct/` and `vm/` on Proxmox (a bare VMID also works), `docker/` and
`vm/` on Unraid, `docker/` on Docker hosts. A guest word always has a slash
(or is a VMID) and a command never does, so a container named `debug` or
`networks` can't be mistaken for the command, and `vm/plex` never touches a
container named plex. A bare name that isn't a command but names a guest is
refused with the right spelling (`'plex' is a guest, not a command: h9g
unraid docker/plex reboot`). They're the same actions as the live view's guest keys, and
the hidden `guests` group (one playbook per verb) does the work:

| Verb | Does |
| --- | --- |
| `start` | start it |
| `shutdown` | clean shutdown, waiting `--timeout S`; on a timeout it asks whether to hard-stop. `shutdown --force` hard-stops without asking |
| `stop` | hard stop right away (Proxmox's stop, `virsh destroy`, `docker kill`) |
| `reboot` | clean reboot. `reboot --force`: clean shutdown (hard stop on a timeout), then start; this also applies pending config |
| `reset` | hard stop, then start |
| `info` | state and config (read-only) |
| `shell` | a shell in a container; a Proxmox VM's serial console |
| `logs` | a container's log: `-f` follows, `--lines N` |

`h9g <host> guests` lists them; `-o wide` adds their IP addresses
(one per Docker network).

**Docker** (Docker hosts and Unraid) has more commands, from the docker pack.
Each lists by default, takes the name as the next word, shows the exact
commands, confirms (`--yes` skips), and refuses to
remove what is in use:

```bash
./h9g nas networks                        # name, driver, subnet, gateway, containers
./h9g nas networks lan                    # inspect: each container's IP and MAC
./h9g nas networks create lan --subnet 192.0.2.0/24 --gateway 192.0.2.1
./h9g nas networks connect lan web --ip 192.0.2.50
./h9g nas volumes | images                # create/rm/prune, pull/rm/prune
./h9g nas container update web --restart unless-stopped --memory 512m --cpus 1.5
./h9g nas container rename web --name www
./h9g nas container edit web              # every setting, each asked from what it has now
./h9g nas container edit web --env TZ=UTC --publish 8080:80
./h9g nas container rollback web          # the container as it was before the last re-create
./h9g nas networks edit lan --label site=a # re-created; its containers keep their IPs
./h9g nas volumes edit data --name data2  # data copied, its containers re-created on it
./h9g nas images edit nginx:1.27 --tag nginx:1.27 --tag nginx:stable
./h9g nas stack                           # compose stacks: up, stopped, or not deployed
./h9g nas stack plan web                  # validate, show what `up` would do
./h9g nas stack edit web                  # $EDITOR, validate, diff, confirm, then offer up
./h9g nas stack edit web --file env       # the stack's .env instead
./h9g nas stack new blog                  # <PREFIX>_STACKS_DIR/blog/compose.yaml
./h9g nas stack up web --yes
./h9g nas stack rollback web              # the files deployed before the last up
./h9g nas compose create blog --image ghost:5 --publish 2368:2368 --mount ./content:/var/lib/ghost/content
                                          # blog/docker-compose.yaml from flags (no editor), checked, then written
./h9g nas tunnel add blog --token "$TOKEN" --after blog
                                          # a Cloudflare Tunnel: blog/docker-compose.override.yaml, token in .env
./h9g nas stack up blog --yes             # deploys the compose file and its override
./h9g pve compose create blog --vmid 103 --image ghost:5  # the same inside Proxmox container 103 (pct exec)
./h9g nas debug unhealthy                 # read-only checks
```

Everything is editable (docs/STANDARD.md §7.8). An edit changes only what
differs: name, restart policy, limits and networks in place, anything else
by re-creating the container (the plan says so, and the old one is kept,
stopped, as `NAME-homelab-old` for `container rollback`). List settings
(`--publish`, `--env`, `--mount`, `--net`, `--label`, ...) are given once
per item and replace the whole list; `--flag ''` empties it, and removing a
mount needs `--drop`. A compose container's change is written into its
compose file and deployed with `docker compose up`; an Unraid container made
from a web UI template is changed in its template too, so the web UI agrees.
The same edit is the `edit` guest verb on every platform:

```bash
./h9g nas docker/web edit --memory 1g
./h9g nas vm/win edit --vcpus 8 --then-restart  # libvirt: virsh define, then a clean restart
./h9g pve ct/101 edit --resize rootfs=16G       # pct set / resize; disks only grow
./h9g pve vm/101 edit --raw                     # its config in your editor, validated
./h9g pve create ct                             # a new LXC container (newest Alpine; asks each field)
./h9g pve ct-docker install --vmid 103          # Docker inside a container (pct exec)
```

**Chains** run playbooks one after another, each step using what the earlier
ones reported (`{vmid}`, `{address}`, `{stack}`, ...). Each step shows its
plan; a failed step stops the chain and says what already ran. A chain can
mix packs: h9g runs every step itself, each in its own pack's sandbox. A
pack can also ship a chain playbook (`@kind: chain`) made of its own
playbooks, which takes `--then 'page/name words...'` for more steps. See
[the standard](docs/STANDARD.md#79-chains).

In the live view, `c` on a host or a guest builds a chain in a popup: `n` adds a
playbook run (asked like Enter, ending in Add), `Enter` edits one, `X`
removes, `J`/`K` reorder, `r` runs them in order. On a host it runs there; on
a guest every step gets that guest, and `{vmid}`, `{name}`, `{address}` are
known from the start. Later steps' fields offer what earlier ones report
(`{vmid}` after `create ct`).

Stacks are what `docker compose ls`
knows plus folders under `<PREFIX>_STACKS_DIR` (e.g. `UNRAID_STACKS_DIR`).

`stop` and `reset` are the hard versions of `shutdown` and `reboot`, as in
Proxmox and libvirt. Changes always ask y/n; `--yes` skips that, and
unattended runs need it.

**The platform's own tools** (`pct`, `qm`, `docker`, `virsh`, ...) go through
`--`, like any command: `h9g pve-ha -- qm list`.

Wrong arguments (an unknown flag or verb, a flag without its value) exit 2;
see [the standard](docs/STANDARD.md#4-runtime) for every exit code.

Every command runs a playbook with the host filled in, so the runtime, the
read-only rules and the confirmations are the same as in the live view.
**Live view.** `h9g` (or `h9g ui [host]`) opens a full-screen view of hosts
and guests in the style of k9s. A header shows this machine, the runtime, how many
hosts are up and the keys for the current view (red ones change something;
greyed-out ones do nothing for the selected row). Below it, a framed table
refreshes in the background every 5 seconds (`,` changes that, `--refresh S`
for one run). Its title says what you're looking at (`guests(pve)[12] </web>`),
and breadcrumbs at the bottom show where you are (`<hosts> <pve> <guests>`).

| Key | Does |
| --- | --- |
| ↑/↓, j/k, PgUp/PgDn, g/G | move |
| ←/→ (Shift: a screen), Home | scroll a table too wide for the window sideways; the first column stays, `◂`/`▸` say there is more |
| Enter | open: a host's guests (a host without guests: its description), a guest's description |
| `a` | **the action menu**: everything you can do to the selected row (below) |
| `d` | describe: host overview or guest config, in a pane |
| `l` | logs, followed live in a pane |
| `s` | a shell on the selected host or guest, in a pane: the live view stays (below; for one command from a script, `h9g <host> -- COMMAND`) |
| `c` | a chain of playbook runs on the selected host or guest (above) |
| `n` `e` `X` | on the hosts table: add (or pick one from `~/.ssh/config`), edit, remove a host, in a popup (see [Adding and changing hosts](#adding-and-changing-hosts)) |
| `e` | edit the selected row, on every table (guests of every kind, networks, volumes, images, stacks, hosts): a form that starts from what it has now (list settings open their own popup: `n` add, Enter edit, `X` remove), then a popup shows what will run, Run does it |
| `S` `D` `K` `R` `E` | start, shutdown, stop (hard), reboot, reset: a popup shows what will run, Run does it |
| `0` | every host's guests in one table (an `ON` column says whose); `0` again goes back. A Proxmox cluster member that is also a host here lists its own guests |
| `/` | filter as you type; Esc clears it |
| `:` | **goes places**, never runs anything: `:hosts`, `:packs`, `:settings`, `:q`, `:<host>` (its guests; a host without guests: its description), `:<host> networks\|volumes\|images\|stacks` (Docker hosts), `:<host> KIND/NAME` (that guest, selected and described). Under a host the prompt shows its name (`unraid:`) and starts there: `networks`, `docker/plex`; another host's name or `hosts` still jumps away. Suggestions show dimmed as you type: Tab or → takes one, Shift-Tab picks another, Enter on a unique prefix goes there, Ctrl-U clears. ↑/↓ (or Ctrl-P/Ctrl-N) step through earlier lines, kept between runs in `~/.local/state/h9g/ui_history` (`$XDG_STATE_HOME`; `H9G_HISTORY=` a file, or empty for none) |
| Ctrl-R, Ctrl-E, Ctrl-L | refresh, toggle the header, redraw |
| `:packs` | The packs: state, trusted commit, ref, playbooks, repository. Enter/`d` describes one (its commits and each playbook's grants); `n` adds one (repository, tag/branch/commit), `e` changes its repository or ref, fetches its newest commit, or disables/enables it, `X` removes it. Each change fetches first and shows everything it would trust in a popup; only Trust changes anything (`h9g packs`, docs/PACKS.md) |
| `,` (or `:settings`) | The live view's own settings (below) |
| Esc/b, q, ? | back, quit, help. `q` goes back like Esc; on the hosts table it (and `:q`) asks "Quit h9g?" first: `y` or Quit leaves, `n`, Esc or `q` stays. Ctrl-C twice leaves without asking |

**The mouse** works too: a click selects a row (a double click opens it), a
click on a column header sorts by it (again: reversed), on a key in the header
presses it, on a breadcrumb goes back there; the wheel scrolls (Shift: sideways).
Popups take clicks on their rows and buttons. Turn it off in `,` to use your
terminal's own selection everywhere (full view always leaves it to the terminal).

**The action menu (`a`)** lists what the selected row can do, one row each:
on a guest its verbs (describe, logs, shell, edit, start, ...), then the
playbooks that run on guests of its kind; on a host its playbooks (its
platform's page plus `linux/`, one row per action of a group), then chain,
edit and remove; on a network, volume, image or stack what its playbook can
do to it (the row's name filled in). Each row says `read-only` or `changes`
(red) and the key that does it directly. Typing filters (the start of a name
first, then anywhere, then descriptions; `dlog` finds `debug logs`), ↑/↓
move, Enter runs. Tab moves to the list, where `d` shows what a playbook is
from its header alone (what it does, its kind, what it asks, which settings
and mounts it gets) and `h` its `--help`, without running it; Esc there goes
back to the menu. To make your own playbook show up on guests, give it
`@guests: ct, vm` and take `--vmid ID` / `--guest NAME`.

**Docker views** (`:networks`, `:volumes`, `:images`, `:stacks`; also from a
Docker host's action menu, where `:stacks` is "compose files"): Enter or `d`
describes the row, `n` creates (images: pull; stacks: a new compose file), `X`
removes (stacks: down), `P` prunes volumes or images. On stacks, which list
every compose file (FILE), Enter shows the file, `d` its containers, `U`
deploys, `e` edits the compose file (in your editor, in a pane: checked by
docker compose, diffed and confirmed before it is saved) and `l` follows the
logs. On a container, the action menu also has `container compose` (the
compose file it comes from), `container raw` (edit that file, the same way)
and `container inspect` (`docker inspect`). On networks, volumes and images `e` edits the row in a
form (an image: its tags). Everything else is in `a`. Changes run in popups,
as playbooks do (below). The guests table of a Docker host has an IP column.

A playbook runs **in popups**, without leaving the screen:

1. Answer its questions: choices, yes/no, typed values, and names picked from
   what's there (networks, stacks, containers). On a name, Enter opens the
   list of them (`/` filters it, Enter picks, Esc closes just the list); the
   import popup's Host field works the same.
2. A group's default action and read-only playbooks (debug) just show their
   output. Any other action shows
   **It will run:** with the command and **Run** / **Cancel** (Cancel
   focused; `y` runs, `n` or Esc cancels); Run runs it with `--yes` and
   streams the output into a pane. An edit runs on Save: its plan and result
   show in the pane.

Playbooks that open your editor (`stack edit`/`new`, `container raw`) run in
a pane, like a shell (below); only `command` still runs in your terminal. Your own playbooks get popups from their `@flags`; `@asks` says
which flags the form asks (see [docs/STANDARD.md](docs/STANDARD.md) §5.1).

**Panes** (describe, logs) open inside the UI. In a pane, j/k and PgUp/PgDn
scroll, g/G jump to the top or end, ←/→ scroll sideways (Shift: half a
screen; `0` and `$` the start and end), `w` wraps long lines, `/` searches
(`n`/`N` for the next and previous match), Ctrl-R reloads, and Esc closes
the pane. `f` is full view: only the text, no frame or header, so your
terminal's selection copies just the log (Esc or `f` leaves it; it stays on
for that kind of pane until you leave it). A log pane keeps following while
you're at the end; scroll up to pause it, `G` or `s` follows again. Closing
it stops the playbook behind it. Escape sequences and control characters in
the output are removed before they're shown, so a log can't drive your terminal.

**Settings (`,`)** are the live view's own, in `~/.config/h9g/config.json`
(`$XDG_CONFIG_HOME`, or `$H9G_CONFIG_DIR`; an example is
[docs/config.example.json](docs/config.example.json)): the refresh rate, logs
in full view, the mouse, and the order playbooks are listed in (Playbook
order: `J`/`K` move one, `g`/`G` to the top or end, `r` the default order;
`help` and the action menu follow it). The Packs row opens `:packs`. Every
change shows what it writes and waits for Write. An `H9G_REFRESH` left in
`config/local.env` from before is still read, and offered once for
config.json; `config/local.env` is never changed for it.

**Shells** (`s`) open in a pane inside the live view, on a terminal of their
own: what the shell prints is drawn there (colours, full-screen programs
like `top` or `less`), and every key goes to it, Ctrl-C, Esc and Ctrl-Z
included. Ctrl-] closes the pane and hangs the shell up; Shift-PgUp/PgDn
scroll back through what has scrolled off. Leaving the shell (`exit`,
Ctrl-D) closes the pane; if it failed (a refused ssh), its last screen stays
until you press a key. The mouse is off in a shell pane, so your terminal's
own selection copies from it. The header hides by itself in windows shorter
than 20 rows.

### Ctrl-C

While a playbook runs (a host command, or one the live view runs in its
pane), Ctrl-C stops it. Stopping a playbook passes it the interrupt first. If it is still running
after 3 seconds (it ignored Ctrl-C, or is stuck), it is killed and its
container removed; a second Ctrl-C kills it at once. Host commands exit with
130. To make this work in both runtimes the CLI runs
each playbook on its own pseudo-terminal and reads your keystrokes itself (in
container mode, Ctrl-C would otherwise go straight into the container).
Playbooks that source `lib/common.sh` exit on Ctrl-C even if the command they
were running handled it.

## Layout

```
h9g                      entry point: the live view; h9g hosts, h9g <host> ...
homelab_cli/             the CLI: discovery, live view (ui*), host commands (route), runner, runtime, packs
playbooks/linux/         the core's playbooks, which every host gets (shell, debug, command)
lib/common.sh            shell helpers playbooks can source
container/               Dockerfile + entrypoint for the runtime image
config/defaults.env      settings passed to playbooks
config/local.env         per-machine setting overrides (gitignored)
config/runtime.json      container vs system mode, mounts
config/runtime.local.json  per-machine runtime overrides (gitignored)
config/access.local.json   which playbooks may run (gitignored; see Access)
config/trusted-packs.json  pack trust pins (see docs/PACKS.md)
packs/<name>/            playbook packs: proxmox, unraid, docker, home-assistant (submodules), and yours (h9g packs add)
docs/STANDARD.md         the standard: grammar, kinds, verb sets, platforms
docs/PACKS.md            pack standard + security model
docs/homelab-pack.schema.json  manifest JSON Schema
templates/               playbook template (copy it), pack template
tests/                   smoke.sh, interrupts.py (Ctrl-C), standard.py (lint), distros.sh (Debian/Alpine/Fedora)
```

## Adding and changing hosts

Hosts live in `config/local.env` (gitignored). You can edit it by hand, or let
h9g do it: it asks what it doesn't know, shows old → new, and writes
only after "Write these? [y/n]".

```bash
./h9g hosts add                    # asks: name, platform, address, ssh port and user
./h9g hosts add nas --platform unraid --address 192.0.2.40 --user root --yes
./h9g hosts edit nas --port 2222   # or with no flags: each value asked, Enter keeps it
./h9g hosts edit nas --user -      # - removes a setting
./h9g hosts edit nas --platform docker
./h9g hosts edit nas --name tower  # rename: NAS_* settings become TOWER_*
./h9g hosts rm nas                 # --purge also removes NAS_STACKS_DIR and the like
./h9g hosts import lab             # from ~/.ssh/config (below)
```

The live view's hosts table has them as keys: `n` add, `e` edit, `X` remove. Add's first field, From ssh
config, picks a `~/.ssh/config` Host and fills in the name, platform and
address (the alias, so ssh keeps its port and user); every field stays
editable. In the live view they open a
popup over the table (it keeps refreshing behind): Tab/↓ and Shift-Tab/↑ move
between fields, Enter or Space on a choice opens its list (↑/↓, a letter
jumps, `/` filters, Enter picks), a letter on a choice jumps to the next
option starting with it, Space toggles a yes/no, Enter moves on, and Next (Save when editing) checks every field (errors show in the
popup). A second popup lists the changes to `config/local.env` with
**Write** / **Cancel**; Cancel has the focus, `y` writes, `n` or Esc cancels.
The live view's add from ssh config uses the derived setting names (`lab` → `LAB_HOST`); the CLI's
import lets you pick others.

- **Names** are what you type (`h9g nas ...`): lowercase letters,
  digits and `-`, not a h9g word (`list`, `hosts`, a platform). `nas`
  becomes `NAS_HOST`. If the name doesn't already say the platform (`pve*`,
  `unraid*`, `docker-*`, `ha`), `NAS_PLATFORM` is written too.
- **ssh port and user** are `NAS_SSH_PORT` / `NAS_SSH_USER`. Leave them empty
  to use the platform default (`PVE_SSH_PORT`, ...) or ssh's. An address that
  is a Host in your ssh config takes its port and user from there.
- **Renaming** (`--name`, or the Name field) moves the host's own settings
  to the new name on the same lines (`NAS_HOST`, `NAS_SSH_USER`,
  `NAS_STACKS_DIR` → `TOWER_*`), and
  `<NEW>_PLATFORM` is written or dropped as the new name needs. Settings
  another host falls back on (`PVE_SSH_PORT`), and settings playbooks read by
  name (`PVE_SHUTDOWN_TIMEOUT`, used by every Proxmox host), keep their name.
- **Shared defaults are respected.** Editing a setting other hosts fall back
  on (`PVE_SSH_PORT` for every Proxmox host without its own) says so first.
  Removing a host keeps settings another host uses or playbooks read by
  name, and never touches `config/defaults.env`.
- **Unattended**, nothing is guessed: `add` needs a name, `--address` and
  `--platform` (unless the name says it), and every write needs `--yes`.
  Bad values are refused (exit 2).

## Importing hosts from your ssh config

`h9g hosts import` asks (the live view's Add host does the same from its
first field):

1. **Which Host?** Aliases from `~/.ssh/config`, `Include`s followed and
   wildcard blocks skipped, each shown as `ssh -G` resolves it.
2. **Which setting gets the address?** A name derived from the Host (first,
   the default: `pve-ha` → `PVE_HA_HOST`; characters a variable can't hold
   become `_`, and a name starting with a digit gets `SSH_` in front:
   `3dprinter` → `SSH_3DPRINTER_HOST`),
   **replace an existing setting** (a list of the `*_HOST` settings, e.g.
   `HA_HOST`), or a new name you type.
3. **Port and user?** Only if the Host sets them itself (not ssh's defaults):
   the group's existing `*_PORT` / `*_USER` settings, a derived name
   (`PVE_HA_SSH_PORT`; `SSH_3DPRINTER_PORT` when the name already starts with
   `SSH_`), a new one, or none. Only ssh settings are offered: never
   `HA_HTTP_PORT`, and never `HA_OS_SSH_PORT`/`HA_OS_SSH_USER`, which belong to
   recovery's HAOS host shell (see [Home Assistant's two SSH
   endpoints](#home-assistants-two-ssh-endpoints)).
4. **What is it?** proxmox, unraid, docker, haos or linux, defaulting to what
   the setting's name says (`--platform`). When that differs from the name,
   `<PREFIX>_PLATFORM` is written too.
5. **Alias or address?** The alias (first, the default) follows later edits
   to your ssh config; the address is fixed and works without it. Either
   works for status checks: an alias is looked up with `ssh -G`.

It then shows old → new and asks "Write these? [y/n]" until you answer y or n. Only changed values are
written: existing lines are updated in place, new ones appended, comments
kept, file mode 600. Values with unexpected characters are refused. Set
`HOMELAB_SSH_CONFIG` to read another file.

Unattended, nothing is guessed: pass the alias and `--host-key` (a name, or
`auto` for the derived one), plus
`--port-key`/`--user-key` (or `none`), `--store alias|address` (default
alias), `--platform`, and `--yes` to write (without it, it only prints what it
would change):

```bash
./h9g hosts import home-assistant --host-key HA_HOST --port-key none --user-key none --platform haos --yes
./h9g hosts import pve-ha --host-key auto --port-key none --user-key none --platform proxmox --yes          # PVE_HA_HOST
```

## Runtime: container or system

`config/runtime.json` sets where playbooks run:

| `mode` | Behaviour |
| --- | --- |
| `container` (default) | Each run is `docker run --rm` in `h9g:local`, built from `container/`. The CLI rebuilds it automatically when anything in `container/` changes. The repo is mounted read-only at `/homelab`. |
| `system` | Run directly on this machine. Pack playbooks are refused unless `allow_packs_on_system` is `true`. |

Override per machine in `config/runtime.local.json` (gitignored). Top-level
keys there replace those in `runtime.json`, and `extra_mounts` adds to the
mount list:

```json
{
  "mode": "container",
  "engine": "podman",
  "network": "bridge",
  "extra_mounts": [
    { "source": "~/.kube", "target": "/root/.kube", "readonly": true }
  ]
}
```

| Key | Default | Meaning |
| --- | --- | --- |
| `mode` | `container` | `container` or `system` |
| `engine` | `auto` | `auto` (docker if installed, else podman), `docker` or `podman` |
| `image` | `h9g:local` | image tag to build and run |
| `network` | `default` | `default` (the engine's own; reaches your LAN through the host), `bridge`, `host` or `none` |
| `selinux` | `auto` | `auto`: when SELinux is enforcing (Fedora), run these containers with `label=disable` so bind mounts work **without relabeling host folders** (relabeling `~/.ssh` can break the host's sshd); `disable-labels` always; `keep` never |
| `mounts` | `~/.ssh` → `/run/host-ssh` | host folders to mount; `readonly` defaults to true; `"packs": true` also gives them to pack playbooks |
| `run_args` | `[]` | extra `docker run` arguments |
| `allow_packs_on_system` | `false` | let pack playbooks run unsandboxed in system mode |

**SSH in the container:** a folder mounted at `/run/host-ssh` is copied into
`/root/.ssh` at start, with permissions ssh accepts. It picks up your keys,
`config` and `known_hosts`, and ignores macOS-only options such as
`UseKeychain`. New `known_hosts` entries last only as long as the container.
Add tools your playbooks need to the `apk add` line in `container/Dockerfile`.

What always runs on the host: h9g itself and the git commands that verify
packs (they must inspect the real checkout).

## Access: which playbooks may run

Every action is its own playbook with its own id (`h9g <host> <group> help`
lists them), so you can allow or deny each one in
`config/access.local.json` (gitignored; start from
`config/access.local.json.example`):

```json
{"rules": [
  {"match": "home-assistant:home-assistant/recovery/restart-core", "allow": "none"},
  {"match": "home-assistant:*", "allow": "read-only"},
  {"match": "core:linux/command", "allow": "none"}
]}
```

- `match` is a pattern on the id: a pack's playbook is
  `<pack>:<page>/<group>/<action>`, the core's `<page>/...` (or
  `core:<page>/...`); a group's id covers all its actions.
- `allow` is `all`, `read-only` (only playbooks that change nothing: no
  `--yes`) or `none`. The first matching rule decides; nothing matching means
  allowed.
- A denied playbook disappears from `help` (which says how many it hid), the
  live view and the chain popup, and is refused however it is started: a
  host command, the live view, a guest verb, a chain step.
- A broken file stops every command (exit 2) rather than guess.

Packs are narrowed further on their own: each pack playbook gets only the
settings (`@settings`) and mounts (`@mounts: ssh`) it names, within what the
pack's manifest lists ([docs/PACKS.md](docs/PACKS.md)).

## Adding a playbook

Copy `templates/playbook.sh` to `playbooks/linux/<name>.sh` (every host), or
to a pack's `playbooks/<page>/<name>.sh` for one platform (commit it there and
trust the new commit). A command with several actions is a folder,
`<page>/<group>/`, with a `_group` header (name, description, kind, the
read-only `@default`), a `_lib.sh` of shared code and one playbook per action:
copy `templates/group/` ([the standard](docs/STANDARD.md#21-groups)). Any executable file works (bash, python, anything
with a shebang). h9g reads these header keys from comment lines (`#`, `//` or
`--`) in the first 40 lines:

```bash
#!/usr/bin/env bash
# @name: Check Proxmox backups
# @description: Report the age of the newest backup per VM
# @kind: script
# @flags: [--host HOST | --ssh-alias NAME]
# @tags: proxmox, backup
```

| Key | Effect |
| --- | --- |
| `name` | Its label in a host's `help` and the live view's playbooks (defaults to the filename) |
| `description` | One-liner next to the label |
| `kind` | Its role: `shell`, `command` or `script`, or a group's (in `_group`): `debug`, `guests`, `actions` (see [the standard](docs/STANDARD.md#6-playbook-kinds) for what each must provide) |
| `hidden` | `true`: a backend playbook or group (like `guests/`) that runs by id but isn't listed in a host's `help` or the live view's action menu |
| `usage` | Argument hint; the live view then leaves the screen to ask for raw arguments (prefer `flags`) |
| `tags` | Extra words the live view's `/` filter matches on its playbooks |
| `order` | Position on its page: lower first (default 100), then by name |
| `interrupt` | `passthrough` sends Ctrl-C to the playbook as a keystroke instead of stopping it (interactive shells). Core playbooks only; ignored for packs |
| `args` | Its words after `h9g <host> <name>`, e.g. `[start\|stop\|LIST] [VMID] [force]`: the playbook then gets them unchanged, and `help` shows them (`VMID`, `NAME` or `GUEST` stands for a guest ID) |
| `aliases` | Other names for it after a host, e.g. `diag, check` |
| `guests` | The guest kinds it runs on (`ct`, `vm` or `docker`): the live view's action menu offers it for them |
| `settings`, `mounts` | In a pack: the manifest settings and the mounts (`ssh`) this playbook gets; it gets no others |
| `default` | In a group's `_group`: the read-only action its name alone runs |

Other `@key:` lines are kept, but lint warns
about them (usually a typo); add new keys to the standard first. Files or folders starting with `_` or `.` are ignored, and so are
non-executable files (the CLI warns if one has a header but no `chmod +x`).

### What a playbook gets

- **Settings:** the keys in `config/defaults.env`, then `config/local.env`,
  with your shell overriding those keys only. Playbooks don't inherit the rest of
  your environment. `HOMELAB_*` variables from the shell (such as
  `HOMELAB_ASSUME_YES=1`) are passed through.
- **Always set:** `HOMELAB_ROOT` (repo; `/homelab` in the container),
  `HOMELAB_LIB`, `HOMELAB_SCRIPT_ID`.
- **Working directory:** the repo root.
- **Shell helpers:** `source "$HOMELAB_LIB/common.sh"` for `step`, `info`,
  `ok`, `warn`, `error`, `die`, `confirm` (honours `HOMELAB_ASSUME_YES=1`),
  `require_cmd`, `require_var`, `wait_until` and `http_ok`.

Keep credentials out of config files. Playbooks authenticate with SSH keys.

### Ask, don't assume

Playbooks ask about anything they can't know for sure, offering the configured
value as the default, and accept a flag for each question so they also run
unattended. `lib/common.sh` provides:

| Helper | Does |
| --- | --- |
| `is_interactive` | true when someone can answer (a terminal, and no `HOMELAB_ASSUME_YES`) |
| `ask VAR "Question" default` | free-text answer; Enter keeps the default |
| `confirm "Question?"` | yes/no, default no |
| `choose VAR "Title" opt…` | numbered question; answer with the number or a name (a whole option, a word in it, or the start of a word; ambiguous answers list the matches). `CHOOSE_FREE=1` lets other text through in `CHOOSE_TEXT` |
| `ssh_shell` | interactive login shell on `SSH_DEST` (pair with `@interrupt: passthrough`) |
| `choose_ssh_target "what" HOST PORT USER` | type an ssh alias or host name straight away, or pick: configured host, a host from a list (your `*_HOST` settings and ssh config HostNames, or type one), or an ssh config alias; honours `TARGET_HOST`/`TARGET_PORT`/`TARGET_USER`/`TARGET_ALIAS` set from flags; sets `SSH_DEST`, `SSH_PORT`, `SSH_HOSTNAME` |
| `flag_ok "$1"` | in a group's shared flag loop: true when the running action's own `@flags` lists the flag |
| `on_interrupt_return CMD` | run CMD (e.g. following a log); Ctrl-C stops it and returns to the playbook instead of ending it |
| `ssh_run CMD`, `ssh_script <<EOF` | run a command or a script on that target |
| `resolve_hostname NAME` | the address ssh would connect to (an ssh config alias becomes its HostName) |
| `need_value "$@"`, `usage_error MSG` | flag parsing: a flag without its value, or any other wrong argument, exits 2 |
| `show_help "$0"` | prints the comment block after the header, for `-h`/`--help` |

Without a terminal, prompts take their defaults, and a playbook stops if a
question has none (for example no host configured). Pick read-only defaults
for anything that changes state. List flags with `@flags:` (shown by `info`)
rather than `@usage:`, which makes the live view leave the screen to ask for raw arguments.

## Platform support

Supported: macOS, Debian, Alpine and Fedora. Other systems may work but
aren't tested.

| | macOS | Debian | Alpine | Fedora |
| --- | --- | --- | --- | --- |
| Install | (`python3` ships with the Xcode command line tools) | `apt install python3 iproute2 curl openssh-client` | `apk add python3 bash curl openssh-client` | `dnf install python3 openssh-clients` |
| Host facts | `ifconfig`, `route`, `networksetup` | `ip`, `/etc/os-release` | `ip` (busybox), `/etc/os-release` | `ip`, `/etc/os-release` |
| Container engine | Docker Desktop, OrbStack, Colima, Podman | Docker or Podman | Docker or Podman | Podman or Docker; SELinux handled |

Playbooks need bash (3.2-compatible, for macOS). Tests: `tests/smoke.sh` on
any machine (it works on a temporary copy of the repo), and `tests/distros.sh`
runs it in Debian, Alpine and Fedora containers.

## Playbook packs

Add someone else's playbooks with `h9g packs` (or `:packs` in the live view):

```bash
h9g packs add https://github.com/someone/homelab-netbox.git --ref v1.2   # clone, review, trust
h9g packs                                   # the packs: state, trusted commit, ref, repository
h9g packs show netbox                       # its playbooks and the settings and mounts each gets
h9g packs edit netbox --ref v1.3            # another tag/branch/commit (or --update, --url, --disable)
h9g packs rm netbox
```

Nothing in a pack runs until you have seen its review (the commit, its
settings, each playbook and what it gets, the diff from the commit you
trusted before) and confirmed it; the commit is then recorded in
`config/trusted-packs.json`. Its folders are pages like the core's, so its
playbooks become commands on those hosts and rows in the live view's
playbooks (with a PACK column). On a page the core comes first, and a pack
can never replace your `shell` or the `--` command.
Upstream changes are disabled until you review them again. Packs run sandboxed
in the container, with only the settings and mounts you allow. See
[docs/PACKS.md](docs/PACKS.md) for the security model and how to write a pack
(manifest schema: [docs/homelab-pack.schema.json](docs/homelab-pack.schema.json),
template: `templates/pack/`).

## Playbooks

These come from the platform packs (`packs/<page>/playbooks/<page>/`), except
`linux/`, which is the core's. Each platform page stays small: a `debug`
group, plus a hidden `guests` group on pages with guests. Shells, host overviews, logs and every guest action come
from the live view and the host commands, which run these playbooks and `linux/`.

### docker/ (Docker hosts and Unraid)

`networks`, `volumes`, `images`, `container` and `stack`, as above;
`compose` (`show`, `create`: a stack's `docker-compose.yaml` from flags) and
`tunnel` (`status`, `add`, `remove`: a Cloudflare Tunnel as the stack's
`docker-compose.override.yaml`; its token goes only into the stack's `.env`,
mode 600, and is never printed; then point the tunnel's public hostnames at
`http://<service>:<port>` in the Cloudflare dashboard); and
`debug` (read-only: `overview containers unhealthy networks disk events dmesg
logs top network`) and the hidden `guests`. Unraid hosts get this page after
their own, so `unraid/guests/` (containers and VMs) wins over
`docker/guests/`. Proxmox hosts offer `stack`, `compose` and `tunnel`
for their containers (`a` on a container, or `--vmid ID`): they run Docker
inside it through `pct exec`, stacks in `PVE_CT_STACKS_DIR` (`/opt/stacks`).
The two `guests/` groups are thin: the container code is shared in
`lib/docker.sh` and `lib/dockerguests.sh`; every edit's plan comes from
`lib/edit.py` (python3, run locally). `stack edit` opens `$VISUAL` or
`$EDITOR` (passed into the container; it has vi and nano). Unattended runs
need `--yes`, and `edit`/`new` need a terminal.

### proxmox/guests and unraid/guests (hidden)

The backend of the guest verbs and the live view's guest keys: one playbook
per verb (`guests/start.sh`, `guests/stop.sh`, ...). `@hidden: true` keeps it
out of `help` and the live view's action menu; a guest without a verb
(`h9g pve-ha vm/101`) gets `describe`. Each
checks a guest's status (a stopped guest can only be started) and confirms
before changing anything. Shutdowns wait `--timeout` seconds (default 180,
`PVE_SHUTDOWN_TIMEOUT`; 120, `UNRAID_STOP_TIMEOUT` on Unraid). Flags:
`--kind ct|vm|docker`, `--vmid ID` or `--guest NAME`,
`--timeout S`, `--force`, `--yes`, and on `list` `--list` (the tab-separated
list `h9g <host> guests` reads). Unattended runs need the guest and `--yes`.

```bash
./h9g pve-ha vm/101 shutdown --force --yes --timeout 60
./h9g pve-ha vm/101 info
```

### linux/shell, debug and linux/command

The same Shell and read-only debug actions for any Linux host. Commands use
them for any host whose platform page lacks one; the hidden `linux/command`
runs `h9g <host> -- COMMAND` (only that: for a session, use shell). The
core's `debug` is the first playbook in the new format: a folder with a
`playbook.json` that says what each action takes (docs/STANDARD.md §15), so
h9g checks the flags, asks in the terminal or the live view's form, and
makes its help (`h9g <host> debug logs --help`).

### proxmox/debug and unraid/debug

Read-only checks on a Proxmox VE host or an Unraid server: nothing is
restarted or changed. Each check is its own playbook in the `debug/` group;
it asks which machine (the configured `PVE_HOST` / `UNRAID_HOST`, a host from
a list, or an ssh config alias).

| Both | Proxmox | Unraid |
| --- | --- | --- |
| `overview` (OS, uptime, memory, disks), `dmesg`, `logs` (errors since boot, one service, recent lines, or follow live until Ctrl-C), `top`, `network` | `failed` services, `versions`, `cluster` (quorum, HA), `guests` (VMs, containers), `storage` (pvesm, ZFS), `services` (PVE daemons and their journals), `tasks` | `array` (state, disks, errors, temps), `docker`, `vms`, `smart` (disks in standby are skipped, not woken), `temps`, `plugins` |

Unraid has no systemd, so `logs` reads `/var/log/syslog` there. Shared checks
live in `lib/debug.sh` for other host playbooks to reuse.

```bash
./h9g pve-ha debug                                       # overview
./h9g pve-ha debug help                                  # the checks
./h9g pve-ha debug guests
./h9g nas debug logs --unit nginx --lines 100
./h9g pve-ha debug services --unit pveproxy --lines 50
./h9g pve-ha debug dmesg --dmesg errors --lines 200
```

Every question has a flag: `--lines N`, `--unit NAME`, `--mode
errors|unit|recent|follow`, `--follow`, `--dmesg errors|all`.

`debug` alone runs `overview`.

### Home Assistant's two SSH endpoints

| What | Connects to | Settings |
| --- | --- | --- |
| `h9g ha shell`, `info`, `logs`, `--`, the live view | the **SSH add-on** (a normal shell in a container) | `HA_HOST` as an ssh config alias (its HostName, Port and User are used), or an address plus `HA_SSH_PORT` / `HA_SSH_USER` (ssh's defaults when unset) |
| `home-assistant/recovery` | the **HAOS host shell** (debug SSH), which still answers when Supervisor and the add-on are down | `HA_HOST`'s address plus `HA_OS_SSH_PORT` (22222) / `HA_OS_SSH_USER` (root) |

The simplest setup is an ssh config `Host` for the add-on and
`HA_HOST=<that alias>`. Recovery resolves the alias's address and connects on
`HA_OS_SSH_PORT`, so one setting covers both.

### home-assistant/recovery

Diagnose and fix a Home Assistant OS host: a group, one playbook per action.
Each asks **which host** (the configured `HA_HOST` (default), a host name or
IP you type, or a `Host` alias from your ssh config; `--host`/`--ssh-alias`)
and checks that it reached the **HAOS host shell** (debug SSH, port 22222),
not the SSH add-on, which is down when Supervisor hangs.

| Action | Does |
| --- | --- |
| `diagnose` | Read-only: is Supervisor stuck reading a network share? |
| `unblock` | Force-unmount the stalled share (asks which when it can't tell: `--share NAME\|all`), wait for Core and add-ons |
| `log` | Show the Supervisor log (asks how many lines: `--lines N`) |
| `addons` | Show add-on states |
| `reload-mount` | Pick a network mount (`--mount NAME`) and reload it (once the NAS is fixed) |
| `restart-core` | Restart Core (asks first) |

The hang `unblock` fixes: Supervisor reads
every backup on network backup shares before it starts Core, and a NAS that
lists files but won't serve reads blocks that forever (boot stops at
`Found N backup files`). The share mounts again on the next reboot, so the hang
repeats until the NAS is fixed.

```bash
./h9g ha recovery           # diagnose (the default)
./h9g ha recovery help      # the actions
./h9g ha recovery log
./h9g ha recovery unblock --share backups --yes
```

Without a terminal it uses the configured host.
