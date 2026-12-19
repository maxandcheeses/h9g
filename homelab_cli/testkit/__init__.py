"""The pack test kit (docs/PACKS.md, "Testing a pack"): a pack's
tests/fixtures/*.json each run one engine command against a fake host whose
tools answer from the fixture, then compare what came out.

    python3 -m homelab_cli.testkit PACK_DIR...   # or --pack NAME, --all

Each run gets a scratch H9G_HOME (never your config, trust or packs): the
pack's working tree is snapshotted into a fresh git repo there and trusted at
that commit, a host `kit` of the fixture's platform is configured, and the
command runs through the real engine and runner in system mode. `ssh` runs
the remote command here; every tool the fixture names (qm, pct, docker,
virsh...) is a stand-in that logs its call and answers with the first
matching canned reply. Standard library only.
"""

from .fixture import Fixture, FixtureError, check, load
from .run import Result, run_fixture, run_pack

__all__ = ["Fixture", "FixtureError", "check", "load", "Result", "run_fixture", "run_pack"]
