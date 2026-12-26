"""Prose may not restate a version bound that `pyproject.toml` can answer.

What went wrong
---------------
`pypdf` was floored at `>=6.21.4,<7` by 11e5d01 (the malformed-PDF DoS cluster), then
moved to `>=7.1.1,<8` by 2507983 / PR #71. The pin changed; two prose copies of it did
not:

* `SECURITY.md` cited `pypdf>=6.21.4` as the review-time control -- off by a whole major
  by the time anyone looked.
* `pyproject.toml`'s own comment above the pin still read "6.21.4 closes every advisory
  in that cluster; `<7` keeps us on the line the suite is verified against", i.e. it
  described a bound the line below it no longer had.

Both are AGENTS.md section 3.2 (a record drifts from the configuration it describes) with
a twist worth keeping: the second sat *in the same file* as the declaration, three lines
above it. Proximity is not an assertion either. And the stale part was the upper bound,
not the floor, which is why ceilings are checked here and not just floors.

Why not just fix the numbers
---------------------------
Fixing them re-arms the same trap. A number in prose has no consumer that can disagree
with it, so it rots silently -- the F-ae857453 shape ("write the four correct counts"
would have rotted again for the same reason). So the floor is cited and, in the same
paragraph, pointed at this check.

What these tests assert
-----------------------
1. Every `name>=x.y.z` in the documents named in `CITED_IN`, where the package is a
   declared runtime dependency, equals what `pyproject.toml` declares. Anchored on the
   declaration, not on the prose.
2. A restated upper bound attached to the same name (`pypdf>=7.1.1,<7`) matches the real
   one. The name is written once and both bounds hang off it, so ceilings are parsed as
   the comma-separated clause list following the name -- matching them independently is
   what let `<7` through in the first version of this test.
3. Reverse guards: the pre-#71 citation is flagged, an unknown package is reported rather
   than skipped, and the corrected sentence passes (a check that cannot go green proves
   nothing -- section 10.5).

Scope
-----
Only documents a reader treats as current. `CHANGELOG.md` is history: it says a floor
*was* raised, so pinning it to today's value would make the record lie. `AGENTS.md` is
excluded by the same argument. A sweep test below fails when a live document starts
citing a bound and is not added to `CITED_IN`.
"""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = REPO_ROOT / "pyproject.toml"

# Documents whose statements are read as "true now".
#
# `docs/lessons.md` quotes the dependency floors it discusses, because the lesson is about
# floors drifting: it says `httpx>=0.27` is the declaration that was duplicated, and that
# the fix was to keep one copy. Those are claims about the current tree, so the sweep test
# below is right to demand they be checked rather than grandfathered.
CITED_IN = ("SECURITY.md", "docs/lessons.md")

# Records of past events, not claims about the current tree.
HISTORICAL = {"CHANGELOG.md", "AGENTS.md"}

SKIP_DIRS = {
    ".git", ".venv", "node_modules", "target", "__pycache__", "dist", "build",
    ".ruff_cache", ".pytest_cache", ".mypy_cache", ".tmp-verify",
}

_PACKAGE = r"[A-Za-z][A-Za-z0-9_.\-]*"
_CLAUSE = r"[<>]=?\s*\d[A-Za-z0-9.\-]*"
# A package name followed by one or more comma-separated bound clauses. The clauses are
# captured as a group because prose writes the name once: `pypdf>=7.1.1,<8`.
_SPEC = re.compile(rf"(?P<name>{_PACKAGE})\s*(?P<clauses>{_CLAUSE}(?:\s*,\s*{_CLAUSE})*)")
_OP = re.compile(r"(?P<op>[<>]=?)\s*(?P<version>\d[A-Za-z0-9.\-]*)")
# Name first, bounds optional: an unbounded dependency still has to be in the table, or a
# document citing `tzdata>=2024.1` would be skipped for lacking anything to compare with.
_NAME_ONLY = re.compile(rf"^\s*(?P<name>{_PACKAGE})(?:\[[^\]]*\])?")


