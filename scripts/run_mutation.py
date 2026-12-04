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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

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

    def __post_init__(self) -> None:
        if self.kind not in (MUTANT, CONTROL):
            raise ValueError(f"arm {self.id}: kind must be mutant/control, got {self.kind!r}")
        if not self.pattern:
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


# The Dependabot uv exclusion (F-ebc40b42). Two targets, because the assertion spans two
# files and this harness mutates one file per target: the config half proves the group
# still excludes exactly what it claims, the manifest half proves the list is derived
# from pyproject.toml rather than restated in the test.
#
# The manifest arms are the load-bearing ones. If the tests were anchored on
# dependabot.yml alone, adding a *new* duplicate declaration would leave every assertion
# green while the updater kept failing -- the defect would simply move to the next
# package that gains a second declaration.
DEPENDABOT_GROUP_ARMS = (
    Arm(
        id="drop-the-exclusion",
        kind=MUTANT,
        description="the exclusion is deleted; the run goes back to failing on httpx",
        pattern='        patterns: ["*"]\n        exclude-patterns: ["httpx"]\n',
        replacement='        patterns: ["*"]\n',
        why=(
            "the exact revert of this fix -- and it must be red, otherwise the exclusion "
            "can be removed again in a tidy-up with nothing noticing"
        ),
    ),
    Arm(
        id="exclude-a-package-with-one-declaration",
        kind=MUTANT,
        description="an exclusion appears for `openai`, which is declared once",
        pattern='        exclude-patterns: ["httpx"]\n',
        replacement='        exclude-patterns: ["httpx", "openai"]\n',
        why="an exclusion the manifest does not justify keeps a healthy package out of the batch",
    ),
    Arm(
        id="exclude-everything",
        kind=MUTANT,
        description="a wildcard exclusion, which disables the group entirely",
        pattern='        exclude-patterns: ["httpx"]\n',
        replacement='        exclude-patterns: ["*"]\n',
        why="`exclude-patterns: ['*']` passes a naive 'is it excluded?' check",
    ),
    Arm(
        id="turn-the-exclusion-into-an-ignore",
        kind=MUTANT,
        description="the exclusion is replaced by an `ignore` rule for httpx",
        pattern='        exclude-patterns: ["httpx"]\n',
        replacement='    ignore:\n      - dependency-name: "httpx"\n',
        why="`ignore` freezes httpx; the config's stated intent is to keep updating it",
    ),
    Arm(
        id="narrow-the-catch-all",
        kind=MUTANT,
        description="the group's `patterns: ['*']` is narrowed to just httpx",
        pattern='      uv-minor-patch:\n        patterns: ["*"]\n',
        replacement='      uv-minor-patch:\n        patterns: ["httpx"]\n',
        why="dropping the catch-all also 'fixes' the failure, by un-grouping everything",
    ),
    Arm(
        id="leak-the-exclusion-into-another-ecosystem",
        kind=MUTANT,
        description="the npm group gains an exclusion for a Python-only package",
        pattern='      npm-minor-patch:\n        patterns: ["*"]\n',
        replacement='      npm-minor-patch:\n        patterns: ["*"]\n'
                    '        exclude-patterns: ["httpx"]\n',
        why="dead config in another ecosystem: the test must require the uv entry specifically",
    ),
    Arm(
        id="control-reword-the-httpx-comment",
        kind=CONTROL,
        description="a sentence of the explanatory comment is rewritten, config untouched",
        pattern=(
            "# httpx is excluded from that group on purpose, and it is the only dependency that\n"
            "# needs excluding."
        ),
        replacement=(
            "# httpx is deliberately out of that group. It is the only dependency in this\n"
            "# repository that needs such treatment."
        ),
        why="the file is mostly prose; an edit that states no pattern must stay green",
    ),
)

