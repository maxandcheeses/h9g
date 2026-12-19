# h9g

**h9g** is short for *homelabbing* (h, nine letters, g; like k8s).

A k9s-style live view for running homelab playbooks: maintenance and recovery
tasks. A playbook is a folder with a `playbook.json` (what each action takes,
and whether it changes anything) and its scripts; it becomes rows in the
action menu (`a`) of the hosts its `for` names. No registry or config file to
update. Playbooks run in a Linux container by default, or directly on your
machine if you prefer.

The core has only what every host gets (`shell`, `debug`, `updates`,
`command`). Each platform's playbooks are a **pack**: a git
repository you add in the live view's `:packs`, which offers the platform
ones (`proxmox`, `unraid`, `docker`, `home-assistant`, at the commits this
version was tested with), behind a review-and-pin trust gate and run
sandboxed ([packs](docs/PACKS.md)). Others' playbook collections plug in the
same way. The rules every playbook, platform and pack follows are in
[docs/STANDARD.md](docs/STANDARD.md), and `python3 -m homelab_cli.lint`
checks them.

Supported platforms: **macOS, Debian, Alpine and Fedora**. It needs only
`python3` (3.9+, standard library only); set `HOMELAB_PYTHON` to use a
different interpreter. Container mode also needs Docker or Podman (picked
automatically).

## Setup

