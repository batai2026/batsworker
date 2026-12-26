"""Run mutation arms against a test file and refuse to report a vacuous pass.

Why this exists (F-9a097c54)
----------------------------
AGENTS.md section 10 says a check that cannot distinguish "fixed" from "unfixed"
is decoration. The check that enforces it here is a *mutation arm*: rewrite the
code the test protects, run the test, and require it to go red. That is a real
verification -- but only if the rewrite actually landed.

On 2026-11-30 it did not, and the harness reported success anyway. A multi-line
pattern written with `\n` was matched against a Dockerfile whose 76 line endings
are all `\r\n`, so `str.replace()` changed nothing, `mutated == pristine`, and the
arm did `continue`d past its assertion. The output looked like five `[caught]`
lines; one of them was a skipped arm wearing the same clothes.

So the three rules below are enforced by construction rather than by discipline:

1. **Line endings are normalised before matching.** Callers write patterns in LF
   form; the file is read, matched and written in LF; the original newline style
   is restored on the way out. Matching a CRLF file with an LF pattern can only
   produce a no-op disguised as a mutation.
2. **A mutation that does not change the bytes is a failure, not a skip.** It is
   reported as `miss` and it fails the run. "The mutant never landed" and "the
   test is blind" are the same amount of evidence, which is none.
3. **Each arm declares the pytest outcome it expects.** A mutant must be caught
   (non-zero exit); a control -- a change that violates nothing -- must stay
   green. Without the control arm, N caught mutants say nothing: a test suite
   that is red on any edit also catches N mutants while being useless. A control
   that goes red is reported as `overred`.

What this script does NOT do
----------------------------
It does not know what to break. Composing the mutants for a given test file is
reasoning about that test's contract; keeping that out of here is deliberate, so
this file stays small enough to be verified itself. See
`tests/test_mutation_harness.py` for the reverse verification of *this* runner.

Usage:
    python scripts/run_mutation.py --root .
    python scripts/run_mutation.py --root . --list
    python scripts/run_mutation.py --root . --only dockerfile_build_lock

Exit 0 when every arm behaved as required (mutants caught, controls green) *and*
every target file was restored byte-for-byte, 1 when any arm misbehaved or the
tree could not be restored, 2 on unreadable input.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Sequence

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

MUTANT = "mutant"
CONTROL = "control"

CAUGHT = "caught"        # a mutant the test noticed          -> required
MISSED = "missed"        # a mutant the test did not notice   -> failure
MISS = "miss"            # the mutation never changed a byte  -> failure
GREEN = "green"          # a control that stayed green        -> required
OVERRED = "overred"      # a control that went red            -> failure

REQUIRED = {MUTANT: CAUGHT, CONTROL: GREEN}

# What each synthetic target is allowed to contain, as a crude sanity net: a
# target whose two files share no line at all is probably mis-wired. Cheap, and
# it catches the "I pointed the arm at the wrong file" mistake.
_MIN_ANCHOR_LINES = 2


@dataclass(frozen=True)
class Arm:
    """One mutation: find this text, replace it, run the tests, expect an outcome."""

    id: str
    kind: str                     # MUTANT | CONTROL
    description: str
    pattern: str                  # LF form; leading whitespace is significant
    replacement: str
    why: str = ""
    # A pattern that embeds a version literal rots the day that version moves. Arms about
    # the declaration may ship a builder that reads the pin out of `pyproject.toml` at run
    # time instead; the callable receives the normalised file text and returns the text
    # with the mutation applied, or None when its own anchor no longer occurs. An arm with
    # a builder ignores `pattern`/`replacement`, which are then documentation only.
    build: Callable[[str], "str | None"] | None = None

    def __post_init__(self) -> None:
        if self.kind not in (MUTANT, CONTROL):
            raise ValueError(f"arm {self.id}: kind must be mutant/control, got {self.kind!r}")
        if not self.pattern and self.build is None:
            raise ValueError(f"arm {self.id}: empty pattern")


@dataclass(frozen=True)
class Target:
    """A file under mutation plus the tests that are supposed to notice."""

    id: str
    path: str                     # repo-relative
    tests: Sequence[str]          # repo-relative test files
    arms: Sequence[Arm]
    rationale: str = ""

    @property
    def expected_for(self) -> dict[str, str]:
        return {a.id: REQUIRED[a.kind] for a in self.arms}


@dataclass
class ArmResult:
    arm: Arm
    outcome: str
    pytest_returncode: int | None
    summary: str = ""
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.outcome == REQUIRED[self.arm.kind]


@dataclass
class TargetResult:
    target: Target
    arms: list[ArmResult] = field(default_factory=list)
    restored: bool = True
    # Set when the committed tree was already red. Kept apart from `arms` because
    # a red baseline is "these tests were failing before I touched anything", not
    # an arm outcome -- folding it into the arm list would let it masquerade as a
    # control that went red.
    baseline_red: ArmResult | None = None

    @property
    def ok(self) -> bool:
        return (self.baseline_red is None and self.restored
                and all(a.ok for a in self.arms))


# ---------------------------------------------------------------------------
# File surgery -- rules 1 and 2 live here
# ---------------------------------------------------------------------------

_CRLF = re.compile(r"\r\n|\r")


def _newline_style(raw: bytes) -> str:
    """The file's dominant line ending, so it can be written back the same way."""
    crlf = raw.count(b"\r\n")
    lf = raw.count(b"\n") - crlf
    if crlf and crlf >= lf:
        return "\r\n"
    return "\n"


def read_normalised(path: Path) -> tuple[str, str]:
    """Return (LF-normalised text, the original newline style)."""
    raw = path.read_bytes()
    return _CRLF.sub("\n", raw.decode("utf-8")), _newline_style(raw)


