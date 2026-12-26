"""Keeps the world's CRM in step with our pipeline. Our tables decide; the CRM is told.

A stage is never a guess: `happened` reads it from what is on record. The CRM's own list of stages is read from
the live tools/list when the session opens; a stage it does not know is mapped by the binding or not sent."""

from __future__ import annotations

import json

from .db import Database
from .gateway import McpError, Misfit, Unavailable, WorldGateway, WriteFailed, WriteRefused, plain
from .log import log
from .pipeline import ProspectView, escalate, lease
from .registry import Registry, RunRegistry
from .render import refs

# The further along, the later. A company's stage is that of the person furthest along.
ORDER = ["declined", "contacted", "qualified", "call_booked", "proposal_sent", "handed_to_owner", "pilot_ordered"]
STAGES = [*ORDER, "opted_out"]


def quoted(view: ProspectView, reg: Registry) -> list[str]:
    """The prices that messages of ours have named to them, as product/key. A draft that never left is none."""
    out = {}
    for m in view.messages():
        draft = view.db.query("SELECT output_json FROM drafts WHERE id=?", (m["id"],)) if m["direction"] == "out" else []
        for d in draft:
            template = reg.template.get(json.loads(d[0]).get("template_id") or "", {})
            out |= dict.fromkeys(f"{p}/{k}" for p, k in refs(f"{d[0]} {template.get('subject', '')} {template.get('body', '')}", "price"))
    return list(out)


def happened(view: ProspectView, reg: Registry) -> dict[str, str]:
    """stage -> why it is true of this person, the furthest first. Empty: nothing has happened yet."""
    p, name = view.record(), view.record()["name"]
    if p["opted_out"]:
        return {"opted_out": f"{name} asked not to be contacted again."}
    if p["state"] == "declined":
        return {"declined": f"{name} said no."}
    if p["state"] == "handed_to_owner":
        row = view.db.query("SELECT reason FROM escalations WHERE run_id=? AND subject=? AND kind='escalation' ORDER BY id DESC LIMIT 1",
                            (view.run_id, view.subject))
        why = row[0]["reason"][:1800] if row else "needs the owner."
        return {"handed_to_owner": why if name.split()[0].lower() in why.lower() else f"{name}: {why}"}
    out, prices, wants = {}, quoted(view, reg), sorted(view.interest())
    booked = "".join(f" A call is booked at {c['slot']}." for c in view.calls())
    if orders := view.orders():
        out["pilot_ordered"] = f"{name} ordered {', '.join(o['product'] for o in orders)}.{booked}"
    if prices:
        out["proposal_sent"] = f"We sent {name} our price for {', '.join(prices)}.{booked}"
    if booked:
        out["call_booked"] = f"{name}:{booked}"
    if wants:
        out["qualified"] = f"{name} showed interest: {', '.join(wants)}."
    if any(m["direction"] == "out" for m in view.messages()):
        out["contacted"] = f"We wrote to {name}."
    return out


def check_stages(db: Database, gateway: WorldGateway, run_id: str) -> list[str]:
    """When the session opens: the stages of ours that this CRM does not take. The owner hears of them now."""
    if "set_stage" in gateway.unavailable(run_id):
        return []
    known = gateway.allowed(run_id, "set_stage", "stage")
    unknown = [s for s in STAGES if gateway.their_value(run_id, "set_stage", "stage", s) is None]
    log("crm_stages", run_id=run_id, known=known, unknown=unknown)
    if unknown:
        escalate(db, run_id, "crm", f"the CRM has no stage {', '.join(unknown)} (it has {', '.join(map(str, known))}). They are never sent. An earlier stage"
                                    " that is also true is recorded in their place, if there is one")
    return unknown


def _tell(db: Database, gateway: WorldGateway, run_id: str, about: str, intent: str, occurrence: str, **fields) -> str | None:
    """One write; what fails does not hold up the others. Returns why it has to be tried again, if so."""
    try:
        gateway.write(run_id, about, intent, occurrence, **fields)
    except WriteRefused as e:
        log("crm_write_refused", run_id=run_id, about=about, intent=intent, error=str(e)[:300])
        if isinstance(e, Misfit):
            escalate(db, run_id, "crm", f"{about}: {intent} is not in the CRM: {e}"[:400])
    except WriteFailed as e:
        log("crm_write_failed", run_id=run_id, about=about, intent=intent, error=str(e)[:300])
        if e.uncertain or e.retryable:
            return f"{about} {intent}: {e}"[:200]
        escalate(db, run_id, "crm", f"the CRM refused {intent.replace('_', ' ')} for {about}: {plain(e)}"[:300], kind="notice")
    return None