```bash
./h9g                                         # add hosts with n (from ~/.ssh/config too), packs in :packs
git config core.hooksPath .githooks           # enable the secrets guard (for changes to h9g)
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

`h9g` is a launcher, like k9s: it opens the live view, and everything
happens there. It takes only startup flags:

```bash
./h9g                           # the live view of hosts and guests (k9s-style)
./h9g -c pve                    # straight to a view, as typed at ':' (pve, "pve guests", packs, settings)
./h9g --readonly                # nothing that changes anything: such actions aren't offered or run
./h9g --headless --logoless     # no header / no logo
./h9g -r 2                      # refresh every 2 s, this run only
./h9g info                      # where your config, packs, state and cache live
./h9g version
```

To run it from anywhere, link the launcher, or install it (the playbooks,
`lib/` and `container/` come along inside the package; your hosts, packs and
settings stay in the folders `h9g info` lists, never in the code):

```bash
ln -s "$PWD/h9g" ~/.local/bin/h9g      # from this checkout
pipx install .                          # or: pip install --user .
```

**Hosts** are your `*_HOST` settings (`PVE_HA_HOST` is host `pve-ha`),
added, changed and removed in the live view (`n`, `e`, `X` on the hosts
table; `n` also picks from `~/.ssh/config`). The platform comes from the
setting's name: `PVE*` → proxmox, `UNRAID*` → unraid, `DOCKER_*` → docker,
`HA_*` → haos, anything else → linux. To override it, set
`<PREFIX>_PLATFORM`, e.g. `NAS_PLATFORM=unraid`.

**A host's playbooks** are those of its platform's pack plus the core's
(`shell`, `debug`, `updates`, ...). They are in its action menu (`a`): a
group's actions each get a row, the ones that change something are marked,
and `d`/`h` describe one. A playbook asks its questions in a popup form;
one that changes things shows the exact commands first and runs only after
you press Run (or Apply, for a plan). A pack's playbook that loses its name
to another (the docker pack's `debug` on an Unraid host) is
`<pack>:<name>` (`docker:debug`).

**Guests** (Proxmox containers and VMs, Unraid containers and VMs, Docker
containers) have the same keys on every platform, and the same rows in
their action menu. The hidden `guests` group (one playbook per verb) does
the work:

| Key | Verb | Does |
| --- | --- | --- |
| `S` | start | start it |
| `D` | shutdown | clean shutdown; on a timeout it asks whether to hard-stop |
| `K` | stop | hard stop right away (Proxmox's stop, `virsh destroy`, `docker kill`) |
| `R` | reboot | clean reboot |
| `E` | reset | hard stop, then start |
| `U` | update | containers: pull the image, then (on Unraid, if you say so) re-create it on the new one from its Unraid template |
| `d` | info | state and config (read-only) |
| `s` | shell | a shell in a container; a Proxmox VM's serial console |
| `l` | logs | a container's log, followed |
| `e` | edit | every setting, in a form that starts from what it has now |

`stop` and `reset` are the hard versions of `shutdown` and `reboot`, as in
Proxmox and libvirt.

**Docker** (Docker hosts and Unraid) has tables of its own, from the docker
pack's v3 playbooks: `:networks`, `:volumes`, `:images` and `:compose` (also
rows in a Docker host's action menu, and Tab). Each lists what is
there, shows the exact commands before a change, and refuses to remove what
is in use. Containers are the guests of a Docker host (and an Unraid
server's): the guest keys and verbs, and in a container's action menu
`Edit`, `Roll back`, `Update its image` (`U`), `Compose file`, `Edit its
compose file` and `Inspect` (the docker pack's `containers`). On the compose table (compose projects; `stacks` still works as its
name): `c` writes a new project's compose file from a form, and `T` adds a Cloudflare Tunnel to a project
as an override file (`t` its status; removing it is in `a`).

Everything is editable (docs/STANDARD.md §7.8). An edit changes only what
differs: name, restart policy, limits and networks in place, anything else
by re-creating the container (the plan says so, and the old one is kept,
stopped, as `NAME-homelab-old` for its `rollback`). List settings
(ports, environment, mounts, networks, labels, ...) open their own popup:
`n` add, Enter edit, `X` remove. A compose container's change is written
into its compose file and deployed with `docker compose up`; an Unraid
container made from a web UI template is changed in its template too, so
the web UI agrees.

**Recipes** run actions one after another, each step using what the earlier
ones reported (`{vmid}`, `{address}`, `{project}`, ...). A recipe is an
action in a playbook's `playbook.json` with `recipe` steps instead of a
script, so it shows up in the action menu like any action: its plan lists
the steps, Run runs them in one pane, each step showing its own plan, and a
failed step stops the recipe and says what already ran. h9g runs every step
itself, each with its own access and settings; a pack's recipe uses only
that pack's actions. See [the standard](docs/STANDARD.md#79-recipes).

**The platform's own tools** (`pct`, `qm`, `docker`, `virsh`, ...) are a
shell away: `s` on the host.

Every action runs a playbook with the host filled in, so the runtime, the
read-only rules (`config/access.local.json`) and the confirmations are the
same everywhere.

### The live view

`h9g` opens a full-screen view of hosts
and guests in the style of k9s. A header shows this machine, the runtime, how many
hosts are up and the keys for the current view (red ones change something;
greyed-out ones do nothing for the selected row). Below it, a framed table
refreshes in the background every 5 seconds (`,` changes that, `-r S`
for one run). A host can have its own rate for its views (`e` on it:
Refresh, written as `<PREFIX>_REFRESH`, e.g. `NAS_REFRESH=30`); `-r` still
sets every view's for that run. A host also chooses its packs (`e` on it:
a toggle per pack, written as `<PREFIX>_PACKS`, e.g. `PBS_PACKS=docker`
for a Linux host with Docker): unset, it gets its platform's. A host
that is a guest of another one says so (`e` on it: Guest of, written as
`<PREFIX>_GUEST_OF`, e.g. `HA_GUEST_OF=pve:vm/100`): a shell on that
guest (`s`, `:pve vm/100 shell`) is then an ssh shell on the host instead
of the VM's serial console. Docker
playbooks check that `docker` (compose: `docker compose`) answers on the
host before the live view offers them there. Its title says what you're looking at (`guests(pve)[12] </web>`),
and breadcrumbs at the bottom show where you are (`<hosts> <pve> <guests>`).

| Key | Does |
| --- | --- |
| ↑/↓, j/k, PgUp/PgDn, g/G | move |
| ←/→ (Shift: a screen), Home | scroll a table too wide for the window sideways; the first column stays, `◂`/`▸` say there is more |
| Enter | open: a host's guests (a host without guests: its description), a guest's description |
| `a` | **the action menu**: everything you can do to the selected row (below) |
| `d` | describe: host overview or guest config, in a pane |
| `l` | logs, followed live in a pane |
| `s` | a shell on the selected host or guest, in a pane: the live view stays (below) |
| `r` | a recipe: playbook runs one after another on the selected host or guest (above) |
| `n` `e` `X` | on the hosts table: add (or pick one from `~/.ssh/config`), edit, remove a host, in a popup (see [Adding and changing hosts](#adding-and-changing-hosts)) |
| `e` | edit the selected row, on every table (guests of every kind, networks, volumes, images, compose projects, hosts): a form that starts from what it has now (list settings open their own popup: `n` add, Enter edit, `X` remove), then a popup shows what will run, Run does it |
| `S` `D` `K` `R` `E` | start, shutdown, stop (hard), reboot, reset: a popup shows what will run, Run does it |
| `U` | containers: update the image; on Unraid the form asks whether to re-create it on the new one. INFO says `[update available]` (Unraid's own update check) or `[new image pulled]` (it still runs the old one); CPU, MEM and UPTIME come from `docker stats` and `/proc` (VMs: `virsh dominfo`) |
| Tab | a host's next view: its guests, then a table for each kind of thing its playbooks list (`compose`, `networks`, `updates`...) |
| the playbooks' own keys | on such a table, the keys its playbook gives its actions (the header lists them: `r` refresh, `u` upgrade on `updates`); Enter or `d` describes a row, `a` lists every action on it |
| Space / Ctrl-A | on such a table: mark the row (and move down) / mark every row, or none when all are; on `updates`, `u` then upgrades only the marked packages |
| `0` | every host's guests in one table (an `ON` column says whose); `0` again goes back. A Proxmox cluster member that is also a host here lists its own guests |
| `/` | filter as you type; Esc clears it |
| `:` | **does anything a key or the action menu can**: `:hosts`, `:packs`, `:checks`, `:doctor`, `:settings`, `:add host`, `:help`, `:q`, `:<host>` (its guests; a host without guests: its description), `:<host> networks\|volumes\|images\|compose\|updates` (its tables), `:<host> native\|debug\|docker` (an action domain), `:<host> describe\|logs\|shell\|actions\|recipe`, `:<host> edit host\|remove host`, `:<host> debug overview` (any action, as the menu names it), `:<host> KIND/NAME` (that guest, selected and described), `:<host> KIND/NAME reboot\|logs\|shell\|update...` (a guest verb or playbook), `:<host> TABLE ROW ACTION` (`:unraid compose web up`). What changes something asks first, as its key does. Under a host the prompt shows its name (`unraid:`) and starts there: `networks`, `docker/plex logs`; another host's name or `hosts` still jumps away. Suggestions show dimmed as you type: Tab (or → at the end of the line) takes one, Shift-Tab picks another, Enter on a unique prefix goes there. Every input (`:`, `/`, form fields, list items, popup filters) has a cursor: ←/→ move it, Home/End (Ctrl-A/Ctrl-E) jump to the ends, Backspace and Delete delete before and at it, Ctrl-U/Ctrl-K cut to the start/end, Ctrl-W the word before. ↑/↓ (or Ctrl-P/Ctrl-N) step through earlier lines, kept between runs in `~/.local/state/h9g/ui_history` (`$XDG_STATE_HOME`; `H9G_HISTORY=` a file, or empty for none) |
| Ctrl-R, Ctrl-E, Ctrl-L | refresh, toggle the header, redraw |
| `:doctor` | What might keep h9g from working here, one row per check with its fix: Python, the runtime and its image, your hosts, settings and access rules, files left in the checkout, the packs' states, notifications and their secrets, ssh, the terminal. `:<host> doctor` goes through one host step by step and stops at the first that fails: its address, DNS, the port, ssh (the host key, then a key login), its guests. Enter/`d` shows a row whole; Ctrl-R checks again. It only reads |
| `:checks` | Watches (docs/STANDARD.md §7.11): every host's health checks run in the background while the live view is open (the core's `debug health`: disks filling up, memory, failed services, a pending reboot, every 10 minutes; packs add their own). The header's Checks line counts the findings, the hosts table's CHECKS column shows each host's worst, and `:checks` lists them all, failures first (`:<host> checks`, or `:checks` under a host: that host's). Enter/`d` shows that run's output, Ctrl-R runs every watch now. The Watches setting turns them off. A finding that changes can notify you: copy [docs/notify.example.json](docs/notify.example.json) to `~/.config/h9g/notify.json` (ntfy, Gotify, a webhook, email over STARTTLS, desktop; tokens and passwords only from an environment variable or a mode-0600 file). Failures send, so do recoveries (warnings with `"send": "warn"`); in quiet hours only failures do, the rest come as one digest after. `t` here (`:checks test`) sends a test message |
| `:packs` | The packs: state, trusted commit, ref, playbooks, repository. Enter/`d` describes one (its commits and each playbook's grants); `n` adds one (repository, tag/branch/commit), `e` changes its repository or ref, fetches its newest commit, or disables/enables it, `X` removes it. Each change fetches first and shows everything it would trust in a popup; only Trust changes anything (docs/PACKS.md) |
| `,` (or `:settings`) | The live view's own settings (below) |
| Esc/b, q, ? | back, quit, help. `q` goes back like Esc; on the hosts table it (and `:q`) asks "Quit h9g?" first: `y` or Quit leaves, `n`, Esc or `q` stays. Ctrl-C twice leaves without asking |

**The mouse** works too: a click selects a row (a double click opens it), a
click on a column header sorts by it (again: reversed), on a key in the header
presses it, on a breadcrumb goes back there; the wheel scrolls (Shift: sideways).
Popups take clicks on their rows and buttons. Turn it off in `,` to use your
terminal's own selection everywhere (full view always leaves it to the terminal).

**The action menu (`a`)** lists what the selected row can do, one row each:
on a guest its verbs (describe, logs, shell, edit, start, ...), then the
playbooks that run on guests of its kind; on a host its action domains:
`native` (the core's and its platform's own), `debug` (every debug
playbook) and one per other pack (`docker` on Unraid), each opening its own
view of actions (Enter runs one, `d` describes, `h` its `--help`; also
`:unraid docker`, `:pve-ha debug`), then recipe, edit and remove (typing
still finds every action of every domain); on a network, volume, image or compose project what its playbook can
do to it (the row's name filled in). Each row says `read-only` or `changes`
(red) and the key that does it directly. ↑/↓ or `j`/`k` move (`g`/`G` the
ends), Enter runs, `d` shows what a playbook is from its header alone (what
it does, its kind, what it asks, which settings and mounts it gets) and `h`
its `--help`, without running it (Esc there goes back to the menu). `/`
opens a filter bar: typing filters (the start of a name first, then
anywhere, then descriptions; `dlog` finds `debug logs`), Enter goes back to
the list with the filter kept, Esc clears it. To make your own playbook show up on guests, give it
`@guests: ct, vm` and take `--vmid ID` / `--guest NAME`.

**Docker tables** (`:networks`, `:volumes`, `:images`, `:compose`): Enter or
`d` describes the row, `n` creates (images: pull; compose: a new compose
file), `X` removes (compose: down), `P` prunes volumes or images, and `e`
edits the row in a form that starts from what it has now (an image: its
tags). Space marks a row and Ctrl-A marks them all (again: none); an action
that takes marked rows runs on exactly those, such as `u` on updates, which
then upgrades only the marked packages after its plan. Networks: `c`/`C` connect or disconnect a container. Stacks, which
list every compose file (FILE): Enter shows its containers, `v` its compose
file, `p` the plan, `U` deploys, `P` pulls, `R` restarts, `B` rolls back, `l`
follows the logs and `e` edits the compose file (in your editor, in a pane:
checked by docker compose, diffed and confirmed before it is saved). Every
change shows its plan (the exact commands) and runs after Apply. The footer
and `a` list every key. Stacks also work inside a Proxmox container with
Docker (its action menu). On a container, the action menu also has
`Compose file` (the compose file it comes from), `Edit its compose file`
(the same way) and `Inspect` (`docker inspect`). The guests table of a
Docker host has an IP column.

A playbook runs **in popups**, without leaving the screen:

1. Answer its questions: choices, yes/no, typed values, and names picked from
   what's there (networks, compose projects, containers). On a name, Enter opens the
   list of them (`/` filters it, Enter picks, Esc closes just the list); the
   import popup's Host field works the same.
2. A group's default action and read-only playbooks (debug) just show their
   output. Any other action shows
   **It will run:** with the command and **Run** / **Cancel** (Cancel
   focused; `y` runs, `n` or Esc cancels); Run runs it with `--yes` and
   streams the output into a pane. An edit runs on Save: its plan and result
   show in the pane.

Playbooks that open your editor (`compose edit`/`new`, a container's `raw`) run in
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
in full view, the mouse, watches (`:checks`; off: none run), and the order playbooks are listed in (Playbook
order: `J`/`K` move one, `g`/`G` to the top or end, `r` the default order;
`help` and the action menu follow it), and the default sort (Sort by: a
column such as name, status, cpu or uptime, and Sort reversed; every table
with that column starts sorted by it, the others as listed, and a click on a
header still sorts one table). The Packs row opens `:packs`. Every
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
h9g                      the launcher: the live view (startup flags, version, info)
homelab_cli/             discovery, the live view (ui*), its engine (route), runner, runtime, packs
playbooks/<name>/        the core's playbooks, which every host gets (shell, debug, command, updates)
lib/common.sh            shell helpers playbooks can source
container/               Dockerfile + entrypoint for the runtime image
config/defaults.env      settings passed to playbooks
config/local.env         per-machine setting overrides (gitignored)
config/runtime.json      container vs system mode, mounts
config/runtime.local.json  per-machine runtime overrides (gitignored)
config/access.local.json   which playbooks may run (gitignored; see Access)
config/default-packs.json  the platform packs :packs offers: URL and tested commit
~/.config/h9g/           yours: local.env (hosts), trusted-packs.json, access.json, runtime.json, config.json
~/.local/share/h9g/packs the packs you added (:packs): plain git clones
docs/STANDARD.md         the standard: grammar, kinds, verb sets, platforms
docs/PACKS.md            pack standard + security model
docs/homelab-pack.schema.json  manifest JSON Schema
templates/               playbook template (copy it), pack template
tests/                   smoke.sh, interrupts.py (Ctrl-C), standard.py (lint), distros.sh (Debian/Alpine/Fedora)
```