def parse_bounds(spec: str) -> list[tuple[str, str]]:
    """[(op, version)] as written, e.g. `>=7.1.1,<8` -> [(>=,7.1.1), (<,8)]."""
    return [(m.group("op"), m.group("version")) for m in _OP.finditer(spec)]


def floor_of(bounds: list[tuple[str, str]]) -> str | None:
    return next((v for op, v in bounds if op == ">="), None)


def ceiling_of(bounds: list[tuple[str, str]]) -> str | None:
    return next((v for op, v in bounds if op in ("<", "<=")), None)


def declared(dependencies: list[str] | None = None) -> dict[str, tuple[str | None, str | None]]:
    """Map each declared runtime dependency to (floor, ceiling).

    `dependencies` is injectable so a guard can run the same code path over a synthetic
    declaration list rather than re-implementing the parsing inside a test.
    """
    if dependencies is None:
        data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
        dependencies = data["project"]["dependencies"]

    out: dict[str, tuple[str | None, str | None]] = {}
    for spec in dependencies:
        body = spec.split(";", 1)[0]  # drop `; sys_platform == 'win32'` markers
        stem = _NAME_ONLY.match(body)
        if not stem:
            continue
        m = _SPEC.search(body)
        bounds = parse_bounds(m.group("clauses")) if m else []
        out[stem.group("name").lower()] = (floor_of(bounds), ceiling_of(bounds))
    return out


def citations(text: str, names: set[str]) -> list[tuple[str, str, str]]:
    """(name, kind, version) for every bound cited in `text` that names a declared dep."""
    hits: list[tuple[str, str, str]] = []
    for m in _SPEC.finditer(text):
        name = m.group("name").lower()
        if name not in names:
            continue
        for op, version in parse_bounds(m.group("clauses")):
            hits.append((name, "floor" if op == ">=" else "ceiling", version))
    return hits


def problems(text: str, table: dict[str, tuple[str | None, str | None]]) -> list[str]:
    """Mismatches between a document's citations and the declaration."""
    found = []
    for name, kind, cited in citations(text, set(table)):
        floor, ceiling = table[name]
        actual = floor if kind == "floor" else ceiling
        if actual is None:
            found.append(f"{name} cites a {kind} of {cited}, but the declaration has none")
        elif cited != actual:
            found.append(f"{name} {kind} cited as {cited}, declared {actual}")
    return found


def _comment_part(line: str) -> str | None:
    """The comment text of a physical line, or None when the line has no comment.

    Quote-aware: `"--no-deps"  # ...` must yield the trailing comment only, and a `#`
    inside a string literal is not a comment.
    """
    in_single = in_double = False
    for i, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            return line[i:]
    return None


