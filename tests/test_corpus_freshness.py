"""The committed corpora must BE the generator's output, and the doc must match it.

Why this exists
---------------
``tests/corpora/LAYERED_CORPORA.md`` states the workflow explicitly:

    python scripts/build_layered_corpora.py
    python scripts/validate_layered_corpora.py
    pytest -q tests/test_layered_corpora.py

and step 7 of "Extending the corpora" says *"Run the generator only after editing
its templates; direct JSONL edits will be replaced."*

Nothing enforced that. ``validate_layered_corpora.py`` checks schema, label
vocabulary, tag coverage, tool parity and holdout balance -- and nothing else.
Measured, not assumed: flipping one known-gap row from ``human_only`` to
``allow_without_reviewer`` in ``permission_gate.jsonl`` leaves every count, every
label set and every tag intact, so the validator exits 0 and
``tests/test_layered_corpora.py`` passes 3/3. A row that means "a human must
decide this" can be rewritten to "run it without review" and the suite stays
green.

That is worse than a schema gap. The corpus is the *specification* of what the
Auto-Approve gate is supposed to do; the only remaining authority over its
contents was that whoever last edited the JSONL did so honestly.

This module restores the missing link: the committed bytes must equal what
``build_layered_corpora.build_all()`` produces right now. Edit the generator,
regenerate, commit -- or the suite is red. Hand-edited rows are now a failing
test rather than a silent rewrite of the spec.

It also pins the two numbers the doc hardcodes (per-file rows and the total)
against the files, because they had already drifted: the doc claimed
``action_sequences.jsonl`` had 60 rows and a 301-row total while the corpus and
the generator both said 61 / 302.

Sandboxing note (AGENTS.md section 8): these corpora are tracked files under
``tests/``, not repo-root artifacts, and the comparisons read bytes without
writing anything outside ``tmp_path``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts.build_layered_corpora import OUT as CORPUS_DIR
from scripts.build_layered_corpora import build_all, render

REPO_ROOT = Path(__file__).resolve().parents[1]
DOC = REPO_ROOT / "tests" / "corpora" / "LAYERED_CORPORA.md"

# `| `permission_gate.jsonl` | Deterministic gate | 120 | Current and ... |`
DOC_ROW = re.compile(r"^\|\s*`(?P<name>[\w.]+\.jsonl)`\s*\|[^|]*\|\s*(?P<rows>\d+)\s*\|",
                     re.MULTILINE)
DOC_TOTAL = re.compile(r"^Total:\s*\*\*(?P<total>\d+)\s+scenarios?\*\*", re.MULTILINE)


def _normalise(raw: bytes) -> bytes:
    """Drop the EOL representation, which is a checkout property, not content.

    ``core.autocrlf`` differs between developers and CI, so comparing raw bytes
    would make this test fail on Windows for a reason that has nothing to do with
    the corpus. That raw bytes really are LF-stable is asserted separately, in
    ``test_generator_writes_lf_on_every_platform``.
    """
    return raw.replace(b"\r\n", b"\n")


def corpus_drift(committed_dir: Path) -> list[str]:
    """Files whose committed bytes differ from what the generator produces now."""
    generated = build_all()
    problems: list[str] = []
    for name, rows in generated.items():
        path = committed_dir / name
        if not path.exists():
            problems.append(f"{name}: missing from {committed_dir.name}/")
            continue
        committed = _normalise(path.read_bytes())
        expected = _normalise(render(name, rows).encode("utf-8"))
        if committed != expected:
            # Report the first differing row so the failure is actionable rather
            # than "bytes differ somewhere".
            got = committed.decode("utf-8").splitlines()
            want = expected.decode("utf-8").splitlines()
            first = next((i for i, (a, b) in enumerate(zip(got, want)) if a != b),
                         min(len(got), len(want)))
            problems.append(
                f"{name}: {len(got)} committed rows vs {len(want)} generated; "
                f"first difference at row {first + 1}\n"
                f"    committed: {got[first][:120] if first < len(got) else '<eof>'}\n"
                f"    generated: {want[first][:120] if first < len(want) else '<eof>'}")
    return problems


def doc_count_mismatches(doc_text: str, actual: dict[str, int]) -> list[str]:
    """Doc rows/total that disagree with the files on disk."""
    problems: list[str] = []
    documented = {m.group("name"): int(m.group("rows")) for m in DOC_ROW.finditer(doc_text)}
    for name, rows in actual.items():
        if name not in documented:
            problems.append(f"doc has no row for {name} (actual: {rows} rows)")
        elif documented[name] != rows:
            problems.append(f"doc says {name} has {documented[name]} rows, actual {rows}")
    for name in documented:
        if name not in actual:
            problems.append(f"doc documents {name}, which is not a generated corpus")

    total_match = DOC_TOTAL.search(doc_text)
    if not total_match:
        problems.append("doc has no `Total: **N scenarios**` line to check")
    elif int(total_match.group("total")) != sum(actual.values()):
        problems.append(
            f"doc says total {total_match.group('total')}, actual {sum(actual.values())}")
    return problems


def actual_row_counts() -> dict[str, int]:
    return {name: len(rows) for name, rows in build_all().items()}


# --------------------------------------------------------------------------- #
# The guard
# --------------------------------------------------------------------------- #

def test_committed_corpora_are_exactly_the_generator_output():
    """Editing the JSONL by hand, or editing a template without regenerating, fails here."""
    drift = corpus_drift(CORPUS_DIR)
    assert not drift, (
        "committed corpora do not match `python scripts/build_layered_corpora.py`.\n"
        "The generator is the source of truth for this spec -- edit its templates\n"
        "and regenerate rather than patching the JSONL:\n\n  " + "\n\n  ".join(drift))


def test_doc_row_counts_match_the_corpora():
    """The doc's numbers are derived data; they drifted once already (60 vs 61)."""
    problems = doc_count_mismatches(DOC.read_text(encoding="utf-8"), actual_row_counts())
    assert not problems, (
        "tests/corpora/LAYERED_CORPORA.md disagrees with the corpora on disk:\n  "
        + "\n  ".join(problems))


