"""The real-shell timeout budget, and the retry that keeps it honest.

Why this file exists
--------------------
``_shell_timeout.py`` carried two separate rules and neither was asserted:

1. **The headroom rule.** AGENTS.md section 1.2 says a timeout budget must sit at
   a stated multiple above the worst *contended* spawn, and that the two 2.4x
   strings in ``_shell_timeout.py`` had to be resolved "one way or the other --
   change the constant to 30.5, or write the rule as >= 2.3x. Do not leave a rule
   you do not satisfy yourself."

   Measured on 2026-11-29: ``REAL_SHELL_TIMEOUT = 30.0`` and the documented worst
   contended spawn is 12.70s, so the true ratio is **2.362x**. The docstring and
   the inline comment both said 2.4x, and the module had **no test file at all**
   -- ``tests/test_shell_timeout.py`` did not exist. Both halves of the rule had
   been written down and neither was checked. Prose that restates a number cannot
   notice when the number stops matching.

2. **The retry must not mask a regression.** The retry exists for a *starved*
   timeout only: one that produced no output, meaning the shell never got
   scheduled. A timeout that produced output must be returned as-is, because
   something actually ran. That is a load-bearing distinction -- invert it and the
   helper starts hiding real failures -- and it was untested.

What these tests do NOT do
--------------------------
They do not time anything (AGENTS.md section 1.1: a measurement taken on this
machine says nothing about a contended CI runner). The headroom test recomputes a
ratio from two numbers that are *recorded in the module*; it asserts the
arithmetic, not the wall clock. The retry tests drive the decision predicate with
sentinel dicts.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from _shell_timeout import REAL_SHELL_TIMEOUT, run_real_shell

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE = REPO_ROOT / "tests" / "_shell_timeout.py"

# The figure the module's own docstring records as the worst contended spawn
# ("2x cores saturated 8.94s .. 12.70s"). Parsed, not duplicated: if someone
# re-measures and records a different worst case, this test follows the record
# instead of quietly testing a number nobody uses any more.
WORST_CONTENDED = re.compile(r"2x cores saturated\s+([\d.]+)s\s*\.\.\s*([\d.]+)s")

# AGENTS.md section 1.2 sets the floor at 2.3x. Reaching a particular higher
# multiple is not required -- the rule is a floor, not a target -- but whatever
# multiple the module claims it must actually deliver.
MIN_HEADROOM = 2.3
CLAIM = re.compile(r"(\d+\.\d+)x")


def _documented_measurement() -> tuple[float, float]:
    match = WORST_CONTENDED.search(MODULE.read_text(encoding="utf-8"))
    assert match, (
        "the measured-spawn table in tests/_shell_timeout.py is gone or reworded. "
        "These tests read the worst contended figure from it; if the table moved, "
        "update WORST_CONTENDED rather than hardcoding the number here.")
    idle_low, contended_high = float(match.group(1)), float(match.group(2))
    return idle_low, contended_high


def test_budget_meets_the_documented_headroom_floor():
    """30.0s must clear AGENTS.md section 1.2's >= 2.3x floor over the worst spawn."""
    _, worst = _documented_measurement()
    ratio = REAL_SHELL_TIMEOUT / worst
    assert ratio >= MIN_HEADROOM, (
        f"REAL_SHELL_TIMEOUT={REAL_SHELL_TIMEOUT} is only {ratio:.2f}x the worst "
        f"contended spawn ({worst}s) recorded in tests/_shell_timeout.py. "
        f"AGENTS.md section 1.2 requires >= {MIN_HEADROOM}x: below that the budget "
        f"falls inside the distribution it is meant to cover, which is how "
        f"test_openshell_falls_back_when_cli_missing went red on main (2743edc) "
        f"with exit_code=None and empty output.")