def comment_claims(path: Path = PYPROJECT) -> list[tuple[int, str, str, str]]:
    """Bounds restated in a comment that sits above a dependency pin.

    The declaration file is not automatically safe from the defect this module guards:
    before the fix, the comment three lines above the pin read "6.21.4 closes every
    advisory in that cluster; `<7` keeps us on the line the suite is verified against".
    The stale half was a *bare* bound -- the package name was not repeated, because the
    pin it described was right there. A parser that only looks for `name>=x` therefore
    misses the original shape entirely, which is why a comment inside the dependency
    block is attributed to the next pin below it.

    Attribution is deliberately narrow: only comments between the opening `dependencies
    = [` and its closing bracket are read, and only the next dependency line counts as
    the subject. Outside that block a bare `<7` has no subject and is not guessed at.
    """
    raw = path.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n")

    start = next((i for i, ln in enumerate(raw)
                  if re.match(r"\s*dependencies\s*=\s*\[", ln)), None)
    if start is None:
        return []
    end = next((i for i in range(start + 1, len(raw))
                if raw[i].lstrip().startswith("]")), len(raw))

    def pin_of(line: str) -> str | None:
        """Package name declared on this physical line, if any."""
        has_comment = _comment_part(line) is not None
        code = line[:line.index(_comment_part(line))] if has_comment else line
        stem = _NAME_ONLY.match(code.strip().strip(",").strip('"'))
        return stem.group("name").lower() if stem else None

    def subject_at(idx: int) -> str | None:
        """Package name of the next dependency string at or below `idx`."""
        for ln in raw[idx:end]:
            name = pin_of(ln)
            if name:
                return name
        return None

    found: list[tuple[int, str, str, str]] = []
    for lineno in range(start, end):
        comment = _comment_part(raw[lineno])
        if comment is None:
            continue
        # Prose never names its subject: the pin it sits next to does. So bounds in a
        # comment are read as bare clauses and attributed to the package on that same
        # line (trailing comment) or the next pin below (comment block). Extracting a
        # name out of prose is what made an earlier version report a package called
        # "floor" -- the word before `>=1.28.1` on the `mcp` line.
        subject = pin_of(raw[lineno]) or subject_at(lineno + 1)
        if subject is None:
            continue
        for op, version in parse_bounds(comment):
            kind = "floor" if op == ">=" else "ceiling"
            found.append((lineno + 1, subject, kind, version))
    return found


def md_files(root: Path):
    """Markdown files under `root`, pruning generated trees before descending into them."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            if name.endswith(".md"):
                yield Path(dirpath, name)


# --------------------------------------------------------------------------- tests


def declared_field(name: str, field: str) -> str | None:
    """Read a single `name<op>version` clause out of the declaration itself.

    Independent of the module's own parser on purpose: deriving *both* sides from
    `declared()` would turn every assertion below into `0 == 0` the moment that
    parser regressed (AGENTS.md section 10.5).
    """
    for dep in tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["dependencies"]:
        if not dep.startswith(name):
            continue
        m = re.search(rf"\{field}\s*([0-9][0-9A-Za-z.\-]*)", dep)
        if m:
            return m.group(1)
    return None


def test_the_declaration_is_parseable_and_not_vacuous():
    """If this collapses to an empty table, every other assertion here is 0 == 0."""
    table = declared()
    assert table, "parsed no runtime dependencies from pyproject.toml"
    # The regression case: a parser change must not quietly stop seeing pypdf. What is
    # pinned is that the parse agrees with the line as literally written -- not the
    # version it currently reads, which Dependabot moves. An earlier version hardcoded
    # ("7.1.1", "8") and went red on a legitimate bump to 7.2.0 while the parser was fine.
    assert table.get("pypdf") == (declared_field("pypdf", ">="), declared_field("pypdf", "<")), (
        f"pypdf parsed as {table.get('pypdf')}; floor/ceiling split is broken"
    )
    # A marker-bearing entry and an unbounded one, so both shapes stay parseable.
    assert table.get("tzdata") == (None, None), "marker-only dependency misparsed"
    assert table.get("websockets") == ("13", None), "floor-only dependency misparsed"


def test_cited_bounds_agree_with_pyproject():
    """The assertion SECURITY.md never had: the cited bound is checked, not trusted."""
    table = declared()
    offenders = []
    for rel in CITED_IN:
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        offenders += [f"{rel}: {p}" for p in problems(text, table)]
    assert not offenders, (
        "prose cites a version bound that pyproject.toml does not declare:\n  "
        + "\n  ".join(offenders)
        + "\nUpdate the prose, or stop restating the number and cite this check instead."
    )


def test_the_regression_case_is_actually_reachable():
    """The pre-#71 value must be *caught*, not merely absent from today's file."""
    table = declared()

    stale = "the floors (e.g. `pypdf>=6.21.4`) remain the review-time control"
    found = problems(stale, table)
    assert found and "6.21.4" in found[0], (
        "the pre-#71 citation was not flagged; the floor comparison is not live"
    )

    # The control half: today's declared floor must pass, read from the declaration rather
    # than copied in. A copied `7.1.1` went stale the moment the pin moved, which is the
    # very failure this module exists to catch.
    current = f"the floors (e.g. `pypdf>={declared_field('pypdf', '>=')}`) remain the review-time control"
    assert problems(current, table) == [], (
        "the corrected sentence does not pass; the check cannot tell right from wrong"
    )


