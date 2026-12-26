"""The mutation runner must fail on the failure mode it was written to prevent.

Why this exists
---------------
`scripts/run_mutation.py` exists because a mutation arm silently no-op'd and the
harness called it a pass (F-9a097c54, AGENTS.md 11.2.1). Writing the runner is
not the fix; proving the runner would have caught that exact shape is.

So every test here is a reverse verification: build a tiny synthetic tree, make
the runner do the forbidden thing, and require it to say FAIL. The interesting
cases are the ones where "nothing happened" would otherwise read as success:

  * a CRLF file matched with an LF pattern (the 2026-11-30 bug verbatim);
  * a mutation whose replacement reproduces the original bytes;
  * a mutant the tests do not notice (the test itself is blind);
  * a control that goes red (the suite is brittle, so caught counts mean nothing);
  * a baseline that is already red (nothing below it is evidence);
  * a file that is not restored byte-for-byte.

The positive cases exist so the negatives cannot pass for the wrong reason: a
runner that always fails would satisfy every assertion above.
"""

from __future__ import annotations

import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import run_mutation as rm  # noqa: E402

# A test module that fails if the marker string is absent from subject.py.
# Deliberately dumb: this test verifies the *runner*, not a real contract.
_DETECTOR = '''\
import pathlib

SUBJECT = pathlib.Path(__file__).with_name("subject.py")


def test_marker_present():
    assert "MARKER" in SUBJECT.read_text(encoding="utf-8")
'''

_SUBJECT = "VALUE = 1  # MARKER\n"


def _tree(tmp_path: Path, *, subject: str = _SUBJECT, detector: str = _DETECTOR,
          newline: str = "\n") -> rm.Target:
    """Create a one-file project plus one test, returning the target to run."""
    (tmp_path / "subject.py").write_bytes(subject.replace("\n", newline).encode("utf-8"))
    (tmp_path / "test_detector.py").write_bytes(detector.replace("\n", newline).encode("utf-8"))
    return rm.Target(
        id="synthetic",
        path="subject.py",
        tests=("test_detector.py",),
        arms=(),
    )


def _arm(arm_id: str, kind: str, pattern: str, replacement: str) -> rm.Arm:
    return rm.Arm(id=arm_id, kind=kind, description=arm_id,
                  pattern=pattern, replacement=replacement)


def _run(target: rm.Target, tmp_path: Path, arms: tuple[rm.Arm, ...]) -> rm.TargetResult:
    target = rm.Target(id=target.id, path=target.path, tests=target.tests, arms=arms)
    return rm.run_target(target, tmp_path, verbose=False)


# ---------------------------------------------------------------------------
# Rule 1: line endings are normalised before matching
# ---------------------------------------------------------------------------

def test_crlf_file_is_mutated_by_an_lf_pattern(tmp_path):
    """The 2026-11-30 bug: a multi-line LF pattern against a CRLF file."""
    target = _tree(tmp_path, subject="A = 1  # MARKER\r\nB = 2\r\n")
    arm = _arm("multi-line", rm.MUTANT,
               pattern="A = 1  # MARKER\nB = 2\n",
               replacement="A = 1\nB = 2\n")   # drops MARKER -> test must fail
    result = _run(target, tmp_path, (arm,))
    assert result.arms[0].outcome == rm.CAUGHT, result.arms[0]

    # And the file came back with its original CRLF endings, not LF.
    assert b"\r\n" in (tmp_path / "subject.py").read_bytes()
    assert result.restored


def test_normalised_round_trip_preserves_bytes(tmp_path):
    for style in ("\n", "\r\n"):
        path = tmp_path / f"f{style == chr(13) + chr(10)}.txt"
        raw = "alpha\nbeta\n".replace("\n", style).encode("utf-8")
        path.write_bytes(raw)
        text, detected = rm.read_normalised(path)
        rm.write_with_style(path, text, detected)
        assert path.read_bytes() == raw, style


# ---------------------------------------------------------------------------
# Rule 2: a mutation that changes no bytes is a failure
# ---------------------------------------------------------------------------