def test_the_stated_ratio_is_true():
    """Every multiple the module claims must be one it actually delivers.

    This is the AGENTS.md section 1.2 defect in its original form: the module said
    2.4x while delivering 2.362x. A restated number rots; a derived one cannot.

    The claimed multiples are *parsed out of the module's prose*, not listed here.
    A hardcoded list would be one more restatement of the same fact, which is the
    failure mode being fixed -- it would need editing whenever the comment is
    reworded, and would silently stop checking if the wording changed.

    Deliberately one-sided. Claiming less than you deliver is the safe direction.
    Claiming more is the bug, because the reader then believes the budget covers a
    slower machine than it does.
    """
    _, worst = _documented_measurement()
    ratio = REAL_SHELL_TIMEOUT / worst

    prose = MODULE.read_text(encoding="utf-8")
    claims = sorted({float(m) for m in CLAIM.findall(prose)})
    assert claims, (
        "no 'N.Nx' headroom claim found in tests/_shell_timeout.py. If the comment "
        "was reworded, update CLAIM rather than deleting this test -- an unstated "
        "budget is exactly what section 1.2 is about.")

    overstated = [c for c in claims if ratio < c]
    assert not overstated, (
        f"tests/_shell_timeout.py claims {overstated}x headroom "
        f"({REAL_SHELL_TIMEOUT}s vs the recorded worst contended spawn of {worst}s) "
        f"but the real ratio is {ratio:.3f}x. AGENTS.md section 1.2: resolve it one "
        f"way or the other -- raise the constant until the claim is true, or write "
        f"the rule as the lower bound you do satisfy. Do not leave a claim you do "
        f"not meet.")

    # The claim must also be meaningful: if the prose were reworded to claim a
    # trivial multiple the check above would pass while asserting nothing.
    assert min(claims) >= MIN_HEADROOM, (
        f"the smallest claimed headroom ({min(claims)}x) is below the "
        f"{MIN_HEADROOM}x floor AGENTS.md section 1.2 sets")


def test_the_claim_parser_would_catch_the_original_defect():
    """Reverse verification (AGENTS.md section 10).

    The test above passes on the fixed text. That proves the parser found
    something, not that it would have caught the bug it exists for. Replay the
    original wording through the same parser and assert it reports an overstatement
    -- otherwise the module could regress to 2.4x and stay green.

    This matters more than usual here: my first version of this file hardcoded the
    expected multiple instead of parsing it, and a later edit that *mentioned* the
    old figure in prose was re-read as a fresh claim. Parsing prose is only useful
    if the parse is shown to discriminate.
    """
    _, worst = _documented_measurement()
    ratio = REAL_SHELL_TIMEOUT / worst

    original = "The constant raises the ceiling (30s = 2.4x the worst spawn observed)"
    caught = [c for c in (float(m) for m in CLAIM.findall(original)) if ratio < c]
    assert caught, (
        "the parser did not flag the original 2.4x claim; this reverse-"
        "verification is no longer exercising what it claims to")

    # And on the current text there is nothing to flag.
    current = MODULE.read_text(encoding="utf-8")
    assert not [c for c in (float(m) for m in CLAIM.findall(current)) if ratio < c]


# --------------------------------------------------------------------------- #
# The retry contract: starved timeouts retry, progress timeouts do not.
# --------------------------------------------------------------------------- #

def _starved():
    return {"timed_out": True, "output": "", "exit_code": None}


def _progressed():
    return {"timed_out": True, "output": "partial output", "exit_code": None}


def _ok():
    return {"timed_out": False, "output": "done", "exit_code": 0, "sandboxed": False}


def test_starved_timeout_is_retried_once():
    """No output at all means the shell never got scheduled -- retrying is safe."""
    seen: list[float] = []

    def run(command, timeout):
        seen.append(timeout)
        return _starved() if len(seen) == 1 else _ok()

    result = run_real_shell(run, "echo hi")
    assert result == _ok()
    assert len(seen) == 2, f"expected exactly one retry, saw {len(seen)} calls"
    assert all(t == REAL_SHELL_TIMEOUT for t in seen), (
        "the helper must pass its own budget, not the caller's")


def test_timeout_with_output_is_not_retried():
    """A timeout that produced output means something ran. Do not paper over it."""
    calls: list[int] = []

    def run(command, timeout):
        calls.append(1)
        return _progressed()

    result = run_real_shell(run, "sleep 999")
    assert result == _progressed()
    assert len(calls) == 1, (
        f"a timeout with output was retried ({len(calls)} calls). That masks a "
        f"real failure: the shell was running and hit the deadline, which is the "
        f"behaviour the test is supposed to observe. AGENTS.md section 1.2.")


def test_success_is_not_retried():
    """No timeout, no retry -- the retry is not a blanket do-over."""
    calls: list[int] = []

    def run(command, timeout):
        calls.append(1)
        return _ok()

    assert run_real_shell(run, "echo hi") == _ok()
    assert len(calls) == 1


def test_a_genuinely_broken_shell_still_fails():
    """Two starved attempts in a row must surface the failure, not swallow it.

    The retry's whole safety argument is "if the shell is genuinely broken the
    second attempt fails the same way". Assert it, rather than asserting the
    sentence.
    """
    calls: list[int] = []

    def run(command, timeout):
        calls.append(1)
        return _starved()

    result = run_real_shell(run, "echo hi")
    assert result["timed_out"] is True
    assert result["output"] == ""
    assert len(calls) == 2, (
        "the helper must give up after `attempts` and return the bad result; "
        "retrying forever would hide a broken shell instead of failing the test")