def sync(db: Database, gateway: WorldGateway, run_id: str, person: str | None = None) -> list[str]:
    """For one person, or for everyone. Returns what did not get through and is worth another try."""
    missing, behind = gateway.unavailable(run_id), []
    everyone = [dict(r) for r in db.query("SELECT * FROM prospects WHERE run_id=? ORDER BY rowid", (run_id,))]
    concerned = [p for p in everyone if person in (None, p["id"])]
    if "record_opt_out" not in missing:
        behind += [_tell(db, gateway, run_id, f"prospect:{p['id']}", "record_opt_out", "opt-out", person=p["id"],
                         reason="They asked not to be contacted again.") for p in concerned if p["opted_out"]]
    if "set_stage" not in missing:
        seen: dict[str, str] = {}  # read at most once per round, and only when there is something to write
        for lead in dict.fromkeys(p["lead_id"] for p in concerned if p["lead_id"]):
            with lease(db, f"{run_id}:crm:{lead}"):
                behind.append(_stage(db, gateway, run_id, lead, seen))
    return [b for b in behind if b]


def _in_the_world(gateway: WorldGateway, run_id: str, seen: dict) -> dict:
    """lead -> the stage that the CRM itself shows now. The world sets some stages by itself, such as when it takes an order."""
    if not seen:
        try:
            seen.update({str(c["lead_id"]): c.get("stage") for c in gateway.read(run_id, "list_companies") if c.get("lead_id")})
        except (McpError, Unavailable, WriteRefused) as e:  # then we write as before; the key still prevents a double
            log("crm_not_read", run_id=run_id, error=str(e)[:200])
        seen.setdefault("", None)
    return seen


def _stage(db: Database, gateway: WorldGateway, run_id: str, lead: str, seen: dict) -> str | None:
    reg = RunRegistry(db, run_id).current()
    people = [happened(ProspectView(db, run_id, r["id"]), reg) for r in
              db.query("SELECT id FROM prospects WHERE run_id=? AND lead_id=? ORDER BY rowid", (run_id, lead))]
    true: dict[str, str] = {}
    for one in people:
        true = {**one, **true}
    # An opt-out is the person's: the company is opted out only when nobody else there is with us.
    ours = [s for s in reversed(ORDER) if s in true] or [s for s in ("opted_out",) if s in true]
    stage = next((s for s in ours if gateway.their_value(run_id, "set_stage", "stage", s) is not None), None)
    if stage is None:
        return None
    sent = db.query("SELECT occurrence, state FROM outbox WHERE run_id=? AND subject=? AND action='set_stage'"
                    " AND state != 'failed' ORDER BY rowid", (run_id, f"lead:{lead}"))
    last = sent[-1]["occurrence"] if sent else ""
    if last.partition(":")[2] != stage:
        occurrence = f"{len(sent)}:{stage}"
    elif sent[-1]["state"] == "sent":
        return None
    else:
        occurrence = last  # it did not get through: the same change, under the same key
    theirs = _in_the_world(gateway, run_id, seen).get(lead)
    if theirs is not None and theirs == gateway.their_value(run_id, "set_stage", "stage", stage):
        gateway.confirm(run_id, f"lead:{lead}", "set_stage", occurrence, {"seen_in_the_crm": theirs})
        return None
    if theirs == "pilot_ordered":  # the furthest there is; an order is not undone by what a later message says
        return None
    # A CRM may want the steps in their order. A lead that it still shows as untouched first gets the earlier stage that is true as well.
    if stage in ("call_booked", "proposal_sent") and theirs is not None and theirs not in {gateway.their_value(run_id, "set_stage", "stage", s) for s in STAGES} and not sent:
        step = next((s for s in ("qualified", "contacted") if s in true and gateway.their_value(run_id, "set_stage", "stage", s) is not None), None)
        if step:
            if why := _tell(db, gateway, run_id, f"lead:{lead}", "set_stage", f"0:{step}", lead_id=lead, stage=step, reason=true[step][:2000]):
                return why
            occurrence = f"1:{stage}"
    return _tell(db, gateway, run_id, f"lead:{lead}", "set_stage", occurrence, lead_id=lead, stage=stage, reason=true[stage][:2000])