def test_pattern_not_found_is_a_miss_not_a_skip(tmp_path):
    target = _tree(tmp_path)
    arm = _arm("ghost", rm.MUTANT, pattern="NOT IN FILE", replacement="x")
    result = _run(target, tmp_path, (arm,))
    assert result.arms[0].outcome == rm.MISS
    assert not result.arms[0].ok
    assert not result.ok


def test_replacement_reproducing_original_is_a_miss(tmp_path):
    """Found, replaced, identical bytes -- still zero evidence."""
    target = _tree(tmp_path)
    arm = _arm("noop", rm.MUTANT,
               pattern="VALUE = 1  # MARKER\n", replacement="VALUE = 1  # MARKER\n")
    result = _run(target, tmp_path, (arm,))
    assert result.arms[0].outcome == rm.MISS, result.arms[0]
    assert "reproduced" in result.arms[0].detail


def test_apply_arm_reports_both_ways(tmp_path):
    text = "a\nb\n"
    landed, why = rm.apply_arm(text, _arm("x", rm.MUTANT, "a\nb\n", "a\nc\n"))
    assert landed == "a\nc\n" and why == ""
    same, why = rm.apply_arm(text, _arm("y", rm.MUTANT, "a\nb\n", "a\nb\n"))
    assert same == text and why


# ---------------------------------------------------------------------------
# Rule 3: mutants must be caught, controls must stay green
# ---------------------------------------------------------------------------

def test_mutant_the_tests_ignore_fails_the_run(tmp_path):
    target = _tree(tmp_path)
    arm = _arm("invisible", rm.MUTANT,
               pattern="VALUE = 1", replacement="VALUE = 2")  # MARKER untouched
    result = _run(target, tmp_path, (arm,))
    assert result.arms[0].outcome == rm.MISSED, result.arms[0]
    assert not result.ok


def test_control_going_red_fails_the_run(tmp_path):
    """Brittle suite: it reds on a harmless edit, so caught counts are worthless."""
    brittle = '''\
import pathlib

SUBJECT = pathlib.Path(__file__).with_name("subject.py")


def test_exact_bytes():
    assert SUBJECT.read_text(encoding="utf-8") == "VALUE = 1  # MARKER\\n"
'''
    target = _tree(tmp_path, detector=brittle)
    arm = _arm("harmless", rm.CONTROL,
               pattern="VALUE = 1", replacement="# a comment\nVALUE = 1")
    result = _run(target, tmp_path, (arm,))
    assert result.arms[0].outcome == rm.OVERRED, result.arms[0]
    assert not result.ok


def test_red_baseline_stops_before_any_arm(tmp_path):
    broken = '''\
def test_already_broken():
    assert False
'''
    target = _tree(tmp_path, detector=broken)
    arm = _arm("m", rm.MUTANT, pattern="VALUE = 1", replacement="VALUE = 2")
    result = _run(target, tmp_path, (arm,))
    assert result.baseline_red is not None
    assert result.arms == [], "no arm may run on an already-red tree"
    assert not result.ok


def test_good_mutants_and_control_pass(tmp_path):
    target = _tree(tmp_path)
    arms = (
        _arm("drop-marker", rm.MUTANT,
             pattern="VALUE = 1  # MARKER\n", replacement="VALUE = 1\n"),
        _arm("harmless", rm.CONTROL,
             pattern="VALUE = 1", replacement="# note\nVALUE = 1"),
    )
    result = _run(target, tmp_path, arms)
    assert [a.outcome for a in result.arms] == [rm.CAUGHT, rm.GREEN], result.arms
    assert result.ok


# ---------------------------------------------------------------------------
# Restoration: the tree must be byte-identical afterwards
# ---------------------------------------------------------------------------

def test_file_is_restored_even_when_pytest_explodes(tmp_path):
    target = _tree(tmp_path)
    before = (tmp_path / "subject.py").read_bytes()
    arm = _arm("explode", rm.MUTANT, pattern="VALUE", replacement="raise SystemExit")
    result = _run(target, tmp_path, (arm,))
    assert (tmp_path / "subject.py").read_bytes() == before
    assert result.restored