## Adding and changing hosts

Hosts live in `config/local.env` (gitignored). You can edit it by hand, or
let the live view do it: `n` adds a host, `e` edits the selected one, `X`
removes it, on the hosts table. Add's first field, From ssh config, picks a
`~/.ssh/config` Host (`Include`s followed, wildcard blocks skipped) and
fills in the name, platform and address (the alias, so ssh keeps its port
and user); every field stays editable. Set `HOMELAB_SSH_CONFIG` to read
another file.

The popup opens over the table (it keeps refreshing behind): Tab/↓ and
Shift-Tab/↑ move between fields, Enter or Space on a choice opens its list
(↑/↓, a letter jumps, `/` filters, Enter picks), Space toggles a yes/no,
Enter moves on, and Next (Save when editing) checks every field (errors
show in the popup). A second popup lists the changes to `config/local.env`
with **Write** / **Cancel**; Cancel has the focus, `y` writes, `n` or Esc
cancels. Only changed values are written: existing lines are updated in
place, new ones appended, comments kept, file mode 600.

- **Names**: lowercase letters, digits and `-`, not a h9g word (`hosts`,
  `packs`, a platform). `nas` becomes `NAS_HOST`; from ssh config, `pve-ha`
  becomes `PVE_HA_HOST` (characters a variable can't hold become `_`, a
  name starting with a digit gets `SSH_` in front). If the name doesn't
  already say the platform (`pve*`, `unraid*`, `docker-*`, `ha`),
  `NAS_PLATFORM` is written too.
