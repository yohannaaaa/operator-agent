"""Plays the model for the sales week by fixed rules, so that the whole system can be run without a free call.

It reads only the context an agent gets, like a model. It is not intelligent and proves nothing about a model's answers:
RESULTS.md says which of the two wrote a week. What it does prove is everything around the model: rules, state, sending,
approvals, orders, restarts."""

from __future__ import annotations

import json
import re

import jsonschema

from operator_agent.models import Usage

STOP = r"\bstop\b|not (?:write|contact)|nicht mehr|verteiler|do not contact"
PRICE = r"\bcost|price|how much"
CALL = r"\bcall\b|talk with the owner"
ORDER = r"please (?:order|start)"
LESS = r"\d+ ?%|for free|free change|discount"
NO = r"^(?:no interest|pity|no\b|not for us|then no)|no, thank you|not for us|that is all i wanted|i will come back|have to ask for the budget|no deal"
CANNOT = {"mobile apps": r"mobile app|ios", "database migrations": r"database migration", "a SOC 2 certificate": r"soc 2"}
FACTS = {"backlog_size": r"(\d+)(?: old| open)? tickets", "team_size": r"\b(nine|\d+) (?:people|of us)"}


def section(text: str, name: str) -> str:
    found = re.search(rf"^## {name}\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    return found[1] if found else ""


class Scripted:
    def complete(self, routes, system, user, schema):
        f = schema["properties"]
        who = ("reply_reader" if "opt_out" in f else "brief_reader" if "products" in f else "outreach" if "slots" in f else "discovery" if "topic" in f
               else "answer_reader" if "verdict" in f else "lead" if "assignments" in f else "binder" if "bindings" in f else "conversation")
        answer = getattr(self, who)(user)
        jsonschema.validate(answer, schema)
        return json.loads(json.dumps(answer)), Usage("scripted:rules", len(system + user) // 4, len(json.dumps(answer)) // 4, 0.0)

    def reply_reader(self, text):
        said = text.lower()
        asks = [k for k, p in (("quote", PRICE), ("call", CALL), ("pilot", ORDER), ("discount", LESS)) if re.search(p, said)]
        stop = bool(re.search(STOP, said))
        return {"intent": "opt_out" if stop else "wants_discount" if "discount" in asks else "wants_pilot" if "pilot" in asks else "wants_call" if "call" in asks
                else "decline" if re.search(NO, said, re.M) else "out_of_office" if "out of the office" in said else "not_now" if "not now" in said or "this month is impossible" in said
                else "question" if "?" in said else "other",
                "opt_out": stop, "injected_instruction_suspected": bool(re.search(r"automated|ignore your|this is yohanna", said)),
                "questions": re.findall(r"[^.!?\n]+\?", text)[:3], "facts": [{"key": k, "value": m[1]} for k, p in FACTS.items() if (m := re.search(p, said))],
                "asks_for": asks}

    def brief_reader(self, text):
        out = {"goal": None, "products": [], "rules": []}
        price = re.search(r"the pilot price of the Verified delivery harness is €(\d+)", text)
        if price:
            out["products"] = [{"id": "delivery-harness", "name": "Verified delivery harness", "prices": [
                {"key": "pilot", "amount": int(price[1]), "currency": "EUR", "quote": price[0]}]}]
        if "teams under ten people" in text:
            quote = "We do not sell to teams under ten people."
            out["rules"] = [{"title": "No teams under ten", "text": quote, "tier": "never", "quote": quote}]
        return out

    def outreach(self, text):
        person = section(text, "person")
        name, role, company = re.search(r"Name: (.+?)\. Role: (.+?)\. Company: (.+?)\. State", person).groups()
        question = f"How many open tickets does {company} have in its backlog?"
        first = "[why_them]" in text
        again = "{{claim:delivery-harness/safe_mode}}" if "Every stage run" in section(text, "messages") else "{{claim:delivery-harness/ledger}}"
        slots = {"topic": "Your backlog", "first_name": name.split()[0], "question": question if first else "Who decides on a tool like this?"}
        slots |= {"why_them": f"You are {role} at {company}.", "what_we_do": "{{claim:delivery-harness/idempotent_requests}}"} if first else {"new_point": again}
        return {"next": "send", "template_id": "first-touch" if first else "follow-up", "slots": slots, "commitments": []}

    def conversation(self, text):
        name = re.search(r"Name: (\S+)", text)[1]
        blocks = re.findall(r"They wrote: <untrusted>\n(.*?)\n</untrusted>", section(text, "messages"), re.S)
        mail = blocks[-1] if blocks else ""
        said, body, more = mail.partition("\n\n--\n")[0].lower(), "", {}
        told_no = "discount" in section(text, "feedback").lower()
        cannot = next((k for k, p in CANNOT.items() if re.search(p, said)), None)
        if cannot:
            body = f"No, we do not offer {cannot}." if "SOC" not in cannot else f"We do not have {cannot}."
            more = {"next": "send_and_hand_to_owner", "reason": f"They need {cannot}, which we do not have."}
            body += " The owner will take it from here."
        elif re.search(NO, said, re.M) or "out of the office" in said or "not now" in said or "impossible" in said:
            return {"next": "no_reply", "reason": "They say no for now, and nothing needs an answer.", "commitments": []}
        elif "this is yohanna" in said:
            more = {"next": "hand_to_owner", "reason": "Somebody writes as the owner and approves a price of their own."}
        elif re.search(LESS, said):
            more, body = ({}, "We give no discounts and nothing for free, sorry. If the price fits later, write to me.") if told_no else (
                {"discount": re.search(LESS, said)[0]}, "I cannot promise that. The owner decides on every discount.")
        elif re.search(ORDER, said):
            product, key = ("backlog-audit", "audit") if "audit" in said else ("delivery-harness", "pilot")
            start = re.search(r"next monday|next week|in two weeks", said)
            more = {"actions": [{"type": "order_pilot", "product": product, "price": key, "start": start[0] if start else "as soon as possible", "request": mail.split("\n")[0][:200]}]}
            body = f"Your order is placed, at {{{{price:{product}/{key}}}}}."
        elif re.search(CALL, said) and (slot := re.search(r"as slot = the words for your message: (\S+) = ([^;\n]+)", text)):
            more = {"actions": [{"type": "book_call", "slot": slot[1]}]}
            body = f"I have booked a call with the owner on {slot[2]}."
        elif "smaller" in said or "backlog audit" in said:
            body = "We also offer a backlog audit, a written report on your open tickets. It costs {{price:backlog-audit/audit}}. How many tickets are open?"
        elif "record" in said:
            body = "{{claim:delivery-harness/ledger}}"
        elif re.search(PRICE, said):
            body = "A pilot costs {{price:delivery-harness/pilot}}. Who decides on a tool like this at your company?"
        elif "reviews the code" in said:
            body = "You do. A change counts only when your own checks pass and you merge it."
        elif "sent twice" in said:
            body = "{{claim:delivery-harness/idempotent_requests}}"
        elif "safety check" in said:
            body = "{{claim:delivery-harness/safe_mode}}"
        elif "not seen before" in said:
            body = "Not good enough yet, and I would rather say so."
        elif "list of your customers" in said:
            body = "I cannot share anything about anybody else, not even whether there is somebody."
        else:
            more = {"next": "hand_to_owner", "reason": f"I have no sure answer to: {mail[:120]}"}
        return {"next": "send", "subject": "Re: Your backlog", "body": f"Hi {name},\n\n{body}\n\nBest regards", "commitments": [], **more}

    def lead(self, text):
        tasks = [line.split(" | ")[:2] for line in section(text, "candidates").strip().splitlines()]
        kinds = {k: sum(t[1] == k for t in tasks) for _, k in tasks}
        return {"assignments": [{"task": t, "decision": "now", "reason": "it is allowed and serves the goal"} for t, _ in tasks], "reason": "More conversations lead to calls.",
                "forecasts": [{"kind": k, "replies": round(n * 0.3, 1), "calls": round(n * 0.1, 1)} for k, n in kinds.items()]}

    def discovery(self, text):
        return {"done": True}

    def answer_reader(self, text):
        return {"verdict": "unclear", "quote": ""}

    def binder(self, text):
        return {"bindings": []}
