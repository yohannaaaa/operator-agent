# First message to Claude Code

Paste this after starting `claude` inside ~/operator-agent:

Read CLAUDE.md and docs/PLAN.md fully, then docs/BRIEF.md, docs/operator-contract-v1.pdf and docs/interim/.
Summarise back to me in 10 lines what we are building and the non-negotiable rules, and list anything in the plan
you think is wrong or missing. Then do timeline step 1 only:
- the operator contract server with the 5 tools (describe, start_session, deliver, status, stop) over the Week 2
  relay transport (copy ../delivery-harness/harness/relay.py with credit),
- the SQLite schema (WAL) with inbox dedupe for event_id / run_id / stop_id and the stop flag,
- the registry schemas (agent, owner, product, rule, discovery) with the owner entry and two products
  (delivery-harness, backlog-audit) and RULES.md with at least 10 numbered rules,
- pytest tests for idempotent start_session/deliver/stop and for "no world write after stop".
Use a Python virtual env (.venv). Do not start any Sim Hours run. Stop when the tests pass and tell me
exactly how to run Check health and Check contract from the Sim Hours page.
