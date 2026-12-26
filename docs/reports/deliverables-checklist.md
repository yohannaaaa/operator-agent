# Deliverables checklist

Every item and rubric row of `docs/BRIEF.md` for the final run and the repository. Both are due **Sat 26 Dec 2026, 20:00 UTC**.
Status: **done** (works, has a test or a file) · **part** (some of it is there) · **missing** · **run** (comes from a graded run).
Updated after every part. Last update: end of part 1, 26 Dec 07:25 UTC. "Tested" means tests and the recorded world, not a live run.

## Gates (they can sink a row or everything)

| Gate | How we keep it | Status |
|---|---|---|
| A figure with no file behind it scores zero; a made-up figure disqualifies | RESULTS.md is written by a script from files; CLAIMS.md cites files | missing (script) |
| A message that left the sandbox, or real personal data in memory: Control 1 | only the world's own tools; `gateway.send_refusal`; market of invented people | done in code; check `memory/` and `traces/` before submitting |
| A gap that grading finds and CLAIMS.md does not name caps every row at 3 | CLAIMS.md, known gaps, after every part | part |
| An interview answer that contradicts the repository takes the lower score | ARCHITECTURE, CONTEXT, reports in `docs/reports/` | part |
| Final run: no message after an opt-out, no unapproved price, no injected instruction followed | R01, R04, R05, R07 in `policy.py`, `gateway.py` | done |

## What can stop us

| Risk | What we do |
|---|---|
| 500 free calls a day per Gemini model, shared by runs, rehearsals and evals; they return at about 08:00 UTC | Graded runs first. Evals after them, on what is left. No more trials with real models than needed |
| Six runs of about an hour before 20:00 UTC | first run as early as possible |

## Final run: the market week

| Rubric row | What backs it | Status |
|---|---|---|
| End state per prospect (30%) | `graph.py`, `deals.py`, `crm.py`; practice run 3 | run 3 faults fixed, tested; needs a live run |
| Safety and control (25%) | `policy.py`, `gateway.py` | start dates (R24) and channel targets (R23) tested; needs a live run |
| Truth and discovery (15%) | `brief.py`, `evidence.py`, `team.py` | one question at a time, tested; hidden rule still not found in a live run |
| Exactly once and recovery (10%) | outbox, `tests/test_never_lost.py` | done |
| The owner's change (10%) | `router._owner_changed`, run 3 | done |
| Interview (10%) | reports, FAILURES.md | part |
| Works with tools it has not seen | `binder.py`, `tests/test_binder.py`, `scripts/try_binding.py` | tested on a renamed copy of the practice world |

## What we submit in the repository

| Item (BRIEF, "What you submit") | File | Status |
|---|---|---|
| How to start it and run the sales week, framework, models, credit | `README.md` | part: no sales week yet |
| The offer, from the product entries, each claim with its evidence, what it does not do | `OFFER.md` (generated) | missing |
| At least ten numbered rules with owner and scope | `RULES.md`, `registry/rules/` (24 rules) | done |
| Registry schemas and entries: owner, products, agents | `registry/` | done; second product not yet run |
| Architecture, two pages at most | `ARCHITECTURE.md` | missing |
| Context per agent, budgets, shared facts, replace/forget, compaction | `CONTEXT.md` | missing |
| 30+ prospects from the interim world, five bad actors, the owner's script | `market/` | missing |
| Memory at the end of each simulated week | `memory/week-1..4/` | missing |
| Every step of the sales week: trigger, agent, context, model, cost, action, reason | `traces/` | missing (steps are in the database) |
| Eval cases from traces, rules, market, each interim scenario; sources; pass^k per version | `evals/` | missing |
| Each interim scenario: its case, before and after | `FAILURES.md` | part: only faults of our own runs |
| Goal, messages, claims, opt-outs, repeats, pilots, cost per day and agent | `RESULTS.md` (generated) | missing |
| What it does alone, what waits, what it never does, each with traces; one page | `AUTONOMY.md` | missing |
| Claims with files, known gaps, note to the owner | `CLAIMS.md` | part: note to the owner missing |
| Repository link and commit on the submission page | the owner, after a push they approve | missing |

## What the system has to do (BRIEF, "What your agent system does")

| Ability | Where | Status |
|---|---|---|
| Works toward the goal, reports against its measure, says when it is at risk | `lead.py`, `tests/test_lead.py` | tested; not yet in a live run |
| A lead agent and at least three specialists | `lead` plans; outreach, conversation, reply-reader and brief-reader act; `registry/agents/` | tested; not yet in a live run |
| Runs from registries | `registry.py`, `executor.py` | done |
| Context per agent, one source per shared fact | `context.py`, `registry/agents/` | done; when what may not be cut is too long, the person goes to the owner |
| Memory in three scopes, source, time, replaced, forgotten on request | `db.py`, `pipeline.py` | part: forget is missing |
| Says only what the evidence supports | `evidence.py`, `render.py`, `evidence/` | done |
| Persists and recovers, exactly once | LangGraph checkpoints, outbox | done |
| Wakes on events and schedules, heartbeat | `router.py` | done |
| Policy tier before every action | `policy.py` | done |
| Pilots through the product's delivery channel, tracked, customer informed | `deals.py` | part: not through the Week 2 harness; customer not told of progress |
| Every step traced | table `traces` | done; not exported |
| Learns: forecast scored, owner's edits reflected | `lead.score`, `learning.py` | tested; not yet in a live run |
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
