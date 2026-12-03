"""Pin the dependency-audit coverage note to the tree (F-ae857453).

What went wrong
---------------
`.github/workflows/dependency-audit.yml` carried a "Coverage note" listing the four
lockfiles the scan covers, each with a package count. When the counts were recomputed
under the scan's own `--all-packages` accounting, all four were wrong, and wrong in both
directions: two higher than the scan reports, two lower, with `565` attached to the file
that holds 470. Nothing noticed, for two reasons that are worth keeping separate:

* The numbers had exactly one consumer -- a human reader. No gate read them.
* Coverage itself never depended on them. The job scans `-r ./`, so the set audited is
  whatever the tree holds; a stale sentence in a comment could not narrow or widen it.

That is AGENTS.md section 3.2 (a doc's counts drift from the configuration; the rule had
already been widened once for exactly this) and section 1.2 (a restated number rots;
a derived one does not). So the fix was not to write the four correct numbers -- they
would rot again, silently, for the same reason. The counts are gone, and what remains is
the *list of files*, which is the part that can actually be compared against the tree.

What these tests assert
-----------------------
1. The note's file list equals what the tree's discoverable lockfiles say. This is the
   assertion the old note never had. It is anchored on the tree, not on the note.
2. The note carries no per-file package counts. A future editor who "helpfully" restores
   them gets a red test carrying the reason, instead of a green one.
3. Reverse guard: a lockfile that appears or disappears changes the expectation, so the
   list cannot silently go stale in either direction (uses a synthetic tree).

Why the raw comment block is read rather than the parsed YAML
-------------------------------------------------------------
YAML comments are discarded by the parser, so `yaml.safe_load` cannot see this note at
all -- and matching substrings anywhere in the file would let a comment in some unrelated
job satisfy a claim about coverage (AGENTS.md section 11.2: text that merely contains the
string is not the thing). The note is therefore located as the comment block that
immediately precedes `name:` at column 0, which is where it lives and the only place a
reader of the workflow header will look.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "dependency-audit.yml"

# Directories that hold downloaded or generated trees. A lockfile inside one of these is
# not a dependency of this repository.
SKIP_DIRS = {
    ".git", ".venv", "node_modules", "target", "__pycache__", "dist", "build",
    ".ruff_cache", ".pytest_cache", ".mypy_cache", ".tmp-verify",
}

# Lockfile names osv-scanner's `scan source -r` keys on. Verified against the sources a
# real scan reports (see the module docstring): the scanner reported exactly the four
# files this set finds in the tree. `requirements*.lock` is deliberately absent -- the
# Python extractor keys on `requirements*.txt`, so the `.lock` exports are not discovered.
# That exclusion is not a coverage gap: every pin in both exports also exists in uv.lock
# at the same version, so intermittent advisories still surface through uv.lock.
DISCOVERABLE = {
    "Cargo.lock",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "uv.lock",
    "poetry.lock",
    "go.sum",
    "Gemfile.lock",
    "composer.lock",
}

# A note claiming "package-lock.json (565 packages)" style counts. Matched as
# "<lockfile name> (<digits> ...)".
_COUNT_CLAIM = re.compile(
    r"(?:%s)\s*\(\s*\d" % "|".join(re.escape(n) for n in sorted(DISCOVERABLE))
)


def discover(root: Path) -> list[str]:
    """Repo-relative paths of lockfiles osv-scanner would discover under `root`.

    Walks with in-place directory pruning: `rglob` would first descend into `.venv` and
    `node_modules` and then drop the results, which costs ~70s on this tree for nothing.
    """
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in filenames:
            if name in DISCOVERABLE:
                found.append(Path(dirpath, name).relative_to(root).as_posix())
    return sorted(found)


def coverage_note(path: Path = WORKFLOW) -> str:
    """The comment block immediately above `name:` at column 0.

    Blank lines between the block and `name:` are allowed -- the workflow separates its
    header comment from the key with one, and that is ordinary YAML. The block itself
    must be contiguous, and it must be the block nearest `name:`, so a comment somewhere
    else in the file cannot satisfy a claim about coverage.
    """
    lines = path.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n")
    try:
        name_at = lines.index("name: Dependency audit")
    except ValueError:
        raise AssertionError("workflow has no `name: Dependency audit` line to anchor on")

    cursor = name_at - 1
    while cursor >= 0 and not lines[cursor].strip():
        cursor -= 1  # blank separator between the header comment and the key

    block: list[str] = []
    while cursor >= 0 and lines[cursor].lstrip().startswith("#"):
        block.append(lines[cursor])
        cursor -= 1
    if not block:
        raise AssertionError("no comment block precedes `name:`; the coverage note is gone")

    note = "\n".join(reversed(block))
    assert "Coverage note:" in note, (
        "the comment block above `name:` is not the coverage note; this test would be "
        "matching the wrong text"
    )
    return note


def named_lockfiles(note: str) -> set[str]:
    """Lockfile paths mentioned in the note, normalised to repo-relative posix form."""
    hits: set[str] = set()
    for token in re.findall(r"[\w./-]*(?:%s)" % "|".join(
            re.escape(n) for n in sorted(DISCOVERABLE)), note):
        hits.add(token.strip("/"))
    return hits


# --------------------------------------------------------------------------- tests


def test_the_note_lists_exactly_the_lockfiles_the_tree_offers():
    """The assertion the old note never had: the list is checked against the tree."""
    expected = discover(REPO_ROOT)
    assert expected, "no discoverable lockfiles found -- the discovery rule is broken"
    assert named_lockfiles(coverage_note()) == set(expected), (
        "the coverage note and the tree disagree about which lockfiles are scanned.\n"
        f"  tree : {sorted(expected)}\n"
        f"  note : {sorted(named_lockfiles(coverage_note()))}\n"
        "Fix the note to match the tree (or the tree, if a lockfile was added on purpose)."
    )


def test_the_note_does_not_restate_per_file_package_counts():
    """Counts are what went stale in both directions; do not reintroduce them."""
    offenders = _COUNT_CLAIM.findall(coverage_note())
    assert not offenders, (
        "the coverage note restates per-file package counts: "
        f"{sorted(set(offenders))}. All four previous counts were wrong, and nothing "
        "reads them -- the scan uses `-r ./`, so coverage is what the tree holds. Take "
        "numbers from the scan output instead of keeping a second copy here "
        "(F-ae857453)."
    )


def test_a_vanished_lockfile_makes_the_note_stale():
    """Reverse guard: the expectation is derived from the tree, in both directions."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for rel in ("uv.lock", "stt/Cargo.lock"):
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("", encoding="utf-8")
        assert discover(root) == ["stt/Cargo.lock", "uv.lock"]

        (root / "stt" / "Cargo.lock").unlink()
        assert discover(root) == ["uv.lock"], "a removed lockfile must drop out"

        (root / "surfaces/gui").mkdir(parents=True)
        (root / "surfaces" / "gui" / "package-lock.json").write_text("", encoding="utf-8")
        assert discover(root) == ["surfaces/gui/package-lock.json", "uv.lock"], (
            "an added lockfile must appear -- otherwise the note cannot be kept honest"
        )


def test_generated_trees_are_not_counted_as_dependencies():
    """A lockfile under node_modules/ or target/ is downloaded, not declared."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "uv.lock").write_text("", encoding="utf-8")
        for junk in ("node_modules/x/package-lock.json", "target/Cargo.lock"):
            target = root / junk
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("", encoding="utf-8")
        assert discover(root) == ["uv.lock"]
