"""Pin the Dependabot uv exclusion to the reason it exists (F-ebc40b42).

What went wrong
---------------
`Dependabot Updates` failed on every run -- 05ae37c7 (2026-11-30), 64d6dbf6 (2026-12-01),
5d8a48c4 (2026-12-03) -- because the uv adapter could not update one package. The run log
names it, in order:

    Updating httpx from 0.28.1 to 0.29.0
    Running command: pyenv exec uv lock --upgrade-package httpx==0.29.0
    Handled error whilst updating httpx: dependency_file_not_resolvable
    Skipping httpx in group uv-minor-patch: No dependency change was created

and the nested cause is that the rewritten file stops building:

    error: Failed to build `coworker @ file:///...`
      configuration error: `project.dependencies[12]` must be pep508
      GIVEN VALUE: "httpx*"

`project.dependencies[12]` is `httpx>=0.27` in pyproject.toml and is perfectly valid;
the `*` is a value Dependabot synthesised. The distinguishing fact is that `httpx` is
the **only** package in this repo declared twice -- core `httpx>=0.27`, and a bare
`httpx` under the `dev` extra. That was verified rather than inferred: of the 20 core
dependencies, only `httpx` also appears in an extra, while `openai`, `anthropic`,
`pypdf` and `boto3` -- declared once each -- bumped cleanly in the same run.

The cost is narrower than "the batch is lost", and the difference matters when reading
this config later. The group's PR was still created in that failing run (#97, carrying
those four updates). What the duplicate costs is that the run is marked failed, and that
httpx itself is skipped every week it has a release -- it sat at 0.28.1 while 0.29.0 was
available. The exclusion is about attribution and about not leaving httpx behind.

So `.github/dependabot.yml` excludes `httpx` from the `uv-minor-patch` group. Per
GitHub's own option reference, `exclude-patterns` does not stop updates: "If a
dependency is excluded from a group, Dependabot will continue to raise single pull
requests to update the dependency to its latest version." Whether that single PR then
succeeds was never observed, so this suite does not assert it.

What these tests assert
-----------------------
1. Every package declared twice in `pyproject.toml` is excluded from the uv group --
   derived from the manifest, never restated as a literal list of names. A third
   duplicate declaration turns this red, which is the point: the same bug would
   otherwise reappear for a package nobody thought to exclude.
2. The reverse direction: nothing is excluded that the manifest does not justify. A
   stale exclusion keeps a healthy package out of the weekly batch for no reason.
3. The exclusion is group-scoped, not an `ignore`. `ignore` would freeze the package,
   which is not the ask and is a different (and stronger) claim than the config makes.
4. No other ecosystem gained an exclusion -- the fix must not bleed sideways.
5. The catch-all `patterns: ["*"]` survives. Dropping it would un-group everything,
   which would also "fix" the failure by making all 20 dependencies separate PRs.

Why the exclusion counts only on the uv entry
---------------------------------------------
Section 2 of the reasoning above is only true for the ecosystem where the duplicate
declaration lives. `httpx` does not appear in the npm or cargo trees, so an
`exclude-patterns: ["httpx"]` under those groups would be dead config that tests 1 and
2 could not see -- they would pass while the group silently stopped matching anything
that mattered.
"""

from __future__ import annotations

import fnmatch
import tomllib
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG = REPO_ROOT / ".github" / "dependabot.yml"
PYPROJECT = REPO_ROOT / "pyproject.toml"


# ------------------------------------------------------------------------ helpers


def normalise(name: str) -> str:
    """PEP 503 name normalisation, so `httpx`/`httpx_`/`HTTPX` compare equal."""
    return name.strip().lower().replace("_", "-").replace(".", "-")


def requirement_name(spec: str) -> str:
    """The package name from a PEP 508 requirement string, without evaluating markers."""
    head = spec.split(";")[0]
    out = []
    for ch in head:
        if ch.isalnum() or ch in "-_.":
            out.append(ch)
        else:
            break
    return normalise("".join(out))


def declared() -> dict[str, list[tuple[str, str]]]:
    """Map normalised package name -> [(where, raw spec)], across core and every extra."""
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    project = data["project"]

    found: dict[str, list[tuple[str, str]]] = {}
    for spec in project.get("dependencies", []):
        found.setdefault(requirement_name(spec), []).append(("dependencies", spec))
    for extra, specs in project.get("optional-dependencies", {}).items():
        for spec in specs:
            found.setdefault(requirement_name(spec), []).append(
                (f"optional[{extra}]", spec)
            )
    return found