def write_with_style(path: Path, normalised: str, style: str) -> None:
    """Write LF text back in the file's own newline style."""
    payload = normalised.replace("\n", style) if style != "\n" else normalised
    path.write_bytes(payload.encode("utf-8"))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def apply_arm(text: str, arm: Arm) -> tuple[str, str]:
    """Apply one arm to normalised text.

    Returns ``(new_text, "")`` when the text changed, or ``(text, reason)`` when it
    did not. Rule 2: callers must treat the second case as a failure; the reason
    string exists so the report can say *why* the mutant never landed.
    """
    if arm.build is not None:
        mutated = arm.build(text)
        if mutated is None:
            return text, "builder found no anchor in the LF-normalised file"
        if mutated == text:
            return text, "replacement reproduced the original bytes"
        return mutated, ""

    if arm.pattern not in text:
        return text, "pattern not found in the LF-normalised file"
    mutated = text.replace(arm.pattern, arm.replacement, 1)
    if mutated == text:
        # Found, replaced, and yet identical: the replacement re-creates the
        # pattern (e.g. pattern == replacement, or a no-op substitution).
        return text, "replacement reproduced the original bytes"
    return mutated, ""


# ---------------------------------------------------------------------------
# Running the tests
# ---------------------------------------------------------------------------

_PYTEST_TALLY = re.compile(r"^\s*\d+ (?:passed|failed|error)", re.M)
_PYTEST_LINE = re.compile(r"^(?:FAILED |ERROR )?\S*::\S+$|^(?:=+ )?.*\d+ (?:passed|failed).*$", re.M)


def summarise_pytest(output: str) -> str:
    """The last pytest tally line, e.g. ``1 failed, 9 passed in 0.7s``."""
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    for line in reversed(lines):
        if re.search(r"\b\d+ (?:passed|failed|error)", line):
            return line.strip("= ").strip()
    return lines[-1][:160] if lines else ""


def run_pytest(tests: Iterable[str], root: Path, timeout: float = 900.0) -> tuple[int, str]:
    """Run the target's test files. Returns (returncode, combined output)."""
    cmd = [sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider",
           "--no-header", *sorted(tests)]
    env = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    try:
        proc = subprocess.run(cmd, cwd=str(root), capture_output=True,
                              timeout=timeout, env={**_os_environ(), **env})
    except subprocess.TimeoutExpired:
        return 124, f"pytest timed out after {timeout:.0f}s"
    out = proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace")
    return proc.returncode, out


def _os_environ() -> dict[str, str]:
    import os
    return dict(os.environ)


def judge(arm: Arm, returncode: int) -> str:
    """Map a pytest exit code onto the arm's expected outcome."""
    red = returncode != 0
    if arm.kind == MUTANT:
        return CAUGHT if red else MISSED
    return OVERRED if red else GREEN


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

def run_target(target: Target, root: Path, verbose: bool = True) -> TargetResult:
    path = root / target.path
    result = TargetResult(target=target)

    pristine_bytes = path.read_bytes()
    pristine_sha = sha256_bytes(pristine_bytes)
    pristine_text, style = read_normalised(path)

    # Baseline: the tree as committed must be green, or neither a mutant nor a
    # control can tell you anything. (A red baseline means "these tests were
    # already failing", which the arm report must not launder as `caught`.)
    rc, out = run_pytest(target.tests, root)
    if rc != 0:
        result.baseline_red = ArmResult(
            arm=Arm(id="baseline", kind=CONTROL, description="committed tree",
                    pattern="<baseline>", replacement="<baseline>"),
            outcome=OVERRED, pytest_returncode=rc, summary=summarise_pytest(out),
            detail="the committed tree is already red; fix that before mutating")
        if verbose:
            print(f"  [baseline red] rc={rc}: {summarise_pytest(out)}")
        return result

    try:
        for arm in target.arms:
            mutated, reason = apply_arm(pristine_text, arm)
            if reason:
                result.arms.append(ArmResult(arm=arm, outcome=MISS,
                                             pytest_returncode=None, detail=reason))
                if verbose:
                    print(f"  [miss] {arm.id}: {reason}")
                continue

            write_with_style(path, mutated, style)
            try:
                rc, out = run_pytest(target.tests, root)
            finally:
                _restore(path, pristine_bytes)
            outcome = judge(arm, rc)
            result.arms.append(ArmResult(arm=arm, outcome=outcome, pytest_returncode=rc,
                                         summary=summarise_pytest(out),
                                         detail=arm.why))
            if verbose:
                print(f"  [{outcome}] {arm.id}: rc={rc} {summarise_pytest(out)}")
    finally:
        _restore(path, pristine_bytes)
        result.restored = is_restored(path, pristine_sha)

    return result


def is_restored(path: Path, pristine_sha: str) -> bool:
    """True when the file on disk is byte-identical to what it was before mutating."""
    return sha256_bytes(path.read_bytes()) == pristine_sha


def _restore(path: Path, pristine_bytes: bytes) -> None:
    path.write_bytes(pristine_bytes)


def check_anchoring(target: Target, root: Path) -> list[str]:
    """Cheap sanity net: every arm's pattern must still be findable in the file."""
    problems: list[str] = []
    path = root / target.path
    if not path.is_file():
        return [f"{target.path}: missing"]
    text, _ = read_normalised(path)
    for arm in target.arms:
        if arm.build is not None:
            if arm.build(text) is None:
                problems.append(f"{target.id}/{arm.id}: builder found no anchor in {target.path}")
            continue
        if arm.pattern not in text:
            problems.append(f"{target.id}/{arm.id}: pattern does not occur in {target.path}")
    for test in target.tests:
        if not (root / test).is_file():
            problems.append(f"{target.id}: test file {test} is missing")
    return problems