MANIFEST_DUPLICATE_ARMS = (
    Arm(
        id="a-new-package-gains-a-second-declaration",
        kind=MUTANT,
        description="`openai` is added to the dev extra, so it is now declared twice",
        pattern='    "pytest-asyncio",\n',
        replacement='    "pytest-asyncio",\n    "openai",\n',
        why=(
            "the bug is not about httpx, it is about declaring a package twice; a second "
            "instance must turn the test red even though dependabot.yml is untouched"
        ),
    ),
    Arm(
        id="the-duplicate-is-repaired-and-the-exclusion-remains",
        kind=MUTANT,
        description="the dev `httpx` entry is deleted, so the exclusion is now stale",
        pattern='    "httpx",\n',
        replacement="",
        why=(
            "repairing the duplicate without dropping the exclusion leaves config that the "
            "manifest no longer explains, and httpx silently out of the weekly batch"
        ),
    ),
    Arm(
        id="control-reorder-the-dev-extra",
        kind=CONTROL,
        description="two entries in the dev extra swap places; the declaration set is identical",
        pattern='    "pytest>=8",\n    "pytest-asyncio",\n',
        replacement='    "pytest-asyncio",\n    "pytest>=8",\n',
        why="order is not part of the claim, so a reorder must stay green",
    ),
)


# SECURITY.md cites the pypdf floor as the review-time control. That sentence is a copy
# of pyproject's declaration, and after PR #71 raised the pin it still said 6.21.4 -- one
# whole major behind -- with nothing red. pyproject's own comment above the pin had the
# same failure on the upper bound (`<7` while the pin said `<8`). These arms prove the
# test notices both shapes coming back, and that a harmless rewrap still passes.
_FLOOR_SENTENCE = (
    "The version floors in `pyproject.toml` (e.g.\n"
    "  `pypdf>=7.1.1`) remain the review-time control for the first two."
)
VERSION_FLOOR_ARMS = (
    Arm(
        id="restore-the-stale-floor",
        kind=MUTANT,
        description="the pre-#71 floor comes back: `pypdf>=6.21.4`",
        pattern=_FLOOR_SENTENCE,
        replacement=(
            "The version floors in `pyproject.toml` (e.g.\n"
            "  `pypdf>=6.21.4`) remain the review-time control for the first two."
        ),
        why="the exact text that survived PR #71 (F-a3d4352e): a restated floor rots "
            "silently, and this one sat a whole major behind the real pin",
    ),
    Arm(
        id="restate-a-stale-upper-bound",
        kind=MUTANT,
        description="a ceiling is restated next to the real floor, and it is the old one",
        pattern=_FLOOR_SENTENCE,
        replacement=(
            "The version floors in `pyproject.toml` (e.g.\n"
            "  `pypdf>=7.1.1,<7`) remain the review-time control for the first two."
        ),
        why="pyproject's comment failed on the bound, not the floor; both are checked",
    ),
    Arm(
        id="cite-a-bound-for-an-unbounded-dep",
        kind=MUTANT,
        description="`tzdata` is declared with no bounds, but gets a floor cited for it",
        pattern=_FLOOR_SENTENCE,
        replacement=(
            "The version floors in `pyproject.toml` (e.g.\n"
            "  `pypdf>=7.1.1`, `tzdata>=2024.1`) remain the review-time control."
        ),
        why="a dependency with no bound must be reported, not skipped (0 == 0 guard)",
    ),
    Arm(
        id="control-rewrap-the-same-sentence",
        kind=CONTROL,
        description="same citation, joined onto one line",
        pattern=_FLOOR_SENTENCE,
        replacement=(
            "The version floors in `pyproject.toml` (e.g. `pypdf>=7.1.1`) remain the "
            "review-time control for the first two."
        ),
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
        id="dependabot_uv_group",
        path=".github/dependabot.yml",
        tests=("tests/test_dependabot_uv_group.py",),
        arms=DEPENDABOT_GROUP_ARMS,
        rationale=(
            "F-ebc40b42: the uv updater failed on every run because httpx is declared "
            "twice. The exclusion is a workaround; these arms keep it honest and keep the "
            "test anchored on the reason rather than on the config"
        ),
    ),
    Target(
        id="manifest_duplicate_declarations",
        path="pyproject.toml",
        tests=("tests/test_dependabot_uv_group.py",),
        arms=MANIFEST_DUPLICATE_ARMS,
        rationale=(
            "the other half: exclude-patterns is derived from pyproject.toml's duplicate "
            "declarations, so a second duplicate turns red without anyone editing the test"
        ),
    ),
)


if __name__ == "__main__":
    raise SystemExit(main())
