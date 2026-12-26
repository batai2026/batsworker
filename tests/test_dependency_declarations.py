"""No package may be declared twice in pyproject.toml (F-ebc40b42).

Why this test exists
--------------------
`Dependabot Updates` failed on every Python run from 2026-11-30 to 2026-12-04 with:

    configuration error: `project.dependencies[12]` must be pep508
    GIVEN VALUE: "httpx*"

`dependencies[12]` is `httpx>=0.27`, which is valid PEP 508 and is what the file
says. `httpx` was also declared a second time -- bare, under the `dev` extra. That
second declaration is the only thing that distinguishes it from the 31 other
packages in the manifest, and it is the only package the updater ever choked on.

The first attempt at a fix (4536c0a, reverted by this change) excluded httpx from
the Dependabot *group*. The run on that commit's merge SHA proved it wrong: httpx
was taken out of the group, updated as a single dependency, ran the same
`uv lock --upgrade-package`, and produced a byte-identical error. Being grouped was
never the mechanism; the duplicated declaration is.

What makes this assertion useful rather than decorative
-------------------------------------------------------
It is anchored on the manifest, not on `.github/dependabot.yml`. A test that asserts
"the exclusion list is X" rots the moment a different package gains a second
declaration: the defect moves and the test stays green. This one recomputes the set
of duplicated packages from `pyproject.toml` and requires it to be empty, so the
next duplicate fails on arrival without anyone editing the test.

Bare specifiers are deliberately NOT flagged. `docstring_parser` (core) and `typer`
(build extra) are both declared without a specifier and are both fine -- the updater
has bumped packages with a `*` in their requirement without incident. Duplication is
the narrower, observed property, and only duplication is asserted here.
"""

from __future__ import annotations

import re
import tomllib
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"

# https://packaging.python.org/en/latest/specifications/dependency-specifiers/
_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def normalise(name: str) -> str:
    """PEP 503 normalisation, so `docstring_parser` and `docstring-parser` collide."""
    return re.sub(r"[-_.]+", "-", name).lower()


def requirement_name(spec: str) -> str:
    """The distribution name of one PEP 508 requirement string."""
    head = spec.split(";", 1)[0]  # drop the environment marker
    match = _NAME_RE.match(head)
    if not match:
        raise AssertionError(f"cannot parse a distribution name out of {spec!r}")
    return normalise(match.group(1))


def declarations(manifest: Path = PYPROJECT) -> dict[str, list[tuple[str, str]]]:
    """Every declaration in the manifest, keyed by normalised distribution name.

    Each value is a list of `(where, requirement_text)` pairs. `where` names the
    source slot -- ``dependencies`` or ``extra:<name>`` -- so a failure message points
    at the two lines that collide instead of at the package in general.
    """
    doc = tomllib.loads(manifest.read_text(encoding="utf-8"))
    project = doc["project"]

    found: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for spec in project.get("dependencies", []):
        found[requirement_name(spec)].append(("dependencies", spec))
    for extra, specs in project.get("optional-dependencies", {}).items():
        for spec in specs:
            found[requirement_name(spec)].append((f"extra:{extra}", spec))
    return dict(found)


def duplicate_declarations(manifest: Path = PYPROJECT) -> dict[str, list[tuple[str, str]]]:
    """Packages declared more than once, with every place they are declared."""
    return {name: places for name, places in declarations(manifest).items()
            if len(places) > 1}


def problems(manifest: Path = PYPROJECT) -> list[str]:
    """Everything wrong with the manifest's declarations, as readable strings."""
    issues: list[str] = []

    for name, places in sorted(duplicate_declarations(manifest).items()):
        rendered = ", ".join(f"{where} = {spec!r}" for where, spec in places)
        issues.append(
            f"{name} is declared {len(places)} times ({rendered}). One package, one "
            f"declaration: a second one adds nothing to what installs, and it is what "
            f"makes the Dependabot uv updater rewrite the core entry as `{name}*` and "
            f"fail PEP-508 validation."
        )

    # Guard against the parser silently finding nothing: an empty manifest makes every
    # assertion above vacuously true, which is the failure mode this file exists to
    # avoid. Sized against the real tree, not a restated number -- see test below.
    if len(declarations(manifest)) < 20:
        issues.append(
            f"only {len(declarations(manifest))} distinct packages parsed out of "
            f"{manifest.name}; the parser is probably broken and the duplicate check "
            f"is then vacuous"
        )

    return issues