def report(results: Sequence[TargetResult]) -> int:
    print()
    print("=" * 74)
    mutants = caught = miss = failed = green = 0
    for tr in results:
        flags = []
        for ar in tr.arms:
            if ar.arm.kind == MUTANT:
                mutants += 1
                if ar.outcome == CAUGHT:
                    caught += 1
            elif ar.outcome == GREEN:
                green += 1
            if ar.outcome == MISS:
                miss += 1
            if not ar.ok:
                failed += 1
                flags.append(f"{ar.arm.id}={ar.outcome}")
        state = "ok" if tr.ok else "FAIL"
        print(f"{state:4}  {tr.target.id:<28} {tr.target.path}")
        if tr.baseline_red is not None:
            print(f"        FAIL baseline red ({tr.baseline_red.pytest_returncode}): "
                  f"{tr.baseline_red.summary}")
            print("        -> no arm was run; the committed tree must be green first")
            continue
        for ar in tr.arms:
            mark = "ok  " if ar.ok else "FAIL"
            print(f"        {mark} {ar.arm.id:<34} {ar.outcome:<8} {ar.summary}")
        if not tr.restored:
            print(f"        FAIL restore: {tr.target.path} is not byte-identical")
        if flags:
            print(f"        -> {', '.join(flags)}")
    print("-" * 74)
    print(f"{caught}/{mutants} mutants caught, {green} control(s) green, "
          f"{miss} arm(s) never landed, {failed} arm(s) misbehaved, "
          f"{sum(1 for t in results if not t.restored)} file(s) un-restored")
    print("=" * 74)
    return 0 if all(t.ok for t in results) else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=".", help="repository root (default: .)")
    parser.add_argument("--list", action="store_true", help="list targets and arms, run nothing")
    parser.add_argument("--only", action="append", default=[],
                        help="run only this target id (repeatable)")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    targets = TARGETS

    if args.only:
        known = {t.id for t in targets}
        unknown = set(args.only) - known
        if unknown:
            parser.error(f"unknown target id(s): {sorted(unknown)}; known: {sorted(known)}")
        targets = [t for t in targets if t.id in args.only]

    if args.list:
        for t in targets:
            print(f"{t.id}  ({t.path})")
            print(f"  tests: {', '.join(t.tests)}")
            for a in t.arms:
                print(f"    {a.kind:<7} {a.id:<32} {a.description}")
        return 0

    print(f"root: {root}")
    print(f"targets: {len(targets)}")
    problems = [p for t in targets for p in check_anchoring(t, root)]
    if problems:
        print("\nanchoring check failed:", file=sys.stderr)
        for p in problems:
            print(f"  {p}", file=sys.stderr)
        return 2

    results: list[TargetResult] = []
    for t in targets:
        print(f"\n{t.id}: {t.path}")
        results.append(run_target(t, root))
    return report(results)


# ---------------------------------------------------------------------------
# The arms
# ---------------------------------------------------------------------------
#
# Composition note: each mutant must correspond to a rule the test file actually
# asserts, and the control must be a change that violates none. An arm whose
# mutant "fails" because pytest cannot even collect the file is not evidence, so
# every mutant below is a minimal edit that keeps the file syntactically valid.


DOCKERFILE_ARMS = (
    Arm(
        id="revert-to-bare-pip-install",
        kind=MUTANT,
        description="back to `pip install .`, which re-resolves from pyproject floors",
        pattern=(
            'RUN pip install --no-cache-dir --require-hashes --only-binary :all: '
            '-r requirements-build.lock \\\n'
            '    && pip install --no-cache-dir --no-deps --no-build-isolation .'
        ),
        replacement='RUN pip install --no-cache-dir .',
        why="the original defect (F-bfdc67f0): image content becomes a function of "
            "PyPI state, not of the commit",
    ),
    Arm(
        id="drop-require-hashes",
        kind=MUTANT,
        description="lock install without --require-hashes",
        pattern='--require-hashes --only-binary :all:',
        replacement='--only-binary :all:',
        why="pip would accept a substituted artifact",
    ),
    Arm(
        id="drop-only-binary",
        kind=MUTANT,
        description="lock install that may silently build an sdist",
        pattern='--require-hashes --only-binary :all: -r requirements-build.lock',
        replacement='--require-hashes -r requirements-build.lock',
        why="a missing wheel becomes a source build needing libxml2 headers",
    ),
    Arm(
        id="drop-no-deps-on-project",
        kind=MUTANT,
        description="project installed without --no-deps, re-resolving the graph",
        pattern='pip install --no-cache-dir --no-deps --no-build-isolation .',
        replacement='pip install --no-cache-dir --no-build-isolation .',
        why="the second half of the same defect; this arm is what the first "
            "version of the test missed because the comment above the RUN "
            "contained the string `--no-deps`",
    ),
    Arm(
        id="drop-lock-copy",
        kind=MUTANT,
        description="build stage stops COPYing the lock",
        pattern='COPY pyproject.toml README.md requirements-build.lock ./',
        replacement='COPY pyproject.toml README.md ./',
        why="the lock name appears in the comment below, so a substring search "
            "over the whole stage still passed",
    ),
    Arm(
        id="harmless-comment",
        kind=CONTROL,
        description="add a comment that violates nothing",
        pattern='WORKDIR /src\n',
        replacement='WORKDIR /src\n# mutation control: this comment changes no instruction\n',
        why="if this turns the suite red, the tests are brittle and the caught "
            "counts above mean nothing",
    ),
)

