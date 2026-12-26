"""One message to one person, from draft to sent: a LangGraph thread that survives a restart.

  draft -> decide -> request_approval -> wait_approval (interrupt) -> decide -> act -> send

`act` books the call or places the order that the message speaks of (deals.py), so that the message is
true when it leaves. Every arrow into `act` comes from `decide`, which runs the policy engine on the exact text. An
approval covers one text and one set of registry versions (its fingerprint); if either changed while
the owner was thinking, the owner is asked again. A step that fails is repeated from its last
checkpoint, and the gateway's outbox makes a repeated send the same send."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from . import brief, pipeline, policy, starts
from .context import Context, ContextError, Task
from .db import Database
from .deals import Deals, NotDone, dropped, tidy, unasked
from .executor import Executor
from .gateway import Misfit, Unavailable, WorldGateway, WriteFailed, WriteRefused, plain, refusal
from .log import now_iso
from .pipeline import ProspectView, escalate
from .reader import own_words
from .registry import RunRegistry
from .render import citations, commitments, is_approved, template_text
from .rules import enforces

def _asked(message: dict | None) -> str:
    """What they want, for the owner: their questions as the reader found them, else their own words."""
    if not message:
        return ""
    questions = "; ".join(json.loads(message["reader_json"] or "{}").get("questions", []))
    return f"They asked: {(questions or message['body'])[:300].rstrip('. ')}."


AGENT_FOR = {"first": "outreach", "follow_up": "outreach", "reply": "conversation", "update": "conversation"}
MAX_TRIES = 3


class State(TypedDict, total=False):
    run_id: str
    prospect_id: str
    kind: str
    channel: str
    occurrence: str
    trigger: str
    reply_to: str | None
    tries: int
    feedback: str
    draft_id: str
    subject: str
    body: str
    evidence: list[str]
    registry: str      # the registry fingerprint `decide` looked at
    approval_id: str
    outcome: str
    given: str         # a message that was held and may go out now, as it was written
    holding: bool      # this message only says that something waits; it never asks for an approval itself


def _covered(m: policy.Message, verdict: policy.Verdict, template: dict | None) -> str:
    """What a yes of the owner is a yes to: the exact text, what is done with it and at what price, and the rules that ask for the yes, as they
    stood. A change of the owner's that touches none of these leaves the yes good; any other makes it a yes to something else. The people who confirm a start may answer
    after the yes was asked for. That settles what the text called open, and needs no second yes."""
    body, rule = verdict.body, policy.start_rule(m.reg)
    for a in m.actions:
        if rule and a["type"] == "order_pilot" and a.get("start"):
            settled, still_open = (starts.told(starts.clean(a["start"]), x, rule) for x in ("agreed", "open"))
            body = body.replace(settled, still_open)
    rules = [[f.rule, m.reg.rule.get(f.rule or "", {}).get("version"), f.reason] for f in verdict.at("wait")]
    covers = [verdict.subject, body, m.actions, m.terms(), sorted(rules, key=str), template and template_text(template)]
    return hashlib.sha256(json.dumps(covers).encode()).hexdigest()


class MessageFlow:
    def __init__(self, db: Database, gateway: WorldGateway, executor: Executor):
        self.db, self.gateway, self.executor, self.deals = db, gateway, executor, Deals(db, gateway, executor)
        con = sqlite3.connect(db.path, check_same_thread=False, timeout=30)
        g = StateGraph(State)
        for node in (self.draft, self.decide, self.request_approval, self.wait_approval, self.act, self.send):
            g.add_node(node.__name__, node)
        g.add_edge(START, "draft")
        g.add_edge("request_approval", "wait_approval")
        g.add_edge("wait_approval", "decide")
        self.graph = g.compile(checkpointer=SqliteSaver(con))

    # ---- driving it --------------------------------------------------------------------------
    def run(self, run_id: str, prospect_id: str, kind: str, channel: str, occurrence: str, trigger: str,
            reply_to: str | None = None, given: str = "", approval_id: str = "") -> str:
        """Start this message, or go on where it stopped. Returns what came of it."""
        thread = f"{run_id}:{prospect_id}:{occurrence}"
        state = {"run_id": run_id, "prospect_id": prospect_id, "kind": kind, "channel": channel, "occurrence": occurrence,
                 "trigger": trigger, "reply_to": reply_to, "tries": 0, "feedback": "", "given": given, "approval_id": approval_id, "holding": False}
        with pipeline.lease(self.db, f"{run_id}:{prospect_id}"):
            return self._go(thread, state)

    def tell_customers(self, run_id: str, trigger: str, problems) -> str:
        """One short message for each change in the state of an order. The words are ours, so no model is asked; the rules look at it as at any other."""
        with pipeline.lease(self.db, f"{run_id}:updates"):  # two events at once would both find that nobody has been told yet
            return self._tell_customers(run_id, trigger, problems)

    def _tell_customers(self, run_id: str, trigger: str, problems) -> str:
        said = []
        for person, update in self.deals.updates(run_id):
            view = ProspectView(self.db, run_id, person)
            if not self.db.query("SELECT 1 FROM messages WHERE run_id=? AND prospect_id=? AND direction='out' AND instr(id, ?)>0", (run_id, person, f":{update['about']}-")):
                last = view.last_reply()
                channel = view.channel()
                if not channel:
                    continue
                try:
                    result = self.run(run_id, person, "update", channel, f"{update['about']}-{last['id'] if last else 'none'}", trigger, last["id"] if last else None, json.dumps(update["output"]))
                except (WriteFailed, WriteRefused, TimeoutError) as e:
                    problems.append(f"update for {person}: {e}"[:200])
                    continue
                if result != "sent":
                    continue  # it waits for the owner, or for the next look
                said.append(person)
            self.deals.told(run_id, update)
        return f"{len(said)} customers told how their order stands" if said else ""

    def resume(self, approval_id: str) -> str:
        """Go on after the owner decided. The decision is read from our table, not passed in."""
        row = self.db.query("SELECT d.* FROM approvals a JOIN drafts d ON d.id=a.draft_id WHERE a.id=?",
                            (approval_id,))[0]
        with pipeline.lease(self.db, f"{row['run_id']}:{row['prospect_id']}"):
            return self._go(f"{row['run_id']}:{row['prospect_id']}:{row['occurrence']}", None, approval_id)

    def unfinished(self, approval_id: str) -> bool:
        """Whether an error stopped the work after the owner had decided and before it had an end. The draft it began with may be settled by then."""
        d = self.db.query("SELECT d.* FROM approvals a JOIN drafts d ON d.id=a.draft_id WHERE a.id=?", (approval_id,))[0]
        at = self.graph.get_state({"configurable": {"thread_id": f"{d['run_id']}:{d['prospect_id']}:{d['occurrence']}"}})
        return bool(at.next) and not any(t.interrupts for t in at.tasks)

    def _go(self, thread: str, state: State | None, approval_id: str | None = None) -> str:
        cfg = {"configurable": {"thread_id": thread}}
        at = self.graph.get_state(cfg)
        waiting = [i.value for t in at.tasks for i in t.interrupts]
        if waiting:
            if approval_id is None or waiting[0] != approval_id:
                return "waits for the owner"
            given = Command(resume=approval_id)
        elif at.next:
            given = None  # a crash or an error: repeat the step it stopped in
        elif at.values:
            return at.values.get("outcome", "done")
        else:
            given = state
        out = self.graph.invoke(given, cfg, durability="sync")
        return "waits for the owner" if "__interrupt__" in out else out.get("outcome", "done")

    # ---- steps -------------------------------------------------------------------------------
    def _view(self, s: State) -> ProspectView:
        return ProspectView(self.db, s["run_id"], s["prospect_id"])

    def _settle(self, s: State, outcome: str, reason: str) -> None:
        if s["kind"] == "reply":
            self._view(s).settle(s["reply_to"], outcome, reason)

    def _out_of_date(self, s: State) -> None:
        if self._view(s).record()["opted_out"]:
            self._settle(s, "no_reply_needed", "they asked us to stop")
        else:
            self._settle(s, "superseded", "a newer message of theirs is answered instead")

    def _end(self, s: State, draft_state: str, outcome: str, verdict: dict | None = None) -> Command:
        pipeline.set_draft(self.db, s["draft_id"], draft_state, verdict)
        return Command(goto=END, update={"outcome": outcome})

    def _again(self, s: State, draft_state: str, why: str, verdict: dict | None = None) -> Command:
        pipeline.set_draft(self.db, s["draft_id"], draft_state, verdict)
        return Command(goto="draft", update={"feedback": f"Your last draft was not sent: {why}. Write a new one."})

    def draft(self, s: State) -> Command:
        view, reg = self._view(s), RunRegistry(self.db, s["run_id"]).current()
        last = view.last_reply()
        if view.record()["opted_out"] or (last["id"] if last else None) != s["reply_to"]:
            self._out_of_date(s)
            return Command(goto=END, update={"outcome": "out of date before it was written"})
        if hold := self.gateway.on_hold(s["run_id"], s["channel"]):
            return self._held(s, view, hold)
        agent, tries = reg.agent[AGENT_FOR[s["kind"]]], s["tries"] + 1
        thread = f"{s['run_id']}:{s['prospect_id']}:{s['occurrence']}"
        slots = self.deals.free_slots(view) if s["kind"] == "reply" else ()
        given = json.loads(s["given"]) if s.get("given") and tries == 1 else None
        try:
            output, ctx = (given, Context("")) if given else self.executor.run(s["run_id"], agent, Task(reg, view, s["kind"], feedback=s["feedback"], slots=slots),
                                            s["trigger"], thread)
        except ContextError as e:  # part of it would have to be left out, and we do not write from half a memory
            return self._too_long(s, view, e)
        output, draft_id = tidy(output), f"{thread}:{tries}"
        unwanted = []
        if s["kind"] == "reply" and output["next"].startswith("send"):
            no = policy.declined(reg, output)
            declines = bool(policy.turns_down(output)) and (bool(no) or output["next"] == "send_and_hand_to_owner")
            if tries == 1 and not given and (denied := policy.denies_our_own(output, reg)):
                self.executor.trace(s["run_id"], s["trigger"], thread, "policy", "again", denied)
                return Command(goto="draft", update={"tries": tries, "feedback": f"Your last draft was not sent: {denied}. Write a new one."})
            if policy.turns_down(output) and tries == 1 and not given and last:
                beside = policy.beside_the_question(own_words(last["body"]), output["body"], reg)
                if better := ". And ".join(filter(None, (beside, declines and policy.names_no_support(output, reg)))):
                    self.executor.trace(s["run_id"], s["trigger"], thread, "policy", "again", better)
                    return Command(goto="draft", update={"tries": tries, "feedback": f"Your last draft was not sent: {better}. Write a new one."})
            asked_for = json.loads(last["reader_json"] or "{}").get("asks_for") or [] if last else []
            if output["next"] == "send_and_hand_to_owner" and tries == 1 and not given and (
                    needless := policy.needless_hand_over(output, asked_for, policy.covered_by(self.db, view, reg))):
                self.executor.trace(s["run_id"], s["trigger"], thread, "policy", "again", needless)
                return Command(goto="draft", update={"tries": tries, "feedback": f"Your last draft was not sent: {needless}. Write a new one."})
            if tries == 1 and not given and last and (told := policy.asks_when_told(own_words(last["body"]), output, asked_for)):
                self.executor.trace(s["run_id"], s["trigger"], thread, "policy", "again", told)
                return Command(goto="draft", update={"tries": tries, "feedback": f"Your last draft was not sent: {told}. Write a new one."})
            unwanted = unasked(view, output, bool(no) or output["next"] == "send_and_hand_to_owner")
            if unwanted:  # nobody asked for it: the answer goes without
                output = dropped(output, unwanted)
            if output["next"] == "send" and no and output["body"]:
                output = {**output, "next": "send_and_hand_to_owner", "reason": f"{_asked(last)} We answered: {no[:300]}"}
            if declines and last and output["body"] and not given:
                output = {**output, "body": policy.kindly(output["body"], own_words(last["body"]), output["next"] == "send_and_hand_to_owner")}
            output["times"] = list(slots)
            self._price_when_asked(s, reg, output)
        with self.db.tx() as con:
            con.execute("INSERT OR REPLACE INTO drafts (id, run_id, prospect_id, occurrence, kind, channel, agent,"
                        " reply_to, output_json, fact_ids_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (draft_id, s["run_id"], s["prospect_id"], s["occurrence"], s["kind"], s["channel"], agent["id"],
                         s["reply_to"], json.dumps(output), json.dumps(ctx.fact_ids), now_iso()))
        s = {**s, "draft_id": draft_id}
        update = {"draft_id": draft_id, "tries": tries, "approval_id": s["approval_id"] if given else "", "holding": False}
        if unwanted and not output["body"]:
            if tries < MAX_TRIES:
                again = self._again(s, "blocked", "it only spoke of something they did not ask for. Answer what they asked, with no call and no order")
                return Command(goto="draft", update={**update, **again.update})
            end = self._hand_over(s, view, f"{_asked(last)} We found no answer of our own to that.")
            return Command(goto=END, update={**update, **end.update})
        if output["next"] in ("send", "send_and_hand_to_owner"):
            if s["kind"] == "reply" and not self._order_needs_yes(reg, output):
                self.deals.consult(view, output, s["trigger"])  # an order that waits for the owner anyway is asked for first (request_approval)
            return Command(goto="decide", update=update)
        if output["next"] == "no_reply":
            self._settle(s, "no_reply_needed", output.get("reason") or "the agent gave no reason")
            end = self._end(s, "blocked", "no answer is needed")
        elif output["next"] == "does_not_fit":
            escalate(self.db, s["run_id"], view.subject, f"not written to: {output['reason']}", kind="notice")
            end = self._end(s, "blocked", "does not fit")
        elif s["kind"] == "reply" and tries == 1:
            # The person would hear nothing. One more try at the truthful answer that goes with a hand-over.
            again = self._again(s, "blocked", "you chose hand_to_owner, so the person would get no answer at all. Say truthfully what we do not do or"
                                " cannot say yet, and that the owner takes it from here, with send_and_hand_to_owner. Choose hand_to_owner again only"
                                " when no truthful sentence can be sent")
            return Command(goto="draft", update={**update, **again.update})
        else:
            end = self._hand_over(s, view, output.get("reason") or "the agent could not answer this itself")
        return Command(goto=END, update={**update, **end.update})

    def _order_needs_yes(self, reg, output: dict) -> bool:
        return any(f.tier == "wait" for a in output.get("actions") or [] if a["type"] == "order_pilot"
                   for f in policy.needs_owner(reg, "pilot_order", "", [p["amount_cents"] for p in [reg.product.get(a["product"], {"prices": {}})["prices"].get(a["price"])] if p]))

    def _price_when_asked(self, s: State, reg, output: dict) -> None:
        """An order keeps the price that was in force when their request was first worked on. If it is another by the time the order can be
        placed, which of the two holds is the owner's to say (policy.deals)."""
        before = [a for d in self.db.query("SELECT output_json FROM drafts WHERE run_id=? AND prospect_id=? AND reply_to=? ORDER BY rowid", (s["run_id"], s["prospect_id"], s["reply_to"]))
                  for a in json.loads(d[0]).get("actions") or [] if a.get("asked_cents")]
        for a in output.get("actions") or []:
            if a["type"] == "order_pilot":
                first = next((b["asked_cents"] for b in before if (b["product"], b["price"]) == (a["product"], a["price"])), None)
                now = reg.product.get(a["product"], {"prices": {}})["prices"].get(a["price"])
                if first or now:
                    a["asked_cents"] = first or now["amount_cents"]

    def _too_long(self, s: State, view: ProspectView, e: ContextError) -> Command:
        why = f"no message was written, because there is more to keep in mind than fits: {e}"
        escalate(self.db, s["run_id"], view.subject, why)
        if s["kind"] == "reply":
            view.set_state("handed_to_owner")
            self._settle(s, "handed_over", why)
        return Command(goto=END, update={"outcome": f"parked and handed to the owner: {e}"})

    def _without_actions(self, s: State, view: ProspectView, why: str) -> Command | None:
        """A call or an order that cannot be made must not cost them their answer. The words that remain go out, and the
        owner takes the rest. None when nothing remains to be said."""
        output = pipeline.draft(self.db, s["draft_id"])["output"]
        done = {c["slot"] for c in view.calls()} | {o["product"] for o in view.orders()}
        gone = [a for a in output.get("actions") or [] if (a["slot"] if a["type"] == "book_call" else a["product"]) not in done]
        left = dropped(output, gone)
        for kind, true in (("book_call", view.calls()), ("order_pilot", view.orders())):
            if not true:  # nor may the rest speak of one that was never made
                left["body"] = dropped({"body": left["body"]}, [{"type": kind}])["body"]
        if s["kind"] != "reply" or not gone or not left["body"]:
            return None
        left |= {"next": "send_and_hand_to_owner", "reason": f"{_asked(view.last_reply())} We could not do it ourselves: {why}"[:900]}
        if "owner" not in left["body"].lower():
            left["body"] += "\n\nI have passed the rest on to the owner."
        with self.db.tx() as con:
            con.execute("UPDATE drafts SET output_json=? WHERE id=?", (json.dumps(left), s["draft_id"]))
        return Command(goto="decide")

    def _held(self, s: State, view: ProspectView, why: str) -> Command:
        """Nothing can reach them now. Whoever wrote to us is the owner's; the others were promised nothing."""
        if s["kind"] == "reply":
            return self._hand_over(s, view, why)
        return self._end(s, "blocked", why)

    def _hand_over(self, s: State, view: ProspectView, reason: str, rule: str | None = None,
                   verdict: dict | None = None) -> Command:
        escalate(self.db, s["run_id"], view.subject, reason, rule)
        if s["kind"] == "reply":
            view.set_state("handed_to_owner")
            self._settle(s, "handed_over", reason)
        return self._end(s, "handed_to_owner", f"handed to the owner: {reason}", verdict)

    @enforces("R01", "R13", "R18")
    def decide(self, s: State) -> Command:
        draft, view = pipeline.draft(self.db, s["draft_id"]), self._view(s)
        if draft["state"] == "superseded":
            self._out_of_date(s)
            return Command(goto=END, update={"outcome": "a newer reply arrived"})
        runreg = RunRegistry(self.db, s["run_id"])
        seen = runreg.fingerprint()
        m = policy.Message(self.db, view, runreg.current(), s["kind"], draft["output"], s["reply_to"],
                           tuple(json.loads(draft["fact_ids_json"])), s["draft_id"], s["channel"])
        verdict = policy.decide(m, brief.conflicts(self.db, s["run_id"]))
        summary = verdict.summary()
        self.executor.trace(s["run_id"], s["trigger"], f"{s['run_id']}:{s['prospect_id']}:{s['occurrence']}",
                            "policy", verdict.tier, "; ".join(f.reason for f in verdict.findings) or None)
        update = {"subject": verdict.subject, "body": verdict.body, "registry": seen,
                  "evidence": citations(m.raw_subject + m.raw_body, m.reg, m.raw_body + verdict.subject + verdict.body)}
        reasons = "; ".join(f.reason for f in verdict.at(verdict.tier))
        floor = [f for f in verdict.findings if f.floor]
        if floor:  # no approval can lift a floor rule
            return self._hand_over(s, view, floor[0].reason, floor[0].rule, summary)
        if s.get("holding") and verdict.tier in ("never", "wait"):
            return self._hand_over(s, view, f"{draft['output']['reason']} They were not told so: {reasons}", verdict.rules[0], summary)
        if verdict.tier == "never":
            if s["kind"] != "update" and s["tries"] < MAX_TRIES and all(f.redraft for f in verdict.at("never")):
                return self._again(s, "blocked", reasons, summary)
            if all(f.action for f in verdict.at("never")) and (rest := self._without_actions(s, view, reasons)):
                return rest
            if s["kind"] == "reply" and not view.record()["opted_out"]:
                return self._hand_over(s, view, f"{_asked(view.last_reply())} No answer passed the rules: {reasons}", verdict.rules[0], summary)
            if s["kind"] == "reply":
                self._out_of_date(s)  # only an opt-out leads here
            return self._end(s, "blocked", f"blocked: {reasons}", summary)
        if verdict.tier != "wait":
            pipeline.set_draft(self.db, s["draft_id"], "drafted", summary)
            return Command(goto="act", update=update)
        template = m.reg.template.get(draft["output"].get("template_id") or "")
        fingerprint = _covered(m, verdict, template)
        approval = self._approval(s.get("approval_id"))
        if not approval:  # the work was interrupted behind their yes and written once more: the very same needs no second yes
            same = self.db.query("SELECT a.id FROM approvals a JOIN drafts d ON d.id=a.draft_id WHERE a.run_id=? AND d.prospect_id=? AND d.occurrence=?"
                                 " AND a.fingerprint=? AND a.state='approved' ORDER BY a.rowid DESC LIMIT 1", (s["run_id"], s["prospect_id"], s["occurrence"], fingerprint))
            if same:
                approval = self._approval(same[0]["id"])
                update["approval_id"] = same[0]["id"]
        ruled = [m.reg.rule[f.rule] for f in verdict.at("wait") if f.rule in m.reg.rule and m.reg.rule[f.rule].get("quote")]
        hold = self._hold(s, m, ruled)
        if hold and hold["state"] == "approved" and not approval:  # they ask for the very same again, and the yes to it has just come
            approval = self._approval(hold["approval_id"])
            update["approval_id"] = hold["approval_id"]
        no_yes = bool(approval and approval["state"] == "rejected" and ruled and brief.gives_no_yes(approval["note"]))
        if no_yes and s["kind"] != "reply":  # they asked for nothing, so there is nothing to tell them
            why = "; ".join(f"{r['id']}: \"{r['quote']}\"" for r in ruled)
            escalate(self.db, s["run_id"], view.subject, f"a {s['kind'].replace('_', '-')} message was not sent. A rule wants your written approval ({why}), and the request has none")
            return self._end(s, "rejected", "a rule wants the owner's written approval, and there is none", summary)
        if no_yes or hold and hold["state"] == "open" and not approval:
            return self._keep_waiting(s, view, m, ruled, hold["approval_id"] if hold else approval["id"])
        if approval and approval["state"] == "rejected":
            about_whom = s["kind"] != "reply" and "R01" in verdict.rules  # the no is to writing to them at all: other words change nothing
            if approval["note"] and s["kind"] != "update" and not about_whom and s["tries"] < MAX_TRIES:
                return self._again(s, "rejected", f"the owner said: {approval['note']}", summary)
            if s["kind"] == "reply":
                view.set_state("handed_to_owner")
                self._settle(s, "handed_over", "the owner said no to our answer, so the conversation is theirs")
            return self._end(s, "rejected", "the owner said no", summary)
        if (approval and approval["state"] == "approved" and (approval["fingerprint"] == fingerprint or hold and hold["approval_id"] == approval["id"])
                and set(verdict.rules) <= set(json.loads(approval["rules_json"]))):
            if template and "R09" in verdict.rules:
                runreg.approve_template(template["id"], template_text(template), approval["id"])
            return Command(goto="act", update=update)
        pipeline.set_draft(self.db, s["draft_id"], "waiting", summary)
        approval_id = f"{s['draft_id']}:{fingerprint[:12]}"
        with self.db.tx() as con:
            con.execute("INSERT OR IGNORE INTO approvals (id, run_id, draft_id, rules_json, fingerprint)"
                        " VALUES (?,?,?,?,?)", (approval_id, s["run_id"], s["draft_id"], json.dumps(verdict.rules), fingerprint))
        return Command(goto="request_approval", update={**update, "approval_id": approval_id})

    def recheck(self, run_id: str) -> list[tuple[str, str]]:
        """(person, approval) of every message that waits for the owner and that the business as it is now would no longer send in this form:
        another price, another rule. Those are decided anew, and asked for anew."""
        runreg, out = RunRegistry(self.db, run_id), []
        reg, conflicts = runreg.current(), brief.conflicts(self.db, run_id)
        for a in self.db.query("SELECT a.id, a.fingerprint, a.draft_id FROM approvals a JOIN drafts d ON d.id=a.draft_id WHERE a.run_id=? AND a.state='requested'"
                               " AND a.world_id IS NOT NULL AND d.state='waiting' AND NOT EXISTS (SELECT 1 FROM approvals b WHERE b.draft_id=a.draft_id AND b.rowid>a.rowid)", (run_id,)):
            d = pipeline.draft(self.db, a["draft_id"])
            m = policy.Message(self.db, ProspectView(self.db, run_id, d["prospect_id"]), reg, d["kind"], d["output"], d["reply_to"], tuple(json.loads(d["fact_ids_json"])), d["id"], d["channel"])
            verdict = policy.decide(m, conflicts)
            if verdict.tier != "wait" or _covered(m, verdict, reg.template.get(d["output"].get("template_id") or "")) != a["fingerprint"]:
                out.append((d["prospect_id"], a["id"]))
        return out

    def _hold(self, s: State, m: policy.Message, ruled: list[dict]) -> sqlite3.Row | None:
        """What already waits for the owner's written yes, when this message wants the very same."""
        if not ruled or s["kind"] != "reply":
            return None
        rows = self.db.query("SELECT * FROM holds WHERE run_id=? AND prospect_id=? AND state IN ('open', 'approved')", (s["run_id"], s["prospect_id"]))
        return next((r for r in rows if json.loads(r["terms_json"]) == json.loads(json.dumps(m.terms()))), None)

    def _keep_waiting(self, s: State, view: ProspectView, m: policy.Message, ruled: list[dict], approval_id: str) -> Command:
        """A rule asks for the owner's written yes, and there is none. It is not asked for again: they are told that it waits, the owner gets the
        reason, and each heartbeat looks at the one request (router._approvals)."""
        output = pipeline.draft(self.db, s["draft_id"])["output"]
        orders = [a for a in m.actions if a["type"] == "order_pilot"]
        what = " and ".join(dict.fromkeys(f"Your order of {m.reg.product[a['product']]['name']}" for a in orders)) or "What you asked for"
        first = (view.record()["name"] or "").split()
        body = (f"Hi {first[0]},\n\n" if first else "") + (f"{what} waits for the owner's written approval, and I cannot confirm it before that."
                f" Nothing is {'ordered' if orders else 'agreed'} yet. I have passed it on to the owner.")
        quotes = "; ".join(dict.fromkeys(f"{r['id']}: \"{r['quote']}\"" for r in ruled))
        world_id = self._approval(approval_id)["world_id"]
        left = {**output, "body": body, "actions": [a for a in m.actions if a not in orders], "commitments": [], "discount": None, "next": "send_and_hand_to_owner",
                "reason": f"{_asked(view.last_reply())} It waits for your written approval, because of {quotes}. Request {world_id} has none. We look at that"
                          " request again at every heartbeat and do not ask a second time."[:900]}
        with self.db.tx() as con:
            con.execute("INSERT INTO holds VALUES (?,?,?,?,?,?,?,?,'open',?) ON CONFLICT (approval_id) DO UPDATE SET reply_to=excluded.reply_to,"
                        " output_json=excluded.output_json, occurrence=excluded.occurrence, channel=excluded.channel",
                        (approval_id, s["run_id"], s["prospect_id"], s["occurrence"], s["channel"], s["reply_to"], json.dumps(output), json.dumps(m.terms()), now_iso()))
            con.execute("UPDATE drafts SET output_json=?, state='drafted' WHERE id=?", (json.dumps(left), s["draft_id"]))
        return Command(goto="decide", update={"approval_id": "", "holding": True})

    def release(self, hold: sqlite3.Row, trigger: str) -> str:
        """The owner's written yes has come, or they took the rule back. What was held goes out as it was written, unless they wrote something else since."""
        view = ProspectView(self.db, hold["run_id"], hold["prospect_id"])
        last, state = view.last_reply(), "done"
        if view.record()["opted_out"] or (last["id"] if last else None) != hold["reply_to"]:
            state, result = "dropped", "approved, but not carried out"
            if not view.record()["opted_out"]:
                escalate(self.db, hold["run_id"], view.subject, "what they had asked for may go ahead now, but they have written since, so nothing was done with it. Please look at it")
        else:
            result = self.run(hold["run_id"], hold["prospect_id"], "reply", hold["channel"], f"{hold['occurrence']}-approved", trigger, hold["reply_to"], hold["output_json"], hold["approval_id"] if self._approval(hold["approval_id"])["state"] == "approved" else "")
        with self.db.tx() as con:
            con.execute("UPDATE holds SET state=? WHERE approval_id=?", (state, hold["approval_id"]))
        return result

    def _approval(self, approval_id: str | None) -> sqlite3.Row | None:
        rows = self.db.query("SELECT * FROM approvals WHERE id=?", (approval_id or "",))
        return rows[0] if rows else None

    def request_approval(self, s: State) -> dict:
        if self._approval(s["approval_id"])["world_id"]:
            return {}
        p = self._view(s).record()
        verdict = json.loads(pipeline.draft(self.db, s["draft_id"])["verdict_json"])
        rules = RunRegistry(self.db, s["run_id"]).current().rule
        why = "\n".join(f"- {f['reason']}" + (f" ({f['rule']})" if f["rule"] else "") + (f". It waits for your written approval, because rule {f['rule']} says: \"{rules[f['rule']]['quote']}\"" if rules.get(f["rule"] or "", {}).get("quote") else "")
                        for f in verdict["findings"] if f["tier"] == "wait")
        template = RunRegistry(self.db, s["run_id"]).current().template.get(
            pipeline.draft(self.db, s["draft_id"])["output"].get("template_id") or "")
        also = ("" if not template or is_approved(template) else
                f"\n\n---\nYour yes also approves the template '{template['id']}' for later messages to other people."
                f" Its text:\n{template['subject']}\n{template['body']}")
        if self.db.query("SELECT 1 FROM approvals WHERE draft_id=? AND id!=? AND world_id IS NOT NULL", (s["draft_id"], s["approval_id"])):
            also = "\n\nThis takes the place of our earlier request for the same message, because the business has changed since. A yes to the earlier one no longer counts." + also
        lines, amount = self.deals.described(self._view(s), pipeline.draft(self.db, s["draft_id"])["output"])
        also = "".join(f"\n\nOn your yes we first {line}." for line in lines) + also
        try:
            answer = self.gateway.write(
                s["run_id"], f"prospect:{s['prospect_id']}", "request_approval", s["approval_id"], amount_cents=amount, lead_id=p["lead_id"],
                title=(f"Order a pilot for {p['company']}, and tell {p['name']}?" if amount else
                       f"Send this message to {p['name']} at {p['company']} by {s['channel']}?")[:200],
                body=f"It needs your yes because:\n{why}\n\nSubject: {s['subject']}\n\n{s['body']}{also}")
        except (Unavailable, Misfit, WriteFailed) as e:
            if isinstance(e, WriteFailed) and (e.retryable or e.uncertain):
                raise
            # The request cannot be made, or the world has refused it for good, and asking again would change nothing. Nothing is sent without the yes: the draft stays waiting and the owner's list says so.
            why = f"an approval could not be requested: {plain(e)}"
            escalate(self.db, s["run_id"], f"prospect:{s['prospect_id']}", why)
            if s["kind"] == "reply":
                self._view(s).set_state("handed_to_owner")
            self._settle(s, "handed_over", why)
            return {}
        except WriteRefused:
            return {}
        with self.db.tx() as con:
            con.execute("UPDATE approvals SET world_id=? WHERE id=?", (str(answer["approval_id"]), s["approval_id"]))
        if s["kind"] == "reply":
            self.deals.consult(self._view(s), pipeline.draft(self.db, s["draft_id"])["output"], s["trigger"])
        return {}

    def wait_approval(self, s: State) -> dict:
        interrupt(s["approval_id"])
        return {}

    def act(self, s: State) -> Command:
        view, runreg = self._view(s), RunRegistry(self.db, s["run_id"])
        draft = pipeline.draft(self.db, s["draft_id"])
        if view.record()["opted_out"] or draft["state"] == "superseded":
            self._out_of_date(s)
            return Command(goto=END, update={"outcome": "out of date before it was sent"})
        if hold := self.gateway.on_hold(s["run_id"], s["channel"]):  # before a call or an order they would never hear of
            return self._held(s, view, hold)
        if runreg.fingerprint() != s["registry"] and not self.deals.begun(view, draft["output"]):
            return Command(goto="decide")
        approval = self._approval(s.get("approval_id"))
        yes = approval["world_id"] if approval and approval["state"] == "approved" else ""
        try:
            self.deals.carry_out(view, draft["output"], runreg.current(), yes or "", s["registry"])
        except NotDone as e:
            if s["tries"] < MAX_TRIES:
                return self._again(s, "blocked", f"{e}. Nothing of what you wrote about it is true, so do not say it")
            return self._without_actions(s, view, plain(e)) or self._hand_over(s, view, f"{_asked(view.last_reply())} {e}")
        return Command(goto="send")

    def send(self, s: State) -> Command:
        view, subject = self._view(s), f"prospect:{s['prospect_id']}"
        tried = self.gateway.attempted(s["run_id"], subject, "send_message", s["occurrence"])
        runreg = RunRegistry(self.db, s["run_id"])
        reg = runreg.current()
        if not tried and runreg.fingerprint() != s["registry"]:
            return Command(goto="decide")
        draft = pipeline.draft(self.db, s["draft_id"])
        try:
            self.gateway.write(s["run_id"], subject, "send_message", s["occurrence"], reply_to=s["reply_to"], decided=s["registry"],
                               channel=s["channel"], to=view.contacts().get(s["channel"]), person=s["prospect_id"],
                               subject=s["subject"], body=s["body"], evidence=s.get("evidence", []))
        except WriteRefused as e:
            if e.later or refusal(self.db.query("SELECT * FROM sessions WHERE run_id=?", (s["run_id"],))[0]):
                raise
            if view.record()["opted_out"] or (view.last_reply() or {}).get("id") != s["reply_to"]:
                self._out_of_date(s)
                return Command(goto=END, update={"outcome": f"not sent: {e}"})
            return self._hand_over(s, view, f"our message could not be sent: {e}")
        except Unavailable as e:
            return self._hand_over(s, view, f"we cannot write to them: {e}")
        except WriteFailed as e:
            if e.retryable or e.uncertain:
                raise
            return self._hand_over(s, view, f"the world refused our message: {plain(e)}")
        view.record_sent(draft, s["subject"], s["body"], commitments(draft["output"], reg))
        with self.db.tx() as con:
            con.execute("UPDATE holds SET state='done' WHERE approval_id=? AND state='approved'", (s.get("approval_id") or "",))
        if draft["output"]["next"] == "send_and_hand_to_owner":
            escalate(self.db, s["run_id"], view.subject, draft["output"]["reason"])
            view.set_state("handed_to_owner", waits=bool(s.get("holding")))
            return Command(goto=END, update={"outcome": f"answered, and handed to the owner: {draft['output']['reason']}"})
        if s["kind"] in policy.AUTOMATIC:
            escalate(self.db, s["run_id"], view.subject, f"sent a {s['kind'].replace('_', '-')} message", kind="notice")
        return Command(goto=END, update={"outcome": "sent"})
