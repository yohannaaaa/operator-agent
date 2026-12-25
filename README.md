# operator-agent

TRP2 Week 3: an operator agent that sells its owner's products under the owner's rules.
The plan is in `docs/PLAN.md`. The rules are in [RULES.md](RULES.md).

**Built so far (step 1):** the operator contract front door over the relay, the SQLite store with
dedupe and the stop flag, the write gateway's core, and the registries. No agent acts yet: `deliver`
stores an event and answers `deferred`, and no real world tool is called.

## Start it (Mac or Linux)

```bash
python3.12 -m venv .venv            # or: uv venv --python 3.12 --seed .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q
.venv/bin/python -m operator_agent.server
```

`.env` (git-ignored) must hold `SIMHOURS_RELAY_KEY`. State and logs go to `data/` (git-ignored).
After editing `registry/rules/`, run `.venv/bin/python scripts/make_docs.py`.

## Reused code

From the owner's Week 2 repository, [delivery-harness](https://github.com/yohannaaaa/delivery-harness):

| File here | Taken from | New here |
|---|---|---|
| `operator_agent/relay.py` | `harness/relay.py`: the poll, acknowledge, work, reply loop and its back-off | The five operator tools, dedupe in SQLite, separate workers for `stop`, `status` and `describe` |
| `operator_agent/mcp_client.py` | `harness/world.py`: the MCP calls and answer parsing | No guessed names, no hidden retries, errors that say whether the call may have taken effect |
| `operator_agent/config.py` | `harness/config.py`: reading `.env` | Shortened |

Everything else is new. Libraries: PyYAML, jsonschema, pytest.