def test_widening_the_starved_rule_is_caught(tmp_path):
    """Reverse verification (AGENTS.md section 10).

    Everything above passes against the real helper. That proves the tests run,
    not that they would catch the dangerous edit. So build the bad shape for
    real: take the module source, delete the `and not output` half of the
    predicate, and run the same assertions against the mutant. If they still
    pass, the suite is decoration.

    Written as a mutation of the actual source rather than a hand-copied
    predicate, because a hand-copied predicate drifts from the original and then
    tests itself.
    """
    source = MODULE.read_text(encoding="utf-8")
    marker = 'return bool(res.get("timed_out")) and not res.get("output")'
    assert marker in source, (
        "the starved predicate has been rewritten; update this mutation to match "
        "so the reverse-verification keeps testing the real code")

    mutated = source.replace(
        marker, 'return bool(res.get("timed_out"))')  # the masking bug
    assert mutated != source

    namespace: dict = {}
    exec(compile(mutated, "<_shell_timeout-mutant>", "exec"), namespace)  # noqa: S102
    mutant_run = namespace["run_real_shell"]

    calls: list[int] = []

    def run(command, timeout):
        calls.append(1)
        return _progressed()

    mutant_run(run, "sleep 999")
    assert len(calls) == 2, (
        "the mutant was expected to retry a timeout that produced output -- if it "
        "did not, this reverse-verification is not exercising the predicate")

    # And the assertion in test_timeout_with_output_is_not_retried is the one that
    # would have noticed: the real helper makes exactly one call.
    calls.clear()
    run_real_shell(run, "sleep 999")
    assert len(calls) == 1


# --------------------------------------------------------------------------- #
# The "do not globally replace timeout=" rule (AGENTS.md section 1.2, scope).
#
# The section names exactly one file as needing the migration -- test_openshell.py,
# whose calls shell out for real -- and names two as must-never-touch: the mocked
# TimeoutExpired in test_sandbox.py (the 5 is a field of a fake exception, no
# subprocess) and test_shell.py::test_timeout_kills_command (timeout=1 *is* the
# thing under test; raising it deletes the assertion).
#
# So this guard is deliberately narrow. A repo-wide "no bare timeout=" rule would
# be exactly the global replacement the section forbids, and would fail on the
# files it protects.
# --------------------------------------------------------------------------- #

def test_openshell_tests_do_not_pass_bare_timeout_literals():
    """The half-migrated file is the one readers copy from, so close it.

    On 2026-11-29 tests/test_openshell.py had four call sites on the shared helper
    (105/187/192/206) and three still passing a bare timeout=5 (120/142/174). The
    prose warning about this exact shape was already in AGENTS.md; nothing checked
    it. Nobody hit a flake from the three -- subprocess.run is faked in those tests,
    so the literal never governs a real wait -- but the file taught the wrong
    pattern to whoever added the next real-shell test, and that one would flake.
    """
    source = (REPO_ROOT / "tests" / "test_openshell.py").read_text(encoding="utf-8")
    offenders = [
        (i, line.strip())
        for i, line in enumerate(source.splitlines(), 1)
        # Numeric literal only: the migrated form passes REAL_SHELL_TIMEOUT, which
        # is the whole point, so it must not be flagged.
        if re.search(r"\.run\([^)]*timeout\s*=\s*\d", line)
    ]
    assert not offenders, (
        "tests/test_openshell.py passes a literal timeout to a real-shell run; use "
        "the shared budget instead:\n"
        + "\n".join(f"  {n}: {t}" for n, t in offenders)
        + "\n\n  ex.run(cmd, timeout=_shell_timeout.REAL_SHELL_TIMEOUT)   # or, with retry:\n"
        "  _shell_timeout.run_real_shell(ex.run, cmd)\n"
        "AGENTS.md section 1.2: a file that is half migrated is the most misleading "
        "shape, because the unchanged half is what readers copy.")


def test_the_protected_literals_are_still_there():
    """The guard's scope is only correct while the exceptions still exist.

    If test_sandbox.py stopped mocking TimeoutExpired, the "never touch this 5"
    note in AGENTS.md would be obsolete and a future reader could migrate it to
    the shared budget -- changing what the test exercises. Same for the timeout=1
    that is the subject of test_shell.py::test_timeout_kills_command.
    """
    sandbox = (REPO_ROOT / "tests" / "test_sandbox.py").read_text(encoding="utf-8")
    assert 'side_effect=TimeoutExpired(cmd="docker", timeout=' in sandbox, (
        "the mocked TimeoutExpired in tests/test_sandbox.py is gone. AGENTS.md "
        "section 1.2 exempts it as 'a field of a fake exception, never a real wait'; "
        "if the test no longer mocks it, update that rule.")

    shell = (REPO_ROOT / "tests" / "test_shell.py").read_text(encoding="utf-8")
    assert 'executor.run(SLEEP_5, timeout=1)' in shell, (
        "test_shell.py::test_timeout_kills_command no longer runs a real sleep with "
        "timeout=1. That literal is the object under test, not a budget -- if it "
        "changed, the 'never raise this one' rule in AGENTS.md section 1.2 needs "
        "rewriting rather than quietly dropping.")


