"""Every dated assessment in docs/ is reachable from the docs index.

Why this exists
---------------
``docs/README.md`` is the only navigation surface for ``docs/``: if a document
is not in that table, nothing in the repo links to it and the next reader has
to know the filename already. That is exactly what happened to the assessment
series -- three of four dated assessments were on disk and none of them was in
the index, so ``docs/maturity-assessment-2026-11-14.md`` and
``-11-23.md`` were only findable by guessing.

The failure arrived the same way as the ones AGENTS.md section 2.1 collects:
each assessment was added by a PR that had no reason to look at the index, and
nothing asserted the two stayed in step. "I checked it when I wrote it" is not
a guard.

What it checks
--------------
For every ``docs/<series>-YYYY-MM-DD.md``:

1. ``docs/README.md`` links to it (forward: a new doc must be announced).
2. The link points at a file that exists (reverse: a renamed or deleted doc
   must not leave a dead row behind).

Deliberately keyed on series rather than a hardcoded file list. A hardcoded
list would need editing every time an assessment is added -- and the moment
someone forgets, the guard passes while the new document is orphaned, which is
the same blind spot one level up.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS = REPO_ROOT / "docs"
INDEX = DOCS / "README.md"
DATED = re.compile(r"^(?P<series>.+)-(?P<date>\d{4}-\d{2}-\d{2})\.md$")


def _dated_series() -> dict[str, list[str]]:
    """``{series: [filename, ...]}`` for every date-stamped doc in docs/."""
    found: dict[str, list[str]] = {}
    if not DOCS.is_dir():
        pytest.skip("docs/ not present")
    for path in sorted(DOCS.glob("*.md")):
        m = DATED.match(path.name)
        if m:
            found.setdefault(m.group("series"), []).append(path.name)
    return found


def _linked_targets(text: str) -> set[str]:
    """Filenames the index links to, for markdown links into this directory."""
    return set(re.findall(r"\((?!https?://)([^)#\s]+\.md)\)", text))


def _unindexed(index_text: str, on_disk: list[str]) -> list[str]:
    linked = {Path(t).name for t in _linked_targets(index_text)}
    return [name for name in on_disk if name not in linked]


def _dead_links(index_text: str) -> list[str]:
    """Rows pointing at a doc that is not on disk."""
    dead: list[str] = []
    for target in sorted(_linked_targets(index_text)):
        candidate = (DOCS / target)
        if not candidate.exists():
            dead.append(target)
    return dead


def test_every_dated_doc_is_in_the_index():
    """A new assessment that is not announced in docs/README.md is invisible."""
    series = _dated_series()
    if not series:
        pytest.skip("no dated documents under docs/")

    index_text = INDEX.read_text(encoding="utf-8")
    problems: list[str] = []
    for name, files in sorted(series.items()):
        for orphan in _unindexed(index_text, files):
            problems.append(
                f"docs/{orphan} exists but docs/README.md does not link to it "
                f"({len(files)} file(s) in the '{name}' series)")

    assert not problems, (
        "dated documents are on disk but unreachable from the docs index:\n  "
        + "\n  ".join(problems))


def test_the_index_has_no_dead_links():
    """The reverse direction: no row left pointing at a removed document."""
    dead = _dead_links(INDEX.read_text(encoding="utf-8"))
    assert not dead, (
        "docs/README.md links to documents that are not on disk:\n  "
        + "\n  ".join(f"docs/{d}" for d in dead))


def test_the_check_catches_an_orphan(tmp_path):
    """Reverse verification (AGENTS.md section 10).

    The two tests above pass on a clean tree, which proves nothing by itself.
    Simulate the exact drift that shipped -- a dated file present, the index
    silent about it -- and assert the check names the file.
    """
    on_disk = ["maturity-assessment-2026-11-08.md",
               "maturity-assessment-2026-11-29.md"]
    index_text = "| [x](maturity-assessment-2026-11-08.md) | ok |\n"

    missing = _unindexed(index_text, on_disk)
    assert missing == ["maturity-assessment-2026-11-29.md"], missing

    # And the fixed index clears it.
    fixed = index_text + "| [y](maturity-assessment-2026-11-29.md) | ok |\n"
    assert _unindexed(fixed, on_disk) == []


def test_the_check_catches_a_dead_row(tmp_path, monkeypatch):
    """A renamed document must not leave a dangling index row either."""
    fake_docs = tmp_path / "docs"
    fake_docs.mkdir()
    (fake_docs / "maturity-assessment-2026-11-08.md").write_text("x", encoding="utf-8")

    monkeypatch.setattr("tests.test_docs_index.DOCS", fake_docs)
    index_text = ("| [a](maturity-assessment-2026-11-08.md) | ok |\n"
                  "| [b](maturity-assessment-2026-11-30.md) | gone |\n")
    assert _dead_links(index_text) == ["maturity-assessment-2026-11-30.md"]
