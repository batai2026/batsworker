"""Pin the GUI (vitest) coverage gate so it cannot silently disappear or loosen (SWOT W5, 2026-12-12).

What went wrong
---------------
SWOT W5 flagged that the GUI unit suite (`surfaces/gui`) runs 240+ vitest tests with **zero
coverage constraint**: `vitest.config.ts` had no `coverage` section and package.json had no
`@vitest/coverage-v8` dependency, so `npm test` went green at any coverage number. The Python
side was already fully guarded by `tests/test_coverage_gate.py` (threshold in pyproject.toml +
a reverse-verified CI-flag guard); the GUI half was the last test-depth asymmetry.

What these tests assert
-----------------------
1. `vitest.config.ts` has a `coverage` section with provider `v8` and a `thresholds` block
   whose four metrics (statements/branches/functions/lines) all exist and are >= the recorded
   floor. A deleted section, a missing metric, a 0, or a negative all fail.
   (Mirror of `test_coverage_gate.py::test_coverage_gate_has_a_threshold`.)
2. The exact recorded threshold values are bound explicitly, so "60 -> 0" cannot slip in as
   an unnoticed edit (the failing direction is built into the assertion).
   (Mirror of `test_coverage_gate.py::test_fail_under_is_not_the_silently_loosened_value`.)
3. `package.json` declares `@vitest/coverage-v8` — the provider cannot run at all without it.
4. The `npm test` script in package.json carries `--coverage`, so the gate actually runs in
   both `gui-unit` and `gui-unit-windows` CI jobs (both `run: npm test`). The npm script is the
   single entry point; a future editor who drops `--coverage` gets a red test here, because
   then the threshold cannot bite. (Mirror of `test_every_pytest_run_carries_the_cov_flag`.)
"""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
GUI_DIR = REPO_ROOT / "surfaces" / "gui"
VITEST_CONFIG = GUI_DIR / "vitest.config.ts"
PACKAGE_JSON = GUI_DIR / "package.json"

# The recorded floors, written on 2026-12-12 as "under the first measured baseline"
# (measured 2026-12-12, whole suite: statements 32.16, branches 26.39, functions 24.68,
# lines 33.82). This is the lowest the gate may go. Raising them is fine; lowering them is
# the failure this file exists to catch.
FLOORS = {"statements": 28, "branches": 20, "functions": 20, "lines": 30}
# The exact values currently in vitest.config.ts (bound explicitly so a silent 28 -> 0 cannot
# pass; if you deliberately move the gate, update both this dict AND the config together).
EXPECTED = {"statements": 28, "branches": 20, "functions": 20, "lines": 30}


def _config_text() -> str:
    return VITEST_CONFIG.read_text(encoding="utf-8")


def _thresholds_block(text: str) -> dict[str, int]:
    """Parse the `thresholds: {...}` object out of vitest.config.ts as integers."""
    m = re.search(r"thresholds:\s*\{(.*?)\}", text, flags=re.S)
    assert m, "no 'thresholds: {' block found in vitest.config.ts — the coverage gate is gone"
    body = m.group(1)
    values: dict[str, int] = {}
    for key in FLOORS:
        km = re.search(rf"\b{key}:\s*(\d+)", body)
        assert km, f"threshold metric '{key}' missing from vitest.config.ts thresholds block"
        values[key] = int(km.group(1))
    return values


def test_coverage_section_exists_with_v8_provider() -> None:
    text = _config_text()
    assert re.search(r"coverage:\s*\{", text), (
        "no 'coverage:' section in vitest.config.ts — `vitest run` has no provider at all, "
        "which is exactly the SWOT W5 gap this file closes"
    )
    assert re.search(r"provider:\s*[\"']v8[\"']", text), (
        "coverage.provider must be 'v8'; a provider-less coverage block does not enforce "
        "thresholds (AGENTS.md 10.4: config presence != semantic effect)"
    )


def test_thresholds_meet_the_floor() -> None:
    values = _thresholds_block(_config_text())
    for metric, floor in FLOORS.items():
        assert values[metric] >= floor, (
            f"threshold '{metric}' is {values[metric]}, below the {floor} floor. Lowering it "
            "silently loosens the gate; the vitest.config.ts comment says lowering is a "
            "deliberate decision, and this test is that sentence enforced."
        )


def test_thresholds_are_not_the_silently_loosened_values() -> None:
    values = _thresholds_block(_config_text())
    assert values == EXPECTED, (
        f"thresholds are {values}; expected {EXPECTED}. If you are deliberately changing "
        "the gate, update this test AND the vitest.config.ts comment together — the two are "
        "the same claim (same pattern as tests/test_coverage_gate.py)."
    )


def test_package_json_declares_coverage_v8() -> None:
    data = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))
    deps = data.get("devDependencies", {})
    assert "@vitest/coverage-v8" in deps, (
        "package.json devDependencies has no @vitest/coverage-v8 — the v8 provider cannot "
        "resolve, so `vitest run --coverage` fails to measure and the threshold never bites"
    )


def test_npm_test_script_carries_coverage_flag() -> None:
    data = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))
    scripts = data.get("scripts", {})
    test_script = scripts.get("test", "")
    assert re.search(r"--coverage\b", test_script), (
        f"npm test script is {test_script!r}; it must call vitest with --coverage, or the "
        "gate never runs on any CI job (both gui-unit jobs run `npm test`). A comment "
        "mentioning --coverage does not count (AGENTS.md 11.2)."
    )


def test_vitest_config_is_not_vacuous() -> None:
    """Anti-vacuum: the test files that vitest runs must actually exist, and the coverage
    include glob must have something to measure (AGENTS.md 8/11.2: 0 == 0 passes)."""
    text = _config_text()
    m = re.search(r"include:\s*\[\s*([\"'][^\"']*[\"'])\s*\]", text)
    assert m, "no include glob in vitest.config.ts test block"
    glob = m.group(1)
    assert ".test." in glob, f"include glob {glob!r} does not match test files"
    test_count = len(list((GUI_DIR / "src").rglob("*.test.ts"))) + len(
        list((GUI_DIR / "src").rglob("*.test.tsx"))
    )
    assert test_count > 0, "no *.test.ts/tsx files under surfaces/gui/src — the suite is empty"
