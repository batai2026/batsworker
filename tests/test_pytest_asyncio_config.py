"""pytest-asyncio's async-fixture loop scope must stay pinned (fixes the
`asyncio_default_fixture_loop_scope is unset` deprecation warning).

Why a guard exists for this at all:

- pytest-asyncio >= 1.x warns on every pytest run if
  `asyncio_default_fixture_loop_scope` is not set, and its future default
  for async fixtures can change without this repo touching a thing.
- This repo has exactly one async fixture, `fake_slack` (tests/conftest.py),
  and it *requires* a function-scoped event loop. Verified by reverse test:
  running tests/test_fake_slack.py with `-o asyncio_default_fixture_loop_scope=module`
  turns 8 tests red (socket teardown/state leaks across the shared loop).
- So the value "function" is not decorative: it pins the only setting under
  which the fixture's contract (each test gets its own loop; `_send_offloop`
  in test_fake_slack.py pushes blocking sends to a thread off that loop) holds.

The guard asserts the *resolved* value (what pytest actually uses), not the
text of pyproject.toml -- a comment saying "function" satisfies nobody.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _pytest_config() -> dict:
    with (REPO_ROOT / "pyproject.toml").open("rb") as fh:
        data = tomllib.load(fh)
    section = data["tool"]["pytest"]["ini_options"]
    assert section, "tool.pytest.ini_options parsed empty -- parser found nothing"
    return section


def test_async_fixture_loop_scope_is_pinned_to_function():
    """The setting exists and resolves to function (not missing, not module/session)."""
    config = _pytest_config()
    assert config.get("asyncio_default_fixture_loop_scope") == "function", (
        "asyncio_default_fixture_loop_scope must be 'function': the fake_slack "
        "fixture needs a per-test loop (module scope makes 8 tests red), and an "
        "unset value would resurrect the pytest-asyncio deprecation warning and "
        "let a future plugin default change our loops silently."
    )


def test_the_guard_actually_sees_the_config(pytestconfig):
    """Anchor on pytest's own view: what it resolved for default_fixture_loop_scope.

    This keeps the guard honest about the *effective* config -- if pyproject.toml
    is edited but the value doesn't reach pytest (wrong key name, wrong section),
    this test reds even though the file check above is green.
    """
    resolved = pytestconfig.getini("asyncio_default_fixture_loop_scope")
    assert resolved == "function", (
        f"pytest resolved asyncio_default_fixture_loop_scope={resolved!r}, "
        "expected 'function'. Fix the pyproject.toml entry, not this test."
    )
