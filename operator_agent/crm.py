"""Keeps the world's CRM in step with our pipeline. Our tables decide; the CRM is told."""

from __future__ import annotations

from .db import Database
from .gateway import WorldGateway, WriteFailed, WriteRefused
from .log import log

# The further along, the later. A company's stage is that of the person furthest along.
ORDER = ["contacted", "in_conversation", "declined", "call_booked", "handed_to_owner", "pilot_ordered"]


def _reason(db: Database, run_id: str, person: dict) -> str:
    row = db.query("SELECT reason FROM escalations WHERE run_id=? AND subject=? AND kind='escalation' ORDER BY id DESC"
                   " LIMIT 1", (run_id, f"prospect:{person['id']}"))
    if person["state"] == "handed_to_owner" and row:
        return f"{person['name']}: {row[0]['reason']}"[:1900]
    return {"contacted": "We wrote to {name}.", "in_conversation": "{name} is in conversation with us.",
            "declined": "{name} said no.", "opted_out": "{name} asked not to be contacted again.",
            "call_booked": "{name} booked a call.", "handed_to_owner": "{name} needs the owner.",
            "pilot_ordered": "{name} ordered a pilot."}[person["state"]].format(name=person["name"])


def _tell(gateway: WorldGateway, run_id: str, about: str, intent: str, occurrence: str, **fields) -> None:
    """One write that fails must not hold up the others."""
    try:
        gateway.write(run_id, about, intent, occurrence, **fields)
    except (WriteFailed, WriteRefused) as e:
        log("crm_write_failed", run_id=run_id, about=about, intent=intent, error=str(e)[:300])


def sync(db: Database, gateway: WorldGateway, run_id: str) -> None:
    missing = gateway.unavailable(run_id)
    people = [dict(r) for r in db.query("SELECT * FROM prospects WHERE run_id=? ORDER BY rowid", (run_id,))]
    if "record_opt_out" not in missing:
        for p in people:
            if p["opted_out"]:
                _tell(gateway, run_id, f"prospect:{p['id']}", "record_opt_out", "opt-out", person=p["id"],
                              reason="They asked not to be contacted again.")
    if "set_stage" in missing:
        return
    leads: dict[str, list[dict]] = {}
    for p in people:
        if p["lead_id"] and p["state"] != "new":
            leads.setdefault(p["lead_id"], []).append(p)
    for lead, known in leads.items():
        # An opt-out is the person's: the company is opted out only when nobody else there is with us.
        active = [p for p in known if p["state"] in ORDER]
        who = max(active, key=lambda p: ORDER.index(p["state"])) if active else known[-1]
        sent = db.query("SELECT occurrence, state FROM outbox WHERE run_id=? AND subject=? AND action='set_stage'"
                        " AND state != 'failed' ORDER BY rowid", (run_id, f"lead:{lead}"))
        last = sent[-1]["occurrence"] if sent else ""
        if last.partition(":")[2] == who["state"]:
            if sent[-1]["state"] == "sent":
                continue
            occurrence = last  # it did not get through: the same change, under the same key
        else:
            occurrence = f"{len(sent)}:{who['state']}"
        _tell(gateway, run_id, f"lead:{lead}", "set_stage", occurrence, lead_id=lead, stage=who["state"],
                      reason=_reason(db, run_id, who))
