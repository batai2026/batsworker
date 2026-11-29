"""Pin the Dockerfile to the repository's lockfile discipline.

Why this exists
---------------
`release.yml` and both packaging scripts install from `requirements-build.lock`;
the image did not. `RUN pip install .` re-resolved the dependency graph from the
pyproject version floors on every build, so the image content was a function of
PyPI's state that morning rather than of the commit. On 2026-11-29 that surfaced
as a red `docker-image` gate with no code change involved: the fresh resolution
picked lxml 6.2.1, an sdist-only release for cp315, and `python:3.15-slim` has no
libxml2/libxslt headers to compile it (F-bfdc67f0). The same code had built green
minutes earlier on lxml 6.2.0.

Same failure family as F-b5444aef (the eval gate ran `pip install -e .` and
re-resolved on every PR), fixed the same way: install the lock, then the project
with `--no-deps`. `docker-image` was the last job with no assertion behind that
rule.

Why the check parses instructions instead of searching the text
--------------------------------------------------------------
The first version of this test searched the whole stage for substrings and a
mutation run proved it was decoration: dropping `--no-deps` from the RUN still
"passed", because the *comment above it* contains the string `--no-deps`. Comment
text satisfying a check about executed commands is exactly the "string exists !=
semantics in effect" trap from AGENTS.md section 10. So the stage is now split
into comment lines and instructions (with `\\` continuations joined), and every
assertion below looks only at instructions.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = REPO_ROOT / "Dockerfile"
BUILD_LOCK = REPO_ROOT / "requirements-build.lock"


def _stage(name: str = "build") -> list[str]:
    """Instructions of `FROM ... AS <name>`, continuations joined, comments dropped."""
    text = DOCKERFILE.read_text(encoding="utf-8").replace("\r\n", "\n")
    blocks = re.split(r"(?m)^FROM\s", text)
    for block in blocks:
        if re.match(rf"\S+\s+AS\s+{name}\b", block, re.I):
            break
    else:
        raise AssertionError(f"Dockerfile has no `FROM ... AS {name}` stage")

    instructions: list[str] = []
    pending = ""
    for raw in block.splitlines()[1:]:
        stripped = raw.strip()
        if not pending and stripped.startswith("#"):
            continue  # a full-line comment is not an instruction
        if stripped.endswith("\\"):
            pending += stripped[:-1] + " "
            continue
        joined = (pending + stripped).strip()
        pending = ""
        if joined and not joined.startswith("#"):
            # Drop trailing inline comments; Docker does not treat `#` as a comment
            # inside a RUN, but ours are all full-line, so anything left is real.
            instructions.append(joined)
    if pending.strip():
        instructions.append(pending.strip())
    return instructions


def problems(instructions: list[str]) -> list[str]:
    """Every way the build stage violates the lockfile-install rule."""
    found: list[str] = []
    pip = [i for i in instructions if re.search(r"\bpip3? install\b", i)]

    if not any(i.upper().startswith("COPY") and "requirements-build.lock" in i
               for i in instructions):
        found.append("build stage never COPYs requirements-build.lock into the image")

    locked = [i for i in pip if "-r requirements-build.lock" in i]
    if not locked:
        found.append("no `pip install -r requirements-build.lock` instruction")
    elif not any("--require-hashes" in i for i in locked):
        found.append("locked install does not pass --require-hashes")
    elif not any("--only-binary" in i for i in locked):
        found.append("locked install does not pass --only-binary :all:, so an "
                     "sdist-only pin would silently need compiler headers")

    # The project itself: `.` as the requirement, always with --no-deps.
    project = [i for i in pip if re.search(r"(?:^|\s)\.(?:\s|$)", i)]
    if not project:
        found.append("nothing installs the project itself (`pip install .`)")
    for inst in project:
        if "--no-deps" not in inst:
            found.append("project install lacks --no-deps, so pip re-resolves the "
                         f"graph from pyproject floors: {inst}")
    return found


def test_dockerfile_installs_from_build_lock():
    stage = _stage()
    assert problems(stage) == [], "\n".join(problems(stage))


def test_build_lock_actually_has_hashes():
    """`--require-hashes` is only meaningful if the lock carries hashes."""
    text = BUILD_LOCK.read_text(encoding="utf-8")
    entries = len(re.findall(r"(?m)^[A-Za-z0-9_.\-]+(?:\[[^\]]*\])?==", text))
    hashes = len(re.findall(r"--hash=sha256:", text))
    assert entries > 0, "no pinned entries parsed out of requirements-build.lock"
    assert hashes >= entries, (
        f"{entries} pinned entries but only {hashes} hashes -- --require-hashes "
        "would fail")


def test_instructions_are_not_empty():
    """Guard against the parser silently matching nothing (0 == 0 would pass)."""
    stage = _stage()
    assert any("pip install" in i for i in stage), stage


def test_old_shape_is_rejected():
    """Control: the pre-fix Dockerfile shape must fail this predicate."""
    old = [
        "apt-get update && apt-get install -y --no-install-recommends git",
        "COPY pyproject.toml README.md ./",
        "RUN pip install --no-cache-dir .",
    ]
    assert problems(old), "predicate accepted a build stage that installs from pyproject"


def test_lock_install_without_binary_flag_is_rejected():
    """Control for the second half: a lock install that may fall back to sdist."""
    half = [
        "COPY requirements-build.lock ./",
        "RUN pip install --require-hashes -r requirements-build.lock",
        "RUN pip install --no-deps .",
    ]
    found = problems(half)
    assert any("--only-binary" in p for p in found), found


def test_project_install_without_no_deps_is_rejected():
    """Control for the third half: `.` installed without --no-deps."""
    stage = [
        "COPY requirements-build.lock ./",
        "RUN pip install --require-hashes --only-binary :all: -r requirements-build.lock",
        "RUN pip install .",
    ]
    found = problems(stage)
    assert any("--no-deps" in p for p in found), found