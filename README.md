# operator-agent

TRP2 Week 3: an operator agent that sells its owner's products under the owner's rules.
Agents propose, code decides: a policy, the owner's approval and one gateway stand between a model and the market.

| Look here | For |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md), [CONTEXT.md](CONTEXT.md) | the agents, why they are split, what each one sees |
| [OFFER.md](OFFER.md), [RULES.md](RULES.md), `registry/` | what is sold, under which rules, and the entries they are written from |
| [RESULTS.md](RESULTS.md), [evals/RESULTS.md](evals/RESULTS.md) | graded runs, sales week, costs, evals |
| [docs/commit-map.tsv](docs/commit-map.tsv) | the commits that reports and results name, and what they are called since the author line was corrected |
| [FAILURES.md](FAILURES.md), [AUTONOMY.md](AUTONOMY.md) | what broke and what changed; what it does alone |
| [CLAIMS.md](CLAIMS.md) | what we claim, what is not proven, and a note to the owner |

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
.venv/bin/python scripts/sales_week.py free       # the free models, from what is not kept for the graded runs
.venv/bin/python scripts/sales_week.py paid       # one paid model, under the hard cap of operator_agent/paid.py
# with --submit it writes traces/, memory/ and results/; then:
.venv/bin/python scripts/export_paid.py && .venv/bin/python scripts/make_docs.py && .venv/bin/python scripts/make_results.py && .venv/bin/python scripts/make_autonomy.py
```

The evals. Results go to `evals/results/<commit>/`:

```bash
.venv/bin/python evals/run_evals.py --k 3                       # fixed answers in place of a model
.venv/bin/python evals/run_evals.py --brain paid --k 3 --keep   # a real model, under the cap
.venv/bin/python evals/run_evals.py --version a59163b           # an older version, taken from git
.venv/bin/python evals/run_evals.py --one-agent                 # one agent in place of the split
.venv/bin/python evals/run_evals.py --breaks                    # one guard taken out at a time
.venv/bin/python evals/report.py                                # writes the tables
```

`.env` (git-ignored) must hold `SIMHOURS_RELAY_KEY` and `GEMINI_API_KEY` (a key from a project without billing). `OPENROUTER_API_KEY` (free models) and `OPENROUTER_PAID_API_KEY` (the capped paid model) are optional. State and logs go to `data/` (git-ignored).
After editing `registry/rules/`, run `.venv/bin/python scripts/make_docs.py`. After changing a product's `live_commit` or the wording of a
claim, run `scripts/make_evidence.py`; until then that claim is not sent. `scripts/try_models.py` tries the
agents on the real free models with made-up text.

## Framework and models

- **LangGraph** with its SQLite checkpointer takes one message from draft to sent (`graph.py`). The rest is plain Python and SQLite.
- **Free:** `gemini-3.5-flash-lite` and `gemini-2.5-flash` at Google, and `nvidia/nemotron-3.5-super-vl:free` at OpenRouter as a slow last resort. Every route in the registry is a free one.
- **Paid, capped:** `google/gemini-3.5-flash-lite` at OpenRouter, for our evals and sales week, and in a run only when the free calls of the day are refused. Every paid call is in `results/paid-calls.json`.

## Reused code

From the owner's Week 2 repository, [delivery-harness](https://github.com/yohannaaaa/delivery-harness):

| File here | Taken from | New here |
|---|---|---|
| `operator_agent/relay.py` | `harness/relay.py`: the poll, acknowledge, work, reply loop and its back-off | The five operator tools, dedupe in SQLite, one connection per thread, opened at start; quick tools answered by the poller; step timings in the log |
| `operator_agent/mcp_client.py` | `harness/world.py`: the MCP calls and answer parsing | No guessed names, no hidden retries, errors that say whether the call may have taken effect |
| `operator_agent/models.py` | `harness/models.py`: the chat request | Free routes, the pace per minute, the stand-in; answers checked against a schema |
| `operator_agent/config.py` | `harness/config.py`: reading `.env` | Shortened |

Everything else in this repository is our own and new for Week 3. The market's teams start from our interim world (`docs/interim/`). Libraries: LangGraph with its SQLite checkpointer, PyYAML, jsonschema, pytest.
