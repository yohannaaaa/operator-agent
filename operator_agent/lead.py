"""The lead: what happens next, and whether the goal is in reach.

It plans and does nothing else. Code counts the pipeline, works out which first messages and follow-ups the rules allow
now, and gives each a name. The lead agent puts that work in order, may hold a task back for one round, and says what
it expects to come of it. Code checks its answer: a task nobody offered it does not exist, and one that it forgets is
done last. The specialists then act as before, through the policy and the gateway, and read the plan from the database.
Without an answer of the model all work is done in the order of the pipeline.

What is expected is written down before the work starts and scored in virtual time afterwards. Whether the goal is at
risk is worked out from the figures, and the owner is told so in figures."""

from __future__ import annotations

import json
import math
import re
from datetime import timedelta

from . import clock, pipeline
from .context import ContextError, Task
from .db import Database
from .executor import Executor
from .log import log, now_iso
from .models import ModelError
from .registry import Registry, RunRegistry

# What a goal can be measured by. The first of these words in the measure, else in the goal's text, decides.
MEASURES = (("calls", "calls booked", r"calls?|meetings?|demos?|appointments?"),
            ("orders", "pilots ordered", r"orders?|ordered|pilots?|sales?|deals?|sold|customers?|contracts?"),
            ("replies", "people who answered", r"repl(?:y|ies)|answers?|responses?|conversations?"))
NUMBERS = {w: n for n, w in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)}
PERIOD = re.compile(r"(\d+|" + "|".join(NUMBERS) + r")[\s-]*(day|week|month)s?\b", re.I)
START = {"first": (0.15, 0.05), "follow_up": (0.10, 0.03)}  # replies and calls a message; only until there are figures of our own
EXTRA_STEP, EXTRA_MOST = 2, 4  # days that a follow-up waits longer than R03 asks, one step a wrong forecast
ENOUGH = 5  # people written to, before our own figures bound a forecast


def _number(word: str) -> int:
    return int(word) if word.isdigit() else NUMBERS[word.lower()]


def target_of(goal: dict) -> dict:
    """{what, words, target, days}, as far as the goal says so. `what` is None when we cannot count it."""
    measure = re.sub(r"_", " ", goal["measure"])
    out = {"what": None, "words": None, "target": goal.get("target"), "days": goal.get("period_days")}
    for text in (measure, goal["text"]):
        found = [(m.start(), what, words) for what, words, pattern in MEASURES if (m := re.search(rf"\b(?:{pattern})\b", text, re.I))]
        if found:
            _, out["what"], out["words"] = min(found)
            break
    if out["what"] and out["target"] is None:
        pattern = next(p for w, _, p in MEASURES if w == out["what"])
        for text in (measure, goal["text"]):  # "3 qualified calls": the number before the thing, with at most two words between
            if m := re.search(rf"\b(\d+|{'|'.join(NUMBERS)})\s+(?:[a-z-]+\s+){{0,2}}?(?:{pattern})\b", text, re.I):
                out["target"] = _number(m[1])
                break
    if out["days"] is None:
        for text in (measure, goal["text"]):
            if m := PERIOD.search(text):
                out["days"] = _number(m[1]) * {"day": 1, "week": 7, "month": 30}[m[2].lower()]
                break
    return out