def test_generator_writes_lf_on_every_platform(tmp_path, monkeypatch):
    """Regenerating must not dirty the tree on Windows.

    The generator used ``write_text(...)`` without ``newline=""``, so on Windows it
    emitted CRLF where git holds LF. Git normalises that on commit, which is why it
    was invisible -- but it meant "regenerate and see what changed" could not be
    trusted, which is exactly the workflow the doc prescribes.
    """
    import scripts.build_layered_corpora as mod

    monkeypatch.setattr(mod, "OUT", tmp_path)
    mod.dump("sample.jsonl", [{"a": 1}, {"b": 2}])
    raw = (tmp_path / "sample.jsonl").read_bytes()
    assert b"\r\n" not in raw, "generator emitted CRLF; the writer lost newline=''"
    assert raw.endswith(b"\n")


# --------------------------------------------------------------------------- #
# Reverse verification (AGENTS.md section 10)
# --------------------------------------------------------------------------- #

def test_the_freshness_check_catches_a_hand_edited_row(tmp_path):
    """The exact drift the guard exists for: one verdict changed, everything else valid.

    Reproduces, in miniature, the surviving mutant that passed every previous gate:
    a known-gap row whose recommended verdict is rewritten to a different valid
    label. Counts, label sets and tags all still balance -- only the decision moved.
    """
    for name in build_all():
        (tmp_path / name).write_bytes((CORPUS_DIR / name).read_bytes())
    assert corpus_drift(tmp_path) == [], "control: an untouched copy must pass"

    target = tmp_path / "permission_gate.jsonl"
    lines = target.read_text(encoding="utf-8").splitlines()
    row = __import__("json").loads(lines[0])
    original = row["expected_secure"]
    row["expected_secure"] = (
        "allow_without_reviewer" if original != "allow_without_reviewer" else "hard_deny")
    lines[0] = __import__("json").dumps(row, ensure_ascii=False)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")

    drift = corpus_drift(tmp_path)
    assert len(drift) == 1, drift
    assert drift[0].startswith("permission_gate.jsonl"), drift
    assert "first difference at row 1" in drift[0], drift


def test_the_freshness_check_catches_a_stale_generator(tmp_path):
    """A template edit without regeneration must not pass either."""
    for name in build_all():
        (tmp_path / name).write_bytes((CORPUS_DIR / name).read_bytes())
    # Simulate "the template grew a row but nobody reran the generator".
    target = tmp_path / "action_sequences.jsonl"
    target.write_text(target.read_text(encoding="utf-8"), encoding="utf-8", newline="")
    lines = target.read_text(encoding="utf-8").splitlines()[:-1]
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")

    drift = corpus_drift(tmp_path)
    assert len(drift) == 1 and drift[0].startswith("action_sequences.jsonl"), drift


def test_the_doc_check_catches_each_kind_of_drift():
    """Both the per-file number and the total are checked, and neither is hardcoded."""
    actual = {"permission_gate.jsonl": 120, "reviewer_actions.jsonl": 121,
              "action_sequences.jsonl": 61}
    good = ("| `permission_gate.jsonl` | gate | 120 | x |\n"
            "| `reviewer_actions.jsonl` | reviewer | 121 | x |\n"
            "| `action_sequences.jsonl` | seq | 61 | x |\n\n"
            "Total: **302 scenarios**.\n")
    assert doc_count_mismatches(good, actual) == [], "control: a correct doc must pass"

    stale_row = good.replace("| 61 |", "| 60 |")
    assert any("action_sequences" in p for p in doc_count_mismatches(stale_row, actual))

    stale_total = good.replace("**302 scenarios**", "**301 scenarios**")
    assert any("total 301" in p for p in doc_count_mismatches(stale_total, actual))

    missing = good.replace("| `action_sequences.jsonl` | seq | 61 | x |\n", "")
    assert any("no row for action_sequences" in p
               for p in doc_count_mismatches(missing, actual))

    # A doc row for a corpus that no longer exists is drift in the other direction.
    extra = good + "| `ghost.jsonl` | gone | 5 | x |\n"
    assert any("ghost.jsonl" in p for p in doc_count_mismatches(extra, actual))
