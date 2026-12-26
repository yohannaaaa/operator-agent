"""Forget something on the owner's word. Says first what it would do; nothing is deleted without --yes.

  .venv/bin/python scripts/forget.py person <run id> <person id> [--yes]
  .venv/bin/python scripts/forget.py fact <run id> <person id>/<fact key> [--yes]
  .venv/bin/python scripts/forget.py business <run id> <kind>/<entry id> [--yes]      (kind: rule, product, ...)"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from operator_agent import config, memory  # noqa: E402
from operator_agent.db import Database  # noqa: E402


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--yes"]
    if len(args) != 3 or args[0] not in ("person", "fact", "business"):
        raise SystemExit(__doc__)
    scope, run_id, ref = args
    db = Database(config.data_dir() / "operator.db")
    owner = db.query("SELECT person FROM owner_person WHERE run_id=?", (run_id,))
    source = f"owner:{owner[0][0]}" if owner else "owner"
    if "--yes" not in sys.argv:
        print(f"would forget {scope} {ref} in run {run_id}. Add --yes to do it; it cannot be undone.")
        return
    first, _, rest = ref.partition("/")
    done = (memory.forget_person(db, run_id, ref, source) if scope == "person" else memory.forget_fact(db, run_id, first, rest, source) if scope == "fact"
            else memory.forget_business(db, run_id, first, rest, source))
    print("forgotten" if done else "nothing of that name is kept")


if __name__ == "__main__":
    main()
