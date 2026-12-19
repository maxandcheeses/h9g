# my-pack

A playbook pack for [h9g](../../docs/PACKS.md).

1. Copy this folder into a new git repository and rename `my-pack` in
   `homelab-pack.json` (it must match the folder name users check it out as).
2. Each playbook is a folder under `playbooks/` with a `playbook.json`
   (docs/STANDARD.md §15): `playbooks/example/` is one to start from (rename
   the folder and its `name` together). Its scripts must be executable, with
   the bit committed (`chmod +x`, then commit; `git ls-files -s` shows
   `100755`). `for` says which hosts get it: `linux` for every host, or a
   platform (`proxmox`, `unraid`, `docker`, `haos`).
3. List every setting your playbooks read in `env`. `TARGET_HOST`,
   `TARGET_PORT`, `TARGET_USER` and `TARGET_ALIAS` are the host a playbook
   runs on (without them it can't tell which host it was run on), and
   `TARGET_PLATFORM` is that host's platform. A host's own settings
   (`NAS_STACKS_DIR` for host `nas`) can't be listed in advance: read the
   platform's (`UNRAID_STACKS_DIR`) instead.
4. Each playbook names the settings and mounts it needs, from those in
   `env`: `"settings": ["UNRAID_HOST", "UNRAID_SSH_PORT"]` and, to ssh with
   the user's keys, `"mounts": ["ssh"]` (or per action). It gets nothing
   else (lint `pack-grant`). `python3 -m homelab_cli.lint --pack my-pack`
   checks it, and `python3 -m homelab_cli.testkit PATH` runs its
   `tests/fixtures/` (docs/PACKS.md, "Testing a pack").
5. Push it, then add it in h9g's live view: `:packs`, `n`, its URL; h9g
   shows the review and trusts the commit you confirm (docs/PACKS.md).
