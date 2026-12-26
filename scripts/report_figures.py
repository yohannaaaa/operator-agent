"""Writes the figures of a report from files of this repo, between its two marks:  .venv/bin/python scripts/report_figures.py [--check]
A report names its files in docs/reports/figures/<name>.json. Its eval results are those of the commit named there."""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "reports" / "figures"
MARKS = re.compile(r"(<!-- figures: (\S+) -->\n).*?(<!-- end of figures -->)", re.S)


def rows(path: str) -> list[dict]:
    return [json.loads(x) for x in (ROOT / path).read_text().splitlines()]


def span(values: list[int]) -> str:
    return f"{min(values)}" if min(values) == max(values) else f"{min(values)} to {max(values)}"


def figures(name: str) -> str:
    of = json.loads((DATA / f"{name}.json").read_text())
    suite, tries, broken, timing = json.loads((ROOT / of["suite"]).read_text()), rows(of["evals"]), rows(of["breaks"]), rows(of["timing"])
    code = (ROOT / of["code_breaks"]).read_text().splitlines()
    cases: dict[str, list[bool]] = {}
    for t in tries:
        cases.setdefault(t["case"], []).append(not t["error"] and not any(t["found"].values()))
    k = {len(v) for v in cases.values()}
    noticed = [b["break"] for b in broken if not (b["passes_whole"] and not b["passes_broken"])]
    kinds = {b["break"] for b in broken}
    old, new = ([t for t in timing if t["code"] == c] for c in ("old", "new"))
    return "\n".join([
        f"- Suite: {suite['passed']} of {suite['tests']} tests passed (`{of['suite']}`).",
        f"- Evals with fixed answers: {sum(all(v) for v in cases.values())} of {len(cases)} cases, {span(list(k))} tries each, on commit `{tries[0]['version']}` (`{of['evals']}`).",
        f"- With one guard taken out at a time: {len(kinds) - len(set(noticed))} of {len(kinds)} noticed, on commit `{broken[0]['version']}` (`{of['breaks']}`).",
        f"- Deliberate breaks of the new code, one at a time: {sum(x.startswith('caught') for x in code)} of {len(code)} are caught by the tests (`{of['code_breaks']}`).",
        f"- Run 6 played again with its delays at a tenth, in a market that does one thing at a time, with fixed answers (`evals/replay/run_6.py`; `{of['timing']}`; the seconds are scaled back up): from the mail to the approval request"
        f" {span([t['mail_to_request_s'] for t in old])} seconds on `{old[0]['commit']}` and {span([t['mail_to_request_s'] for t in new])} on the new code; `start_session` answered after"
        f" {span([t['session_open_s'] for t in new])}; the owner's first answer came after {span([t['first_answer_after_start_s'] for t in old])} and now after {span([t['first_answer_after_start_s'] for t in new])}.",
    ]) + "\n"


def main() -> int:
    stale = []
    for path in sorted((ROOT / "docs" / "reports").glob("*.md")):
        text = path.read_text()
        new = MARKS.sub(lambda m: m[1] + figures(m[2]) + m[3], text)
        if new != text:
            stale.append(path.name)
            if "--check" not in sys.argv:
                path.write_text(new)
    print("out of date:" if stale and "--check" in sys.argv else "written:", ", ".join(stale) or "none")
    return bool(stale) and "--check" in sys.argv


if __name__ == "__main__":
    raise SystemExit(main())