# A second target from the same family, so the runner is exercised against more
# than one file shape: the corpus validator is a Python predicate rather than a
# Dockerfile, and its guard reads the module directly.
VALIDATOR_ARMS = (
    Arm(
        id="revert-to-one-way-rule",
        kind=MUTANT,
        description="restore the one-directional known_gap rule",
        pattern=(
            '    if gap_declared and not differs:\n'
            '        raise ValidationError('
        ),
        # The one-way version only asked "difference => gap declared"; it never
        # looked at the reverse direction. `if False` keeps the branch present
        # (so the diff is a one-line semantic change, not a deletion that might
        # break collection for unrelated reasons).
        replacement=(
            '    if False:\n'
            '        raise ValidationError('
        ),
        why="PR #92's defect: a row whose two verdicts agree but which still "
            "carries known_gap was accepted",
    ),
    Arm(
        id="harmless-comment",
        kind=CONTROL,
        description="add a comment that violates nothing",
        pattern='    differs = row["expected_current"] != row["expected_secure"]\n',
        replacement=('    # mutation control: no instruction changed\n'
                     '    differs = row["expected_current"] != row["expected_secure"]\n'),
        why="guards against the validator's tests being red on any edit",
    ),
)


# The push-coverage rule (AGENTS.md 10.5). Two mutants on *different layers* on
# purpose: arm A breaks the call site in `main()` and leaves the rule perfect, arm
# B breaks the rule and leaves the call site alone. A test file that only called
# `push_coverage_problems()` directly would be green on A -- the rule would be
# correct, the gate would check nothing.
PUSH_COVERAGE_ARMS = (
    Arm(
        id="unwire-from-main",
        kind=MUTANT,
        description="main() stops calling the push-coverage rule",
        pattern="        push = push_coverage_problems(doc, jobs)\n",
        replacement="        push = []  # mutation: rule never runs\n",
        why="AGENTS.md 10.5: a perfect rule that main() never calls is a gate that "
            "checks nothing, and function-level unit tests cannot see it",
    ),
    Arm(
        id="rule-returns-nothing",
        kind=MUTANT,
        description="the rule itself is reduced to `return []`",
        pattern="def push_coverage_problems(doc: Doc, jobs: list[Job]) -> list[str]:\n",
        replacement=("def push_coverage_problems(doc: Doc, jobs: list[Job]) -> list[str]:\n"
                     "    return []  # mutation: verdicts never produced\n"),
        why="the `on push` column becomes prose again: every claim about push "
            "coverage passes unexamined",
    ),
    Arm(
        id="harmless-comment",
        kind=CONTROL,
        description="add a comment that violates nothing",
        pattern="def push_coverage_problems(doc: Doc, jobs: list[Job]) -> list[str]:\n",
        replacement=("def push_coverage_problems(doc: Doc, jobs: list[Job]) -> list[str]:\n"
                     "    # mutation control: no instruction changed\n"),
        why="if this turns the suite red, every CAUGHT above means nothing",
    ),
)


# `docs/lessons.md` is the tracked mirror of the local ledger, and every claim in it is a
# `path:line` citation -- a derived fact. Two of its reverse guards live inside
# tests/test_lessons_anchors.py and call `_problems()` directly, which is exactly the
# shape AGENTS.md 10.5 warns about: break the *wiring* between the document check and its
# callers and the function-level guards stay green while the document goes unchecked.
#
# So the mutants are aimed at the two layers separately:
#   * parser-level  -- an empty citation set, which must not be 0 == 0
#   * wiring-level  -- the real-document check no longer asserting anything
# plus a control that adds an unreferenced helper (changes the file, violates no rule).
LESSONS_ANCHOR_ARMS = (
    Arm(
        id="citation-parser-matches-nothing",
        kind=MUTANT,
        description="the citation parser returns an empty list, so no claim is checked",
        pattern=(
            "    found: list[tuple[str, int]] = []\n"
            "    for pattern in (_JOINT, _SPLIT):\n"
        ),
        replacement=(
            "    return []  # mutation: the parser finds nothing\n"
            "    found: list[tuple[str, int]] = []\n"
            "    for pattern in (_JOINT, _SPLIT):\n"
        ),
        why=(
            "with an empty citation set the document check iterates over nothing and "
            "passes; only test_every_citation_resolves_to_a_real_line's `assert entries` "
            "turns that into a red, and only if the check is wired to real text"
        ),
    ),
    Arm(
        id="document-check-stops-consuming-the-checker",
        kind=MUTANT,
        description="the real-document check no longer calls _problems()",
        pattern=(
            "    entries = _citations(text)\n"
            "    return _problems(root or REPO_ROOT, text), entries\n"
        ),
        replacement=(
            "    entries = _citations(text)\n"
            "    return [], entries  # mutation: the document goes unchecked\n"
        ),
        why=(
            "AGENTS.md 10.5, aimed at the wiring layer: every other reverse guard in this "
            "file calls _problems() itself, so they all stay green while the actual "
            "document goes unverified"
        ),
    ),
    Arm(
        id="harmless-helper",
        kind=CONTROL,
        description="add a helper that no check depends on",
        pattern='_MAX_RANGE = 200\n',
        replacement=(
            '_MAX_RANGE = 200\n'
            "\n"
            "\n"
            "def _mutation_control_helper() -> None:\n"
            '    """A function nothing calls; violates no rule."""\n'
        ),
        why="if this turns the suite red, every CAUGHT above means nothing",
    ),
)


