"""No document of this repo goes out with a gap in it: a figure with no file behind it is worth nothing."""

import re
import subprocess
import sys

import pytest

from operator_agent import config

GAP = re.compile(r"@[A-Za-z][\w -]*@|\b(?-i:TODO|TBD|TBC|FIXME|XXX+)\b|\?\?+|\{\{|\}\}|\$\{\w+\}|%\(\w+\)|<[A-Z][A-Z_ ]+>|\b[XN]+(?:\.[XN]+)? ?%|\b[XN]+ (?:of|out of) (?:[XN]+|\d+)\b"
                 r"|\[(?:fill|insert|number|figure|to come|x+)\b[^\]]*\](?!\()|_{4,}|\bNaN\b", re.I)
CASED = re.compile(r"\b[XN]+(?: of| out of|\.[XN]+| ?%)")


def gaps(text: str) -> list[str]:
    """What is written as code is shown, not left open; a placeholder of ours between @ signs is a gap there too."""
    plain = re.sub(r"```.*?```|`[^`\n]*`", " ", text, flags=re.S)
    found = [m[0] for m in GAP.finditer(plain) if not re.match(r"[xn]", m[0]) or CASED.match(m[0]) or m[0].isupper()]
    return found + [x for x in re.findall(r"@[A-Z][A-Z_ -]*@", text) if x not in found]


def documents() -> list[str]:
    if not (config.ROOT / ".git").exists():  # a copy of the folder, as the check of the checks uses
        return [str(p.relative_to(config.ROOT)) for p in config.ROOT.rglob("*.md") if not {".venv", "data", "private"} & set(p.parts[len(config.ROOT.parts):])]
    return subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "*.md"], cwd=config.ROOT, capture_output=True, text=True, check=True).stdout.splitlines()


@pytest.mark.parametrize("text,gap", [
    ("- Suite: @SUITE@.", True), ("- Suite: @suite count@.", True), ("Evals: `@EVALS@`", True), ("It took TBD seconds", True), ("XX% of them", True), ("N of 63 cases", True), ("[fill in] cases", True), ("We saw ?? of them", True), ("{{figure}}", True),
    ("Suite: 848 of 848", False), ("a todo list", False), ("A message carries `{{price:...}}`", False), ("Write to ops@firm.example or sales@firm.example", False), ("[figures](RESULTS.md)", False), ("Is that so?", False)])
def test_a_gap_is_seen_and_ordinary_text_is_not(text, gap):
    assert bool(gaps(text)) is gap


def test_no_document_has_a_gap():
    there = {d for d in documents() if (config.ROOT / d).exists()}
    assert "CLAIMS.md" in there or not (config.ROOT / ".git").exists()
    assert {d: g for d in sorted(there) if (g := gaps((config.ROOT / d).read_text()))} == {}


def test_the_figures_of_the_reports_are_those_of_the_files():
    subprocess.run([sys.executable, config.ROOT / "scripts" / "report_figures.py", "--check"], check=True)
