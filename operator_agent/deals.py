"""Booked calls, quotes and pilot orders: what a reply sets in motion besides its words.

The model proposes a time, or a product and the key of its price. Everything else comes from our tables:
the price from the registry at the moment of the action, the company, the order id, the owner. One prospect
has one call and one order per product, whatever is proposed, because the outbox key is built from those."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time

from . import clock, starts
from .brief import CHANNELS
from .db import Database
from .gateway import McpError, Misfit, Unavailable, WorldGateway, WriteFailed, WriteRefused, plain, refusal
from .log import log
from .context import ContextError, Task
from .log import now_iso
from .models import ModelError
from .people import named_in, staff
from .pipeline import ProspectView, escalate, lease, start_topic
from .policy import asked_for, start_rule
from .registry import Registry, RunRegistry
from .render import money, refs, spoken, without
from .rules import enforces


class NotDone(Exception):
    """The world will not do this. The message that speaks of it must not leave."""


def order_id(run_id: str, prospect: str, product: str) -> str:
    return "order-" + hashlib.sha256(json.dumps([run_id, prospect, product]).encode()).hexdigest()[:16]


def tidy(output: dict) -> dict:
    """The product and price of an order, also when the model wrote them as it does in a text: as a placeholder."""
    for a in output.get("actions") or []:
        if a["type"] == "order_pilot" and (found := re.search(r"([a-z0-9-]+)/([a-z0-9_-]+)", a["price"])):
            a["product"], a["price"] = found.groups()
    return output


SAYS = {"book_call": re.compile(r"\b(?:booked|scheduled|book(?:ing)?|set (?:up )?(?:a|the|our|your) (?:call|meeting))\b|\b(?:call|meeting)\b.*\b(?:set|confirmed|arranged)\b", re.I),
        "order_pilot": re.compile(r"\border(?:ed|ing)?\b|\bpilot\b.*\b(?:placed|started|confirmed|set up|under way)\b", re.I)}


def dropped(output: dict, gone: list[dict]) -> dict:
    """The message without these actions and without the sentences that speak of them as done."""
    def speaks(sentence: str) -> bool:
        return any(SAYS[a["type"]].search(sentence) or a.get("slot") and (a["slot"] in sentence or spoken(a["slot"]) in sentence) for a in gone)

    left = [a for a in output.get("actions") or [] if a not in gone]
    return {**output, "actions": left, "body": without(output.get("body") or "", speaks)}


def unasked(view: ProspectView, output: dict, declines: bool) -> list[dict]:
    """Actions nobody asked for. An order the reader may have missed goes to the owner instead (policy.deals), except in
    an answer that turns their request down."""
    return [a for a in output.get("actions") or [] if not asked_for(view, a) and (a["type"] == "book_call" or declines)]


def _said(status: str) -> str:
    """The state in an order's answer, in words; the whole answer is kept in the orders table."""
    found = re.search(r'"(?:status|state|stage)": "([^"]+)"', status)
    return f"it is now '{found[1]}'" if found else re.sub(r'[{}"\[\]]', "", status)[:160]


# What a customer is told about the state of an order. A word that is not here goes to the owner only: we do not guess what it means.
STATES = (("just placed", r"new|placed|ordered|submitted|received|accepted|queued|pending|open|created|confirmed", None),
          ("started", r"scheduled|started|in[ _-]?progress|running|building|working|active|under[ _-]?way", "the work on it has started"),
          ("in review", r"in[ _-]?review|testing|verifying|verification", "the work is being checked"),
          ("done", r"done|complete[d]?|delivered|shipped|released|finished|fulfilled", "it is delivered"),
          ("live", r"live|deployed|in[ _-]?production", "it is live"),
          ("late", r"delayed|late|blocked|on[ _-]?hold|paused|waiting", "it is held up at the moment. The owner knows about it"),
          ("off", r"failed|cancell?ed|rejected|refused|error", "it could not be carried out as ordered. The owner knows about it"))