# The 2026-12-02 failure in one sentence: v1.0.7 was published with draft=false,
# prerelease=false and all 14 assets, but `/releases/latest` still resolved to
# v1.0.5, so every installed client was told it was up to date. No build failed,
# no check went red -- the pointer is set by a human checkbox at publish time,
# after every workflow has finished.
#
# Four mutants, one per assumption the script makes, plus a control.
LATEST_RELEASE_ARMS = (
    Arm(
        id="hides-every-problem",
        kind=MUTANT,
        description="evaluate() reports nothing no matter what it was given",
        pattern=("    want = newest_eligible(releases)\n"
                 "    if want is None:\n"
                 "        return None, [], []\n"),
        replacement=("    want = newest_eligible(releases)\n"
                     "    if want is None:\n"
                     "        return None, [], []\n"
                     "    return want, [], []  # mutation: every problem hidden\n"),
        why="this is the entire value of the script: a checker that always says "
            "'ok' is the 2026-12-02 incident with extra steps",
    ),
    Arm(
        id="unverified-becomes-a-problem",
        kind=MUTANT,
        description="an unreadable manifest is reported as a pointer defect",
        pattern=('        unverified.append(f"cannot read the served latest.json'
                 '{detail}")\n'),
        replacement=('        problems.append(f"cannot read the served latest.json'
                     '{detail}")  # mutation\n'),
        why="the bug this script had on its first live run: a CDN timeout "
            "printed 'make v1.0.7 the latest release' while /latest already "
            "was v1.0.7. A diagnostic that cannot separate 'I could not look' "
            "from 'it is wrong' manufactures a wrong fix.",
    ),
    Arm(
        id="counts-drafts",
        kind=MUTANT,
        description="drafts become eligible to be 'latest'",
        pattern=('live = [r for r in releases if not r.get("draft") '
                 'and not r.get("prerelease")]'),
        replacement='live = [r for r in releases if not r.get("prerelease")]  # mutation',
        why="a drafted-but-unpublished release is not installable; treating one "
            "as latest would report a phantom version no client can fetch",
    ),
    Arm(
        id="counts-prereleases",
        kind=MUTANT,
        description="prereleases become eligible to be 'latest'",
        pattern=('live = [r for r in releases if not r.get("draft") '
                 'and not r.get("prerelease")]'),
        replacement='live = [r for r in releases if not r.get("draft")]  # mutation',
        why="GitHub's definition excludes prereleases; accepting one makes the "
            "check demand /latest serve an rc",
    ),
    Arm(
        id="orders-by-published-at",
        kind=MUTANT,
        description="ordering key switched from created_at to published_at",
        pattern='live.sort(key=lambda r: r.get("created_at") or "", reverse=True)',
        replacement=('live.sort(key=lambda r: r.get("published_at") or "", '
                     'reverse=True)  # mutation'),
        why="GitHub sorts by created_at (the commit date, not the publication "
            "date). On this repo's current data both keys agree, so ONLY this "
            "arm can prove the test has power -- see "
            "test_newest_eligible_orders_by_created_at_not_published_at",
    ),
    Arm(
        id="harmless-comment",
        kind=CONTROL,
        description="add a comment that violates nothing",
        pattern="def newest_eligible(releases: list[dict]) -> dict | None:\n",
        replacement=("def newest_eligible(releases: list[dict]) -> dict | None:\n"
                     "    # mutation control: no instruction changed\n"),
        why="if this turns the suite red, every CAUGHT above means nothing",
    ),
)


# ---------------------------------------------------------------------------
# Audit coverage note (F-ae857453)
# ---------------------------------------------------------------------------
#
# The note used to list four lockfiles with a package count each. Recomputed under the
# scan's own --all-packages accounting, all four were wrong and wrong in both directions
# (565 written against the file holding 470, 173 against 156, 558 against 565, 127
# against 132). Coverage was never affected -- the job scans `-r ./` -- but nothing read
# the numbers either, which is why they rotted in silence. The fix deleted them; these
# arms prove the test would notice them coming back, and that it holds the file list to
# the tree rather than to a second copy of the list.
AUDIT_NOTE_ARMS = (
    Arm(
        id="restore-a-wrong-package-count",
        kind=MUTANT,
        description="a per-file package count reappears in the note, and a wrong one",
        pattern=(
            "# surfaces/gui/package-lock.json, surfaces/gui/src-tauri/Cargo.lock, "
            "stt/Cargo.lock and\n"
            "# uv.lock. The list is asserted by"
        ),
        replacement=(
            "# surfaces/gui/package-lock.json (565 packages), surfaces/gui/src-tauri/"
            "Cargo.lock,\n"
            "# stt/Cargo.lock and uv.lock. The list is asserted by"
        ),
        why="this is the exact shape of F-ae857453: 565 sits on the file that holds 470",
    ),
    Arm(
        id="drop-a-lockfile-from-the-list",
        kind=MUTANT,
        description="the note omits surfaces/gui/src-tauri/Cargo.lock",
        pattern="surfaces/gui/src-tauri/Cargo.lock, stt/Cargo.lock and\n",
        replacement="stt/Cargo.lock and\n",
        why="the list has to be compared against the tree, so an omission must be red",
    ),
    Arm(
        id="name-a-lockfile-that-is-not-there",
        kind=MUTANT,
        description="the note claims a Cargo.lock that the tree does not have at that path",
        pattern="# uv.lock. The list is asserted by",
        replacement="# stt/daemon/Cargo.lock and uv.lock. The list is asserted by",
        why="the other direction: a path that cannot be discovered must not pass either",
    ),
    Arm(
        id="control-rewrap-the-same-sentence",
        kind=CONTROL,
        description="re-wrapped prose, same file list, no count",
        pattern=(
            "# surfaces/gui/package-lock.json, surfaces/gui/src-tauri/Cargo.lock, "
            "stt/Cargo.lock and\n"
            "# uv.lock. The list is asserted by"
        ),
        replacement=(
            "# surfaces/gui/package-lock.json, stt/Cargo.lock,\n"
            "# surfaces/gui/src-tauri/Cargo.lock and uv.lock. The list is asserted by"
        ),
        why="if a harmless reflow goes red, the three mutants above prove nothing",
    ),
)


_REPO_ROOT = Path(__file__).resolve().parents[1]