class Lead:
    def __init__(self, db: Database, executor: Executor):
        self.db, self.executor = db, executor

    # ---- the figures ---------------------------------------------------------------------------
    def counts(self, run_id: str) -> dict[str, int]:
        one = lambda sql: self.db.query(sql, (run_id,))[0][0]  # noqa: E731
        states = {r[0]: r[1] for r in self.db.query("SELECT state, COUNT(*) FROM prospects WHERE run_id=? GROUP BY state", (run_id,))}
        return {**states, "calls": one("SELECT COUNT(*) FROM calls WHERE run_id=?"),
                "orders": one("SELECT COUNT(DISTINCT prospect_id) FROM orders WHERE run_id=? AND placed=1"),
                "replies": one("SELECT COUNT(DISTINCT prospect_id) FROM messages WHERE run_id=? AND direction='in'"),
                "waiting for the owner": one("SELECT COUNT(*) FROM drafts WHERE run_id=? AND state='waiting'"),
                "promises open": one("SELECT COUNT(*) FROM commitments WHERE run_id=? AND state='open'")}

    def goal_state(self, run_id: str, reg: Registry, open_tasks: int = 0) -> dict:
        """How far the goal is, and `risk`: why it is not in reach as things stand, or None."""
        goal = target_of(next(iter(reg.owner.values()))["goal"])
        counts, now = self.counts(run_id), pipeline.virtual_now(self.db, run_id)
        first = self.db.query("SELECT virtual_now FROM inbox WHERE run_id=? AND virtual_now IS NOT NULL ORDER BY virtual_now LIMIT 1", (run_id,))
        days = max(0.0, clock.days_between(first[0][0], now)) if first else 0.0
        out = {**goal, "done": counts.get(goal["what"]) if goal["what"] else None, "days_gone": round(days, 1), "counts": counts, "risk": None}
        if out["done"] is None or not out["target"] or out["done"] >= out["target"]:
            return out
        still = counts.get("in_conversation", 0) + counts.get("contacted", 0) + counts.get("new", 0) + (counts.get("call_booked", 0) if goal["what"] == "orders" else 0)
        missing, left = out["target"] - out["done"], out["days"] - days if out["days"] else None
        if left is not None and left <= 0:
            out["risk"] = "the time is up"
        elif still < missing:
            out["risk"] = f"{missing} more are needed, and only {still} people are still open to it"
        elif left is not None and days >= out["days"] / 2 and out["done"] / out["target"] < days / out["days"]:
            out["risk"] = f"{days:.0f} of {out['days']} days are gone"
        return out

    # ---- the plan ------------------------------------------------------------------------------
    def plan(self, run_id: str, trigger: str, tasks: list[dict]) -> list[str]:
        """The ids of the tasks to do now, in order. tasks: [{id, kind, person, channel}]. The same trigger keeps its plan."""
        stored = self.db.query("SELECT task FROM assignments WHERE run_id=? AND trigger=? AND decision='now' ORDER BY rank", (run_id, trigger))
        if self.db.query("SELECT 1 FROM plans WHERE run_id=? AND trigger=?", (run_id, trigger)):
            offered = {t["id"] for t in tasks}
            planned = {r[0] for r in self.db.query("SELECT task FROM assignments WHERE run_id=? AND trigger=?", (run_id, trigger))}
            return [r[0] for r in stored if r[0] in offered] + [t["id"] for t in tasks if t["id"] not in planned]
        reg = RunRegistry(self.db, run_id).current()
        state = self.goal_state(run_id, reg)
        answer, made_by = self._asked(run_id, trigger, reg, state, tasks) if len(tasks) > 1 else (None, "default")  # one task needs no order
        said = {a["task"]: a for a in reversed((answer or {}).get("assignments", []))}
        order = [a["task"] for a in (answer or {}).get("assignments", [])]
        held_before = {r[0] for r in self.db.query("SELECT task FROM assignments WHERE run_id=? AND decision='hold'", (run_id,))}
        rows = []
        for t in sorted(tasks, key=lambda t: order.index(t["id"]) if t["id"] in order else len(order)):
            a = said.get(t["id"], {})
            hold = a.get("decision") == "hold" and t["id"] not in held_before  # once: nobody is put off for good
            rows.append((run_id, trigger, t["id"], t["person"], "outreach", "hold" if hold else "now", len(rows),
                         str(a.get("reason") or "in the order of the pipeline")[:300]))
        if invented := set(said) - {t["id"] for t in tasks}:
            log("lead_invented", run_id=run_id, tasks=sorted(map(str, invented))[:10])
        now = pipeline.virtual_now(self.db, run_id)
        with self.db.tx() as con:
            con.execute("INSERT OR IGNORE INTO plans VALUES (?,?,?,?,?,?,?)", (run_id, trigger, made_by, json.dumps(state), int(bool(state["risk"])),
                                                                              str((answer or {}).get("reason") or "all that is allowed")[:500], now))
            con.executemany("INSERT OR IGNORE INTO assignments VALUES (?,?,?,?,?,?,?,?)", rows)
        go = [r[2] for r in rows if r[5] == "now"]
        self._forecast(run_id, trigger, reg, [t for t in tasks if t["id"] in go], (answer or {}).get("forecasts") or [], made_by, now)
        if tasks:
            log("planned", run_id=run_id, trigger=trigger, made_by=made_by, now=go, held=[r[2] for r in rows if r[5] == "hold"])
        return go

    def _asked(self, run_id: str, trigger: str, reg: Registry, state: dict, tasks: list[dict]) -> tuple[dict | None, str]:
        goal = [f"{state['done']} of {state['target'] or 'an open number of'} {state['words']}, day {state['days_gone']:g} of {state['days'] or 'an open period'}"
                if state["what"] else "The measure of this goal is not one we can count."] + ([f"At risk: {state['risk']}"] if state["risk"] else [])
        lines = []
        for t in tasks:
            view = pipeline.ProspectView(self.db, run_id, t["person"])
            p, known = view.record(), view.attributes()
            lines.append(f"{t['id']} | {t['kind']} | {p.get('role') or 'role unknown'}, {p['company']} | {t['channel']} | "
                         + (", ".join(f"{k}: {v}"[:60] for k, v in list(known.items())[:4] if not k.startswith("contact.")) or "nothing more known"))
        try:
            answer, _ = self.executor.run(run_id, reg.agent["lead"], Task(reg, lines={
                "work.goal_state": goal, "work.pipeline_counts": [", ".join(f"{k}: {v}" for k, v in state["counts"].items())],
                "work.candidates": lines, "work.forecasts": self._past(run_id)}), trigger)
            return answer, "lead"
        except (ModelError, ContextError, KeyError) as e:
            log("lead_not_asked", run_id=run_id, error=str(e)[:200])
            return None, "default"

    # ---- what we expected, and what came of it ---------------------------------------------------
    def _rates(self, run_id: str, kind: str) -> tuple[int, int, int]:
        """(people written to, how many answered, how many booked a call) in the forecasts scored so far."""
        rows = self.db.query("SELECT people_json, replies, calls FROM forecasts WHERE run_id=? AND kind=? AND scored_at IS NOT NULL", (run_id, kind))
        return sum(len(self._written(run_id, kind, json.loads(r[0]))) for r in rows), sum(r[1] for r in rows), sum(r[2] for r in rows)

    def _written(self, run_id: str, kind: str, people: list[str]) -> dict[str, str]:
        """person -> when our message of this kind went out, for those who got one."""
        sent = {r[0]: r[1] for r in self.db.query("SELECT prospect_id, MAX(virtual_at) FROM messages WHERE run_id=? AND direction='out' AND kind=? GROUP BY prospect_id", (run_id, kind))}
        return {p: sent[p] for p in people if p in sent}

    def _forecast(self, run_id: str, trigger: str, reg: Registry, tasks: list[dict], said: list[dict], made_by: str, now: str) -> None:
        """Before the work starts. Who already stands in an open forecast is not counted twice."""
        wait = next((r["params"]["min_days_between"] for r in reg.rule.values() if r["id"] == "R03" and "min_days_between" in r.get("params", {})), 3)
        for kind in START:
            open_ = {p for r in self.db.query("SELECT people_json FROM forecasts WHERE run_id=? AND kind=? AND scored_at IS NULL", (run_id, kind)) for p in json.loads(r[0])}
            people = [t["person"] for t in tasks if t["kind"] == kind and t["person"] not in open_]
            if not people:
                continue
            n, (written, replied, booked) = len(people), self._rates(run_id, kind)
            f = next((f for f in said if f.get("kind") == kind), None)
            rate = (replied / written, booked / written) if written >= ENOUGH else START[kind]
            by, values = ("lead", (f["replies"], f["calls"])) if f and made_by == "lead" else ("default", (n * rate[0], n * rate[1]))
            values = [min(max(float(v), 0.0), float(n)) for v in values]
            if written >= ENOUGH:  # our own figures bound a hope: at most twice what came of the messages so far
                values = [min(v, 2 * n * r + 1) for v, r in zip(values, rate)]
            due = (clock.parse(now) + timedelta(days=wait)).isoformat().replace("+00:00", "Z")
            with self.db.tx() as con:
                con.execute("INSERT OR IGNORE INTO forecasts (run_id, trigger, kind, people_json, expected_replies, expected_calls, made_by, made_at, due_at)"
                            " VALUES (?,?,?,?,?,?,?,?,?)", (run_id, trigger, kind, json.dumps(people), round(values[0], 2), round(values[1], 2), by, now, due))
            log("forecast", run_id=run_id, kind=kind, people=n, replies=round(values[0], 2), calls=round(values[1], 2), by=by, due=due)

    def score(self, run_id: str) -> int:
        """Compare each forecast that is due with what happened. One whose messages have not gone out yet waits."""
        now, scored = pipeline.virtual_now(self.db, run_id), 0
        for f in self.db.query("SELECT * FROM forecasts WHERE run_id=? AND scored_at IS NULL", (run_id,)):
            people = json.loads(f["people_json"])
            sent = self._written(run_id, f["kind"], people)
            days = clock.days_between(f["made_at"], f["due_at"])
            if clock.days_between(f["due_at"], now) < 0 or not sent or any(clock.days_between(at, now) < days for at in sent.values()):
                continue
            answered = {p for p, at in sent.items() for m in self.db.query(
                "SELECT virtual_at FROM messages WHERE run_id=? AND prospect_id=? AND direction='in'", (run_id, p)) if clock.days_between(at, m[0]) >= 0}
            calls = len(answered & {r[0] for r in self.db.query("SELECT prospect_id FROM calls WHERE run_id=?", (run_id,))})
            share = len(sent) / len(people)  # those who got no message say nothing about the forecast
            wrong = abs(f["expected_replies"] * share - len(answered)) > max(1.0, len(sent) / 4)
            change = (f"expected {f['expected_replies'] * share:.1f} replies and {len(answered)} of {len(sent)} answered. From {ENOUGH} people on, the next forecast is held to these figures"
                      if wrong else None)
            with self.db.tx() as con:
                con.execute("UPDATE forecasts SET replies=?, calls=?, scored_at=?, change=? WHERE run_id=? AND trigger=? AND kind=?",
                            (len(answered), calls, now, change, run_id, f["trigger"], f["kind"]))
            if wrong:
                self._adapt(run_id, f, len(answered) - f["expected_replies"] * share, change.split(". From")[0], now)
            log("forecast_scored", run_id=run_id, kind=f["kind"], expected=f["expected_replies"], replies=len(answered), calls=calls, sent=len(sent), change=change)
            scored += 1
        return scored

    # ---- what we do differently -------------------------------------------------------------------
    def answered(self, run_id: str) -> dict[tuple[str, str], tuple[int, int]]:
        """(channel, kind of message) -> (sent, answered), for first messages and follow-ups whose time to be answered is over, or that were answered."""
        now, out, wait = pipeline.virtual_now(self.db, run_id), {}, self._least_days(run_id)
        for m in self.db.query("SELECT channel, kind, virtual_at, (SELECT n.direction FROM messages n WHERE n.run_id=m.run_id AND n.prospect_id=m.prospect_id AND n.seq>m.seq"
                               " ORDER BY n.seq LIMIT 1) AS next FROM messages m WHERE run_id=? AND direction='out' AND kind IN ('first', 'follow_up')", (run_id,)):
            if m["next"] or clock.days_between(m["virtual_at"], now) >= wait:
                sent, got = out.get((m["channel"], m["kind"]), (0, 0))
                out[m["channel"], m["kind"]] = (sent + 1, got + (m["next"] == "in"))
        return out

    def _least_days(self, run_id: str) -> float:
        return RunRegistry(self.db, run_id).current().rule.get("R03", {}).get("params", {}).get("min_days_between", 3)

    def _learned(self, run_id: str, what: str):
        rows = self.db.query("SELECT after FROM adaptations WHERE run_id=? AND what=? ORDER BY seq DESC LIMIT 1", (run_id, what))
        return json.loads(rows[0][0]) if rows else None

    def channel_order(self, run_id: str, allowed: list[str]) -> list[str]:
        """The allowed channels, the one that brings answers first. It only puts them in order: none is added and none is taken away."""
        learned = self._learned(run_id, "channel_order") or []
        return sorted(allowed, key=lambda c: learned.index(c) if c in learned else len(learned))

    def extra_days(self, run_id: str) -> int:
        """How much longer than the rule asks a follow-up waits. Never less than none, so R03 always holds."""
        return min(max(int(self._learned(run_id, "extra_days") or 0), 0), EXTRA_MOST)

    def waited(self, view, run_id: str) -> bool:
        """On top of what the rules ask (policy.may_follow_up): have the extra days gone by as well?"""
        extra = self.extra_days(run_id)
        ours = [m for m in view.messages() if m["direction"] == "out"]
        return not extra or not ours or clock.days_between(ours[-1]["virtual_at"], view.now) >= self._least_days(run_id) + extra

    def _adapt(self, run_id: str, f, by: float, because: str, now: str) -> None:
        """A wrong forecast changes the order of the channels for first messages, or how long a follow-up waits. Nothing else can be changed from here."""
        counts = self.answered(run_id)
        if f["kind"] == "first":
            what, params = "channel_order", RunRegistry(self.db, run_id).current().rule.get("R20", {}).get("params", {})
            before = self.channel_order(run_id, params.get("channel_order", ["email"]))
            expect = START["first"][0]

            def rate(channel):  # few messages say little, so each channel starts from what we expect of one we have not tried
                sent, got = counts.get((channel, "first"), (0, 0))
                return (got + expect * ENOUGH) / (sent + ENOUGH)
            after = sorted(before, key=lambda c: -rate(c))
        else:
            what, before = "extra_days", self.extra_days(run_id)
            after = min(before + EXTRA_STEP, EXTRA_MOST) if by < 0 else max(before - EXTRA_STEP, 0)
        if after == before:
            return
        figures = {f"{c} {k}": f"{got} of {sent}" for (c, k), (sent, got) in sorted(counts.items())}
        with self.db.tx() as con:
            con.execute("INSERT OR IGNORE INTO adaptations (run_id, trigger, kind, what, before, after, because, counts, virtual_at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (run_id, f["trigger"], f["kind"], what, json.dumps(before), json.dumps(after), because, json.dumps(figures), now))
        self.executor.trace(run_id, f["trigger"], None, "lead", "changed_plan", f"{what}: {json.dumps(before)} -> {json.dumps(after)}, because we {because}. Answered so far: {json.dumps(figures)}")
        log("plan_changed", run_id=run_id, what=what, before=before, after=after, because=because)

    def _past(self, run_id: str) -> list[str]:
        rows = self.db.query("SELECT * FROM forecasts WHERE run_id=? AND scored_at IS NOT NULL ORDER BY scored_at DESC, rowid DESC LIMIT 5", (run_id,))
        return [f"{r['kind']} to {len(self._written(run_id, r['kind'], json.loads(r['people_json'])))} people: expected {r['expected_replies']:g} replies and"
                f" {r['expected_calls']:g} calls, got {r['replies']} and {r['calls']}" + (f". Wrong: {r['change']}" if r["change"] else "") for r in rows] + [
                    f"{kind.replace('_', '-')} on {channel}: {got} of {sent} answered" for (channel, kind), (sent, got) in sorted(self.answered(run_id).items())]

    def report(self, run_id: str) -> None:
        """Tell the owner, once, that the goal is at risk; once, that its time is up; and once when it is reached or cannot be counted."""
        s = self.goal_state(run_id, RunRegistry(self.db, run_id).current())
        if s["what"] is None:
            return pipeline.escalate(self.db, run_id, "goal", "we cannot count the measure of your goal, so we cannot say whether it is at risk. We count replies, calls and orders.", kind="notice")
        if not s["target"]:
            return
        figures = f"{s['done']} of {s['target']} {s['words']}" + (f", day {math.floor(s['days_gone'])} of {s['days']}" if s["days"] else "")
        about = "goal reached" if s["done"] >= s["target"] else "goal missed" if s["risk"] == "the time is up" else "goal at risk" if s["risk"] else None
        if about and not self.db.query("SELECT 1 FROM escalations WHERE run_id=? AND subject=?", (run_id, about)):
            pipeline.escalate(self.db, run_id, about, figures + (f". The goal is at risk: {s['risk']}" if about == "goal at risk" else ""), kind="notice")
