"""A fake host's tool (qm, pct, docker...): logs its call, then answers with
the first canned reply whose `args` glob matches its arguments. The kit
writes a small sh script per tool that runs this module with the reply file
and the log baked in (a pack's playbook gets no variables of the kit's).

    python3 -m homelab_cli.testkit.tool REPLIES.json LOG NAME ARG...
"""

import fnmatch
import json
import os
import sys


def main(argv) -> int:
    replies_path, log, name, args = argv[0], argv[1], argv[2], argv[3:]
    line = " ".join([name] + args)
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(line.replace("\n", "\\n") + "\n")
    with open(replies_path, encoding="utf-8") as fh:
        replies = json.load(fh).get(name, [])
    joined = " ".join(args)
    for r in replies:
        if not fnmatch.fnmatchcase(joined, r["args"]):
            continue
        if r.get("exec"):                       # run what follows `--` (pct exec ID -- CMD)
            rest = args[args.index("--") + 1:] if "--" in args else []
            if not rest:
                sys.stderr.write(f"testkit: {line}: exec, but nothing after --\n")
                return 127
            sys.stdout.flush()
            os.execvp(rest[0], rest)
        sys.stdout.write(r.get("stdout", ""))
        sys.stderr.write(r.get("stderr", ""))
        return int(r.get("exit", 0))
    with open(log + ".unmatched", "a", encoding="utf-8") as fh:
        fh.write(line.replace("\n", "\\n") + "\n")
    sys.stderr.write(f"testkit: no canned reply for: {line}\n")
    return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