def test_a_restated_upper_bound_is_checked_too():
    """The pyproject comment's failure was the bound, not the floor: it said `<7`.

    The name is written once and both bounds hang off it, which is exactly the case the
    first version of this module missed by matching ceilings independently.
    """
    table = declared()
    floor = declared_field("pypdf", ">=")
    ceiling = declared_field("pypdf", "<")
    # A ceiling that cannot equal the declared one, derived rather than restated.
    stale_ceiling = f"{ceiling}.1"
    assert problems(f"`pypdf>={floor},<{stale_ceiling}`", table), "a stale upper bound must be caught"
    assert problems(f"`pypdf>={floor},<{ceiling}`", table) == [], "the real bound must pass"
    # A ceiling with no floor still has to be seen.
    assert problems(f"`pypdf<{stale_ceiling}`", table), "a bare stale ceiling must be caught"


def test_a_cited_bound_with_no_declaration_is_flagged():
    """An unparseable package must not be skipped silently (0 == 0 protection)."""
    table = {"pypdf": (declared_field("pypdf", ">="), declared_field("pypdf", "<")), "other": (None, None)}
    assert problems("`other>=1.2.3`", table), (
        "a package whose floor is unknown must be reported, not ignored"
    )


def test_every_citing_document_is_in_scope():
    """A live document that starts citing a bound must be added to CITED_IN."""
    names = set(declared())
    unscoped = []
    for path in md_files(REPO_ROOT):
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel in CITED_IN or rel in HISTORICAL:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if citations(text, names):
            unscoped.append(rel)

    assert not unscoped, (
        "these documents cite a declared dependency's version but are not in CITED_IN, "
        f"so nothing checks them: {sorted(unscoped)}. Add them to CITED_IN, or to "
        "HISTORICAL if they record past events rather than describing the tree."
    )
    assert CITED_IN, "CITED_IN is empty -- the sweep above would pass vacuously"
    assert not (set(CITED_IN) & HISTORICAL), "a file cannot be both current and historical"


def test_the_declaration_file_does_not_restate_a_stale_bound():
    """The defect lived three lines above the pin, so the file holding it is in scope."""
    table = declared()
    offenders = [
        f"pyproject.toml:{lineno}: {name} {kind} cited as {version}, "
        f"declared {table.get(name)}"
        for lineno, name, kind, version in comment_claims()
        if (name in table) and (version != (table[name][0] if kind == "floor"
                                           else table[name][1]))
    ]
    assert not offenders, (
        "pyproject.toml's own comments restate a bound the declaration contradicts:\n  "
        + "\n  ".join(offenders)
        + "\nDescribe the history in prose without a bound, or cite the pin line."
    )


def test_a_comment_restating_the_bound_is_reachable():
    """Guard: the comment sweep must see a stale bound when one is present."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        fake = Path(tmp, "pyproject.toml")
        fake.write_text(
            'dependencies = [\n'
            "    # 6.21.4 closes the cluster; <7 keeps us on the supported line\n"
            '    "pypdf>=7.1.1,<8",\n'
            "]\n",
            encoding="utf-8",
        )
        claims = comment_claims(fake)
        assert any(k == "ceiling" and v == "7" for _, _, k, v in claims), (
            f"the stale `<7` in a comment was not seen: {claims}"
        )
        # And the control: a comment that mentions no bound yields nothing.
        fake.write_text('dependencies = [\n    "pypdf>=7.1.1,<8",\n]\n'
                        "# the pin above is the authority\n", encoding="utf-8")
        assert comment_claims(fake) == [], "a bound-free comment must yield no claim"
