"""Pin the coverage gate so it cannot silently disappear or loosen (SWOT W5, 2026-12-12).

What went wrong
---------------
The SWOT W5 weakness claimed "no coverage gate: green at 0% stays green". That claim was
checked against `.github/workflows/ci.yml` only -- and the file indeed only carries
`--cov --cov-report=term` lines, no threshold. The threshold lives one file away, in
`[tool.coverage.report] fail_under = 82` of `pyproject.toml`, which pytest-cov reads
automatically (verified 2026-12-12: a 28-test subset reported
"FAIL Required test coverage of 82.0% not reached ... exit 1"). So the gate exists and
bites; the SWOT statement was wrong for the same reason doc counts drift -- a truth that
was only asserted in one place (AGENTS.md 3.2 / 1.2 pattern, and AGENTS.md 10: the check
scope was narrower than the fault scope).

The real gaps the SWOT finding pointed at are still real:

1. The threshold itself has no guard. Nothing stops an editor from deleting `fail_under`
   or setting it to 0; `pytest --cov` would then go green at any number. The 2026-11-11
   note says lowering it is "a deliberate decision, not a way to unblock a red build" --
   this test is that sentence enforced.
2. The GUI unit suite (surfaces/gui) has no coverage provider at all: `vitest.config.ts`
   has no `coverage` section and package.json has no `@vitest/coverage-v8` dependency.
   That half of the SWOT finding is still open (tracked separately).

What these tests assert
-----------------------
1. `[tool.coverage.report].fail_under` exists in pyproject.toml and is >= 80 (the 82
   floor with one point of slack for future tweaks; 0 / absent / deleted all fail).
2. Every `pytest ...` command line in ci.yml carries `--cov` and `--cov-report`, so the
   gate actually runs on both Linux matrix legs and the Windows leg. A future editor who
   drops `--cov` gets a red test, because then the threshold cannot bite.
3. Reverse guard on the threshold: a `fail_under` <= the recorded floor is rejected, so
   a "tiny tweak" of 82 -> 0 cannot slip through as a number change without the test
   noticing (the failing direction is built into the assertion, not trusted to humans).

The ci.yml lines are read as raw text and filtered to pytest invocations only, so a
comment that merely contains "--cov" cannot satisfy the requirement (AGENTS.md 11.2:
comments are not commands).
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = REPO_ROOT / "pyproject.toml"
CI = REPO_ROOT / ".github" / "workflows" / "ci.yml"

# The recorded floor, written on 2026-11-11 as "a point under the measured 83.38%".
# This is the lowest the gate may go. Raising it is fine (and encouraged by the comment
# in pyproject.toml); lowering it is the failure this file exists to catch.
MIN_FAIL_UNDER = 80
EXPECTED_FAIL_UNDER = 82


def test_coverage_gate_has_a_threshold() -> None:
    with PYPROJECT.open("rb") as fh:
        data = tomllib.load(fh)
    report = data["tool"]["coverage"]["report"]
    fail_under = report.get("fail_under")
    assert isinstance(fail_under, (int, float)), (
        "fail_under must be a number; got None or non-numeric. A missing threshold "
        "means pytest --cov goes green at 0% -- exactly the gap SWOT W5 flagged."
    )
    assert fail_under >= MIN_FAIL_UNDER, (
        f"fail_under is {fail_under}, below the {MIN_FAIL_UNDER} floor. Lowering it "
        "silently loosens the gate; the pyproject.toml comment says lowering is a "
        "deliberate decision, and this test is that sentence enforced."
    )


def test_fail_under_is_not_the_silently_loosened_value() -> None:
    """Bind the current value explicitly so '82' cannot drift to '0' as an unnoticed edit."""
    with PYPROJECT.open("rb") as fh:
        data = tomllib.load(fh)
    fail_under = data["tool"]["coverage"]["report"].get("fail_under")
    assert fail_under == EXPECTED_FAIL_UNDER, (
        f"fail_under is {fail_under!r}; expected {EXPECTED_FAIL_UNDER!r}. If you are "
        "deliberately changing the threshold, update this test AND the coverage note in "
        "pyproject.toml together -- the two are the same claim."
    )


def _pytest_command_lines(text: str) -> list[str]:
    """The actual `pytest` invocations in ci.yml, comments excluded."""
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if stripped.startswith("python "):
            stripped = re.sub(r"^python\s+", "", stripped)
        # YAML `run: pytest ...` (possibly via `python -m pytest ...` wrapped in a
        # multi-line block, but this repo writes pytest as a direct command).
        stripped = re.sub(r"^run:\s*", "", stripped)
        if stripped.startswith("pytest "):
            lines.append(stripped)
    return lines


def test_every_pytest_run_carries_the_cov_flag() -> None:
    text = CI.read_text(encoding="utf-8")
    cmd_lines = _pytest_command_lines(text)
    assert cmd_lines, "no `pytest ...` command lines found in ci.yml; the gate never runs"
    # A standalone `--cov` flag is what makes pytest-cov enforce fail_under. The check
    # must NOT match `--cov-report`, which contains "--cov" as a substring but does not
    # enable the threshold (reverse-verified 2026-12-12: the naive `"--cov" in line`
    # went green after --cov was deleted, because --cov-report alone satisfied it --
    # AGENTS.md 10.4: string presence != semantics).
    broken = [
        line for line in cmd_lines
        if not re.search(r"--cov(?:\s|$)", line) or "--cov-report" not in line
    ]
    assert not broken, (
        "these pytest invocations lack --cov --cov-report, so fail_under cannot bite "
        f"(AGENTS.md 11.2: comments that merely mention --cov do not count):\n"
        + "\n".join(broken)
    )


def test_pytest_command_lines_are_not_empty() -> None:
    """Anti-vacuum: the regex/filter above must actually find commands (AGENTS.md 8/11.2)."""
    text = CI.read_text(encoding="utf-8")
    assert _pytest_command_lines(text), (
        "the pytest-line filter matched nothing; a format change in ci.yml has hidden "
        "the invocations this file guards, and 0 == 0 would otherwise pass"
    )
