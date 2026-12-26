"""A declared floor may not exceed a ceiling another dependency imposes (F-111 shape).

What went wrong
---------------
Dependabot PR #111 raised six Python floors in one PR. Five of them were ordinary
bumps -- each resolves to a newer version on its own (measured with
`uv pip compile`, not inferred): openai>=3.61.0, anthropic>=2.16.0,
boto3>=1.44.17 and pypdf>=7.2.0,<8 all succeed in isolation. The sixth did not:

    httpx>=0.27 -> >=0.29.0

and the PR still looked like a routine minor bump, because one unsatisfiable floor
looks exactly like five satisfiable ones in a title that says "6 updates".

`httpx>=0.29.0` is unsatisfiable *in this graph*. python-telegram-bot declares
`httpx<0.29` on every 22.x release (22.0 and 22.1 say `httpx~=0.27`, which PEP 440
reads as `>=0.27, ==0.*` and therefore admits 0.29; 22.2 onwards say `<0.29`), and
there is no 23.0. So uv answered the raised floor by walking python-telegram-bot
back from 22.8 to 22.1 -- a seven-minor-version *downgrade* of a package, inside a
PR titled "bump ... 6 updates".

Nothing in the repository objected to that. The four red checks on the PR were
about pypdf's floor drifting away from a prose copy of it, i.e. an unrelated
bookkeeping rule fired while the actual defect -- a backwards move -- produced no
signal at all. `scripts/check_lock_consistency.py` cannot see it either: it only
asks whether the requirements-*.lock exports match uv.lock, and they did.

Why this file exists rather than an ignore entry alone
------------------------------------------------------
An `ignore:` in dependabot.yml stops the weekly re-proposal, which is necessary,
but it is a claim about the world ("this bump cannot be satisfied") with nothing
checking it. When python-telegram-bot 23 finally drops the cap, the ignore would
either silently keep us off every httpx security update, or quietly become false.
So the ignore is anchored here: the same capability that justifies it is asserted,
and the assertion fails the day the justification expires.

What is asserted
----------------
1. For every package this project declares, the declared specifier is still
   satisfiable once the *unconditional* requirements of every installed
   distribution are applied. A floor past somebody's ceiling is a contradiction,
   and the failure names the distribution that imposes it.
2. Every `dependency-name` in a dependabot.yml `ignore:` entry is still justified,
   i.e. something installed excludes the package's *next minor* bump from the
   version currently pinned in requirements-dev.lock. Otherwise the entry is rot
   and must be deleted. Deliberately narrower than "does anything still cap it":
   a cap that no longer bites still leaves the ignore entry lying about the graph.
3. Controls: the parser finds a non-empty declaration table and a non-empty cap
   table (or the whole file is 0 == 0), the PR #111 declaration is reported
   against the real cap, and the corrected declaration is not.

Scope and its limits, stated plainly
------------------------------------
Caps are read from *installed* distribution metadata, not from uv.lock, because
uv.lock does not record them (verified: python-telegram-bot's lock entry carries
zero requires-dist records). That means this check describes the environment it
runs in. CI installs requirements-dev.lock, which includes the `messaging` extra,
so python-telegram-bot is present there; `test_ci_installs_the_package_imposing_the_cap`
asserts that absent-mindedly -- without it, a `skip` here could become a permanent
silent hole in CI.

Requirements carrying a marker are skipped rather than evaluated. Extra-gated
requirements genuinely do not constrain a resolve that does not select the extra,
and platform-gated ones would need the runner's platform to judge; skipping both
can only cause a missed contradiction, never a false one.
"""

from __future__ import annotations

import importlib.metadata
import re
import tomllib
from collections import defaultdict
from pathlib import Path

import yaml
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"
DEV_LOCK = ROOT / "requirements-dev.lock"
DEPENDABOT = ROOT / ".github" / "dependabot.yml"


def normalise(name: str) -> str:
    """PEP 503 normalisation, so `python-telegram-bot` and its underscores collide."""
    return re.sub(r"[-_.]+", "-", name).lower()


def declarations(manifest: Path = PYPROJECT) -> dict[str, list[tuple[str, SpecifierSet]]]:
    """Every declared package -> [(where, specifier)], core and extras alike.

    A package declared in both places is kept as two entries rather than one: the
    point of the check is that *each* declaration is satisfiable, and collapsing
    them would hide a core/extras disagreement.
    """
    doc = tomllib.loads(manifest.read_text(encoding="utf-8"))
    project = doc["project"]

    found: dict[str, list[tuple[str, SpecifierSet]]] = defaultdict(list)
    for spec in project.get("dependencies", []):
        req = Requirement(spec)
        found[normalise(req.name)].append(("dependencies", req.specifier))
    for extra, specs in project.get("optional-dependencies", {}).items():
        for spec in specs:
            req = Requirement(spec)
            found[normalise(req.name)].append((f"extra:{extra}", req.specifier))
    return dict(found)


