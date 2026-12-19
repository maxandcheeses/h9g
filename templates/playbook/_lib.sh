# shellcheck shell=bash
# What the actions share (docs/STANDARD.md §15): lib/ and the connection (the
# host's TARGET_* settings). playbook.json says what each action takes; h9g
# checks the inputs before any of this runs, and nothing here prompts.
LIB=${HOMELAB_LIB:-$(cd "$(dirname "$0")/../.." && pwd)/lib}
# shellcheck source=../../lib/common.sh
source "$LIB/common.sh"
# shellcheck source=../../lib/h9g.sh
source "$LIB/h9g.sh"
choose_ssh_target "host" "" "22" "root"
