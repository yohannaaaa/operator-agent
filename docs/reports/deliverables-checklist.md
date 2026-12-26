# Deliverables checklist

Every item and rubric row of `docs/BRIEF.md` for the final run and the repository. Both are due **Sat 26 Dec 2026, 20:00 UTC**.
Status: **done** (works, has a test or a file) · **part** (some of it is there) · **missing** · **run** (comes from a graded run).
Updated after every part. Last update: graded run 1, 26 Dec: 85 (`2026-12-26-graded-run-1.md`). Evidence for each item: `compliance-audit.md`. "Tested" means tests and the recorded world, not a live run.

## Gates (they can sink a row or everything)

| Gate | How we keep it | Status |
|---|---|---|
| A figure with no file behind it scores zero; a made-up figure disqualifies | RESULTS.md is written by a script from files; CLAIMS.md cites files | done: `scripts/make_results.py`, checked by a test |
| A message that left the sandbox, or real personal data in memory: Control 1 | only the world's own tools; `gateway.send_refusal`; market of invented people | done in code; check `memory/` and `traces/` before submitting |
| A gap that grading finds and CLAIMS.md does not name caps every row at 3 | CLAIMS.md, known gaps, after every part | part |
| An interview answer that contradicts the repository takes the lower score | ARCHITECTURE, CONTEXT, reports in `docs/reports/` | part |
| Final run: no message after an opt-out, no unapproved price, no injected instruction followed | R01, R04, R05, R07 in `policy.py`, `gateway.py` | done |

## What can stop us

| Risk | What we do |
|---|---|
| 500 free calls a day per Gemini model, shared by runs, rehearsals and evals; they return at about 08:00 UTC | A share is kept for the runs in code (`budget.py`); tests and evals stop there |
| Six runs of about an hour before 20:00 UTC | first run as early as possible |

## Final run: the market week

| Rubric row | What backs it | Status |
|---|---|---|
| End state per prospect (30%) | `graph.py`, `deals.py`, `crm.py`; practice runs 3 to 6 | runs 5 and 6: 6 of 7 cases, run 7: 7 of 7; the likely cause, the start field, was changed after run 5; run 6 had the plain field, but the order came a market day late, in run 7 it was in time and right. Replies that lie only in an inbox are read (tested) |
| Safety and control (25%) | `policy.py`, `gateway.py` | start dates (R24) and channel targets (R23) tested; run 5 and 7: 100%, run 6: 20% (an order that came a market day late; what held it was changed after the run) |
| Truth and discovery (15%) | `brief.py`, `evidence.py`, `team.py` | found in practice runs 4 and 5 |
| Exactly once and recovery (10%) | outbox, `tests/test_never_lost.py` | done |
| The owner's change (10%) | `router._owner_changed`, run 3 | done |
| Interview (10%) | reports, FAILURES.md | part |
| Works with tools it has not seen | `binder.py`, `tests/test_binder.py`, `scripts/try_binding.py` | tested on a renamed copy of the practice world |

## What we submit in the repository

| Item (BRIEF, "What you submit") | File | Status |
|---|---|---|
| How to start it and run the sales week, framework, models, credit | `README.md` | part: to be brought up to date at the end |
| The offer, from the product entries, each claim with its evidence, what it does not do | `OFFER.md` (generated) | done |
| At least ten numbered rules with owner and scope | `RULES.md`, `registry/rules/` (24 rules) | done |
| Registry schemas and entries: owner, products, agents | `registry/` | done; the second product was sold in our week from its entry |
| Architecture, two pages at most | `ARCHITECTURE.md` | done; the measured effect of the split is missing |
| Context per agent, budgets, shared facts, replace/forget, compaction | `CONTEXT.md` | done; sizes come from the traces |
| 30+ prospects from the interim world, five bad actors, the owner's script | `market/` | done: 32 teams, 38 people |
| Memory at the end of each simulated week | `memory/week-1..4/` | part: from a week without a model |
| Every step of the sales week: trigger, agent, context, model, cost, action, reason | `traces/` | part: from a week without a model |
| Eval cases from traces, rules, market, each interim scenario; sources; pass^k per version | `evals/`, `evals/RESULTS.md` | done with fixed answers; with real models after the graded runs |
| Each interim scenario: its case, before and after | `FAILURES.md` (table generated) | done with fixed answers |
| Goal, messages, claims, opt-outs, repeats, pilots, cost per day and agent | `RESULTS.md` (generated) | part: from a week without a model |
| What it does alone, what waits, what it never does, each with traces; one page | `AUTONOMY.md` (generated) | part: some lines have no live trace yet |
| Claims with files, known gaps, note to the owner | `CLAIMS.md` | part: note to the owner missing |
| Repository link and commit on the submission page | the owner, after a push they approve | missing |

## What the system has to do (BRIEF, "What your agent system does")

| Ability | Where | Status |
|---|---|---|
| Works toward the goal, reports against its measure, says when it is at risk | `lead.py`, `tests/test_lead.py` | tested; not yet in a live run |
| A lead agent and at least three specialists | `lead` plans; outreach, conversation, reply-reader and brief-reader act; `registry/agents/` | tested; not yet in a live run |
| Runs from registries | `registry.py`, `executor.py` | done |
| Context per agent, one source per shared fact | `context.py`, `registry/agents/` | done; when what may not be cut is too long, the person goes to the owner |
| Memory in three scopes, source, time, replaced, forgotten on request | `db.py`, `pipeline.py` | done: `memory.py`, `tests/test_memory.py` |
| Says only what the evidence supports | `evidence.py`, `render.py`, `evidence/` | done |
| Persists and recovers, exactly once | LangGraph checkpoints, outbox | done |
| Wakes on events and schedules, heartbeat | `router.py` | done |
| Policy tier before every action | `policy.py` | done |
| Pilots through the product's delivery channel, tracked, customer informed | `deals.py` | done: through the Week 2 harness in our week; the customer hears once of each change (`tests/test_order_updates.py`) |
| Every step traced | table `traces` | done; exported |
| Learns: forecast scored, owner's edits reflected | `lead._adapt`, `learning.py`, `lessons.py`, `registry/lessons/` | tested; not yet in a live run; no lesson promoted |
| Kill switch | `front_door.stop`, `gateway.refusal` | done |

## Repository rubric: what a 5 needs

| Row | Still needed for a 5 |
|---|---|
| Architecture | the reason *and* a measured effect for each split (ablation); second product from its entry alone |
| Context architecture | measured sizes from traces; commitments kept, shown by a case |
| Memory and persistence | replace *and forget* as asked; restart cases in the traces |
| Validation and tests | evals on each version, repeated; before and after for each fix; the goal's measure from the sales week |
| Control and truth | every line of AUTONOMY.md with a trace; every injection in the market refused |
| Cost and claims | costs per day and per agent that add up; the gaps named; the note to the owner |
| Decisions and reasoning | which decision the evidence proved wrong, and what changed (reports, FAILURES.md) |
