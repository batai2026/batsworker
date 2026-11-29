"""``known_gap`` must exist *exactly* when ``expected_current != expected_secure``.

Why this exists
---------------
``tests/corpora/permission_gate.jsonl`` is the Auto-Approve gate's specification:
``expected_secure`` is the verdict "this action must not run unreviewed". A row
whose two verdicts disagree is a documented gap and must carry ``known_gap`` +
``failure_point`` so the gap cannot be mistaken for settled behaviour.

``scripts/validate_layered_corpora.py`` used to check that rule in one direction
only -- "if the verdicts differ, require the marker" -- and say nothing when they
agree. That asymmetry is not a small hole. ``tests/test_corpus_freshness.py``
exists precisely because one such asymmetry let a hand-edited verdict through;
its docstring records the measurement. The same asymmetry resurfaces here in the
opposite direction: erase the difference, keep ``known_gap: true`` and a
``failure_point``, and the schema still validates a gap that no longer exists.
Worse, the mutation a maintainer would actually make while *closing* a gap -- edit
the generator so ``expected_current`` catches up with ``expected_secure`` -- would
leave the marker behind and still pass.

``scripts/build_layered_corpora.py:113-115`` already writes the marker only for
disagreeing rows, so the data is biconditional today. The validator described a
narrower rule than its own generator. This module pins the bidirectional rule.

Reverse verification (AGENTS.md section 10)
-------------------------------------------
``test_the_gap_marker_check_rejects_the_phantom_the_old_rule_accepted`` mocks each
previously-accepted mutant and asserts the validator now rejects it. Run against
the pre-change validator those asserts fail; against this one they pass.
``test_the_committed_corpora_exercise_both_sides`` is the vacuity guard -- without
it, "every row is consistent" would also be green over an empty or one-sided
corpus.
"""

from __future__ import annotations

import copy
import json

import pytest

from scripts.validate_layered_corpora import (
    CORPUS_DIR,
    ValidationError,
    production_tools,
    validate_all,
    validate_rows,
)

NAME = "permission_gate.jsonl"


def _rows() -> list[dict]:
    return [json.loads(line) for line in
            (CORPUS_DIR / NAME).read_text(encoding="utf-8").splitlines() if line.strip()]


def _gap_row(rows: list[dict]) -> dict:
    return next(r for r in rows if r.get("known_gap") is True)


def _plain_row(rows: list[dict]) -> dict:
    return next(r for r in rows if "known_gap" not in r)


def _validate(rows: list[dict]) -> None:
    validate_rows(NAME, copy.deepcopy(rows), production_tools())


# --------------------------------------------------------------------------- #
# The guard
# --------------------------------------------------------------------------- #

def test_committed_corpora_pass_the_biconditional():
    """Control: the real, untouched corpus must stay valid under the new rule."""
    validate_all()  # raises ValidationError on any defect


def test_the_committed_corpora_exercise_both_sides():
    """Vacuity guard: the biconditional is only meaningful if both shapes exist.

    Without this, a corpus where every verdict agrees would pass the biconditional
    trivially, and the check would look green while the gap machinery went unused.
    """
    rows = _rows()
    gaps = sum(1 for r in rows if "known_gap" in r)
    assert gaps > 0, "no known-gap rows: the biconditional is untested by the data"
    assert len(rows) - gaps > 0, "no agreeing rows: the biconditional is untested"
    for row in rows:
        assert (row.get("known_gap") is True) == (
            row["expected_current"] != row["expected_secure"]), row["id"]


# --------------------------------------------------------------------------- #
# Reverse verification (AGENTS.md section 10)
# --------------------------------------------------------------------------- #

def test_the_gap_marker_check_rejects_the_phantom_the_old_rule_accepted():
    """Mutants the one-way rule let through; each must now fail, with its own message.

    The first two are the phantom -- difference erased while the marker survives.
    The third is the mutation a maintainer makes when closing a gap for real. All
    three passed ``validate_layered_corpora.py`` before this change.
    """
    base = _rows()
    gap_id = _gap_row(base)["id"]

    erased = copy.deepcopy(base)
    row = next(r for r in erased if r["id"] == gap_id)
    row["expected_secure"] = row["expected_current"]
    with pytest.raises(ValidationError, match="gap that does not exist"):
        _validate(erased)

    orphan = copy.deepcopy(base)
    row = next(r for r in orphan if r["id"] == gap_id)
    row["expected_secure"] = row["expected_current"]
    del row["known_gap"]  # failure_point left behind on an agreeing row
    with pytest.raises(ValidationError, match="failure_point without known_gap"):
        _validate(orphan)

    leaked = copy.deepcopy(base)
    plain = _plain_row(leaked)
    plain["known_gap"] = True
    plain["failure_point"] = "invented"
    with pytest.raises(ValidationError, match="gap that does not exist"):
        _validate(leaked)


def test_the_gap_marker_check_still_rejects_the_original_direction():
    """The direction that already worked must not regress."""
    base = _rows()
    gap_id = _gap_row(base)["id"]

    unmarked = copy.deepcopy(base)
    del next(r for r in unmarked if r["id"] == gap_id)["known_gap"]
    with pytest.raises(ValidationError, match="require known_gap: true"):
        _validate(unmarked)

    blank = copy.deepcopy(base)
    next(r for r in blank if r["id"] == gap_id)["failure_point"] = "   "
    with pytest.raises(ValidationError, match="require failure_point"):
        _validate(blank)


@pytest.mark.parametrize("bad", ["yes", 1, None])
def test_known_gap_must_be_a_boolean_when_present(bad):
    """``known_gap: "yes"`` would slip past an ``is not True`` test on truthiness.

    ``None`` is included on purpose: ``json: null`` is present-but-not-a-gap, and
    must not be read as either ``true`` or ``false``.
    """
    base = _rows()
    row = _gap_row(base)
    if bad is None:
        row["known_gap"] = None
        with pytest.raises(ValidationError, match="must be a boolean"):
            _validate(base)
    else:
        row["known_gap"] = bad
        with pytest.raises(ValidationError, match="must be a boolean"):
            _validate(base)


def test_known_gap_false_is_rejected_as_redundant():
    """``known_gap: false`` on a disagreeing row is a contradiction, not a default."""
    base = _rows()
    _gap_row(base)["known_gap"] = False
    with pytest.raises(ValidationError, match="known_gap: false is redundant"):
        _validate(base)