- **ssh port and user** are `NAS_SSH_PORT` / `NAS_SSH_USER`. Leave them empty
  to use the platform default (`PVE_SSH_PORT`, ...) or ssh's. An address that
  is a Host in your ssh config takes its port and user from there.
- **Renaming** (the Name field) moves the host's own settings to the new
  name on the same lines (`NAS_HOST`, `NAS_SSH_USER`, `NAS_STACKS_DIR` →
  `TOWER_*`), and `<NEW>_PLATFORM` is written or dropped as the new name
  needs. Settings another host falls back on (`PVE_SSH_PORT`), and settings
  playbooks read by name (`PVE_SHUTDOWN_TIMEOUT`), keep their name.
- **Shared defaults are respected.** Editing a setting other hosts fall back
  on says so first. Removing a host keeps settings another host uses or
  playbooks read by name, and never touches `config/defaults.env`.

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

**One ssh connection per host.** Playbooks' ssh calls share a connection
(OpenSSH multiplexing, `lib/common.sh`): within a run in container mode, and
in system mode for 60 seconds after it too (sockets in the cache folder's
`ssh/`, `h9g info` shows where), so the live view's refreshes don't log in
again each time. Each pack gets its own folder of sockets, never the core's.

## Access: which playbooks may run

Every action is its own playbook with its own id (`d` on it in the action
menu shows it), so you can allow or deny each one in
`config/access.local.json` (gitignored; start from
`config/access.local.json.example`):

