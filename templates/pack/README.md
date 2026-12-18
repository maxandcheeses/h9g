# my-pack

A playbook pack for [h9g](../../docs/PACKS.md).

1. Copy this folder into a new git repository and rename `my-pack` in
   `homelab-pack.json` (it must match the folder name users check it out as).
2. Put executable playbooks under `playbooks/<page>/` (`chmod +x` and commit
   them; the executable bit must be in git). The folder is the page, as in
   h9g itself: `linux/` for every host, or a platform's page (`proxmox/`,
   `unraid/`, `docker/`, `home-assistant/`) for that platform's hosts.
3. List every setting your playbooks read in `env`. `TARGET_HOST`,
   `TARGET_PORT`, `TARGET_USER` and `TARGET_ALIAS` are the host a playbook
   runs on (without them it can't tell which host it was run on), and
   `TARGET_PLATFORM` is that host's platform. A host's own settings
   (`NAS_STACKS_DIR` for host `nas`) can't be listed in advance: read the
   platform's (`UNRAID_STACKS_DIR`) instead.
4. Each playbook names the settings and mounts it needs, from those in
   `env`: `# @settings: UNRAID_HOST UNRAID_SSH_PORT` and, to ssh with the
   user's keys, `# @mounts: ssh`. It gets nothing else (lint `pack-grant`).
   Several related actions are a group: a folder with a `_group` header and
   one playbook per action (h9g's `templates/group/`).
5. Push it, then add it in h9g's live view: `:packs`, `n`, its URL; h9g
   shows the review and trusts the commit you confirm (docs/PACKS.md).