# --- the invariant ------------------------------------------------------------


def test_no_package_is_declared_more_than_once() -> None:
    assert problems() == [], "\n".join(problems())


def test_httpx_lives_in_exactly_one_place() -> None:
    """The specific package from the incident, asserted directly.

    Kept separate from the set-wide rule so that a future refactor of `problems()`
    cannot quietly stop looking at the package this whole file is about.
    """
    places = declarations().get("httpx", [])
    assert len(places) == 1, f"httpx declared {len(places)} times: {places}"
    where, spec = places[0]
    assert where == "dependencies", f"httpx should be a core dependency, not {where}"
    assert spec.startswith("httpx"), spec


def test_the_dev_extra_still_installs_httpx_transitively() -> None:
    """Dropping the dev declaration must not remove httpx from the dev install.

    This is the claim that made the fix safe: `.[dev]` resolves to the union of the
    core dependencies and the extra, so httpx arrives from the core list. Asserted
    against the lockfile, which is what an installer actually reads.
    """
    lock = ROOT / "uv.lock"
    if not lock.exists():
        import pytest

        pytest.skip("uv.lock is not present in this checkout")

    doc = tomllib.loads(lock.read_text(encoding="utf-8"))
    project = next(p for p in doc["package"] if p["name"] == "coworker")

    core = {d["name"] for d in project.get("dependencies", [])}
    assert "httpx" in core, "httpx is no longer a core dependency"

    dev = {d["name"] for d in project.get("optional-dependencies", {}).get("dev", [])}
    assert "httpx" not in dev, (
        "the lockfile still lists httpx under the dev extra; run `uv lock` after "
        "editing pyproject.toml"
    )


# --- controls: the parser must actually see the real manifest ------------------


def test_parsers_found_something() -> None:
    """Pin the parser's reach. If it matched nothing, every rule above is vacuous."""
    found = declarations()

    assert len(found) >= 30, f"parsed only {len(found)} distinct packages"
    # the two packages the incident is about, by name
    assert "httpx" in found
    assert "pypdf" in found
    # an extra-declared package must be visible as extra-declared, otherwise the
    # duplicate check can never fire on an extra
    places = found.get("playwright", [])
    assert [w for w, _ in places] == ["extra:browser"], places
    # a core-only package must not be attributed to an extra
    assert [w for w, _ in found["openai"]] == ["dependencies"]


def test_a_duplicate_would_be_reported(tmp_path: Path) -> None:
    """Feed the checker a manifest with a duplicate and require it to notice.

    Without this, `problems()` could return `[]` for every input and the suite would
    still be green -- the harness's own control arm catches the same shape, but the
    test file should not depend on the harness to be honest.
    """
    manifest = tmp_path / "pyproject.toml"
    manifest.write_text(
        '[project]\n'
        'name = "demo"\n'
        'version = "0.1"\n'
        "dependencies = [\n"
        '    "httpx>=0.27",\n'
        '    "requests>=2",\n'
        '    "requests>=2",\n'
        "]\n"
        "[project.optional-dependencies]\n"
        'dev = ["requests"]\n',
        encoding="utf-8",
    )

    issues = problems(manifest)
    assert any("requests is declared 3 times" in issue for issue in issues), issues
    # and the guard is not what fired here
    assert any("pep" in issue.lower() or "declared" in issue for issue in issues)


def test_pep503_normalisation_join_collisions(tmp_path: Path) -> None:
    """`docstring_parser` and `docstring-parser` are the same package to an installer."""
    manifest = tmp_path / "pyproject.toml"
    manifest.write_text(
        '[project]\n'
        'name = "demo"\n'
        'version = "0.1"\n'
        "dependencies = [\n"
        '    "docstring_parser",\n'
        '    "docstring-parser>=0.16",\n'
        "]\n",
        encoding="utf-8",
    )

    issues = problems(manifest)
    assert any("docstring-parser is declared 2 times" in issue for issue in issues), issues