# --------------------------------------------------------------------------- #
# The census itself (the table in AGENTS.md section 1.2).
#
# The two guards above police one file and two exemptions. Neither notices the
# *table* going stale, and on 2026-12-01 it was stale in the worst possible way:
# its total still read 16 while the rows beneath it had changed. The
# `test_openshell.py` row -- 3 sites, the only row marked "should change" -- had
# been fully migrated to zero, and two files the table never mentioned
# (test_net_trust.py, test_repair_installed_ca_bundle.py) had appeared in its
# place. A total that still adds up is exactly how a drifted census survives
# review; AGENTS.md section 2.2 says recompute, never re-read.
#
# This derives the census from the AST rather than from lines of text. A number
# inside a string, comment or docstring is not a call site: a text-based count
# written while measuring this reported 16, because it counted this very
# module's docstring quoting the old shape (AGENTS.md section 7.2 -- matching
# text also counts prose). That false positive is also why the table's own total
# moved 16 -> 15 with no code change at all.
# --------------------------------------------------------------------------- #

# Every bare numeric `timeout=` call site under tests/, by file: the sorted tuple
# of values found. Recording the *values* rather than a count is the difference
# between noticing "a site vanished" and noticing "a 2s budget quietly became 7s"
# -- the second leaves the row count identical, so a count-only census would pass
# a change that is exactly the kind section 1.2 says to judge one at a time.
TIMEOUT_CENSUS = {
    "test_automation.py": (5.0,),                  # asyncio.wait_for, in-process event
    "test_contributing_commands.py": (300.0,),     # subprocess.run, doc-command check
    "test_engine.py": (5.0,),                      # threading.Barrier, in-process sync
    "test_eval_matrix.py": (0.1, 120.0),           # matrix.run_matrix; subprocess.run
    "test_fake_slack.py": (5.0,) * 9,              # asyncio.wait_for, in-process event
    "test_interactions.py": (2.0,),                # asyncio.wait_for, in-process event
    "test_net_trust.py": (5.0,),                   # socket.create_connection, loopback
    "test_repair_installed_ca_bundle.py": (5.0,),  # socket.create_connection, loopback
    "test_sandbox.py": (5.0, 5.0),                 # TimeoutExpired: a mocked exception
    "test_security_workflow.py": (30.0,),          # ex.run against real Docker
    "test_shell.py": (1.0,),                       # the object under test, not a budget
    "test_subagent_jobs.py": (10.0,),              # _wait_job: real wait for the job thread
}


def _numeric_timeout_sites(path: Path) -> list[tuple[int, float]]:
    """`timeout=<number>` keyword arguments actually present in the code."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[tuple[int, float]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for kw in node.keywords:
            if kw.arg != "timeout":
                continue
            val = kw.value
            if isinstance(val, ast.Constant) and isinstance(val.value, (int, float)) \
                    and not isinstance(val.value, bool):
                found.append((val.lineno, float(val.value)))
    return found


def test_timeout_census_matches_the_tree():
    """The census in AGENTS.md section 1.2 must equal what the code actually has.

    When this fails after a new `timeout=` call site appears, the fix is to
    *judge* the site -- real subprocess waiting, a fake exception's field, or the
    object under test -- and record the verdict in both the table and
    TIMEOUT_CENSUS. It is deliberately not a "no bare timeouts" rule: section 1.2
    forbids a global replace because those three answers need different
    treatment, and a rule that cannot tell them apart would fail on the files it
    is meant to protect.
    """
    actual: dict[str, tuple[float, ...]] = {}
    for path in sorted((REPO_ROOT / "tests").rglob("*.py")):
        sites = _numeric_timeout_sites(path)
        if sites:
            actual[path.name] = tuple(sorted(v for _, v in sites))

    assert actual == TIMEOUT_CENSUS, (
        "the tests/ timeout census changed. AGENTS.md section 1.2 cites it as the "
        "evidence behind the 'never globally replace timeout=' rule, and a drifted "
        "census is worse than a missing one: the totals can still add up while the "
        "rows beneath them have come to mean something else.\n"
        f"  recorded: {TIMEOUT_CENSUS}\n"
        f"  actual:   {actual}\n"
        "Judge each site (real wait / fake exception / object under test), then "
        "update the section 1.2 table and this constant in the same change.")
