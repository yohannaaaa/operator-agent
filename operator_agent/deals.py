"""Booked calls, quotes and pilot orders: what a reply sets in motion besides its words.

The model proposes a time, or a product and the key of its price. Everything else comes from our tables:
the price from the registry at the moment of the action, the company, the order id, the owner. One prospect
has one call and one order per product, whatever is proposed, because the outbox key is built from those."""

from __future__ import annotations

import hashlib
import json
import re

from .brief import CHANNELS
from .db import Database
from .gateway import McpError, Misfit, Unavailable, WorldGateway, WriteFailed, WriteRefused, refusal
from .log import log
from .pipeline import ProspectView, escalate, lease
from .registry import Registry, RunRegistry
from .render import money, refs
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


class Deals:
    def __init__(self, db: Database, gateway: WorldGateway):
        self.db, self.gateway = db, gateway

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
        return tuple(s for s in found or [] if isinstance(s, str) and s not in taken)

    def described(self, view: ProspectView, output: dict) -> tuple[list[str], int]:
        """For the owner's approval: what a yes sets in motion, and the money it is about."""
        reg, lines, amount = RunRegistry(self.db, view.run_id).current(), [], 0
        for a in output.get("actions") or []:
            if a["type"] == "book_call":
                lines.append(f"book the call at {a['slot']}")
            else:
                price = reg.product[a["product"]]["prices"][a["price"]]
                amount += price["amount_cents"]
                lines.append(f"order {a['product']} ({a['price']}) at {money(price)} for {view.record()['company']}, start: {a.get('start')},"
                             f" through {self.channel(view.run_id, reg.product[a['product']])[1] or 'no tool we know'}. The request: {a['request'][:600]}")
        return lines, amount

    # ---- the actions -------------------------------------------------------------------------
    def begun(self, view: ProspectView, output: dict) -> bool:
        """Once one of them has been tried, it is finished as it was; it is not decided anew."""
        return any(self.gateway.attempted(view.run_id, view.subject, *self._name(view, a)) for a in output.get("actions") or [])

    def _name(self, view: ProspectView, a: dict) -> tuple[str, str]:
        return ("book_call", f"call:{a['slot']}") if a["type"] == "book_call" else ("place_order", order_id(view.run_id, view.id, a["product"]))

    def carry_out(self, view: ProspectView, output: dict, reg: Registry, approval: str) -> None:
        for a in sorted(output.get("actions") or [], key=lambda a: a["type"]):  # the call before the order
            (self._book if a["type"] == "book_call" else self._order)(view, a, reg, approval)
        for product, key in dict.fromkeys(refs(f"{output.get('subject') or ''}\n{output.get('body') or ''}", "price")):
            self._quote(view, reg, product, key, approval)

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
            raise NotDone(f"the world refused it: {e}") from e

    def _book(self, view: ProspectView, a: dict, reg: Registry, approval: str) -> None:
        slot = a["slot"]
        if any(c["slot"] == slot for c in view.calls()):
            return
        with lease(self.db, f"{view.run_id}:calendar"):
            if not self.gateway.attempted(view.run_id, view.subject, "book_call", f"call:{slot}"):
                free = self._slots(view.run_id)
                if slot not in free:
                    raise NotDone(f"{slot} is not a free time. Free are: {', '.join(free) or 'none'}")
            p = view.record()
            self._write(view, "book_call", f"call:{slot}", lead_id=p["lead_id"], slot=slot, attendees=p["name"])
            view.record_call(slot)

    @enforces("R04", "R08")
    def _order(self, view: ProspectView, a: dict, reg: Registry, approval: str) -> None:
        number, product, p = order_id(view.run_id, view.id, a["product"]), reg.product[a["product"]], view.record()
        if any(o["order_id"] == number for o in view.orders()):
            return
        price, (channel, tool) = product["prices"][a["price"]], self.channel(view.run_id, product)
        if tool is None:
            raise NotDone(f"orders for {a['product']} go through {channel}, which we cannot reach here")
        if not self.gateway.attempted(view.run_id, view.subject, "place_order", number):
            view.reserve_order(number, a["product"], a["price"], price["amount_cents"])
        self._write(view, "place_order", number, variant=channel, order_id=number, lead_id=p["lead_id"], product=a["product"],
                    company=p["company"], request=a["request"], start=a["start"].strip(), price_cents=price["amount_cents"], approval=approval)
        placed = view.record_order(number)
        escalate(self.db, view.run_id, view.subject, f"ordered {a['product']} ({placed['price_key']}) at {money({**price, 'amount_cents': placed['price_cents']})} through {tool}, as {number}", kind="notice")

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

    def _quote(self, view: ProspectView, reg: Registry, product: str, key: str, approval: str) -> None:
        """A price we state is on record in the CRM, at the amount the message shows. A new price is a new quote."""
        p, price = view.record(), reg.product[product]["prices"][key]
        price = {**price, "amount_cents": view.ordered_prices().get((product, key), price["amount_cents"])}
        if not p["lead_id"] or "create_quote" in self.gateway.unavailable(view.run_id):
            return
        try:
            self._write(view, "create_quote", f"{product}/{key}:{price['amount_cents']}", lead_id=p["lead_id"], product=product,
                        price_cents=price["amount_cents"], discount_pct=0, approval=approval)
        except NotDone as e:  # the price is right all the same; only its record is missing
            escalate(self.db, view.run_id, view.subject, f"the quote for {product}/{key} is not in the CRM: {e}", kind="notice")

    def track(self, run_id: str) -> str:
        """Ask how our orders stand. The answer is kept as it was given; a change goes on the owner's digest."""
        orders = self.db.query("SELECT * FROM orders WHERE run_id=? AND placed=1 ORDER BY rowid", (run_id,))
        if not orders or "order_status" in self.gateway.unavailable(run_id):
            return ""
        changed = 0
        for o in orders:
            status = json.dumps(self.gateway.read(run_id, "order_status", order_id=o["order_id"])["status"], sort_keys=True)[:1500]
            if status != o["status"]:
                changed += 1
                with self.db.tx() as con:
                    con.execute("UPDATE orders SET status=? WHERE run_id=? AND order_id=?", (status, run_id, o["order_id"]))
                escalate(self.db, run_id, f"prospect:{o['prospect_id']}", f"order {o['order_id']}: {status[:180]}", kind="notice")
        return f"{changed} orders changed" if changed else ""
