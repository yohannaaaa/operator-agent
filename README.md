# operator-agent

TRP2 Week 3: an operator agent that sells its owner's products under the owner's rules.
The plan is in `docs/PLAN.md`. The rules are in [RULES.md](RULES.md).

Read next: [ARCHITECTURE.md](ARCHITECTURE.md), [CONTEXT.md](CONTEXT.md), [OFFER.md](OFFER.md), [RESULTS.md](RESULTS.md), and what is not proven yet in [CLAIMS.md](CLAIMS.md).

What we know about the market worlds, and the design choices made for them: `docs/MARKET_WORLD.md`. A report of
each step: `docs/reports/`.

How one event travels: `front_door.py` stores it, `router.py` decides who works on it, `executor.py` runs an
agent on the context that `context.py` builds, `graph.py` takes the draft through `policy.py` and the owner's
approval, and `gateway.py` is the only way out.

## Start it (Mac or Linux)

```bash
python3.12 -m venv .venv            # or: uv venv --python 3.12 --seed .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q
.venv/bin/python -m operator_agent.server
```

Our own sales week, four simulated weeks in the market of `market/`. It needs the Week 2 repository beside this one, for the pilots:

```bash
.venv/bin/python scripts/sales_week.py scripted   # no model call, under a minute
.venv/bin/python scripts/sales_week.py free       # the real free models, from what is not kept for the graded runs
.venv/bin/python scripts/make_docs.py && .venv/bin/python scripts/make_results.py   # after a week with --submit
.venv/bin/python scripts/calls.py                 # model calls per run and agent, and what is left today
```

`.env` (git-ignored) must hold `SIMHOURS_RELAY_KEY` and `GEMINI_API_KEY` (a key from a project without billing). State and logs go to `data/` (git-ignored).
After editing `registry/rules/`, run `.venv/bin/python scripts/make_docs.py`. After changing a product's `live_commit` or the wording of a
claim, run `scripts/make_evidence.py`; until then that claim is not sent. `scripts/try_models.py` tries the
agents on the real free models with made-up text.

## Reused code

From the owner's Week 2 repository, [delivery-harness](https://github.com/yohannaaaa/delivery-harness):

| File here | Taken from | New here |
|---|---|---|
| `operator_agent/relay.py` | `harness/relay.py`: the poll, acknowledge, work, reply loop and its back-off | The five operator tools, dedupe in SQLite, one connection per thread, opened at start; quick tools answered by the poller; step timings in the log |
| `operator_agent/mcp_client.py` | `harness/world.py`: the MCP calls and answer parsing | No guessed names, no hidden retries, errors that say whether the call may have taken effect |
| `operator_agent/models.py` | `harness/models.py`: the chat request | Free routes only, answers checked against a schema |
| `operator_agent/config.py` | `harness/config.py`: reading `.env` | Shortened |

Everything else is new. Libraries: LangGraph with its SQLite checkpointer, PyYAML, jsonschema, pytest.