def test_restored_is_false_if_bytes_differ(tmp_path, monkeypatch):
    """The restore check must be able to say no.

    A tampering writer that also defeats the final rewrite: `restored` must flip
    to False and the target must not count as ok. Without this, `restored` is a
    field nobody has ever seen be False -- i.e. decoration.
    """
    target = _tree(tmp_path)
    arm = _arm("m", rm.MUTANT, pattern="VALUE = 1", replacement="VALUE = 2")

    def corrupting_restore(path: Path, pristine_bytes: bytes) -> None:
        path.write_bytes(pristine_bytes + b"# tampered\n")

    monkeypatch.setattr(rm, "_restore", corrupting_restore)
    result = _run(target, tmp_path, (arm,))
    assert result.restored is False
    assert not result.ok


# ---------------------------------------------------------------------------
# The arms shipped for this repo must be anchored in the real files
# ---------------------------------------------------------------------------

def test_shipped_arms_are_anchored():
    problems = [p for t in rm.TARGETS for p in rm.check_anchoring(t, REPO_ROOT)]
    assert problems == [], "\n".join(problems)


def test_every_shipped_target_has_a_control():
    """Without a control, N caught mutants cannot distinguish 'good tests' from
    'always red'."""
    for target in rm.TARGETS:
        kinds = [a.kind for a in target.arms]
        assert rm.CONTROL in kinds, f"{target.id} has no control arm"
        assert rm.MUTANT in kinds, f"{target.id} has no mutant arm"


def test_shipped_arm_ids_are_unique():
    for target in rm.TARGETS:
        ids = [a.id for a in target.arms]
        assert len(ids) == len(set(ids)), f"{target.id}: duplicate arm ids {ids}"


# ---------------------------------------------------------------------------
# Arms that build their mutation must not be able to lie about it
#
# 2026-12-07: a routine bump of the pypdf pin to 7.2.0 left five arms whose patterns
# still said `7.1.1` / `1.44`. They reported `miss` -- "the anchor is gone" -- which is
# the right symptom, but only because two checks below existed. The arms now take their
# anchors from the declaration at run time; these keep that honest.
# ---------------------------------------------------------------------------

def test_a_frozen_literal_that_is_gone_is_reported_not_skipped():
    """The shape that broke: a pattern carrying a version that has since moved."""
    arm = rm.Arm(id="stale", kind=rm.MUTANT, description="frozen literal",
                 pattern="`pypdf>=1.0.0`) remain", replacement="x")
    target = rm.Target(id="probe", path="SECURITY.md",
                       tests=("tests/test_version_floors.py",), arms=(arm,))
    problems = rm.check_anchoring(target, REPO_ROOT)
    assert len(problems) == 1, problems


def test_a_builder_that_finds_nothing_is_reported_not_skipped():
    arm = rm.Arm(id="dead", kind=rm.MUTANT, description="builder finds nothing",
                 pattern="", replacement="", build=lambda text: None)
    target = rm.Target(id="probe", path="SECURITY.md",
                       tests=("tests/test_version_floors.py",), arms=(arm,))
    problems = rm.check_anchoring(target, REPO_ROOT)
    assert len(problems) == 1, problems


def test_a_builder_mutation_outside_the_citation_grammar_is_refused():
    """A bare `7.2.0.0` is invisible to the guard, so it would read as `missed`.

    That is a false "the test is blind" verdict, and it happened on the first attempt at
    this fix. `_cite` refuses it instead, so the arm is reported as unable to land.
    """
    sentence = ("The version floors in `pyproject.toml` (e.g.\n"
                "  `pypdf>=7.2.0`) remain the review-time control")
    assert rm._cite(sentence, "7.2.0.0") is None
    assert rm._cite(sentence, "pypdf>=7.2.0") is not None
    assert rm._cite(sentence, "pypdf>=7.2.0", "tzdata>=2024.1") is not None