def _declared_floor(name: str) -> str:
    """The floor `pyproject.toml` currently declares for `name`.

    Read at run time, never copied in. An arm that anchors on a literal like `pypdf>=7.1.1`
    stops landing the moment Dependabot moves that pin -- which is exactly what happened on
    2026-12-07, when a routine bump to 7.2.0 left four arms marked `miss` and one target
    with no working anchor at all. Reading the declaration is also the honest shape: the
    arm is "restore an *older* floor", not "restore 6.21.4 in particular".
    """
    deps = tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    for spec in deps["project"]["dependencies"]:
        if spec.split(";", 1)[0].strip().lower().startswith(name.lower()):
            m = re.search(r">=\s*(\d[0-9A-Za-z.\-]*)", spec)
            if m:
                return m.group(1)
    raise LookupError(f"no floor declared for {name} in pyproject.toml")


# A citation the guard can actually read: a package name followed by at least one bound.
# `test_version_floors` locates citations with this same shape, so a mutation that leaves
# the grammar (say a bare `7.2.0.0` with no name) is invisible to the test and would be
# reported as `missed` -- a false "the guard is blind" reading. Cheap to check, so check.
_WELL_FORMED = re.compile(
    r"[A-Za-z][A-Za-z0-9_.\-]*"
    r"(?:\s*[<>]=?\s*\d[A-Za-z0-9.\-]*(?:\s*,\s*[<>]=?\s*\d[A-Za-z0-9.\-]*)*)"
)


def _cite(sentence: str, *clauses: str) -> str | None:
    """Swap the `e.g. ...` citation in the SECURITY.md sentence for `clauses`.

    Each clause is one backticked, parseable `name<bound>` group; they are written as a
    comma-separated list, the way prose in this file lists citations. Returns None when the
    sentence has no citation slot, when there are no clauses, or when any clause is not
    something the guard could parse -- all of which are "this arm cannot land", which the
    anchoring check then reports rather than hides.
    """
    if not clauses or not all(_WELL_FORMED.fullmatch(c) for c in clauses):
        return None
    spec = "`, `".join(clauses)
    pat = re.compile(r"(\(e\.g\.[\s\S]*?`)[^`]*(`\) remain the review-time control)")
    new, n = pat.subn(lambda m: f"{m.group(1)}{spec}{m.group(2)}", sentence, count=1)
    return new if n else None


def _lifeline(text: str) -> tuple[str, str] | None:
    """`(current citation, whole sentence)` for the sentence that cites the pypdf floor.

    Both halves are read from the file, so nothing here goes stale: the sentence is
    located by its stable wording, not by the version inside it.
    """
    m = re.search(r"The version floors in `pyproject\.toml`[\s\S]*?`\) remain the "
                  r"review-time control", text)
    if not m:
        return None
    sentence = m.group(0)
    cited = re.search(r"`([^`]+)`\) remain", sentence)
    return (cited.group(1) if cited else ""), sentence


# SECURITY.md cites the pypdf floor as the review-time control. That sentence is a copy
# of pyproject's declaration, and after PR #71 raised the pin it still said 6.21.4 -- one
# whole major behind -- with nothing red. pyproject's own comment above the pin had the
# same failure on the upper bound (`<7` while the pin said `<8`). These arms prove the
# test notices both shapes coming back, and that a harmless rewrap still passes.
#
# The arms build their pattern from the live declaration (`_declared_floor`) rather than
# from a frozen copy of it. Freezing the version is what broke them on 2026-12-07: the pin
# moved to `7.2.0`, the patterns still said `7.1.1`, and all four arms reported `miss`.
# A mutant whose anchor no longer exists is not evidence, so it must not be allowed to
# exist -- hence builders, plus the anchoring check that already fails the run.
def _mutant_stale_floor(text: str) -> str | None:
    found = _lifeline(text)
    if found is None:
        return None
    cited, sentence = found
    name = cited.split(">")[0].split("<")[0].strip()
    new = _cite(sentence, f"{name}>={_declared_floor('pypdf')}.0")
    return text.replace(sentence, new, 1) if new else None


def _mutant_stale_upper_bound(text: str) -> str | None:
    found = _lifeline(text)
    if found is None:
        return None
    cited, sentence = found
    new = _cite(sentence, f"{cited},<7")
    return text.replace(sentence, new, 1) if new else None


def _mutant_bound_for_unbounded(text: str) -> str | None:
    found = _lifeline(text)
    if found is None:
        return None
    cited, sentence = found
    name = cited.split(">")[0].split("<")[0].strip()
    new = _cite(sentence, f"{name}>={_declared_floor('pypdf')}", "tzdata>=2024.1")
    return text.replace(sentence, new, 1) if new else None


def _control_rewrap(text: str) -> str | None:
    found = _lifeline(text)
    if found is None:
        return None
    _, sentence = found
    one_line = " ".join(sentence.split())
    return text.replace(sentence, one_line, 1) if one_line != sentence else None


VERSION_FLOOR_ARMS = (
    Arm(
        id="restore-the-stale-floor",
        kind=MUTANT,
        description="an older floor comes back in place of the declared one",
        pattern="<built from the declared floor at run time>",
        replacement="<the declared floor with its last segment advanced>",
        build=_mutant_stale_floor,
        why="the exact text that survived PR #71 (F-a3d4352e): a restated floor rots "
            "silently, and this one sat a whole major behind the real pin",
    ),
    Arm(
        id="restate-a-stale-upper-bound",
        kind=MUTANT,
        description="a ceiling is restated next to the real floor, and it is the old one",
        pattern="<built from the current citation at run time>",
        replacement="<the same citation plus `,<7`>",
        build=_mutant_stale_upper_bound,
        why="pyproject's comment failed on the bound, not the floor; both are checked",
    ),
    Arm(
        id="cite-a-bound-for-an-unbounded-dep",
        kind=MUTANT,
        description="`tzdata` is declared with no bounds, but gets a floor cited for it",
        pattern="<built from the current citation at run time>",
        replacement="<the same citation plus `tzdata>=2024.1`>",
        build=_mutant_bound_for_unbounded,
        why="a dependency with no bound must be reported, not skipped (0 == 0 guard)",
    ),
    Arm(
        id="control-rewrap-the-same-sentence",
        kind=CONTROL,
        description="same citation, joined onto one line",
        pattern="<the live sentence, as written>",
        replacement="<the same sentence on one line>",
        build=_control_rewrap,
        why="if a reflow goes red, the three mutants above prove nothing",
    ),
)


