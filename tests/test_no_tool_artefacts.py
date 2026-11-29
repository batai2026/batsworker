"""No editor/tool debris in tracked text.

Why this exists
---------------
Three times in one sitting, an edit landed text that was never part of the
document: a fragment like

    new" string="true">

in front of a real line. Twice it hit a table row (CONTRIBUTING.md's CI table,
then a paragraph in SECURITY.md) and once an assessment doc. Only the first
was caught, and only because a test happened to assert on the table's shape --
the other two shipped into a commit.

That is AGENTS.md section 10 in its purest form: the guard that existed tested
"is the gate-stub command correct", not "is this file still a document". A
check that only looks at one file cannot see the same corruption one file over.

What it checks
--------------
Every tracked text file, for two signatures that have no legitimate role in
prose, code, or config in this repo:

* ``string="true"`` / ``string="false"`` -- a JSON/XML attribute that leaked
  out of an editing tool's payload. A fragment *quoted in backticks* is exempt:
  that is a document talking about the debris, which is the point of this file,
  not an instance of it.
* a line beginning with ``new"`` -- the leading half of that same payload.

Scope is deliberately whole-repo rather than per-file: the failure migrates
between files, so a per-file guard re-learns it each time.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

# Text files worth scanning. Binary formats and vendor trees are not documents.
SUFFIXES = {
    ".md", ".markdown", ".py", ".toml", ".cfg", ".ini", ".json", ".yml", ".yaml",
    ".txt", ".rst", ".sh", ".ps1", ".html", ".css", ".ts", ".tsx", ".js",
    ".rs", ".lock",
}

ATTRIBUTE = re.compile(r'string="(?:true|false)"')
TRUNCATED_AT_EOL_START = re.compile(r'^new"')
BACKTICK_SPAN = re.compile(r"`[^`]*`")


def _quoted_for_discussion(line: str, pos: int) -> bool:
    """Is the match at ``pos`` inside a `backticked span`?

    Prose that explains the failure (the docstrings in this repo do) names the
    fragment in backticks. That is a mention, not an emission, and firing on it
    would get the guard deleted rather than trusted.
    """
    return any(m.start() < pos < m.end() for m in BACKTICK_SPAN.finditer(line))


def _tracked_files() -> list[Path]:
    """Tracked files only -- an untracked scratch file is not shipped prose."""
    proc = subprocess.run(["git", "ls-files", "-z"], cwd=REPO_ROOT,
                          capture_output=True)
    if proc.returncode != 0:
        pytest.skip("git unavailable; cannot enumerate tracked files")
    names = proc.stdout.decode("utf-8", "replace").split("\0")
    return [REPO_ROOT / n for n in names if n]


def _rel(path: Path) -> str:
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.name


def _offences(paths: list[Path]) -> list[str]:
    """Every debris hit in ``paths``, as ``file:line: why -> excerpt``."""
    found: list[str] = []
    me = Path(__file__).resolve()
    for path in paths:
        if path.suffix.lower() not in SUFFIXES:
            continue
        try:
            if path.resolve() == me:      # this file quotes what it hunts
                continue
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for match in ATTRIBUTE.finditer(line):
                if _quoted_for_discussion(line, match.start()):
                    continue              # a mention, not an emission
                found.append(
                    f"{_rel(path)}:{lineno}: an editing-tool payload fragment "
                    f'(`string="true"`) -> {line.strip()[:90]!r}')
                break
            if not _quoted_for_discussion(line, 0) and \
                    TRUNCATED_AT_EOL_START.search(line):
                found.append(
                    f"{_rel(path)}:{lineno}: a truncated editing-tool payload at "
                    f"the start of a line -> {line.strip()[:90]!r}")
    return found


def test_no_editing_tool_debris_in_tracked_text():
    offences = _offences(_tracked_files())
    assert not offences, (
        "tracked text contains editing-tool debris, which renders as broken "
        "prose and silently drops table rows:\n  " + "\n  ".join(offences))


def test_the_scanner_finds_the_fragment_that_shipped_twice(tmp_path):
    """Reverse verification (AGENTS.md section 10).

    The check above passes on a clean tree, which proves nothing by itself.
    Feed the scanner the exact corruption that reached a commit twice and
    assert it is reported -- otherwise "no offences" is indistinguishable from
    "looked at nothing".
    """
    bad = tmp_path / "bad.md"
    bad.write_text("a paragraph that is fine\n"
                   'new" string="true">> a second paragraph\n',
                   encoding="utf-8")
    offences = _offences([bad])
    assert len(offences) == 2, f"expected both signatures, got {offences}"
    assert any('string="true"' in o for o in offences)
    assert any("truncated" in o for o in offences)


def test_a_backticked_mention_is_not_an_offence(tmp_path):
    """The guard must not fire on documentation *about* the debris.

    Without this, the first true positive (a note explaining the failure) is
    indistinguishable from a false one, and the guard gets deleted instead of
    trusted.
    """
    ok = tmp_path / "ok.md"
    ok.write_text('a malformed edit once wrote `new" string="true">` in front\n',
                  encoding="utf-8")
    assert _offences([ok]) == []