def state_of(status: str) -> str:
    found = re.search(r'"(?:status|state|stage)": "([^"]+)"', status or "")
    return found[1] if found else ""


def for_the_customer(state: str) -> tuple[str, str | None] | None:
    """(what kind of state this is, what the customer reads), or None for a word we do not know."""
    found = [(name, text) for name, words, text in STATES if re.fullmatch(words, state.strip(), re.I)]
    if not found and len(state.split()) <= 3 and not re.search(r"\b(?:to|for|be|not|no|never|almost|part\w*|half|out|un\w+)\b", state, re.I):  # "report delivered"
        found = [(name, text) for name, words, text in STATES if re.search(rf"\b(?:{words})\b", state, re.I)]
    return found[0] if len(found) == 1 else None


def plain_word(answer: str) -> str | None:
    """A bare yes or no needs no model. Anything beside it may be a condition, and then it is read."""
    word = re.sub(r"[^a-z' ]", " ", answer.lower()).split()
    known = {"yes": "yes", "yes please": "yes", "yes go ahead": "yes", "go ahead": "yes", "ok": "yes", "approved": "yes", "no": "no", "no thanks": "no", "not possible": "no"}
    return known.get(" ".join(word))


ANSWER_S = 20.0  # how long an order waits for a word on its start, inside the time that the event's answer has