# The second half of the same defect: pyproject's own comment above the pin still said
# "6.21.4 closes every advisory in that cluster; `<7`" after PR #71 moved the pin to
# `>=7.1.1,<8`. That is the shape a `name>=x` matcher cannot see -- the stale bound is
# bare, because the pin it describes is on the next line.
_PJ_COMMENT = (
    "    # the authority on which line we are on -- this comment used to restate the "
    "bound,\n"
    "    # and that second copy is exactly what went stale (F-a3d4352e).\n"
)
PYPROJECT_COMMENT_ARMS = (
    Arm(
        id="restore-the-stale-bare-bound",
        kind=MUTANT,
        description="the comment above the pin restates the abandoned `<7`",
        pattern=_PJ_COMMENT,
        replacement=(
            "    # cluster; <7 keeps us on the line the suite is verified against.\n"
        ),
        why="this is the text PR #71 left behind, three lines above the pin it "
            "contradicted",
    ),
    Arm(
        id="restore-a-stale-floor-with-a-name",
        kind=MUTANT,
        description="the comment cites `>=6.21.4` as if it were still the floor",
        pattern=_PJ_COMMENT,
        replacement=(
            "    # the cluster is closed at >=6.21.4; the pin on the next line is the "
            "authority.\n"
        ),
        why="the named form must be caught too, not only the bare one",
    ),
    Arm(
        id="control-describe-the-same-history-without-a-bound",
        kind=CONTROL,
        description="the history recounted with no version expression in it",
        pattern=_PJ_COMMENT,
        replacement=(
            "    # the authority on which line we are on. This comment used to restate "
            "the bound,\n"
            "    # and that second copy is exactly what went stale (F-a3d4352e).\n"
        ),
        why="a prose edit that states no bound must not turn the check red",
    ),
)


# A package declared twice in pyproject.toml (F-ebc40b42).
#
# The first fix for this defect excluded httpx from the Dependabot *group* (4536c0a).
# The run on that commit's merge SHA produced a byte-identical error, because the
# exclusion only moved httpx from the grouped path to the individual one and both end
# in the same `uv lock --upgrade-package`. Being grouped was never the mechanism; the
# duplicated declaration was. These arms hold the assertion to the *manifest*, so the
# defect stays caught when it reappears on a different package.
#
# `_PJ_DEV_ANCHOR` is the pre-fix text: a bare `httpx` sitting in the dev extra, which
# is what the reverted fix removed.
_PJ_DEV_ANCHOR = (
    '    "pytest-asyncio",\n'
    '    # httpx is NOT repeated here on purpose.'
)
_PJ_DEV_REPLACEMENT = (
    '    "pytest-asyncio",\n'
    '    "httpx",\n'
    '    # httpx is NOT repeated here on purpose.'
)


def _mutant_duplicate_in_extra(text: str) -> str | None:
    """Put a second copy of a *core* dependency into the `browser` extra.

    Both halves are read live. The earlier version anchored on
    `browser = ["playwright>=1.44"]`; a routine Dependabot bump of that pin to 1.65.3
    silently retired the arm, so the rule "duplication is what breaks the updater, not
    httpx" was no longer demonstrated by anything. The package name is lifted from the
    real core list too, so this stays a duplicate even if `openai` is ever dropped.
    """
    line = re.search(r'^browser = \["[^"]+"\]$', text, re.M)
    if not line:
        return None
    core = re.search(r'^    "([A-Za-z][A-Za-z0-9_.\-]*)(?:\[[^\]]*\])?[><=!~]',
                     text, re.M)
    if not core:
        return None
    extra = f'{line.group(0)[:-1]}, "{core.group(1)}"]'
    return text.replace(line.group(0), extra, 1)


DEPENDENCY_DECLARATION_ARMS = (
    Arm(
        id="reintroduce-the-dev-httpx",
        kind=MUTANT,
        description="a bare `httpx` goes back into the dev extra: the exact pre-fix state",
        pattern=_PJ_DEV_ANCHOR,
        replacement=_PJ_DEV_REPLACEMENT,
        why=(
            "this is the state the Dependabot uv updater choked on for four consecutive "
            "runs; if it is green, the fix can be undone by a tidy-up with nothing noticing"
        ),
    ),
    Arm(
        id="duplicate-a-different-package",
        kind=MUTANT,
        description="a second declaration of `openai` in an extra -- not httpx",
        pattern="<built from the live `browser = [...]` line at run time>",
        replacement="<the same line plus a second copy of a core dependency>",
        build=_mutant_duplicate_in_extra,
        why=(
            "proves the rule is about duplication rather than about httpx. A guard that "
            "only knows this one package leaves the next duplicate free to arrive, which "
            "is exactly how a test anchored on dependabot.yml would have failed"
        ),
    ),
    Arm(
        id="duplicate-under-the-other-separator",
        kind=MUTANT,
        description="a duplicate whose name is spelt with `-` where the core uses `_`",
        pattern=_PJ_DEV_ANCHOR,
        replacement=(
            '    "pytest-asyncio",\n'
            '    "docstring-parser>=0.18",\n'
            '    # httpx is NOT repeated here on purpose.'
        ),
        why=(
            "`docstring_parser` is already a core dependency; PEP 503 says these are the "
            "same distribution, so a matcher comparing raw strings would miss it"
        ),
    ),
    Arm(
        id="control-add-one-new-declaration",
        kind=CONTROL,
        description="a brand-new package declared once, in an extra",
        pattern='    "mypy>=1.13",\n]',
        replacement='    "mypy>=1.13",\n    "coverage[toml]>=7",\n]',
        why="adding a single new dependency must not turn the check red",
    ),
)


