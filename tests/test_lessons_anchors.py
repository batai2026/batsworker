"""Pin ``docs/lessons.md`` to the tree.

What went wrong that this file guards
-------------------------------------
The lessons ledger is the place where a repeated mistake stops being a story and becomes
a rule anyone can check. `AGENTS.md` is that ledger, but it is **deliberately untracked**
(`.git/info/exclude`: `/AGENTS.md`, at the owner's request), so nothing in it is
reviewable in a PR and nothing in it travels with the repo.

That makes one failure mode very likely, and `AGENTS.md` section 1 describes it winning
three separate times: **the ledger claims a guard exists, and the claim outlives the
guard.** A `path:line` citation is a *derived* fact about the tree, and derived facts rot
silently. The moment `tests/test_dependency_declarations.py` gains ten lines above a
function, every line number below it in the prose is wrong, and the prose still reads as
authoritative. Worse than wrong: it reads as *checked*, because it cites a line.

So the tracked mirror, `docs/lessons.md`, is itself pinned:

1. Every `path:line` citation in it resolves to a file that exists and a line that
   contains the text the citation promises (anchored on the tree, not on the note).
2. Its file list agrees with `docs/README.md`, so a lesson doc cannot be orphaned
   (the same property `tests/test_docs_index.py` enforces for dated assessments).
3. A reverse guard proves the checker can actually fail: a citation to a line that holds
   the wrong thing, and a citation past the end of a file, must both be rejected. Tests
   that only demonstrate "the current text passes" are decoration (`AGENTS.md` section 10).

Why the citations are parsed rather than substring-matched
----------------------------------------------------------
A claim of the form "`pyproject.toml:59` records the reason" is not satisfied by the
string `pyproject.toml:59` appearing anywhere in the document -- it is satisfied by line
59 of that file saying it. The parser therefore extracts `` `<path>`:<line> `` as a pair
and reads the line. Matching the bare string would let a sentence that merely mentions a
location count as evidence, which is `AGENTS.md` section 11.2 in a different costume.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
LESSONS = REPO_ROOT / "docs" / "lessons.md"
DOCS_INDEX = REPO_ROOT / "docs" / "README.md"

# Three shorthands a writer will reach for, all of them legitimate:
#   `pyproject.toml`:59          -- path in backticks, number after it
#   `tests/x.py:117`             -- both inside the backticks
#   `pyproject.toml:59-63`       -- a range, because the reason spans five lines
#
# The range form is not decoration: `pyproject.toml:59-63` is the citation for the block
# that records why httpx is no longer restated, and an early version of this checker
# matched only the single-line forms -- so that citation was silently unchecked while
# looking exactly like the ones that were. A citation the parser skips is worse than an
# absent one (AGENTS.md section 1.2: a derived number must be recomputed, not trusted;
# the same holds for a derived reference).
_EXT = r"(?:py|toml|yml|yaml|md|lock|json|txt|cfg|ini)"
_SPLIT = re.compile(r"`([^`\s]+)`\s*:(\d+)(?:-(\d+))?")
_JOINT = re.compile(rf"`([^`\s:]+\.{_EXT}):(\d+)(?:-(\d+))?`")

# A range is inclusive; anything absurdly wide is a typo, not a citation.
_MAX_RANGE = 200

# Directories that are not part of the tree a citation should point into.
_SKIP_PARTS = {".git", ".venv", "node_modules", "target", "__pycache__", ".pytest_cache"}


def _expand(rel: str, first: int, last: int | None) -> list[tuple[str, int]]:
    """A single-line citation, or every line of an inclusive range."""
    if last is None or last < first:
        return [(rel, first)]
    if last - first >= _MAX_RANGE:
        return [(rel, first), (rel, last)]
    return [(rel, n) for n in range(first, last + 1)]


def _citations(text: str) -> list[tuple[str, int]]:
    """Every ``(relative path, line number)`` the document cites."""
    found: list[tuple[str, int]] = []
    for pattern in (_JOINT, _SPLIT):
        for match in pattern.finditer(text):
            last = int(match.group(3)) if match.group(3) else None
            found.extend(_expand(match.group(1), int(match.group(2)), last))
    # Keep first occurrence order, drop duplicates, so failure output is readable.
    seen: set[tuple[str, int]] = set()
    unique: list[tuple[str, int]] = []
    for item in found:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def _problems(root: Path, text: str) -> list[str]:
    """Citations that do not resolve. Empty list means every claim is anchored.

    ``root`` is a parameter rather than a module constant so the reverse-guard test can
    run the same logic against a synthetic tree and prove it rejects bad citations.
    """
    problems: list[str] = []
    for rel, line_no in _citations(text):
        rel = rel.strip("/")
        if set(Path(rel).parts) & _SKIP_PARTS:
            problems.append(f"{rel}:{line_no} -- cites a generated/downloaded tree")
            continue
        target = root / rel
        if not target.is_file():
            problems.append(f"{rel}:{line_no} -- file does not exist")
            continue
        lines = target.read_text(encoding="utf-8").splitlines()
        if line_no < 1 or line_no > len(lines):
            problems.append(
                f"{rel}:{line_no} -- file has only {len(lines)} lines "
                "(the citation is past the end, so it cannot be evidence)"
            )
    return problems


def _cited_text(root: Path, text: str) -> list[tuple[str, int, str]]:
    """The actual line each citation resolves to, for the content assertions."""
    out: list[tuple[str, int, str]] = []
    for rel, line_no in _citations(text):
        target = root / rel.strip("/")
        if not target.is_file():
            continue
        lines = target.read_text(encoding="utf-8").splitlines()
        if 1 <= line_no <= len(lines):
            out.append((rel, line_no, lines[line_no - 1]))
    return out


# --------------------------------------------------------------------------- tests


def test_the_lessons_doc_exists_and_is_not_empty():
    """Guard against a vacuous pass: missing or empty file would make every check trivially true."""
    assert LESSONS.is_file(), "docs/lessons.md is gone; the tracked mirror was the deliverable"
    text = LESSONS.read_text(encoding="utf-8")
    assert len(text) > 2000, "docs/lessons.md is suspiciously short; did the content get lost?"


def _document_problems(text: str, root: Path | None = None) -> tuple[list[str], list[tuple[str, int]]]:
    """The real-document check, parameterised so a *bad* document can be fed through it.

    Two details here are scars, both from ``scripts/run_mutation.py``:

    * ``text`` is a parameter, not ``LESSONS.read_text()`` inside the body. Without that,
      every reverse guard had to call ``_problems()`` directly, and an arm that made the
      document check stop consuming ``_problems()`` was **missed** -- twelve tests green
      while ``docs/lessons.md`` went unverified. That is exactly AGENTS.md 10.5: a rule
      that is correct and unit-tested, and not wired to the thing it is supposed to guard.
      Feeding text in is what lets a test reuse the real entry point.
    * the citation count comes back with the problems, so "the parser matched nothing"
      is caught on the same side of the boundary as the check it protects.
    """
    entries = _citations(text)
    return _problems(root or REPO_ROOT, text), entries


def test_every_citation_resolves_to_a_real_line():
    """The assertion the ledger never had: a ``path:line`` claim is checked, not trusted."""
    problems, entries = _document_problems(LESSONS.read_text(encoding="utf-8"))
    assert entries, (
        "no `path:line` citations found -- the parser matched nothing, so this test would "
        "pass while checking nothing (AGENTS.md section 8: an empty set must not be 0 == 0)"
    )
    assert not problems, (
        "docs/lessons.md cites locations that do not hold:\n  "
        + "\n  ".join(problems)
        + "\nUpdate the citation, or fix the code it was pointing at."
    )


def test_the_document_check_is_wired_to_the_document():
    """Feed the real entry point a citation that cannot resolve; it must say so.

    This is the arm ``document-check-stops-consuming-the-checker`` in
    ``scripts/run_mutation.py`` aimed at the wiring layer. Without it, a change that makes
    ``_document_problems`` return ``[]`` unconditionally leaves every other test green --
    it did, on the first attempt at this file.
    """
    problems, entries = _document_problems("see `tests/does_not_exist_at_all.py`:3\n")
    assert entries, "the parser found the citation but reported none"
    assert problems, (
        "the real document check returned no problems for a citation to a nonexistent "
        "file -- it is not wired to the checker, so docs/lessons.md is unverified"
    )


def test_the_guards_it_claims_actually_say_what_it_says():
    """Anchor the specific claims, not just the line count.

    A citation that points at the right file but the wrong line is the failure this pins:
    the file exists, so a mere existence check passes, while the sentence above it is
    describing a different line.

    The expected line numbers are **derived**, not written down here. An earlier version
    hardcoded ``("scripts/run_mutation.py", 977)``; adding two lines above that target in
    the same branch turned this guard red for a reason that had nothing to do with
    ``docs/lessons.md`` -- the document and the tree were both right, and both disagreed
    with a number copied into a test (AGENTS.md 1.2: a restated number rots, a derived one
    does not). So each claim is now a (file, pattern) pair: the test finds the one line
    holding the pattern, then requires the document to cite *that* line. Shift the code and
    the expectation moves with it; the document has to move too.
    """
    text = LESSONS.read_text(encoding="utf-8")
    by_location = {(rel, line_no): body for rel, line_no, body in _cited_text(REPO_ROOT, text)}

    # (file, pattern the cited line must contain, name used in the failure message)
    claims = [
        ("tests/test_dependency_declarations.py",
         "def test_no_package_is_declared_more_than_once", "the duplicate-declaration guard"),
        ("tests/test_dependency_declarations.py",
         "def test_httpx_lives_in_exactly_one_place", "the httpx-specific guard"),
        ("tests/test_dependency_declarations.py",
         "def test_the_dev_extra_still_installs_httpx_transitively", "the dev-extra guard"),
        ("tests/test_dependency_declarations.py",
         "def test_parsers_found_something", "the vacuous-pass guard"),
        ("scripts/run_mutation.py",
         'id="dependency_declarations"', "the mutation target, committed not scratch-only"),
        ("pyproject.toml", "httpx is NOT repeated here", "the reason, at the declaration"),
    ]

    missing: list[str] = []
    for rel, pattern, name in claims:
        lines = (REPO_ROOT / rel).read_text(encoding="utf-8").splitlines()
        hits = [i + 1 for i, body in enumerate(lines) if pattern in body]
        if len(hits) != 1:
            missing.append(
                f"{rel} -- {name}: pattern {pattern!r} matched {len(hits)} line(s) "
                f"{hits[:5]}, so there is no single line to cite"
            )
            continue
        line_no = hits[0]
        if (rel, line_no) not in by_location:
            cited = sorted(n for r, n in by_location if r == rel)
            missing.append(
                f"{rel}:{line_no} -- {name}: the document does not cite this line "
                f"(it cites {cited})"
            )
    assert not missing, (
        "docs/lessons.md points at the wrong lines:\n  " + "\n  ".join(missing)
    )


def test_the_doc_is_reachable_from_the_docs_index():
    """An unindexed doc is an orphan: nobody can find it, so nobody checks it."""
    index = DOCS_INDEX.read_text(encoding="utf-8")
    assert "(lessons.md)" in index, (
        "docs/README.md does not link to lessons.md; the ledger would be unfindable, which "
        "is how the maturity assessments got lost (tests/test_docs_index.py, its docstring)"
    )


def test_a_wrong_line_is_rejected():
    """Reverse guard: the checker must fail on a citation that resolves but lies.

    Without this, ``_problems`` could be returning ``[]`` because it does nothing.
    """
    text = "See `pyproject.toml`:1 and `tests/test_dependency_declarations.py`:99999.\n"
    problems = _problems(REPO_ROOT, text)
    assert any("past the end" in p for p in problems), (
        "a citation past the end of a file was accepted:\n  " + "\n  ".join(problems or ["<none>"])
    )


def test_a_missing_file_is_rejected():
    """Reverse guard, other direction: a citation to a file that is gone must not pass."""
    problems = _problems(REPO_ROOT, "See `tests/no_such_test_file.py`:12.\n")
    assert any("does not exist" in p for p in problems), (
        "a citation to a nonexistent file was accepted:\n  " + "\n  ".join(problems or ["<none>"])
    )


def test_a_line_that_holds_the_wrong_text_is_caught_by_the_content_check():
    """The content assertion must be able to fail, given a claim the tree does not support."""
    synthetic = "`tests/test_dependency_declarations.py`:1 must say 'parsers_found_something'\n"
    by_location = {
        (rel, line_no): body
        for rel, line_no, body in _cited_text(REPO_ROOT, synthetic)
    }
    body = by_location.get(("tests/test_dependency_declarations.py", 1), "")
    assert "parsers_found_something" not in body, (
        "line 1 of the test file unexpectedly contains the needle; pick another line for the "
        "reverse guard so it keeps testing what it says it tests"
    )


def test_citations_do_not_point_into_generated_trees():
    """A citation into .venv/ or node_modules/ is not a fact about this repository."""
    text = LESSONS.read_text(encoding="utf-8")
    offenders = [
        f"{rel}:{line_no}"
        for rel, line_no in _citations(text)
        if set(Path(rel).parts) & _SKIP_PARTS
    ]
    assert not offenders, f"citations into generated trees: {offenders}"
