"""Assert the container-image reference stays the repository's own GHCR image.

Why this exists
---------------
`docker.yml` publishes to ``ghcr.io/${{ github.repository }}`` — in this repo
that is ``ghcr.io/batai2026/batsworker``. Three live docs (maturity-roadmap,
egress-and-openshell, openworker-design-zh) once quoted a hard-coded
``ghcr.io/andrewyng/openworker:<tag>`` instead, written back when the fork still
lived upstream. Anyone following the doc pulled an image this repo does not own —
a supply-chain doc smell (docs/design/swot-2026-12.md W2).

This is the AGENTS.md §2.1 case: a manual sweep with no assertion re-grows. The
drift had already happened 4 times (same string, three files, plus the archive
worklog). So the sweep ships with a test that fails the build the moment a live
doc names a foreign GHCR owner.

Why the baseline is derived, not hard-coded
-------------------------------------------
The owner is read from `git remote get-url origin` rather than written as
"batai2026": if the repo ever moves under another owner, a hard-coded name
would start flagging the repo's *own* legitimate image references, and the check
would have to be touched to match reality instead of the other way round (the
§1.2 trap: a number copied into the guard rots).

Why archive/ is excluded
------------------------
``docs/archive/worklog-2026-10-25.md`` records what *was true on that date*;
rewriting history to match today would falsify the record. The rule is: no live
doc (outside archive/) quotes a foreign owner. Archive keeps its truth.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS = REPO_ROOT / "docs"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
DOCKER_YML = WORKFLOWS / "docker.yml"

# A ghcr reference that names a concrete owner, e.g. ghcr.io/andrewyng/openworker.
# Two capture groups: (owner, repo). The lookahead skips the workflow expression
# form (${{ github.repository }}), which is dynamic and not a concrete owner.
_OWNERED_GHCR = re.compile(r"ghcr\.io/(?!\$|\{)([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)")
# The expression form docker.yml must use: owned by the running repository.
_REPO_REF = "ghcr.io/${{ github.repository }}"


def _repo_owner_repo() -> tuple[str, str]:
    """(owner, repo) of the origin remote, e.g. ('batai2026', 'batsworker')."""

    out = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    if out.returncode != 0:
        raise AssertionError(
            "no `origin` remote to derive the ownership baseline from — "
            "`git remote get-url origin` failed"
        )
    url = out.stdout.strip()
    # Handles https://github.com/<owner>/<repo>.git and git@github.com:<owner>/<repo>.git
    m = re.search(r"[:/]([^/:]+)/([^/.]+?)(?:\.git)?$", url)
    if not m:
        raise AssertionError(f"cannot parse owner/repo out of origin URL: {url!r}")
    return m.group(1), m.group(2)


def _live_docs() -> list[Path]:
    """All docs/ .md files except those under archive/."""
    return [p for p in DOCS.rglob("*.md") if "archive" not in p.parts]


def _doc_refs(path: Path) -> list[tuple[str, str]]:
    """(owner, repo) pairs the doc quotes as ghcr.io/<owner>/<repo> refs."""
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    return [m.groups() for m in _OWNERED_GHCR.finditer(text)]


def test_no_live_doc_quotes_a_foreign_ghcr_owner() -> None:
    """Every ghcr.io/<owner>/<repo> ref in a live doc must be this repo's own."""

    owner, repo = _repo_owner_repo()
    offenders: list[tuple[Path, str]] = []
    for doc in _live_docs():
        for doc_owner, doc_repo in _doc_refs(doc):
            if (doc_owner, doc_repo) == (owner, repo):
                continue  # the repo's own image — legitimate
            # The workflow-expression form resolves to the running repo.
            offenders.append((doc, f"ghcr.io/{doc_owner}/{doc_repo}"))

    assert not offenders, (
        "Live docs reference a GHCR image this repo does not own (SWOT W2). "
        "Fix the wording to follow docker.yml's ghcr.io/${{ github.repository }} "
        "or move the record under docs/archive/:\n"
        + "\n".join(f"  {doc.relative_to(REPO_ROOT)}: {ref}" for doc, ref in offenders)
    )


def test_docker_yml_uses_the_repository_owned_expression() -> None:
    """The workflow itself must not regress to a hard-coded owner."""

    text = DOCKER_YML.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert _REPO_REF in text, (
        "docker.yml no longer pushes to ghcr.io/${{ github.repository }} — "
        "it would publish under a hard-coded owner again."
    )


def test_live_docs_exist_and_are_parsed() -> None:
    """Anti-vacuum: the scan must actually see the docs that once drifted."""

    names = {p.name for p in _live_docs()}
    assert "maturity-roadmap.md" in names
    assert "egress-and-openshell.md" in names
    assert "openworker-design-zh.md" in names
    assert not any("archive" in p.parts for p in _live_docs()), (
        "archive/ must be excluded from the live-doc scan"
    )