def unconditional_caps() -> dict[str, list[tuple[str, str, SpecifierSet]]]:
    """Installed package -> [(capper, capper version, specifier)] for marker-free caps."""
    caps: dict[str, list[tuple[str, str, SpecifierSet]]] = defaultdict(list)
    for dist in importlib.metadata.distributions():
        name = getattr(dist, "name", None)
        if not name:
            continue
        try:
            requires = dist.requires or []
        except Exception:                                    # noqa: BLE001
            continue
        for raw in requires:
            try:
                req = Requirement(raw)
            except Exception:                                # noqa: BLE001
                continue
            if req.marker is not None or not req.specifier:
                continue
            caps[normalise(req.name)].append((normalise(name), dist.version, req.specifier))
    return dict(caps)


def _bounds(spec: SpecifierSet) -> tuple[Version | None, bool, Version | None, bool]:
    """(lower, lower_inclusive, upper, upper_inclusive) from the tightest clauses."""
    lower: Version | None = None
    lower_inc = True
    upper: Version | None = None
    upper_inc = True
    for clause in spec:
        if clause.operator in ("==", "===") and "*" in clause.version:
            # A wildcard pin (`==2.0.*`) is a single-sided constraint in disguise. It is
            # skipped rather than translated, so this function can only under-report.
            continue
        try:
            version = Version(clause.version)
        except InvalidVersion:
            continue
        if clause.operator in (">=", ">"):
            inclusive = clause.operator == ">="
            if lower is None or version > lower:
                lower, lower_inc = version, inclusive
            elif version == lower:
                lower_inc = lower_inc and inclusive
        elif clause.operator in ("<", "<="):
            inclusive = clause.operator == "<="
            if upper is None or version < upper:
                upper, upper_inc = version, inclusive
            elif version == upper:
                upper_inc = upper_inc and inclusive
        elif clause.operator in ("==", "==="):
            low = Version(clause.version)
            lower, lower_inc, upper, upper_inc = low, True, low, True
    return lower, lower_inc, upper, upper_inc


def is_empty(spec: SpecifierSet) -> bool:
    """True when no version can satisfy `spec`.

    Only bound-to-bound contradictions are detected, which is the shape that
    matters: a floor above a ceiling. Wildcard and exclusion-only specifiers are
    treated as satisfiable -- under-reporting, never over-reporting.
    """
    lower, lower_inc, upper, upper_inc = _bounds(spec)
    if lower is None or upper is None:
        return False
    if lower > upper:
        return True
    return lower == upper and not (lower_inc and upper_inc)


def contradictions(
    declared: dict[str, list[tuple[str, SpecifierSet]]],
    caps: dict[str, list[tuple[str, str, SpecifierSet]]],
) -> list[str]:
    """Declarations that cannot be satisfied alongside some installed package's cap."""
    problems: list[str] = []
    for package, places in sorted(declared.items()):
        for where, spec in places:
            for capper, capper_version, cap in caps.get(package, []):
                combined = SpecifierSet(str(spec)) & cap
                if is_empty(combined):
                    problems.append(
                        f"{package} is declared {where} as {spec or '(any version)'}, but "
                        f"{capper} {capper_version} requires {package}{cap}. "
                        f"Both cannot hold, so a resolver answers the declaration by "
                        f"moving {capper} backwards instead of failing."
                    )
    return problems


# --- the invariant ------------------------------------------------------------


def test_declared_floors_are_satisfiable_with_installed_caps() -> None:
    problems = contradictions(declarations(), unconditional_caps())
    assert not problems, (
        "a declared version range contradicts a cap another installed package imposes:\n  "
        + "\n  ".join(problems)
        + "\nLower the floor, add the matching ceiling, or pin the capping package "
        "forward. Raising the floor alone makes the resolver trade a downgrade for a "
        "failure -- neither is an upgrade."
    )


def _next_minor(version: str) -> str:
    """`0.28.1` -> `0.29`, i.e. the next MINOR bump Dependabot would offer.

    Deliberately not the next patch: the ignore entries name semver-minor, so the
    claim being checked is "a minor bump is excluded", and testing it against a
    patch bump would pass for the wrong reason -- `0.28.1 -> 0.28.2` is accepted
    by `<0.29` even though the minor bump is not.
    """
    release = Version(version).release
    return f"{release[0]}.{release[1] + 1}"


def _locked_version(package: str) -> str | None:
    """The exact version of `package` in requirements-dev.lock, if pinned there."""
    if not DEV_LOCK.exists():
        return None
    pattern = re.compile(rf"^{re.escape(package)}==" + r"([^\s\\;]+)", re.M | re.I)
    match = pattern.search(DEV_LOCK.read_text(encoding="utf-8", errors="replace"))
    return match.group(1) if match else None


