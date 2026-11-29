"""Regression test for the `gate-stub` line in CONTRIBUTING.md.

Why this exists
---------------
CONTRIBUTING.md told contributors to reproduce `gate-stub` with a bare

    python -m coworker.eval.matrix --case evals/ci-case --stub --check-baseline

Run from the repo root that does two things CI never does:

* it pins ``--workspace`` to the repo root, and the outbound payload embeds the
  workspace path, ``git status``, recent commits and the per-turn clock, so the
  byte comparison drifts and the job goes **red** locally; and
* it materialises the case's ``workspace/notes.txt`` in the repo root -- the
  destination is wiped, so the file can never be cleaned up, only deleted by
  hand. An untracked file in a clean tree is the visible symptom.

This is the "document describes a state the tool no longer has" failure from
AGENTS.md section 2/3, on the one line of CONTRIBUTING.md that is executable.
The fix is a documentation fix, so the guard has to be a test: a doc-only patch
that nobody re-checks is exactly what regresses.

The check is deliberately split:
* a cheap structural half (always runs) -- the snippet must carry both pins;
* an execution half (skipped when the eval case is absent, e.g. a shallow
  export) -- it runs the real command and asserts exit 0 and no new untracked
  file. Skipped rather than silently passing: a skip is countable, a vacuous
  pass is not.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE = REPO_ROOT / "evals" / "ci-case"


def _contributing() -> str:
    return (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")


FENCE = re.compile(r"^```[a-zA-Z]*\n(.*?)^```", re.S | re.M)


def _gate_stub_snippet() -> str:
    """The one fenced block in CONTRIBUTING.md that runs eval.matrix."""
    hits = [m.group(1) for m in FENCE.finditer(_contributing())
            if "coworker.eval.matrix" in m.group(1)]
    assert len(hits) == 1, (
        f"expected exactly one fenced block invoking eval.matrix in "
        f"CONTRIBUTING.md, found {len(hits)}")
    return hits[0]


def test_ci_job_table_is_well_formed():
    """Every `What CI runs` row starts with a table pipe.

    This exists because a malformed edit once wrote `new" string="true">` in
    front of the `gate-stub` row: the row stopped being a table row, and every
    snippet-based test kept passing because they only read fenced blocks. A
    broken table is invisible to a parser that never looks at tables.
    """
    lines = _contributing().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("| Job |"))
    rows: list[str] = []
    for line in lines[start + 2:]:
        if not line.startswith("|"):
            break
        assert line.startswith("| `"), f"malformed CI table row: {line[:80]!r}"
        rows.append(line)
    assert len(rows) == 13, f"expected the 13 required checks, found {len(rows)}"
    stub = [line for line in rows if "`gate-stub`" in line]
    assert len(stub) == 1, "the gate-stub row is missing from the CI table"
    assert "COWORKER_STATE_DIR" in stub[0], (
        "the CI table still advertises the bare gate-stub command; it points at "
        "the eval block below by naming the two flags it needs")


def _first_cell_rows(lines: list[str], header_prefix: str) -> list[str]:
    """First cell of every table row under the first line starting with `header_prefix`."""
    start = next(i for i, line in enumerate(lines) if line.startswith(header_prefix))
    out: list[str] = []
    for line in lines[start + 2:]:
        if not line.startswith("|"):
            break
        cells = line.split("|")[1:-1]
        if cells:
            out.append(cells[0].strip().strip("`").strip())
    return out


def test_ci_job_list_agrees_with_the_gate_document():
    """The two documents that record CI composition must name the same checks.

    AGENTS.md section 3.2 (revised) says the rule's scope is "any document that
    records the composition of CI" and names CONTRIBUTING.md and
    docs/branch-protection.md. Both pin the number 13 -- independently.

    That is not enough. Two hardcoded 13s keep passing while the two documents
    name different jobs, so the reader of one gets a list the gate does not
    enforce. Measured before this test existed: renaming `docker-image` in
    CONTRIBUTING.md alone left all 32 guards green, while the same rename in
    docs/branch-protection.md turned 2 red -- because that file is anchored to
    the workflows via `check_branch_protection.offline_problems`, and this one
    was anchored only to itself. Asymmetric, and the unanchored side was this one.

    Comparing the two lists closes it from this side; it does not make this file
    authoritative. A rename applied consistently to both documents still passes
    here and is caught by test_branch_protection's workflow anchor, which is the
    only check that knows what CI actually runs.
    """
    contrib = _first_cell_rows(_contributing().splitlines(), "| Job |")
    gate_doc = _first_cell_rows(
        (REPO_ROOT / "docs" / "branch-protection.md")
        .read_text(encoding="utf-8").splitlines(),
        "| check |",
    )

    # A count floor first: if either parser silently matched nothing, the set
    # comparison below would be 0 == 0 and pass vacuously (AGENTS.md section 8,
    # test_parsers_actually_found_something).
    assert len(contrib) == 13, f"CONTRIBUTING.md parsed {len(contrib)} rows, not 13"
    assert len(gate_doc) == 13, (
        f"docs/branch-protection.md parsed {len(gate_doc)} rows, not 13")

    only_contrib = sorted(set(contrib) - set(gate_doc))
    only_gate = sorted(set(gate_doc) - set(contrib))
    assert not only_contrib and not only_gate, (
        "the two CI-composition documents disagree about which checks exist.\n"
        f"  only in CONTRIBUTING.md:        {only_contrib}\n"
        f"  only in docs/branch-protection.md: {only_gate}\n"
        "A new job must be added to both -- see AGENTS.md section 3.2.")


def test_gate_stub_snippet_pins_an_empty_workspace():
    """Structural half: the command must not let --workspace default to the repo.

    `matrix`'s default workspace is the cwd, so an omitted flag is the bug, not
    a stylistic slip.
    """
    snippet = _gate_stub_snippet()
    assert "--workspace" in snippet, (
        "the gate-stub snippet omits --workspace, so it runs against the repo "
        "root: payload bytes drift (red locally) and notes.txt lands in-tree")
    assert "--check-baseline" in snippet


def test_gate_stub_snippet_pins_a_state_dir():
    """The state dir is the other half of what CI pins `${{ runner.temp }}`."""
    snippet = _gate_stub_snippet()
    assert "COWORKER_STATE_DIR" in snippet, (
        "the gate-stub snippet does not set COWORKER_STATE_DIR, so user-level "
        "skills/memories leak into the payload and bytes drift")


def test_gate_stub_command_reproduces_green_and_leaves_no_litter(tmp_path):
    """Execution half: run the documented command exactly, as written.

    A doc claim about a command is only worth the run behind it (AGENTS.md
    section 10). The argv is *parsed out of the snippet*, not restated here:
    a copy in the test would pass while the doc said something else. Assertions
    cover both halves of the bug -- exit 0, and a tree the run did not touch.
    """
    if not CASE.exists():
        pytest.skip(f"eval case not present at {CASE}")
    if shutil.which("git") is None:
        pytest.skip("needs git to assert the tree stays clean")

    # Stand in for the snippet's `mktemp -d` terms; the flags come from the doc.
    ws = tmp_path / "ws"
    state = tmp_path / "state"
    ws.mkdir()
    state.mkdir()
    argv, snippet_env = _argv_from_snippet(str(ws), str(state))

    before = _untracked()

    env = dict(os.environ)
    env.pop("COWORKER_API_TOKEN", None)
    env.update(snippet_env)

    run = subprocess.run(argv, cwd=REPO_ROOT, env=env, capture_output=True,
                         text=True, encoding="utf-8", errors="replace",
                         timeout=300)
    tail = (run.stdout or "") + (run.stderr or "")
    assert run.returncode == 0, (
        f"the documented gate-stub command is not green locally ({argv}):\n"
        + tail[-1500:])
    assert "bytes_drift" not in tail

    after = _untracked()
    assert after == before, (
        "running the documented gate-stub command changed the working tree: "
        f"new untracked {sorted(after - before)}")


MKTEMP = re.compile(r"\$\(mktemp -d\)")


def _argv_from_snippet(ws: str, state: str) -> tuple[list[str], dict[str, str]]:
    """Turn the documented shell snippet into (argv, env) with mktemp substituted.

    Only the shapes the snippet actually uses are supported -- backslash-newline
    continuations, leading `VAR=value` assignments, and `$(mktemp -d)` terms.
    An unsupported shape raises rather than silently running something else.
    """
    # A shell expands every `$(mktemp -d)` in source order and each expansion is
    # a distinct directory, so substitution has to sweep left to right across the
    # *whole* snippet -- the env prefix first, then the arguments. Substituting
    # env-then-argv would hand the workspace path to COWORKER_STATE_DIR.
    # Order matches the snippet: the `COWORKER_STATE_DIR=` prefix comes first.
    spare = [state, ws, str(Path(ws).parent)]

    def sub(_match: re.Match[str]) -> str:
        if not spare:
            raise AssertionError("more `mktemp -d` terms than the guard knows about")
        return spare.pop(0)

    body = MKTEMP.sub(sub, _gate_stub_snippet())
    # Only backslash-CONTINUATIONS are shell syntax; a blanket `replace("\\", " ")`
    # would eat the separator in a Windows temp path like C:\\Users\\...\\ws.
    body = re.sub(r"\\[ \t]*\n", " ", body)
    if body.rstrip().endswith("\\"):
        body = body.rstrip()[:-1]
    tokens = [t.strip("\"'") for t in body.split()]   # a shell strips the quotes
    while tokens and tokens[0] in ("sudo", "env"):
        tokens.pop(0)

    # `VAR=value` prefixes in the snippet apply to the child, not this process.
    env: dict[str, str] = {}
    while tokens and re.match(r"^[A-Z_][A-Z0-9_]*=", tokens[0]):
        key, _, value = tokens.pop(0).partition("=")
        env[key] = value
    if not tokens or tokens[0] != "python":
        raise AssertionError(f"snippet does not start with `python -m ...`: {body!r}")

    return [sys.executable] + tokens[1:], env


def _untracked() -> set[str]:
    out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"],
                         cwd=REPO_ROOT, capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    return {line[3:].strip() for line in out.stdout.splitlines()
            if line.startswith("??")}
