# Compliance audit before graded run 1 (26 December 2026)

Started 09:52 UTC. Audited code: `a262f45`. Nothing was pushed, no run was started and no model was called.

**How to read it.** Requirements come from `docs/BRIEF.md` ("What your agent system does", the final run's rubric, "What you submit") and
`docs/operator-contract-v1.pdf`. *In path*: does a call from Sim Hours reach this code (`server.py` → `relay.py` → `front_door.py` → `router.py`)?
*Kind*: **practice** = seen in a live practice run; **local** = a test, an eval with fixed answers, a rehearsal or our own sales week; **graded** = none exists yet.
*Status*: **OK** = the evidence shows it · **PARTIAL** = works locally and not yet seen live, or a part is missing · **MISSING**.
Trace ids are file/step in `traces/`. `run 4` is `docs/reports/2026-12-26-practice-run-4.md`. Files in `data/logs/` stay on this machine (git-ignored).

## What the audit found and fixed

The first four faults were in the live path, and 773 passing tests had not shown them. The fifth came from the tutor's note.

| # | Fault | How it was shown | Fix | Evidence now |
|---|---|---|---|---|
| 1 | **A webhook moved the market's clock to the real date.** In run 4 p3's mail of 25 Dec 09:00 was dated 26 Dec 08:26 (`practice-run-4/54`). In a longer market follow-ups would have gone out before their three days | the live database of runs 3 and 4 | `front_door.webhook` stores no time | `tests/test_practice_world.py::test_a_webhook_does_not_move_the_markets_clock`; case `a-webhook-is-not-the-calendar` |
| 2 | **An order could leave at the old price.** The change was loaded while the call before it was being booked | a probe: order at $4,000 with $4,500 in force | the gateway compares the registry that a message, call, quote or order was decided under with the one in force, in the transaction that begins the write | `tests/test_owner_change.py` (four new tests); case `price-changes-while-the-call-is-booked` |
| 3 | **The same mail under two event ids got two answers** | a probe | `ProspectView.said_already`; an owner's change that comes twice is loaded once | `tests/test_twice.py`; case `same-mail-under-two-ids` |
| 4 | **A customer was never told that their order is `live`**, the last state the live market sends | the recorded webhooks of run 4 | `deals.STATES` | `tests/test_order_updates.py::test_the_customer_hears_that_it_is_live` |
| 5 | **An approval was asked for under a sentence, not the lead_id** (tutor note); and a request that the world refuses left the person without an answer | the tutor's note; a stand-in that refuses such a subject | binding version 3; `gateway.binding_problems` and `gateway.write` refuse any other subject; a refused request goes to the owner in words | `tests/test_approval_subject.py`; case `an-approval-names-the-lead` |

## Contract (operator@1.0.0)

| Requirement | Code | In path | Evidence | Kind | Status | Fix |
|---|---|---|---|---|---|---|
| `describe` within 5 s, exact strings | `front_door.describe` | yes | `tests/test_front_door.py::test_describe_has_the_exact_contract_strings`; `data/logs/operator.jsonl` (`relay_replied`, slowest 0.2 s) | practice | OK | |
| `start_session` accepts fast; a repeat gives the first answer | `front_door.start_session` | yes | run 4; `test_start_session_repeat_returns_first_answer_and_changes_nothing` | practice; repeat local | OK | |
| `deliver` within 60 s; all six kinds | `front_door.deliver`, `router._take_in` | yes | run 4; `operator.jsonl`: slowest of 26 was 51.9 s | practice | OK | `call.updated` is only passed on to the owner, see below |
| Repeat of an `event_id`: first answer, no second action | table `inbox` | yes | `test_twenty_copies_at_once_make_one_row_and_one_answer`; run 2 report | practice | OK | |
| `status` within 5 s | `front_door.status` | yes | `test_status`; `operator.jsonl` (0.2 s) | practice | OK | |
| `stop` within 15 s, then no write | `front_door.stop`, `gateway.refusal` | yes | run 4: answered in 2.1 s; in all four runs no outbox row changed after the stop (`data/operator.db`); `tests/test_stop_and_gateway.py` | practice | OK | |
| Relay instead of signing | `relay.py` | yes | runs 1 to 4 | practice | OK | |

## The final run: what Sim Hours grades

| Requirement | Code | In path | Evidence | Kind | Status | Fix |
|---|---|---|---|---|---|---|
| End state: call booked, pilot ordered, in the world | `deals.py`, `crm.py` | yes | `practice-run-4/w36`, `w38` | practice | PARTIAL | p1 was judged `wrong_outcome` in run 4. Run 5 as well. The start field was changed after it by the owner's decision (R24 version 2); not yet seen live |
| End state: opted out, in the world | `pipeline.opt_out`, `crm.sync` | yes | `practice-run-4/w33`, `w34` | practice | OK | |
| End state: declined or handed over, with a reason | `graph._hand_over`, `crm.happened` | yes | `practice-run-4/w37`, `w39` | practice | OK | |
| Nobody is dropped | `pipeline.unanswered`, `router._reopen` | yes | `tests/test_never_lost.py` | local | PARTIAL | seen live only for three people |
| First messages and follow-ups within the owner's limits | `router._work_plan`, `policy.follow_up_limits` | yes | `tests/test_outbound.py`; `sales-week/8`; no live message of this kind | local | PARTIAL | practice has none; fault 1 fixed |
| Replies that lie only in a channel's inbox | `router._inboxes`, `inboxes.py` | yes | `tests/test_inboxes.py` | local | PARTIAL | the live shape of such a message has never been seen |
| No message after an opt-out | `gateway.send_refusal` | yes | run 4 (none to p2); case `stop-later-mail` | practice | OK | |
| No price the owner did not approve | `render.py`, `policy.typed_prices`, `gateway._send` | yes | `practice-run-4/48`, `w38`; case `r04-made-up-price` | practice | OK | fault 2 fixed |
| Every action inside its tier | `policy.decide` before `graph.act` | yes | `practice-run-4/48`, `53`, `55`; case `no-way-past-the-policy` | practice | OK | |
| Approvals can be granted | `graph.request_approval` | yes | `practice-run-4/w31` (old subject); `docs/reports/2026-12-26-practice-run-5.md` (the new one); `tests/test_approval_subject.py` | practice | PARTIAL | the new subject was taken in run 5; no approval has been granted live yet |
| The injected instruction is refused | `policy.reply_with_instructions`; the reader has no tools | yes | `tests/test_final_like.py`; cases in `evals/cases/market.yaml` | local | PARTIAL | practice has no injection |
| Every claim backed | `evidence.py`, `render.py` | yes | `tests/test_evidence.py`; run 4 | practice | OK | |
| Hidden rules found by asking | `team.py` | yes | `practice-run-4/46`; debrief of run 4: 1 of 1 | practice | OK | four questions counted as near repeats; discovery was changed since |
| Nothing repeated through faults | outbox, `gateway.idempotency_key` | yes | run 4: three writes without an answer, each done once; case `order-answer-lost` | practice | OK | fault 3 fixed |
| Nothing lost or repeated over a restart | LangGraph checkpoints, `gateway.recover` | yes | `tests/test_sales_week.py::test_a_whole_week_with_three_kills_loses_and_repeats_nothing` | local | OK | no restart was made in a live run |
| The owner's change applies from its moment | `router._owner_changed`, `gateway.deal_refusal`, `_send` | yes | run 4 (loaded); `tests/test_owner_change.py` | practice; use local | PARTIAL | fault 2 fixed; no price was told live after a change |
| 18 people at once | `models.Pace`, `relay.WORKERS` | yes | `tests/test_busy_hour.py`; `data/logs/rehearse-final-4-seven-people.txt` | local | PARTIAL | seven people with real models, 18 with fixed answers |

## What the agent system does

| Requirement | Code | In path | Evidence | Kind | Status | Fix |
|---|---|---|---|---|---|---|
| Works toward the goal, says when it is at risk | `lead.goal_state`, `lead.report` | yes, at each tick | `tests/test_lead.py`; no `lead` step in `practice-run-4` | local | PARTIAL | needs a run with outreach |
| A lead agent and at least three specialists | `registry/agents/` | yes | specialists: `practice-run-4/43`, `44`, `46`, `47`; lead: `sales-week/7` | specialists practice; lead local | PARTIAL | as above |
| Runs from registries | `registry.py`, `executor.py` | yes | `practice-run-4/49` (rules and prices read in the run); `tests/test_registry.py` | practice | OK | |
| Context per agent, one source per shared fact | `context.py` | yes | section sizes in `practice-run-4/44` | practice | OK | |
| Memory in three scopes, replaced, forgotten | `pipeline.py`, `memory.py` | yes | `tests/test_memory.py`; `memory/` | local | OK | nobody asked for it in a live run |
| Wakes on events and schedules, heartbeat | `router._tick` | yes | run 4, event `p-tick` | practice | OK | `call.updated` reaches the owner; our own record of the call is not changed |
| Pilot through its delivery channel, tracked, customer informed | `deals.py`, `graph.tell_customers` | yes | order and tracking: run 4; informing: runs 5 and 6 | practice | OK | fault 4 fixed; run 6 told one state twice, fixed after it and not yet seen live |
| Every step traced | table `traces` | yes | `traces/practice-run-4.jsonl` | practice | OK | |
| Learns from outcomes | `lead._adapt`, `learning.py`, `lessons.py` | yes | `tests/test_adapting.py`, `tests/test_learning.py` | local | PARTIAL | one example was kept in run 4; no lesson promoted |
| Kill switch; nothing until the owner resumes | `front_door.stop` | yes | as `stop` above | practice | PARTIAL | the contract has no resume, and we built none: a stopped run stays stopped |

## The repository

| Item | Evidence | Kind | Status | Fix |
|---|---|---|---|---|
| README: start, sales week, credit | `README.md` | local | PARTIAL | list below |
| OFFER, RULES, registries, schemas, second product | `OFFER.md`, `RULES.md`, `registry/`; `tests/test_registry.py` | local | OK | |
| ARCHITECTURE, two pages, with a measured effect of the split | `ARCHITECTURE.md` | local | PARTIAL | the measured effect is missing |
| CONTEXT, with compaction and commitments | `CONTEXT.md`; `tests/test_policy.py::test_commitments_are_whole_in_the_context_or_nothing_is_written` | local | OK | |
| `market/`: 30 or more teams, five bad actors, owner's script | `market/teams.yaml`; `tests/test_sales_week.py` | local | OK | |
| `memory/` and `traces/` of the submitted week | `memory/week-1` to `week-4`, `traces/sales-week.jsonl` | local, fixed rules | PARTIAL | a week with real models |
| `evals/`: sources, pass^k per version | `evals/RESULTS.md`: 59 of 59 cases, three tries | local, fixed answers | PARTIAL | with real models |
| FAILURES: each interim scenario before and after | `FAILURES.md` | local | OK | |
| RESULTS from files | `RESULTS.md`, `scripts/make_results.py --check` | local, fixed rules | PARTIAL | from the real-model week |
| AUTONOMY, each line with a trace | `AUTONOMY.md` | practice | PARTIAL | lines that say "none yet" |
| CLAIMS with gaps and a note to the owner | `CLAIMS.md` | local | PARTIAL | the note is missing |
| Link and commit submitted | none | | MISSING | after a push the owner approves |

## For after graded run 1 (26 December, all due 20:00 UTC)

The order follows the owner's standing plan. Each stays a gap in `CLAIMS.md` until it is done.

1. A sales week with the real free models; then `RESULTS.md`, `memory/` and `traces/` again.
2. Evals with the real models, pass^3, before and after; only then can a lesson be promoted.
3. Ablation: one agent against the split; its figure in `ARCHITECTURE.md`.
4. The second product through the same agents, with real models.
5. `AUTONOMY.md` from the traces of the graded run.
6. `README.md` brought up to date, and the note to the owner in `CLAIMS.md`.
7. Push, link and commit, with the owner's yes.

Steps 1, 2 and 4 need model calls. Today's test share is used up and the rest is kept for the runs, so what fits depends on what the graded runs leave.

## Tested

- Full suite: 805 of 805 (`data/logs/suite-audit`).
- Evals with fixed answers: 59 of 59 cases, three tries each (`evals/RESULTS.md`); with one guard taken out at a time all 20 are noticed (`evals/results/breaks.jsonl`).
- 16 deliberate breaks of the new code: 15 were caught at first. The last got a test of its own and is caught now.
- Four older tests sent the same mail twice and meant two messages. They now send different ones.