def test_every_dependabot_ignore_is_still_justified() -> None:
    """An `ignore:` entry is a claim about the graph; it must not outlive its reason.

    The first version of this test asked whether the *committed* declaration was
    satisfiable with the caps present. That is true by construction on a green
    tree, so it failed on the correct configuration -- the wrong answer, the right
    way round to be wrong. What makes an ignore entry legitimate is narrower: the
    *next* minor bump of that package must be excluded by something installed.
    """
    if not DEPENDABOT.exists():
        return
    config = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))
    caps = unconditional_caps()

    unjustified: list[str] = []
    for update in config.get("updates") or []:
        for entry in update.get("ignore") or []:
            names = entry.get("dependency-name")
            if not names:
                continue
            for name in ([names] if isinstance(names, str) else names):
                package = normalise(name)
                if not caps.get(package):
                    unjustified.append(
                        f"{package} is ignored in dependabot.yml, but nothing installed "
                        f"caps it any more -- delete the entry so its updates flow again"
                    )
                    continue
                locked = _locked_version(package)
                if locked is None:
                    unjustified.append(
                        f"{package} is ignored in dependabot.yml but no version is pinned "
                        f"in {DEV_LOCK.name}, so 'the next minor bump is blocked' cannot "
                        f"be checked -- either pin it or drop the ignore"
                    )
                    continue
                candidate = _next_minor(locked)
                excluded_by = [
                    f"{capper} {capper_version} ({cap})"
                    for capper, capper_version, cap in caps[package]
                    if Version(candidate) not in cap
                ]
                if not excluded_by:
                    unjustified.append(
                        f"{package} is ignored in dependabot.yml, but no installed package "
                        f"excludes its next minor bump ({locked} -> {candidate}). Delete "
                        f"the entry so the update flows again"
                    )

    assert not unjustified, "\n  ".join([""] + unjustified)


# --- controls -----------------------------------------------------------------


def test_the_parsers_found_something() -> None:
    """Without this, every assertion above passes as 0 == 0."""
    declared = declarations()
    assert len(declared) >= 20, f"parsed only {len(declared)} declared packages"

    # The regression case, by name: the package whose cap caused #111.
    assert "httpx" in declared, "httpx is no longer a declared dependency"
    caps = unconditional_caps()
    assert caps, "read no caps at all from the installed environment"
    assert "httpx" in caps, (
        "nothing installed caps httpx, so the contradiction check cannot fire on the "
        "package this file exists for -- is the `messaging` extra installed?"
    )


def test_ci_installs_the_package_imposing_the_cap() -> None:
    """Keep the skip above from becoming a permanent, silent hole in CI."""
    if not DEV_LOCK.exists():
        return
    text = DEV_LOCK.read_text(encoding="utf-8", errors="replace")
    assert "python-telegram-bot==" in text, (
        "requirements-dev.lock no longer installs python-telegram-bot, the package that "
        "caps httpx. The check above would then be vacuous in CI regardless of what it "
        "says locally."
    )


def test_the_pr_111_declaration_is_reported() -> None:
    """The exact declaration that shipped a downgrade must be caught."""
    declared = {"httpx": [("dependencies", SpecifierSet(">=0.29.0"))]}
    caps = {"httpx": [("python-telegram-bot", "22.8", SpecifierSet("<0.29"))]}

    problems = contradictions(declared, caps)
    assert problems, "httpx>=0.29 against python-telegram-bot's <0.29 was not reported"
    assert "python-telegram-bot" in problems[0], problems[0]

    # Control: the corrected declaration must pass, or the check cannot tell right
    # from wrong (section 10.5 -- a check that cannot go green proves nothing).
    fixed = {"httpx": [("dependencies", SpecifierSet(">=0.27,<0.29"))]}
    assert contradictions(fixed, caps) == [], "the corrected declaration was rejected"


def test_extra_gated_caps_are_not_treated_as_hard_caps() -> None:
    """`aisuite` caps anthropic below 1.0 only when its `anthropic` extra is selected.

    This is the near-miss that made the first version of the fix wrong: the cap is
    real in `requires()`, but the marker is `extra == "anthropic" or extra == "all"`,
    and this project installs neither. A checker that ignored markers would have
    rejected a perfectly good declaration -- and pushed me to add a ceiling nobody
    needed.
    """
    caps = unconditional_caps()
    anthropic_caps = caps.get("anthropic") or []
    assert not any(capper == "aisuite" for capper, _, _ in anthropic_caps), (
        "aisuite's anthropic cap is extra-gated and must not be read as unconditional: "
        f"{anthropic_caps}"
    )


def test_bound_arithmetic_is_right() -> None:
    """The emptiness test itself, both directions."""
    assert is_empty(SpecifierSet(">=0.29") & SpecifierSet("<0.29")), "0.29 vs <0.29"
    assert not is_empty(SpecifierSet(">=0.27,<0.29") & SpecifierSet("<0.29")), "corrected"
    # Equal bounds are satisfiable only when both ends are inclusive.
    assert not is_empty(SpecifierSet(">=1.0,<=1.0")), ">=1.0,<=1.0 admits 1.0"
    assert is_empty(SpecifierSet(">1.0,<=1.0")), ">1.0,<=1.0 admits nothing"