# ---------------------------------------------------------------------------
# AGENTS.md 11.2.1: the reverse-verification has to live in the repo
# ---------------------------------------------------------------------------

def test_reverse_verifier_cases_are_anchored():
    """The reverse-verifier's `old` snippets must still exist in the runner.

    A drifted reverse-verifier is the same defect one level up: it would print
    `PATTERN MISSING`, carry on, and we would read a clean run as evidence.
    """
    from scripts import verify_mutation_harness as vh

    runner, _ = rm.read_normalised(REPO_ROOT / vh.RUNNER)
    missing = [desc for desc, old, _new, _test in vh.CASES if old not in runner]
    assert missing == [], "\n".join(missing)


def test_reverse_verifier_targets_real_self_tests():
    """Every case must name a test that exists in this file."""
    from scripts import verify_mutation_harness as vh

    defined = {name for name in dir(sys.modules[__name__])
               if name.startswith("test_")}
    unknown = [test for _d, _o, _n, test in vh.CASES if test not in defined]
    assert unknown == [], f"reverse-verifier names tests that do not exist: {unknown}"


def test_reverse_verifier_is_in_the_repo_not_a_scratch_dir():
    """AGENTS.md 11.2.1 closed the "script lives outside the repo" gap."""
    assert (REPO_ROOT / "scripts" / "verify_mutation_harness.py").is_file()


# ---------------------------------------------------------------------------
# The CI wiring must not be allowed to rot into a permanent `skipped`
# ---------------------------------------------------------------------------

def _pytest_job() -> dict:
    import yaml

    ci = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml")
                        .read_text(encoding="utf-8"))
    return ci["jobs"]["pytest"]


def test_ci_runs_the_reverse_verifier_on_at_least_one_matrix_leg():
    """A step guarded by an `if:` that no matrix leg satisfies is dead weight.

    This is the AGENTS.md 1.1 shape one level down: the job is green, the step
    says `skipped`, and nothing in the repo asserts the two conditions can ever
    intersect. Read the matrix and evaluate the guard against it.
    """
    job = _pytest_job()
    versions = [str(v) for v in job["strategy"]["matrix"]["python-version"]]
    verifier_steps = [s for s in job["steps"]
                      if (s.get("run") or "").strip().startswith(
                          "python scripts/verify_mutation_harness.py")]
    assert len(verifier_steps) == 1, (
        f"expected exactly one reverse-verifier step, found {len(verifier_steps)}")
    guard = verifier_steps[0].get("if") or ""
    assert guard, "the reverse-verifier step is unguarded; pin it to one matrix leg"

    satisfiable = [v for v in versions if f"'{v}'" in guard or f'"{v}"' in guard]
    assert satisfiable, (
        f"the guard {guard!r} names no matrix version; matrix is {versions}, "
        "so the step would always be skipped")


def test_ci_pytest_still_runs_the_suite():
    """The reverse-verifier is an addition, not a replacement."""
    job = _pytest_job()
    runs = [s.get("run", "") for s in job["steps"]]
    assert any("pytest tests" in r for r in runs), runs


# ---------------------------------------------------------------------------
# End to end: the shipped arms actually run, and their verdicts are required
# ---------------------------------------------------------------------------

def test_shipped_targets_run_green():
    """Run the real arms against the real files.

    This is the outer assertion: whatever the unit tests above prove about the
    mechanism, the arms shipped for this repository must still catch their
    mutants. Slow (~15s), so it is the last thing here on purpose.
    """
    results = [rm.run_target(t, REPO_ROOT, verbose=False) for t in rm.TARGETS]
    problems = []
    for tr in results:
        if tr.baseline_red is not None:
            problems.append(f"{tr.target.id}: baseline red -- {tr.baseline_red.summary}")
        if not tr.restored:
            problems.append(f"{tr.target.id}: {tr.target.path} not byte-restored")
        problems.extend(f"{tr.target.id}/{a.arm.id}: {a.outcome} ({a.summary})"
                        for a in tr.arms if not a.ok)
    assert problems == [], "\n".join(problems)