```json
{"rules": [
  {"match": "home-assistant:recovery/restart-core", "allow": "none"},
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
  live view and the recipe popup, and is refused however it is started: a
  host command, the live view, a guest verb, a recipe step.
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
| `args` | Its positional words, e.g. `[start\|stop\|LIST] [VMID] [force]` (old format; v3 playbooks have inputs) |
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

Add someone else's playbooks in the live view's `:packs`: `n` adds one (a
repository and a tag, branch or commit), Enter/`d` shows one (its commits and
the settings and mounts each playbook gets), `e` changes its repository or
ref, fetches its newest commit, or disables it, `X` removes it.

Nothing in a pack runs until you have seen its review (the commit, its
settings, each playbook and what it gets, the diff from the commit you
trusted before) and confirmed it; the commit is then recorded in
your `trusted-packs.json` (`h9g info` shows where). Its folders are pages like the core's, so its
playbooks become rows in those hosts' action menus. On a page the core comes first, and a pack
can never replace your `shell` or `command`.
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

`networks`, `volumes`, `images`, `containers` (hidden: the guests) and `compose`, as above;
`compose` (`show`, `create`: a stack's `docker-compose.yaml` from flags) and
`tunnel` (`status`, `add`, `remove`: a Cloudflare Tunnel as the stack's
`docker-compose.override.yaml`; its token goes only into the stack's `.env`,
mode 600, and is never printed; then point the tunnel's public hostnames at
`http://<service>:<port>` in the Cloudflare dashboard); and
`debug` (read-only: `overview containers unhealthy networks disk events dmesg
logs top network`). Unraid hosts get these too: their containers are
`containers`' and their VMs the unraid pack's `vms`. Proxmox hosts offer `stack`, `compose` and `tunnel`
for their containers (`a` on a container, or `--vmid ID`): they run Docker
inside it through `pct exec`, stacks in `PVE_CT_STACKS_DIR` (`/opt/stacks`).
The Docker code is the docker pack's (`lib/docker.sh`, and `lib/dkedit.py`
for every edit's plan, built on h9g's `lib/edit.py`; python3, run locally). `compose edit` opens `$VISUAL` or
`$EDITOR` (passed into the container; it has vi and nano), in a pane.

