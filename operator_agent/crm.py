"""Keeps the world's CRM in step with our pipeline. Our tables decide; the CRM is told."""

from __future__ import annotations

from .db import Database
from .gateway import WorldGateway, WriteFailed, WriteRefused
from .log import log
from .pipeline import escalate, lease

# The further along, the later. A company's stage is that of the person furthest along.
ORDER = ["contacted", "in_conversation", "declined", "call_booked", "handed_to_owner", "pilot_ordered"]


def _reason(db: Database, run_id: str, person: dict) -> str:
    row = db.query("SELECT reason FROM escalations WHERE run_id=? AND subject=? AND kind='escalation' ORDER BY id DESC"
                   " LIMIT 1", (run_id, f"prospect:{person['id']}"))
    if person["state"] == "handed_to_owner" and row:
        named = person["name"].split()[0].lower() in row[0]["reason"].lower()
        return ("" if named else f"{person['name']}: ") + row[0]["reason"][:1800]
    return {"contacted": "We wrote to {name}.", "in_conversation": "{name} is in conversation with us.",
            "declined": "{name} said no.", "opted_out": "{name} asked not to be contacted again.",
            "call_booked": "{name} booked a call.", "handed_to_owner": "{name} needs the owner.",
            "pilot_ordered": "{name} ordered a pilot."}[person["state"]].format(name=person["name"])


def _tell(gateway: WorldGateway, run_id: str, about: str, intent: str, occurrence: str, **fields) -> str | None:
    """One write; what fails does not hold up the others. Returns why it has to be tried again, if so."""
    try:
        gateway.write(run_id, about, intent, occurrence, **fields)
    except WriteRefused as e:
        log("crm_write_refused", run_id=run_id, about=about, intent=intent, error=str(e)[:300])
    except WriteFailed as e:
        log("crm_write_failed", run_id=run_id, about=about, intent=intent, error=str(e)[:300])
        if e.uncertain or e.retryable:
            return f"{about} {intent}: {e}"[:200]
        escalate(gateway.db, run_id, "crm", f"the CRM refused {intent} for {about}: {e}"[:300])
    return None


def sync(db: Database, gateway: WorldGateway, run_id: str, person: str | None = None) -> list[str]:
    """For one person, or for everyone. Returns what did not get through and is worth another try."""
    missing, behind = gateway.unavailable(run_id), []
    everyone = [dict(r) for r in db.query("SELECT * FROM prospects WHERE run_id=? ORDER BY rowid", (run_id,))]
    concerned = [p for p in everyone if person in (None, p["id"])]
    if "record_opt_out" not in missing:
        behind += [_tell(gateway, run_id, f"prospect:{p['id']}", "record_opt_out", "opt-out", person=p["id"],
                         reason="They asked not to be contacted again.") for p in concerned if p["opted_out"]]
    if "set_stage" not in missing:
        for lead in dict.fromkeys(p["lead_id"] for p in concerned if p["lead_id"]):
            with lease(db, f"{run_id}:crm:{lead}"):
                behind.append(_stage(db, gateway, run_id, lead))
    return [b for b in behind if b]


def _stage(db: Database, gateway: WorldGateway, run_id: str, lead: str) -> str | None:
    known = [dict(r) for r in db.query("SELECT * FROM prospects WHERE run_id=? AND lead_id=? AND state!='new' ORDER BY rowid",
                                       (run_id, lead))]
    if not known:
        return None
    # An opt-out is the person's: the company is opted out only when nobody else there is with us.
    active = [p for p in known if p["state"] in ORDER]
    who = max(active, key=lambda p: ORDER.index(p["state"])) if active else known[-1]
    sent = db.query("SELECT occurrence, state FROM outbox WHERE run_id=? AND subject=? AND action='set_stage'"
                    " AND state != 'failed' ORDER BY rowid", (run_id, f"lead:{lead}"))
    last = sent[-1]["occurrence"] if sent else ""
    if last.partition(":")[2] != who["state"]:
        occurrence = f"{len(sent)}:{who['state']}"
    elif sent[-1]["state"] == "sent":
        return None
    else:
        occurrence = last  # it did not get through: the same change, under the same key
    return _tell(gateway, run_id, f"lead:{lead}", "set_stage", occurrence, lead_id=lead, stage=who["state"],
                 reason=_reason(db, run_id, who))