SUPPRESSION_OWNER_ARMS = (
    Arm(
        id="drop-owner-chrono",
        kind=MUTANT,
        description="chrono's ADVISORIES row loses its owner key",
        pattern=(
            '    "rustsec-2026-0543": {"package": "chrono", "ecosystem": "crates.io", "fixed_at": None,\n'
            '                          "owner": "batai2026 (on serde_with bump: is chrono_0_4 still optional?)"},'
        ),
        replacement='    "rustsec-2026-0543": {"package": "chrono", "ecosystem": "crates.io", "fixed_at": None},',
        why="the defect SWoT T1/ST1 named: a row with a due date and nobody accountable "
            "(F-26ed8d28's sibling) -- test_every_live_entry_has_an_owner must red",
    ),
    Arm(
        id="owner-render-always-dash",
        kind=MUTANT,
        description="render_markdown stops emitting the owner, always printing &mdash;",
        pattern='        owner = report.owner if report.owner else "&mdash;"',
        replacement='        owner = "&mdash;"',
        why="the second anchor of the test: an owner present in ADVISORIES but dropped "
            "from the rendered table must red on the cells[1] check",
    ),
    Arm(
        id="owner-else-or-equivalent",
        kind=CONTROL,
        description="style-only rewrite of the same expression (if/else -> or)",
        pattern='        owner = report.owner if report.owner else "&mdash;"',
        replacement='        owner = report.owner or "&mdash;"',
        why="byte-identical output, so neither the owner test nor the byte-level "
            "register comparison may red on a semantically neutral edit",
    ),
)


TARGETS: tuple[Target, ...] = (
    Target(
        id="version_floor_citations",
        path="SECURITY.md",
        tests=("tests/test_version_floors.py",),
        arms=VERSION_FLOOR_ARMS,
        rationale=(
            "AGENTS.md 3.2: SECURITY.md cited pypdf>=6.21.4 as the review-time control "
            "after PR #71 moved the pin to 7.1.1, and pyproject's own comment three lines "
            "above the pin still described the `<7` bound. Nothing compared either copy"
        ),
    ),
    Target(
        id="pin_comment_restates_the_bound",
        path="pyproject.toml",
        tests=("tests/test_version_floors.py",),
        arms=PYPROJECT_COMMENT_ARMS,
        rationale=(
            "the other half of the same drift: the defect lived in the file that declares "
            "the floor, three lines above it. Its stale bound was bare (`<7`), so a "
            "matcher looking for `name>=x` cannot see it (F-a3d4352e)"
        ),
    ),
    Target(
        id="audit_coverage_note",
        path=".github/workflows/dependency-audit.yml",
        tests=("tests/test_audit_coverage_note.py",),
        arms=AUDIT_NOTE_ARMS,
        rationale=(
            "AGENTS.md 3.2: a doc's counts drift from the configuration, and this note's "
            "four counts had drifted to zero of four correct with nothing red (F-ae857453)"
        ),
    ),
    Target(
        id="dockerfile_build_lock",
        path="Dockerfile",
        tests=("tests/test_dockerfile_build_lock.py",),
        arms=DOCKERFILE_ARMS,
        rationale="six arms, one per rule the test file asserts plus a control",
    ),
    Target(
        id="corpus_gap_marker",
        path="scripts/validate_layered_corpora.py",
        tests=("tests/test_corpus_gap_marker.py",),
        arms=VALIDATOR_ARMS,
        rationale="the biconditional added by PR #92",
    ),
    Target(
        id="push_coverage_rule",
        path="scripts/check_branch_protection.py",
        tests=("tests/test_branch_protection.py",),
        arms=PUSH_COVERAGE_ARMS,
        rationale="AGENTS.md 10.5: a rule wired into a function but not into main()",
    ),
    Target(
        id="dependency_declarations",
        path="pyproject.toml",
        tests=("tests/test_dependency_declarations.py",),
        arms=DEPENDENCY_DECLARATION_ARMS,
        rationale=(
            "F-ebc40b42: Dependabot failed every Python run for four days with "
            "`project.dependencies[12] must be pep508 / GIVEN VALUE: \"httpx*\"`, because "
            "httpx was declared twice. The first fix excluded it from the group and the "
            "very next run failed identically, so the guard is anchored on the manifest"
        ),
    ),
    Target(
        id="latest_release_pointer",
        path="scripts/check_latest_release.py",
        tests=("tests/test_latest_release.py",),
        arms=LATEST_RELEASE_ARMS,
        rationale=(
            "the 2026-12-02 silent upgrade failure: v1.0.7 published while "
            "/releases/latest still served v1.0.5, with nothing red anywhere"
        ),
    ),
    Target(
        id="lessons_anchors",
        path="tests/test_lessons_anchors.py",
        tests=("tests/test_lessons_anchors.py", "tests/test_docs_index.py"),
        arms=LESSONS_ANCHOR_ARMS,
        rationale=(
            "a lessons doc that cites `path:line` is a page of derived facts; unpinned "
            "they rot silently and still read as checked (AGENTS.md 1.2 / 3.2)"
        ),
    ),
    Target(
        id="suppression_owners",
        path="scripts/check_suppressions.py",
        tests=("tests/test_suppressions.py",),
        arms=SUPPRESSION_OWNER_ARMS,
        rationale=(
            "SWoT T1/ST1: chrono/zvariant legacy debt had due dates but no owner; "
            "test_every_live_entry_has_an_owner asserts both anchors (ADVISORIES and "
            "the rendered table) -- these arms keep that guard shipping"
        ),
    ),
)


if __name__ == "__main__":
    raise SystemExit(main())