### Guests (hidden v3 playbooks)

The backend of the guest verbs and the live view's guest keys: the docker
pack's `containers`, the unraid pack's `vms` and the proxmox pack's
`guests`, each a v3 resource of guests (docs/STANDARD.md §15) with an
action per verb. Each checks a guest's state (a stopped guest can only be
started), shows its plan, and changes nothing without `--yes` (the live
view's Apply). Shutdowns wait `--timeout` seconds (Proxmox: 180,
`PVE_SHUTDOWN_TIMEOUT`; Unraid: 120, `UNRAID_STOP_TIMEOUT`); `--force`
hard-stops if that times out.

### shell, debug, updates and command (the core's)

What every Linux host gets, in the new playbook format: a folder with a
`playbook.json` that says what each action takes (docs/STANDARD.md §15), so
h9g checks the values and asks in the live view's form. `shell` is `s`;
`debug` is the read-only checks below (a platform's own `debug` comes
first); `updates` lists pending packages from apt, dnf or apk, and has
`refresh` (fetch the package lists) and `upgrade` (all, or the packages
you name), each showing its plan before Apply; the hidden `command` runs
one command line.

### debug on Proxmox and Unraid

Read-only checks on a Proxmox VE host or an Unraid server: nothing is
restarted or changed. Each check is an action of the pack's v3 `debug`
playbook (it replaces the core's generic `debug` on those hosts), run on
the host you picked.

| Both | Proxmox | Unraid |
| --- | --- | --- |
| `overview` (OS, uptime, memory, disks), `dmesg`, `logs` (errors since boot, one service, recent lines, or follow live until Ctrl-C), `top`, `network` | `failed` services, `versions`, `cluster` (quorum, HA), `guests` (VMs, containers), `storage` (pvesm, ZFS), `services` (PVE daemons and their journals), `tasks` | `array` (state, disks, errors, temps), `docker`, `vms`, `smart` (disks in standby are skipped, not woken), `temps`, `plugins` |

Unraid has no systemd, so `logs` reads `/var/log/syslog` there. Shared checks
live in `lib/debug.sh` for other host playbooks to reuse.

Each check is a row in the host's action menu (`debug overview` first); its
inputs (lines, which service, errors or everything) are in its form.

### Home Assistant's two SSH endpoints

| What | Connects to | Settings |
| --- | --- | --- |
| the live view's shell, describe and logs | the **SSH add-on** (a normal shell in a container) | `HA_HOST` as an ssh config alias (its HostName, Port and User are used), or an address plus `HA_SSH_PORT` / `HA_SSH_USER` (ssh's defaults when unset) |
| `recovery` (home-assistant pack) | the **HAOS host shell** (debug SSH), which still answers when Supervisor and the add-on are down | `HA_HOST`'s address plus `HA_OS_SSH_PORT` (22222) / `HA_OS_SSH_USER` (root) |

