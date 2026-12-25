# h9g

**h9g** is short for *homelabbing* (h, nine letters, g; like k8s).

A k9s-style live view for running homelab playbooks: maintenance and recovery
tasks. A playbook is a folder with a `playbook.json` (what each action takes,
and whether it changes anything) and its scripts; it becomes rows in the
action menu (`a`) of the hosts its `for` names. No registry or config file to
update. Playbooks run in a Linux container by default, or directly on your
machine if you prefer.

The core has only what every host gets (`shell`, `debug`, `updates`,
`files`, `command`). Each platform's playbooks are a **pack**: a git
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
[Runtime](#runtime-container-or-system)); even then only the actions whose
`mounts` name `ssh` get them. They run in container mode only,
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
                                #   (the Read-only setting, `,`, makes every session so; the header says READ-ONLY)
./h9g --headless --logoless     # no header / no logo
./h9g --crumbsless              # no breadcrumbs (messages still show at the bottom)
./h9g --logs-full               # log panes open in full view, this run only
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
added, changed and removed in the live view (`n` and `e` on the hosts
table, Remove host in `e`'s popup; `n` also picks from `~/.ssh/config`). The platform comes from the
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
| `u` | start | start it (up) |
| `x` | shutdown | clean shutdown; on a timeout it asks whether to hard-stop |
| Ctrl-K | stop | hard stop right away (kill: Proxmox's stop, `virsh destroy`, `docker kill`) |
| `r` | reboot | clean reboot |
| `a` | reset | hard stop, then start (in the action menu) |
| `a` | update | containers: pull the image, then (on Unraid, if you say so) re-create it on the new one from its Unraid template (in the action menu) |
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
`Edit`, `Roll back`, `Update its image`, `Compose file`, `Edit its
compose file` and `Inspect` (the docker pack's `containers`). On the compose table (compose projects; `stacks` still works as its
name): `c` writes a new project's compose file from a form, and `a` › Add a Cloudflare Tunnel adds one to a project
as an override file (`t` its status; removing it is in `a` too).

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
hosts are up and the main keys in two groups. First h9g's own, the same five in
every view (Esc back, `a`, `:`, `/`, `?`; in a pane the ones that don't work
there are greyed out); then the context's, named over them (`guests(pve)`),
ten at most plus your own hotkeys and tags: each view always shows the same
keys in the same order, red ones change something, greyed-out ones do nothing
for the selected row, so nothing moves as you go. `?` lists every key, split
the same way: the keys here, then h9g's.

Your own keys for actions go in `~/.config/h9g/hotkeys.json` (copy
[docs/hotkeys.example.json](docs/hotkeys.example.json)): a key on a resource
kind (or `host`) runs an action on it, the same way as from `a` (its form, its
plan and confirm, the access rules), and shows in the header and `?`.
`python3 -m homelab_cli.lint --hotkeys` checks the file; a broken binding is
reported when the live view starts and left out. Below it, a framed table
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
| `d` | describe: host overview (starting with its watch findings: what failed, where, when) or guest config, in a pane |
| `l` | logs, followed live in a pane |
| `s` | a shell on the selected host or guest, in a pane: the live view stays (below) |
| `n` | on the hosts table: add a host (or pick one from `~/.ssh/config`), in a popup; edit or remove one with `edit host` in its action menu (`a`) (see [Adding and changing hosts](#adding-and-changing-hosts)) |
| `e` | edit the selected row, on every table (guests of every kind, networks, volumes, images, compose projects): a form that starts from what it has now (list settings open their own popup: `n` add, Enter edit, `X` remove), then a popup shows what will run, Run does it |
| `u` `x` Ctrl-K `r` | start (up), shutdown, stop (hard, kill), reboot: a popup shows what will run, Run does it. Reset and the rest are in `a`. Keys are k9s-style: Shift+letter only sorts, what deletes or kills is on Ctrl, the rest is lowercase or in `a` |
| `a` › update | containers: update the image; on Unraid the form asks whether to re-create it on the new one. INFO says `[update available]` (Unraid's own update check) or `[new image pulled]` (it still runs the old one); CPU, MEM and UPTIME come from `docker stats` and `/proc` (VMs: `virsh dominfo`) |
| Tab | a host's next view: its guests, then a table for each kind of thing its playbooks list (`compose`, `networks`, `updates`...) |
| the playbooks' own keys | on such a table, the keys its playbook gives its actions (the header lists them: `r` refresh, `u` upgrade on `updates`); Enter or `d` describes a row, `a` lists every action on it |
| Space / Ctrl-Space | on guests and on such tables: mark the row (and move down) / clear the marks. With rows marked, a key or a row of `a` (which then offers only what every marked row has) runs on all of them: their inputs asked once, every row's plan in one confirm, then a few at a time in one pane, each line prefixed with its row, and a summary of what worked; the failed rows stay marked. An action made for marked rows (`u` on `updates`) gets them all at once instead |
| `0` | every host's guests in one table (an `ON` column says whose); `0` again goes back. A Proxmox cluster member that is also a host here lists its own guests |
| `1`-`9` | only the hosts with that tag (a host's Tags field, `<PREFIX>_TAGS`; the header lists them, in the Tag order setting); again: every host. On every host's guests (`0`), only those hosts' guests. `:hosts TAG` does it too, `/tag=prod` filters by it |
| Ctrl-G | switch host: a list (`/` filters by name, platform or tag); the host picked opens in the same kind of view (`pve › compose` → `nas › compose`) when it has one, else its guests or describe. `:switch host` too |
| `/` | filter as you type; Esc clears it. Words are ANDed, each a regular expression (plain text when it isn't one): `!word` leaves those rows out, `status=stopped` or `status!=running` looks at one column (`/kind=vm !test`) |
| Shift+letter | sort by the column whose letter is underlined in its header (again: reversed); a click on the header does the same |
| Ctrl-A (`:aliases`) | every `:` word that goes somewhere from here (global ones, and in a host's context its tables, action domains and host words), with its other names (a playbook's `aliases`, a table's kind) and its key; Enter goes there, `/` filters, Ctrl-A again closes it |
| Ctrl-Z | only the bad rows: stopped, exited or unhealthy, an unreachable host or a failing check, a run that failed. `<bad>` in the title says so; again: every row |
| Ctrl-W | wide: the columns a playbook keeps out of the way (full ids, digests, mount points) show too, on that kind of table, for the session; on guests a TREND column (CPU over the last refreshes; `d` shows CPU and memory sparklines) |
| `c` / Ctrl-Y | copy the row as you'd type it after a host (`ct/105`, `container/plex`, a host's name; with rows marked, all of them) / the whole row, tab-separated. OSC 52: works over ssh too, where the terminal allows it. In a pane (describe, logs) `c` copies the lines in view |
| `y` | view the row's definition: `docker inspect` JSON, a compose file, a Proxmox config, a VM's XML, coloured; `e` there edits it |
| Ctrl-T | attach to a guest's console or main process (`docker attach`, `pct console`, `qm terminal`, `virsh console`); `a` → shell as picks the shell and user `s` uses |
| Ctrl-S | save the rows in view (filtered, sorted, the columns shown) as CSV or JSON in `~/.local/state/h9g/tables/` (mode 0600); in a pane, its text |
| Ctrl-R / Ctrl-P | reload now / freeze the view (nothing reloads it until Ctrl-P again; FROZEN in the title) |
| Ctrl-F | port-forward: on a host, a guest with an address, or a row with PORTS (a container), pick the port and a local one; h9g runs `ssh -N -L 127.0.0.1:LOCAL:...` on this machine through the host (a VM entered over ssh: through it, with the host as ProxyJump), and `127.0.0.1:LOCAL` reaches it. `:pf` lists them (`d` the ssh command, Ctrl-D stops one); quitting stops them all. The only ssh h9g starts itself (docs/STANDARD.md §5.2 rule 10) |
| `:` | **does anything a key or the action menu can**: `:hosts`, `:xray`, `:pulse`, `:pf`, `:events`, `:packs`, `:runs`, `:aliases`, `:checks`, `:doctor`, `:settings`, `:add host`, `:help`, `:q`, `:<host>` (its guests; a host without guests: its description), `:<host> networks\|volumes\|images\|compose\|updates` (its tables), `:<host> proxmox\|debug\|docker` (an action domain: its platform's, named after it), `:<host> describe\|logs\|shell\|actions\|port-forward\|recipe`, `:<host> edit host\|remove host`, `:<host> checks\|events\|doctor`, `:<host> debug overview` (any action, as the menu names it), `:<host> KIND/NAME` (that guest, selected and described), `:<host> KIND/NAME reboot\|logs\|shell\|update...` (a guest verb or playbook), `:<host> TABLE ROW ACTION` (`:unraid compose web up`). What changes something asks first, as its key does. Under a host the prompt shows its name (`unraid:`) and starts there: `networks`, `docker/plex logs`; another host's name or `hosts` still jumps away. Suggestions show dimmed as you type: Tab (or → at the end of the line) takes one, Shift-Tab picks another, Enter on a unique prefix goes there. Every input (`:`, `/`, form fields, list items, popup filters) has a cursor: ←/→ move it, Home/End (Ctrl-A/Ctrl-E) jump to the ends, Backspace and Delete delete before and at it, Ctrl-U/Ctrl-K cut to the start/end, Ctrl-W the word before. ↑/↓ (or Ctrl-P/Ctrl-N) step through earlier lines, kept between runs in `~/.local/state/h9g/ui_history` (`$XDG_STATE_HOME`; `H9G_HISTORY=` a file, or empty for none) |
| `[` `]` `-` | back and forward through the views you visited (each as you left it: filter, sort, selected row), and the last view (again: back). The last 50, for the session |
| Ctrl-R, Ctrl-E, Ctrl-L | refresh, toggle the header, redraw |
| `:doctor` | What might keep h9g from working here, one row per check with its fix: Python, the runtime and its image, your hosts, settings and access rules, files left in the checkout, the packs' states, notifications and their secrets, ssh, the terminal. `:<host> doctor` goes through one host step by step and stops at the first that fails: its address, DNS, the port, ssh (the host key, then a key login), its guests. Enter/`d` shows a row whole; Ctrl-R checks again. It only reads |
| `:checks` | Watches (docs/STANDARD.md §7.11): every host's health checks run in the background while the live view is open (the core's `debug health`: disks filling up, memory, failed services, a pending reboot, every 10 minutes; packs add their own). The header's Checks line counts the findings, the hosts table's CHECKS column shows each host's worst, and `:checks` lists them all, failures first (`:<host> checks`, or `:checks` under a host: that host's). Enter/`d` shows that run's output, Ctrl-R runs every watch now. The Watches setting turns them off. A finding that changes can notify you: copy [docs/notify.example.json](docs/notify.example.json) to `~/.config/h9g/notify.json` (ntfy, Gotify, a webhook, email over STARTTLS, desktop; tokens and passwords only from an environment variable or a mode-0600 file). Failures send, so do recoveries (warnings with `"send": "warn"`); in quiet hours only failures do, the rest come as one digest after. `t` here (`:checks test`) sends a test message |
| `:xray` | Everything as one tree: hosts open into their guests and tables, a running container or VM into the tables inside it, a table into its rows. Each level loads the first time you open it (Enter, → or `+`; `←` or `-` closes, `*` opens three levels, Ctrl-R loads a node again). `d` describes, `o` opens the node's own view, `l` `s` and the power keys work on hosts and guests |
| `:pulse` | Every host at a glance: up or not, CPU (load per CPU), memory and disk in use with sparklines of the last samples, load, uptime, guests running/all, failing checks, open port-forwards. From each host's `debug pulse` (read-only, one ssh, every refresh). Enter opens the host's guests |
| `:events` | Events as they come (docs/STANDARD.md §7.12): docker's (a container started, died, ran out of memory, went unhealthy), Proxmox's tasks as they end, and each host's journal warnings and errors, newest first, the last 1000 in memory. Its sources run while it is open (`:<host> events`, or `:events` under a host: only that host's). Ctrl-Z shows only warnings and errors, `d` an event in full, Enter its object's row. A source that can't run says why at the top and is tried again later. The docker and Proxmox sources also run while a view of their host is open: an event reloads the tables it is about at once, so a container made outside h9g shows without waiting for the refresh (Settings → Live events turns this off) |
| `:pf` | Your port-forwards (Ctrl-F opens one): local address, host, what, port, state. `d` shows the ssh command, Ctrl-D stops one |
| `:runs` | Every action you ran from the live view (a form's Run or Apply, a guest verb, an action on marked rows): when, where, what, its exit code, how long it took, its arguments (secret inputs masked). Closing the output pane of a run that changes things (an upgrade) leaves it running: it is listed first with EXIT `running`, Enter opens its output live again, Ctrl-K there stops it. Quitting h9g, or closing its terminal, leaves it running too (the quit confirm names it): open `:runs` next time. Marked rows that hadn't started yet are skipped. Nobody can answer a question there, so a run that asks one fails and its output says why. Enter/`d` shows its output, `r` runs it again with the same arguments, through its plan and confirm again (one with a secret input can't). Kept in `~/.local/state/h9g/runs/` (mode 0600, the last 200, output capped at 1 MiB); `H9G_RUNS=0` keeps none, and then quitting stops what is running. Tables refreshing, describe and watches aren't runs |
| `:packs` | The packs: state, trusted commit, ref, playbooks, repository. Enter/`d` describes one (its commits and each playbook's grants); `n` adds one (repository, tag/branch/commit), `e` changes its repository or ref, fetches its newest commit, or disables/enables it, Ctrl-D removes it. Each change fetches first and shows everything it would trust in a popup; only Trust changes anything. The pack indexes named in `config.json` (`"pack_indexes"`, https only) add `indexed` rows, which `n` adds the same way; an index trusts nothing (docs/PACKS.md) |
| `,` (or `:settings`) | The live view's own settings (below) |
| Esc/b, q, ? | back, quit, help. `q` goes back like Esc; on the hosts table it (and `:q`) asks "Quit h9g?" first: `y` or Quit leaves, `n`, Esc or `q` stays. Ctrl-C twice leaves without asking |

**The mouse** works too: a click selects a row (a double click opens it), a
click on a column header sorts by it (again: reversed), on a key in the header
presses it, on a breadcrumb goes back there; the wheel scrolls (Shift: sideways).
Popups take clicks on their rows and buttons. Turn it off in `,` to use your
terminal's own selection everywhere (full view always leaves it to the terminal).

**The action menu (`a`)** lists what the selected row can do, in tabs: first
the row itself (`host`: describe, logs, shell, guests, port-forward, edit;
`guest`: the same kind of thing for a guest, with its power verbs in a `power` tab), then one
tab per playbook that has something for it (`updates`, `files`, `debug`,
`compose`, ...; a playbook with a single action is a row of the first tab). A
network, volume, image or compose project has one list, without tabs: what
its playbook can do to it (the row's name filled in).

A row has the action's name, `changes` in red when it changes something, and the key that does it
directly. Under the list is the selected action's description (up to two lines; `d` has
all of it), and whether it is read-only. ↑/↓ or `j`/`k` move, past a tab's last row to the next tab; Tab or
←/→ turn the tabs (or click one), PgDn/PgUp a page, `g`/`G` go to the ends. Enter runs, `d` shows what a playbook is from its header alone (what
it does, its kind, what it asks, which settings and mounts it gets) and `h`
its `--help`, without running it. Leaving what an action opened (its output, a
table, a shell), or cancelling its form or plan, goes back to the menu where you
left it: the same tab, row and filter (`q` closes it, `:` goes straight to the
`:` prompt). `/`
opens a filter bar over every tab: typing filters (the start of a name first, then
anywhere, then descriptions; `dlog` finds `debug logs`), Enter goes back to
the list with the filter kept, Esc clears it. To make your own playbook show up on guests, give it
`@guests: ct, vm` and take `--vmid ID` / `--guest NAME`.

The actions of a host are also views of their own, by domain: `:<host> proxmox`
or `linux` (the core's and its platform's; `:<host> native` too), `:<host> debug`
(every debug playbook) and one per other pack (`:unraid docker`). Enter runs
one there, `d` describes it, `h` shows its `--help`.

**Docker tables** (`:networks`, `:volumes`, `:images`, `:compose`): Enter or
`d` describes the row (a compose project: Enter goes inside), `n` creates (images: pull; compose: a new compose
file), Ctrl-D removes (compose: down), `a` › prune prunes volumes or images, and `e`
edits the row in a form that starts from what it has now (an image: its
tags). Space marks a row and Ctrl-Space clears the marks; an action
that takes marked rows runs on exactly those, such as `u` on updates, which
then upgrades only the marked packages after its plan. Networks: `c` connects a container (`a` disconnects one). Stacks, which
list every compose file (FILE): `d` shows its containers, Enter goes inside
it (`o`: straight to its services, a table of SERVICE IMAGE REPLICAS PORTS
STATUS where `l` follows one service's logs, `r` restarts it, `y` shows its
part of the compose file and `a` scales, pulls or re-creates it alone;
`:<host> project/NAME services` too), `v` its compose file, `p` the plan, `u` deploys (up), `r` restarts, Ctrl-D takes it down, `l`
follows the logs and `e` edits the compose file (in your editor, in a pane:
checked by docker compose, diffed and confirmed before it is saved). Every
change shows its plan (the exact commands) and runs after Apply. The footer
and `a` list every key (pull and roll back are in `a`). Stacks also work inside a Proxmox container with
Docker (its action menu). On a container, the action menu also has
`Compose file` (the compose file it comes from), `Edit its compose file`
(the same way) and `Inspect` (`docker inspect`). The guests table of a
Docker host has an IP column.

**Image updates** (`:image-updates`, or `:outdated`; `:updates` is each
host's package updates): each image a container runs, checked against its
registry (`up to date`, `update available`, `pulled, not running`, `pinned`,
`local`). The registries are asked at most every 6 hours per host (h9g keeps
the answer: an action's `cache`); Ctrl-R asks now, and a watch warns in
`:checks`. Mark rows and press `u`: one plan pulls them and re-creates what
runs them (compose services through their project, Unraid template
containers with Unraid's updater; any other container is named, to re-create
with `e`).

**Snapshots and backups** (Proxmox: Tab to `snapshots` and `backups`, or
`:<host> snapshots`; a guest's action menu has *Take a snapshot* and *Back
up now*): `n` takes a snapshot (or backs a guest up with vzdump), `r` rolls
back to the snapshot (a running guest is shut down cleanly first; the plan
says what is lost) or restores the backup (as a new guest, the next free id,
unless you name one and say `--replace`), and Ctrl-D removes it. A watch
warns in `:checks` about failed backup jobs and guests without a backup in
the last `PVE_BACKUP_MAX_AGE` days (7).

**Safety snapshots.** An upgrade inside a Proxmox container or VM, or an edit
of a guest's settings, offers `[ ] Snapshot ct/105 first` in its plan's
confirm (Space ticks it). Apply then takes the snapshot before the change.
In `:runs` such a run shows `u` under UNDO, and `u` rolls the guest back to
that snapshot and removes it, after showing both plans.

**Copying files** (`files`, in every host's and guest's action menu):
`Copy files to it…` and `Copy files from it…` copy a file or folder between
this machine and a host, a Proxmox container, a Docker container or a VM,
through the same connection everything else uses (`cat` for a file, `tar`
for a folder). The plan names both paths and any file it replaces; a folder
is never merged into one that is there. In container mode only the path you
named is mounted, for that run only (docs/STANDARD.md §7.13).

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
a pane, like a shell (below); only `command` still runs in your terminal. Your own playbooks get popups from their actions' `inputs`, in order
(see [docs/STANDARD.md](docs/STANDARD.md) §5.1).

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

In a logs pane `0`-`9` pick how far back it goes (`0` the last lines, `1`
1m, `2` 5m, `3` 15m, `4` 30m, `5` 1h, `6` 3h, `7` 6h, `8` 24h, `9` all; `0`
here, not the start column: Shift-← goes back), `t` toggles timestamps, `p`
shows the previous run (a host's or container's boot before; a docker
container has none, and the pane says so). `m` drops a marker line with the
time, Ctrl-S saves what's shown to `~/.local/state/h9g/logs/` (mode 0600),
`c` copies the lines in view (or the match) to your clipboard (OSC 52; it
works over ssh, in terminals that allow it). With guests marked, `l`
follows all of their logs in one pane, each line `[name]` in its own colour.

**Settings (`,`)** are the live view's own, in `~/.config/h9g/config.json`
(`$XDG_CONFIG_HOME`, or `$H9G_CONFIG_DIR`; an example is
[docs/config.example.json](docs/config.example.json)): the refresh rate, logs
in full view, the mouse, watches (`:checks`; off: none run), live events (`:events`'s sources behind open views), and the order playbooks are listed in (Playbook
order: `J`/`K` move one, `g`/`G` to the top or end, `r` the default order;
`help` and the action menu follow it), and the default sort (Sort by: a
column such as name, status, cpu or uptime, and Sort reversed; every table
with that column starts sorted by it, the others as listed, and a click on a
header still sorts one table). Skin picks the colours: `dark` (the
default), `light`, `solarized`, `mono` (no colour), or your own
`~/.config/h9g/skins/NAME.json` (see
[docs/skin.example.json](docs/skin.example.json)); moving through the list
repaints the screen with each. Columns (also `:columns`, on a table: that
table's) picks a resource table, then its columns: `J`/`K` order them,
Space makes one shown, wide-only (Ctrl-W) or hidden; the column naming the
rows always shows. Tag order puts the hosts' tags in the order `1`-`9` take
them (the rest follow alphabetically). The Packs row opens `:packs`. Every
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
playbooks/<name>/        the core's playbooks, which every host gets (shell, debug, command, updates, files)
lib/common.sh            shell helpers playbooks can source
container/               Dockerfile + entrypoint for the runtime image
config/defaults.env      settings passed to playbooks
config/local.env         per-machine setting overrides (gitignored)
config/runtime.json      container vs system mode, mounts
config/runtime.local.json  per-machine runtime overrides (gitignored)
config/access.local.json   which playbooks may run (gitignored; see Access)
config/default-packs.json  the platform packs :packs offers: URL and tested commit
~/.config/h9g/           yours: local.env (hosts), trusted-packs.json, access.json, runtime.json, config.json, skins/
~/.local/share/h9g/packs the packs you added (:packs): plain git clones
docs/STANDARD.md         the standard: grammar, kinds, verb sets, platforms
docs/PACKS.md            pack standard + security model
docs/homelab-pack.schema.json  manifest JSON Schema
templates/               playbook template (copy it), pack template
tests/                   smoke.sh, interrupts.py (Ctrl-C), standard.py (lint), distros.sh (Debian/Alpine/Fedora)
```

## Adding and changing hosts

Hosts live in `config/local.env` (gitignored). You can edit it by hand, or
let the live view do it: `n` on the hosts table adds a host, and `edit host`
in a host's action menu (`a`, or `:<host> edit host`) edits it. That popup
ends with **Remove host**. STATUS is whether its ssh port answers; a host that doesn't says when it last did (`unreachable, seen 3h ago`, kept in `~/.local/state/h9g/seen.json`). Add's first field, From ssh config, picks a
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
- **An API connection** (docs/STANDARD.md §16): `e` asks for API URL, token
  file or variable, pin or CA, and plain http, when a pack can use one
  (the proxmox pack: guests, the power verbs, `:pulse`). Only settings are
  written (`PVE_API_URL`, `PVE_API_TOKEN_FILE`, ...), never the token
  itself, which goes in a file only you can read (`chmod 600`). An https URL needs the
  server's pin or a CA; `:pve doctor` shows the server's pin, to copy after
  you've checked it on the server. Emptying API URL removes them all.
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

Packs are narrowed further on their own: each pack action gets only the
settings (`settings`) and mounts (`"mounts": ["ssh"]`) its manifest names, within what the
pack's manifest lists ([docs/PACKS.md](docs/PACKS.md)).

## Adding a playbook

A playbook is a folder with a `playbook.json` and one script per action.
Copy `templates/playbook/` to `playbooks/<name>/` (the core's) or to a
pack's `playbooks/<name>/` (commit it there and trust the new commit), and
set `name` to the folder's name. [The standard](docs/STANDARD.md#15-v3-playbooks-manifests)
has every key; the ones you will use first:

```json
{
  "name": "backups",
  "description": "The age of the newest backup per VM",
  "for": ["proxmox"],
  "mounts": ["ssh"],
  "actions": {
    "list": {"run": "list.sh", "output": "rows", "description": "Newest backup per VM (read-only)"},
    "prune": {"run": "prune.sh", "changes": true, "description": "Removes backups older than --days",
              "inputs": [{"name": "days", "type": "int", "min": 1, "default": 30}]}
  }
}
```

| Key | Effect |
| --- | --- |
| `for` | Which hosts get it: `linux` (every host), a platform (`proxmox`, `unraid`, `docker`, `haos`), or `guest:<kind>` to run inside a guest |
| `kind` | Its role: `script`, `actions`, `debug`, `guests`... (see [the standard](docs/STANDARD.md#6-playbook-kinds) for what each must provide) |
| `actions` | One per thing it does, each with its `run` script, `description`, `inputs` (h9g checks them and asks for them; the script gets `H9G_IN_<NAME>`), `changes` (it plans first and runs after a confirm), `output` (`text`, `rows`, `kv`, `checks`) |
| `default` | The read-only action its name alone runs |
| `resources` | Tables in the live view: an action that lists rows, and actions that act on a row (`on`) with a `key` |
| `hidden` | A backend playbook (like the packs' `guests`) that runs by id but isn't listed in a host's `help` or the live view's action menu |
| `tags`, `aliases`, `order` | Words the live view's `/` filter matches; other names after a host; position, lower first |
| `settings`, `mounts` | In a pack: the manifest settings and the mounts (`ssh`) its actions get; they get no others |

A script prints plain lines (its log) and `::h9g` lines (`h9g_row`,
`h9g_kv`, `h9g_plan`, `h9g_check`, `h9g_result` in `lib/h9g.sh`). An action
with `changes` runs twice: first `H9G_PHASE=plan`, where it only prints what it
would run (`h9g_plan`), then, after the confirm, `H9G_PHASE=apply`. Check it
with `python3 -m homelab_cli.lint playbooks/<name>`.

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
  `require_cmd`, `wait_until` and `http_ok`.

Keep credentials out of config files. Playbooks authenticate with SSH keys.

### Ask, don't assume

Anything an action can't know for sure is an input, with the configured
value as its default (`"default": {"setting": "PVE_CT_STORAGE"}`): the live
view asks in a form, and without a terminal a required input nobody gave is
a usage error. Scripts never prompt. `lib/common.sh` gives them:

| Helper | Does |
| --- | --- |
| `choose_ssh_target "what" HOST PORT USER` | the host the action runs on, from `TARGET_HOST`/`TARGET_PORT`/`TARGET_USER`/`TARGET_ALIAS`; sets `SSH_DEST`, `SSH_PORT`, `SSH_HOSTNAME` |
| `ssh_run CMD`, `ssh_script <<EOF`, `ssh_shell` | run a command or a script on that target, or a login shell (with `"interrupt": "passthrough"`) |
| `on_interrupt_return CMD` | run CMD (e.g. following a log); Ctrl-C stops it and returns to the script instead of ending it |
| `step`, `info`, `ok`, `warn`, `die`, `usage_error MSG` | output, and the exits (1, or 2 for a value the script refuses) |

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
ref, fetches its newest commit, or disables it, Ctrl-D removes it.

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

### shell, debug, updates, files and command (the core's)

What every Linux host gets, in the new playbook format: a folder with a
`playbook.json` that says what each action takes (docs/STANDARD.md §15), so
h9g checks the values and asks in the live view's form. `shell` is `s`;
`debug` is the read-only checks below (a platform's own `debug` comes
first); `updates` lists pending packages from apt, dnf or apk (REBOOT marks
those that need one), and has `refresh` (fetch the package lists),
`upgrade` (all, or the packages you name; on Proxmox a dist-upgrade) and
`reboot`, each showing its plan before Apply, and a watch for pending
security updates. Unraid's OS and plugins are the unraid pack's `plugins`,
and Home Assistant's Core, OS, Supervisor and add-ons its pack's
`ha-updates`; `files` lists a folder
(`list`) and copies files and folders up (`push`) or down (`pull`), there
or inside a guest; the hidden `command` runs one command line.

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

With its REST API too (`HA_API_URL`, a long-lived access token of an admin
user in `HA_API_TOKEN_FILE`; `e` on the host), `ha-updates` lists and
installs over the API instead of the add-on's `ha` command, and shows
integrations' and devices' updates as well. Recovery always uses ssh: it is
for when Home Assistant itself doesn't answer.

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

## License

Copyright (C) 2026 Maxwell Luong

h9g is free software: you can redistribute it and/or modify it under the
terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version. It is distributed in the hope that it will be useful, but WITHOUT
ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
FOR A PARTICULAR PURPOSE. See [LICENSE](LICENSE) for the full text
(GPL-3.0-or-later).
