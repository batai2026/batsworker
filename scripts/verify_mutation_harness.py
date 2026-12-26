"""Reverse-verify that tests/test_mutation_harness.py has discriminating power.

Why this exists (AGENTS.md section 10, rule 2)
----------------------------------------------
`tests/test_mutation_harness.py` is itself a suite of assertions, and a suite of
assertions can be decoration: green on the fixed code *and* green on the broken
code. The only way to know is to break `scripts/run_mutation.py` on purpose, one
rule at a time, and require the named self-test to go red.

This is the same argument the runner makes about the project's tests, applied one
level up. It is checked in rather than kept in a scratch directory for the same
reason: a verification nobody can re-run is a claim, not evidence.

Each case is a (description, old, new, test) tuple. A case whose `old` text is
missing from the runner is reported as `PATTERN MISSING` and fails the run --
that is the F-9a097c54 shape (a drifted pattern silently doing nothing) and it
must not be laundered into a pass.

The control run at the end is mandatory: if the unmutated runner is red, every
`CAUGHT` above is meaningless (a suite red on any edit catches everything).

Usage:
    python scripts/verify_mutation_harness.py [--root .]

Exit 0 when all cases are caught, the control is green, and the runner file is
byte-restored; 1 otherwise.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Sequence

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.run_mutation import read_normalised, write_with_style  # noqa: E402

RUNNER = "scripts/run_mutation.py"
HARNESS = "tests/test_mutation_harness.py"

# (description, text to replace, replacement, self-test that must go red)
CASES: tuple[tuple[str, str, str, str], ...] = (
    (
        "M1 line endings are not normalised before matching",
        'return _CRLF.sub("\\n", raw.decode("utf-8")), _newline_style(raw)',
        'return raw.decode("utf-8"), _newline_style(raw)',
        "test_crlf_file_is_mutated_by_an_lf_pattern",
    ),
    (
        "M2 an arm that never landed is recorded as caught",
        """            if reason:
                result.arms.append(ArmResult(arm=arm, outcome=MISS,
                                             pytest_returncode=None, detail=reason))""",
        """            if reason:
                result.arms.append(ArmResult(arm=arm, outcome=CAUGHT,
                                             pytest_returncode=1, detail=reason))""",
        "test_pattern_not_found_is_a_miss_not_a_skip",
    ),
    (
        "M3 a byte-identical replacement is not a miss",
        """    if mutated == text:
        # Found, replaced, and yet identical: the replacement re-creates the
        # pattern (e.g. pattern == replacement, or a no-op substitution).
        return text, "replacement reproduced the original bytes\"""",
        """    if mutated == text:
        return mutated, \"\"""",
        "test_replacement_reproducing_original_is_a_miss",
    ),
    (
        "M4 an already-red baseline is ignored",
        "    rc, out = run_pytest(target.tests, root)\n    if rc != 0:",
        "    rc, out = run_pytest(target.tests, root)\n    if False:",
        "test_red_baseline_stops_before_any_arm",
    ),
    (
        "M5 a control that goes red is still reported green",
        "    return OVERRED if red else GREEN",
        "    return GREEN",
        "test_control_going_red_fails_the_run",
    ),
    (
        "M6 the restore check always says yes",
        "    return sha256_bytes(path.read_bytes()) == pristine_sha",
        "    return True",
        "test_restored_is_false_if_bytes_differ",
    ),
    (
        "M7 a missed mutant does not fail the target",
        "        return (self.baseline_red is None and self.restored\n"
        "                and all(a.ok for a in self.arms))",
        "        return self.restored",
        "test_mutant_the_tests_ignore_fails_the_run",
    ),
)


def _pytest(target: str, root: Path, timeout: float) -> subprocess.CompletedProcess[bytes]:
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, "-m", "pytest", target, "-q", "-p", "no:cacheprovider",
         "--no-header"],
        cwd=str(root), capture_output=True, timeout=timeout, env=env,
    )


def _last_line(proc: subprocess.CompletedProcess[bytes]) -> str:
    lines = [ln for ln in proc.stdout.decode("utf-8", "replace").splitlines() if ln.strip()]
    return lines[-1].strip()[:100] if lines else ""


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=".", help="repository root (default: .)")
    parser.add_argument("--timeout", type=float, default=300.0)
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    runner = root / RUNNER
    pristine_bytes = runner.read_bytes()
    pristine_text, style = read_normalised(runner)

    rows: list[tuple[str, str, str, str]] = []
    try:
        for desc, old, new, test in CASES:
            if old not in pristine_text:
                rows.append((desc, test, "PATTERN MISSING", ""))
                continue
            write_with_style(runner, pristine_text.replace(old, new, 1), style)
            try:
                proc = _pytest(f"{HARNESS}::{test}", root, args.timeout)
            finally:
                runner.write_bytes(pristine_bytes)
            rows.append((desc, test, "CAUGHT" if proc.returncode else "MISSED",
                         _last_line(proc)))
    finally:
        runner.write_bytes(pristine_bytes)

    control = _pytest(HARNESS, root, args.timeout)
    control_state = "GREEN" if control.returncode == 0 else f"RED({control.returncode})"
    restored = runner.read_bytes() == pristine_bytes

    print()
    for desc, test, verdict, tail in rows:
        print(f"{verdict:15} {desc}")
        print(f"                {test}")
        if tail:
            print(f"                {tail}")
    print()
    print(f"control (unmutated runner): {control_state}")
    print(f"restored byte-identical   : {restored}")

    bad = [r for r in rows if r[2] != "CAUGHT"]
    print(f"\n{len(rows) - len(bad)}/{len(rows)} mutations caught; "
          f"control {control_state}; restored {restored}")
    return 0 if not bad and control_state == "GREEN" and restored else 1


if __name__ == "__main__":
    raise SystemExit(main())