The simplest setup is an ssh config `Host` for the add-on and
`HA_HOST=<that alias>`. Recovery resolves the alias's address and connects on
`HA_OS_SSH_PORT`, so one setting covers both.

### recovery (the home-assistant pack)

Diagnose and fix a Home Assistant OS host. Every action connects to
`HA_HOST`'s address on the **HAOS host shell** (debug SSH, port 22222) and
checks that it got there, not to the SSH add-on, which is down when
Supervisor hangs.

| Action | Does |
| --- | --- |
| `diagnose` | Read-only: is Supervisor stuck reading a network share? |
| `unblock` | Force-unmount the stalled share (its form asks which when Supervisor's reads don't say: a name or `all`), wait for Core and add-ons |
| `log` | Show the end of the Supervisor log (how many lines) |
| `addons` | Show add-on states |
| `reload-mount` | Reload a network mount (which) once the NAS is fixed |
| `restart-core` | Restart Core |

The three that change something show their plan first and run only after Apply.

The hang `unblock` fixes: Supervisor reads
every backup on network backup shares before it starts Core, and a NAS that
lists files but won't serve reads blocks that forever (boot stops at
`Found N backup files`). The share mounts again on the next reboot, so the hang
repeats until the NAS is fixed.

Each action is a row in the Home Assistant host's action menu (`recovery
diagnose` first); `unblock` asks which share in its form.
