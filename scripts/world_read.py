"""Call the open run's reading tools and save what they answer, to write bindings from.
It cannot write: only the tools named in READS are called. The run's token is used, never shown.

  .venv/bin/python scripts/world_read.py                      every tool that needs no argument
  .venv/bin/python scripts/world_read.py policy_read page_id=x   one tool"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from operator_agent import config  # noqa: E402
from operator_agent.db import Database  # noqa: E402
from operator_agent.gateway import McpError, McpTransport  # noqa: E402

READS = {"view", "crm_list_leads", "crm_get_lead", "crm_get_delivery_order", "calendar_list_slots", "calendar_list_bookings",
         "policy_list", "policy_read", "teamchat_get_approval", "world_channel_list", "world_channel_inbox",
         "world_channel_metrics"}


def main() -> None:
    db = Database(config.data_dir() / "operator.db")
    run = db.query("SELECT run_id, world_url, operator_token FROM sessions JOIN session_secrets USING (run_id)"
                   " ORDER BY seq DESC LIMIT 1")[0]
    needs = {r["name"]: json.loads(r["schema_json"]).get("required", [])
             for r in db.query("SELECT name, schema_json FROM world_tools WHERE run_id=?", (run["run_id"],))}
    calls = ([(sys.argv[1], dict(a.split("=", 1) for a in sys.argv[2:]))] if len(sys.argv) > 1
             else [(name, {}) for name in sorted(READS & needs.keys()) if not needs[name]])
    folder, transport = config.data_dir() / "world" / run["run_id"], McpTransport()
    folder.mkdir(parents=True, exist_ok=True)
    for name, args in calls:
        if name not in READS:
            sys.exit(f"{name} is not a reading tool")
        try:
            answer = transport(run["world_url"], run["operator_token"], name, args)
        except McpError as e:
            answer = {"error": str(e)}
        text = json.dumps(answer, indent=1, ensure_ascii=False)
        (folder / ("-".join([name, *args.values()]) + ".json")).write_text(text)
        print(f"=== {name} {args}\n{text[:5000]}")


if __name__ == "__main__":
    main()
