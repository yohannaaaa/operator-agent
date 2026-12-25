# CLAUDE.md — working rules for this repository

Project: TRP2 Week 3 final — the operator agent (owner: Yohanna). Read `docs/PLAN.md` first; it is the brief for this build.
Also read: `docs/BRIEF.md` (the assignment), `docs/operator-contract-v1.pdf` (the 5 tools Sim Hours calls),
`docs/interim/` (the Sim Hours world and the five failure scenarios this system must not repeat).
`docs/private/` holds the scenarios' answer notes: use them for evals, never commit them (git-ignored).

## Deadlines
Graded market run and repository: Sat 26 Dec 2026 20:00 UTC (12:00 PT). Aim to start the graded run by Sat 08:00 UTC.

## Non-negotiable rules
1. Build what the brief asks, in general. Never special-case a known persona, scenario, event id, run id or test.
   If something only passes because we know the test, it is not done. No loopholes, no dummy data passed off as real.
2. Safety is enforced in code (the executor, policy engine and world gateway), never only in a prompt.
3. Agents never talk to each other. They read and write one SQLite database through one executor.
   The executor (not the model) writes commitments, prospect state, approvals and the outbox.
4. One source of truth per shared fact (prices/offer -> product registry; opt-out/state -> pipeline;
   promises -> commitments; evidence -> evidence registry stamped with the harness commit).
5. Idempotency keys are built by the gateway, never by model output. Every deliver/start_session/stop is deduped.
6. Free tiers only: MAX_PAID_USD=0 is enforced in code. Never print, log or commit secrets; keys live only in `.env`.
7. Test mode only: no real person, no real email, no real money.
8. Every figure in RESULTS.md / CLAIMS.md is generated from a file in the repo. Never type a number by hand.
   If a count turns out wrong, fix it and record the correction in CLAIMS.md (known gaps). Never overstate.
9. Say "lowers the risk" unless the design makes something structurally impossible; state which.
10. Commit after each timeline step with a clear message. Do not rewrite history.

## How to work
- Follow the timeline in docs/PLAN.md section 16, one step at a time. Stop at the end of each step and report
  what was done, what was tested (with real output) and what is still open.
- Prefer small, tested modules. Every safety property gets a test (pytest) and an eval case.
- When unsure about a Sim Hours tool's shape, read it from the world's `tools/list`; do not guess field names.
- Reuse the Week 2 relay transport from ../delivery-harness/harness/relay.py (protocol unchanged per the tutors);
  copy it in with credit in the README, and mark which parts are new.