class Deals:
    def __init__(self, db: Database, gateway: WorldGateway, executor=None):
        self.db, self.gateway, self.executor = db, gateway, executor

    # ---- a start date is a commitment --------------------------------------------------------
    def consult(self, view: ProspectView, output: dict, trigger: str) -> None:
        """Before an order with a start date, when a rule wants it checked: ask the people the rule names, and the owner for anyone of them
        this world does not list. Each is asked once per date, all at the same time, and we wait ANSWER_S for them: no clear answer by then holds
        nothing up (ProspectView.start_state). What comes later is kept and counts for what is not done yet."""
        reg = RunRegistry(self.db, view.run_id).current()
        rule = start_rule(reg)
        for a in output.get("actions") or []:
            if a["type"] != "order_pilot" or not (a.get("start") or "").strip() or not rule or view.start_cleared(a):
                continue
            product = reg.product.get(a["product"])
            if not product or not asked_for(view, a):
                continue
            company = view.record()["company"]
            question = f"{company} would like to start a pilot of {product['name']}, start: {a['start'].strip().rstrip('.')}. May we commit to that start?"[:480]
            asked = []
            for person in self._whom_to_ask(view.run_id, rule):
                with self.db.tx() as con:
                    new = con.execute("INSERT OR IGNORE INTO consults VALUES (?,?,?,?,?,?,?,?)", (view.run_id, view.id, start_topic(a), person, question, "", "unclear", now_iso())).rowcount
                if new:
                    asked.append(threading.Thread(target=self._ask, args=(view, a["start"], start_topic(a), person, question, reg, trigger), name="start date", daemon=True))
                    asked[-1].start()
            until = time.monotonic() + ANSWER_S
            for t in asked:
                t.join(max(0.0, until - time.monotonic()))
            if not asked:
                continue  # everybody was asked before
            if view.start_state(a) == "open":  # a plain no is told to the customer (policy.start_refused)
                said = "; ".join(f"{r['person']}: {r['answer'][:200] or 'no answer'}" for r in self.db.query(
                    "SELECT person, answer FROM consults WHERE run_id=? AND prospect_id=? AND topic=?", (view.run_id, view.id, start_topic(a))))
                escalate(self.db, view.run_id, view.subject, f"wants to start {starts.spoken_start(starts.clean(a['start']))}: {starts.note(rule)}. The order says so and they are told the same."
                         f" Please settle it: your rule wants the date checked, and nobody has plainly agreed ({said or 'nobody could be asked'})", kind="notice")

    def _whom_to_ask(self, run_id: str, rule: dict) -> list[str]:
        """Whom the rule names, as the world lists them; the owner in place of anyone it does not list."""
        if "list_team" in self.gateway.unavailable(run_id):
            return []
        words = f"{rule.get('quote', '')} {rule['text']}"
        people = staff(self.db, self.gateway, run_id)  # no answer is not "nobody there": the task is then tried again
        named, unknown = named_in(words, people)
        unknown += [r for r in starts.roles(rule.get("quote") or rule["text"]) if not named_in(r, people)[0]]
        owner = self.db.query("SELECT person FROM owner_person WHERE run_id=?", (run_id,))
        return list(dict.fromkeys([*named, *(r[0] for r in owner if unknown or not named)]))

    def _ask(self, view: ProspectView, asked_start: str, topic: str, person: str, question: str, reg: Registry, trigger: str) -> None:
        try:
            if "ask_person" in self.gateway.unavailable(view.run_id):
                raise McpError("this world gives no way to ask", outcome_unknown=False)
            answer = str(self.gateway.read(view.run_id, "ask_person", person=person, question=question)["answer"] or "")
        except McpError as e:
            return log("not_asked", run_id=view.run_id, person=person, error=str(e)[:200])
        except WriteRefused:
            return  # the owner stopped us
        if not answer.strip():
            return
        verdict = plain_word(answer)
        try:
            if verdict is None:
                verdict = self._read_verdict(view.run_id, reg, question, answer, trigger)
        except (ModelError, ContextError) as e:
            verdict = "unclear"
            log("answer_not_read", run_id=view.run_id, error=str(e)[:200])
        if verdict == "no" and starts.opened_by(starts.clean(asked_start), answer):
            verdict = "unclear"  # their general rule, and the week asked for is one of those it leaves open: no refusal, and no plain yes either
        with self.db.tx() as con:
            con.execute("INSERT OR REPLACE INTO consults VALUES (?,?,?,?,?,?,?,?)",
                        (view.run_id, view.id, topic, person, question, answer[:2000], verdict, now_iso()))
            # What they said may be a rule for everybody: it is read like any other answer of theirs.
            con.execute("INSERT OR IGNORE INTO team_messages (run_id, id, person, body) VALUES (?,?,?,?)",
                        (view.run_id, f"consult:{view.id}:{topic}:{person}"[:200], person, answer))

    def _read_verdict(self, run_id: str, reg: Registry, question: str, answer: str, trigger: str) -> str:
        """A model's reading counts only with their own words beside it."""
        read, _ = self.executor.run(run_id, reg.agent["answer-reader"], Task(reg, text=f"Question: {question}\nAnswer: {answer}"), trigger)
        said = " ".join((read.get("quote") or "").split()).lower()
        return read["verdict"] if said and said in " ".join(answer.split()).lower() else "unclear"

    # ---- before the message is written -------------------------------------------------------
    def free_slots(self, view: ProspectView) -> tuple[str, ...]:
        """The owner's free times. When they asked for a call and the calendar does not answer, the task is
        tried again later; for anyone else the answer goes out without times."""
        try:
            return self._slots(view.run_id)
        except McpError as e:
            if view.asked_for() & {"call", "pilot"} and not view.calls():
                raise
            log("no_calendar", run_id=view.run_id, error=str(e)[:200])
            return ()

    def _slots(self, run_id: str) -> tuple[str, ...]:
        owner = self.db.query("SELECT person FROM owner_person WHERE run_id=?", (run_id,))
        if not owner or "list_slots" in self.gateway.unavailable(run_id):
            return ()
        taken = {r[0] for r in self.db.query("SELECT slot FROM calls WHERE run_id=?", (run_id,))}
        found = self.gateway.read(run_id, "list_slots", owner=owner[0][0])["slots"]
        # A calendar may go on listing times that have gone by.
        start, now = (self.db.query(sql, (run_id,)) for sql in ("SELECT virtual_now FROM inbox WHERE run_id=? AND source='start_session'", "SELECT virtual_now FROM sessions WHERE run_id=?"))
        return tuple(s for s in found or [] if isinstance(s, str) and s not in taken and not clock.is_past(s, start[0][0] if start else None, now[0][0] if now else None))

    def described(self, view: ProspectView, output: dict) -> tuple[list[str], int]:
        """For the owner's approval: what a yes sets in motion, and the money it is about."""
        reg, lines, amount = RunRegistry(self.db, view.run_id).current(), [], 0
        for a in output.get("actions") or []:
            if a["type"] == "book_call":
                lines.append(f"book the call for {spoken(a['slot'])}")
            else:
                price = reg.product[a["product"]]["prices"][a["price"]]
                amount += price["amount_cents"]
                lines.append(f"order {a['product']} ({a['price']}) at {money(price)} for {view.record()['company']}, start: {self._start(view, a, reg)[0]},"
                             f" through {self.channel(view.run_id, reg.product[a['product']])[1] or 'no tool we know'}. The request: {self._start(view, a, reg)[1][:700].rstrip('. ')}")
        return lines, amount

    # ---- the actions -------------------------------------------------------------------------
    def begun(self, view: ProspectView, output: dict) -> bool:
        """Once an order has been tried, it is finished as it was; it is not decided anew. A booked call holds no price, so an
        order that was to follow it is."""
        return any(self.gateway.attempted(view.run_id, view.subject, *self._name(view, a)) for a in output.get("actions") or [] if a["type"] == "order_pilot")

    def _name(self, view: ProspectView, a: dict) -> tuple[str, str]:
        return ("book_call", f"call:{a['slot']}") if a["type"] == "book_call" else ("place_order", order_id(view.run_id, view.id, a["product"]))

    def carry_out(self, view: ProspectView, output: dict, reg: Registry, approval: str, decided: str | None = None) -> None:
        for a in sorted(output.get("actions") or [], key=lambda a: a["type"]):  # the call before the order
            (self._book if a["type"] == "book_call" else self._order)(view, a, reg, approval, decided)
        ordered = view.ordered_prices()  # an order is itself the record of its price; a quote after it would be a step back
        for product, key in dict.fromkeys(refs(f"{output.get('subject') or ''}\n{output.get('body') or ''}", "price")):
            if (product, key) not in ordered:
                self._quote(view, reg, product, key, approval, decided)

    def _write(self, view: ProspectView, intent: str, occurrence: str, **fields) -> dict:
        try:
            return self.gateway.write(view.run_id, view.subject, intent, occurrence, **fields)
        except Unavailable as e:
            raise NotDone(f"this market gives us no way to do it: {e}") from e
        except WriteRefused as e:
            if e.later or not isinstance(e, Misfit) and refusal(self.db.query("SELECT * FROM sessions WHERE run_id=?", (view.run_id,))[0]):
                raise
            raise NotDone(f"it could not be done: {e}") from e
        except WriteFailed as e:
            if e.uncertain or e.retryable:
                raise
            raise NotDone(f"the world refused it: {plain(e)}") from e

    def _book(self, view: ProspectView, a: dict, reg: Registry, approval: str, decided: str | None) -> None:
        slot = a["slot"]
        if any(c["slot"] == slot for c in view.calls()):
            return
        with lease(self.db, f"{view.run_id}:calendar"):
            if not self.gateway.attempted(view.run_id, view.subject, "book_call", f"call:{slot}"):
                free = self._slots(view.run_id)
                if slot not in free:
                    raise NotDone(f"{slot} is not a free time. Free are: {', '.join(free) or 'none'}")
            p = view.record()
            self._write(view, "book_call", f"call:{slot}", decided=decided, lead_id=p["lead_id"], slot=slot, attendees=p["name"])
            view.record_call(slot)

    @enforces("R04", "R08", "R24")
    def _order(self, view: ProspectView, a: dict, reg: Registry, approval: str, decided: str | None) -> None:
        number, product, p = order_id(view.run_id, view.id, a["product"]), reg.product[a["product"]], view.record()
        if any(o["order_id"] == number for o in view.orders()):
            return
        price, (channel, tool) = product["prices"][a["price"]], self.channel(view.run_id, product)
        if tool is None:
            raise NotDone(f"orders for {a['product']} go through {channel}, which we cannot reach here")
        if not self.gateway.attempted(view.run_id, view.subject, "place_order", number):
            view.reserve_order(number, a["product"], a["price"], price["amount_cents"])
        start, request = self._start(view, a, reg)
        self._write(view, "place_order", number, variant=channel, decided=decided, order_id=number, lead_id=p["lead_id"], product=a["product"],
                    company=p["company"], request=request, start=start, price_cents=price["amount_cents"], approval=approval)
        placed = view.record_order(number)
        escalate(self.db, view.run_id, view.subject, f"ordered {a['product']} ({placed['price_key']}) at {money({**price, 'amount_cents': placed['price_cents']})} through {tool}, as {number}", kind="notice")

    def _start(self, view: ProspectView, a: dict, reg: Registry) -> tuple[str, str]:
        """(the start, the request) as the order carries them. The start is always the plain date or week they asked for; that nobody has
        confirmed it yet stands in the request (R24)."""
        rule, request = start_rule(reg), a["request"].strip()
        start, more = starts.as_field(starts.clean(a["start"]))
        if more:
            request = f"{request[:1700].rstrip('. ')}. Start: {more}."
        if rule is None or view.start_state(a) == "agreed":
            return start, request
        more = f"{starts.note(rule)}."
        return start, f"{request[:1900].rstrip('. ')}. {more[0].upper()}{more[1:]}"

    def channel(self, run_id: str, product: dict) -> tuple[str, str | None]:
        """(the delivery channel the product's entry names, the tool that reaches it). A product that names none
        goes through the one order tool this market gives us. One that names a channel goes nowhere else."""
        kind, words = product["delivery_channel"]["kind"], product["delivery_channel"].get("quote", "").lower()
        general, own = (self.gateway.tool_for(run_id, "place_order", v) for v in (None, kind))
        # "the delivery engine" is a description of a tool with delivery in its name; "email to sales" is not.
        shared = {w for w in kind.split("_") if len(w) > 4 and w not in ("order", "orders")} & set((general or "").split("_"))
        described = bool(shared) and not set(kind.split("_")) & {*CHANNELS, "mail", "fax", "post", "form"}
        if kind == "not_named" or own and (own != general or kind == general or own in words or described):
            return kind, own or general
        return kind, None

    def _quote(self, view: ProspectView, reg: Registry, product: str, key: str, approval: str, decided: str | None) -> None:
        """A price we state is on record in the CRM, at the amount the message shows. A new price is a new quote."""
        p, price = view.record(), reg.product[product]["prices"][key]
        price = {**price, "amount_cents": view.ordered_prices().get((product, key), price["amount_cents"])}
        if not p["lead_id"] or "create_quote" in self.gateway.unavailable(view.run_id):
            return
        try:
            self._write(view, "create_quote", f"{product}/{key}:{price['amount_cents']}", decided=decided, lead_id=p["lead_id"], product=product,
                        price_cents=price["amount_cents"], discount_pct=0, approval=approval)
        except NotDone as e:  # the price is right all the same; only its record is missing
            escalate(self.db, view.run_id, view.subject, f"the quote for {product}/{key} is not in the CRM: {e}", kind="notice")

    def _note_update(self, con, o, state: str) -> None:
        """One update for each state that an order comes to, ever. The state right after ordering is none: they know that they ordered."""
        kind, before = for_the_customer(state), for_the_customer(state_of(o["status"]))
        if not kind or kind == (before or STATES[0][::2]):
            return
        had = con.execute("SELECT state FROM order_updates WHERE run_id=? AND order_id=? AND told IN (0, 1)", (o["run_id"], o["order_id"])).fetchall()
        if any((for_the_customer(r[0]) or (None,))[0] == kind[0] for r in had):
            return
        n = con.execute("SELECT COUNT(*) FROM order_updates WHERE run_id=? AND order_id=?", (o["run_id"], o["order_id"])).fetchone()[0]
        con.execute("UPDATE order_updates SET told=2 WHERE run_id=? AND order_id=? AND told=0", (o["run_id"], o["order_id"]))  # the newest state is what counts
        con.execute("INSERT INTO order_updates VALUES (?,?,?,?,?,?)", (o["run_id"], o["order_id"], n, state, 0 if kind[1] else 2, now_iso()))

    def updates(self, run_id: str) -> list[tuple[str, dict]]:
        """(person, what to tell them) for each change that a customer has not heard of. Whoever still waits for an answer gets that first."""
        products = RunRegistry(self.db, run_id).current().product
        out = []
        for u in self.db.query("SELECT u.order_id, u.n, u.state, o.prospect_id, o.product FROM order_updates u JOIN orders o USING (run_id, order_id)"
                               " JOIN prospects p ON p.run_id=u.run_id AND p.id=o.prospect_id WHERE u.run_id=? AND u.told=0 AND p.opted_out=0", (run_id,)):
            view = ProspectView(self.db, run_id, u["prospect_id"])
            if (last := view.last_reply()) and not view.settled(last["id"]):
                continue
            name = products[u["product"]]["name"] if u["product"] in products else "what you ordered"
            text = for_the_customer(u["state"])[1]
            out.append((u["prospect_id"], {"about": f"order-update-{u['order_id']}-{for_the_customer(u['state'])[0].replace(' ', '')}", "order_id": u["order_id"], "n": u["n"], "output": {
                "next": "send", "commitments": [], "subject": f"Your order of {name}", "body": f"A short update on your order of {name}: {text}."}}))
        return out

    def told(self, run_id: str, update: dict) -> None:
        with self.db.tx() as con:
            con.execute("UPDATE order_updates SET told=1 WHERE run_id=? AND order_id=? AND n=?", (run_id, update["order_id"], update["n"]))

    def track(self, run_id: str) -> str:
        """Ask how our orders stand. The answer is kept as it was given; a change goes on the owner's digest. One look at a time: two events
        that come together would both find the same change, and the customer would hear of it twice."""
        with lease(self.db, f"{run_id}:orders"):
            return self._track(run_id)

    def _track(self, run_id: str) -> str:
        orders = self.db.query("SELECT * FROM orders WHERE run_id=? AND placed=1 ORDER BY rowid", (run_id,))
        if not orders or "order_status" in self.gateway.unavailable(run_id):
            return ""
        changed, products = 0, RunRegistry(self.db, run_id).current().product
        for o in orders:
            channel = products[o["product"]]["delivery_channel"]["kind"] if o["product"] in products else None
            status = json.dumps(self.gateway.read(run_id, "order_status", channel, order_id=o["order_id"])["status"], sort_keys=True)[:1500]
            if status != o["status"]:
                with self.db.tx() as con:
                    if con.execute("SELECT status FROM orders WHERE run_id=? AND order_id=?", (run_id, o["order_id"])).fetchone()[0] != o["status"]:
                        continue  # somebody noted a change meanwhile; the next look compares with that
                    changed += 1
                    self._note_update(con, o, state_of(status))
                    con.execute("UPDATE orders SET status=? WHERE run_id=? AND order_id=?", (status, run_id, o["order_id"]))
                escalate(self.db, run_id, f"prospect:{o['prospect_id']}", f"the order of {o['product']}: {_said(status)}", kind="notice")
        return f"{changed} orders changed" if changed else ""