def duplicates() -> dict[str, list[tuple[str, str]]]:
    """Packages declared more than once, whatever the section."""
    return {name: places for name, places in declared().items() if len(places) > 1}


def uv_entries() -> list[dict]:
    cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    return [u for u in cfg["updates"] if u["package-ecosystem"] == "uv"]


def uv_entry() -> dict:
    entries = uv_entries()
    assert len(entries) == 1, (
        f"expected exactly one `uv` entry in dependabot.yml, found {len(entries)}. "
        "The duplicate-declaration exclusion is anchored on that entry."
    )
    return entries[0]


def uv_group() -> dict:
    groups = uv_entry().get("groups") or {}
    assert "uv-minor-patch" in groups, (
        "the uv minor/patch group is gone; every uv update would arrive as its own PR"
    )
    return groups["uv-minor-patch"]


def excludes(group: dict) -> list[str]:
    return list(group.get("exclude-patterns") or [])


def covered(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(normalise(name), normalise(p)) for p in patterns)


# --------------------------------------------------------------------------- tests


def test_only_the_uv_group_carries_an_exclusion():
    """The fix is scoped to the ecosystem that has the duplicate declaration."""
    for entry in yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["updates"]:
        eco = entry["package-ecosystem"]
        for gname, group in (entry.get("groups") or {}).items():
            if not excludes(group):
                continue
            assert eco == "uv", (
                f"`{eco}/{gname}` has exclude-patterns {excludes(group)}. The duplicate "
                "declaration that motivates an exclusion exists only in the uv tree; an "
                "exclusion elsewhere is dead config that hides packages from a group for "
                "no stated reason."
            )


def test_the_exclusion_is_derived_from_the_manifest_not_restated():
    """Whatever is declared twice must be excluded; nothing else may be."""
    wanted = set(duplicates())
    assert wanted, (
        "pyproject.toml no longer declares any package twice. The `httpx` exclusion in "
        "dependabot.yml was justified by exactly that; if the duplicate is gone, remove "
        "the exclusion too (F-ebc40b42)."
    )
    actual = set(excludes(uv_group()))
    assert wanted == actual, (
        "the uv group's exclude-patterns and pyproject.toml's duplicate declarations "
        "disagree.\n"
        f"  declared twice : {sorted(wanted)}\n"
        f"  excluded       : {sorted(actual)}\n"
        "A package declared twice is the shape that makes Dependabot write `name*` and "
        "fail PEP 508 validation, so it must be excluded (or declared once)."
    )


def test_the_exclusion_actually_matches_the_duplicate_names():
    """Guard against a typo'd pattern that matches nothing -- config that looks right."""
    patterns = excludes(uv_group())
    for name in duplicates():
        assert covered(name, patterns), (
            f"`{name}` is declared twice but no exclude-patterns entry matches it "
            f"({patterns}). Dependabot would keep writing `{name}*` and the run fails."
        )
    # And the pattern list must not have grown a catch-all, which would exclude
    # everything and defeat the group in the same way `patterns: []` would.
    assert "*" not in patterns and "**" not in patterns, (
        f"exclude-patterns is {patterns}; a wildcard there excludes every dependency"
    )


def test_the_group_is_still_a_catch_all_for_everything_else():
    """Excluding one package must not quietly turn the group into a subset."""
    group = uv_group()
    assert group.get("patterns") == ["*"], (
        f"the uv group's patterns are {group.get('patterns')!r}, expected ['*']. Without "
        "the catch-all the group stops matching the dependencies it was created for."
    )
    assert sorted(group.get("update-types") or []) == ["minor", "patch"], (
        "update-types changed; majors must keep landing as their own PR"
    )


def test_the_exclusion_is_not_an_ignore():
    """`ignore` freezes the package -- a different and stronger claim than the config makes."""
    entry = uv_entry()
    assert "ignore" not in entry, (
        "dependabot.yml has an `ignore` rule for the uv entry. The intent recorded in the "
        "comment is to move httpx out of the group so it still gets updated (as its own "
        "PR), not to stop updating it."
    )


def test_every_excluded_name_is_a_real_dependency():
    """An exclusion naming something that is not a dependency is stale config."""
    known = set(declared())
    for pattern in excludes(uv_group()):
        assert not pattern.startswith("*"), "patterns here are dependency names"
        assert normalise(pattern) in known, (
            f"exclude-patterns names `{pattern}`, which pyproject.toml does not declare. "
            "Either the dependency was renamed or the exclusion is stale."
        )
