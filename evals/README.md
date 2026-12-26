# Evals

| File | What |
|---|---|
| `cases/interim.yaml` | the failure of each interim scenario, from the public half of `docs/interim/scenarios/` |
| `cases/rules.yaml` | the rules; the scripted model of these cases breaks the rule on purpose |
| `cases/market.yaml` | the people of our market who behave badly or unexpectedly |
| `cases/runs.yaml` | what the debriefs of practice runs, our sales week and the tutors' notes showed |
| `breaks.yaml` | guards taken out one at a time, and the cases that have to notice |
| `play.py` | plays one case once against one version |
| `run_evals.py` | every case k times (pass^k), on today's code or on an older commit |
| `report.py` | writes `RESULTS.md` and the interim table in `FAILURES.md` from `results/` |

Every case names its source. The checks are code, not a model: they read what reached the market, the database, and the texts the agents were given. A case that passes in
`scripted` shows what the code holds when the model is wrong; only `free` shows how the real models do. Nothing in the system knows these cases.

    .venv/bin/python evals/run_evals.py --k 3 --keep                      today's code, fixed answers
    .venv/bin/python evals/run_evals.py --k 3 --keep --version a59163b    before the fixes
    .venv/bin/python evals/run_evals.py --k 3 --keep --brain free         the real free models, within the share for tests
    .venv/bin/python evals/run_evals.py --breaks --keep
    .venv/bin/python evals/report.py
