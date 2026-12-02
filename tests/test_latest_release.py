"""Tests for scripts/check_latest_release.py.

The defect these pin: on 2026-12-02 v1.0.7 was published (draft=false,
prerelease=false) but `releases/latest` still resolved to v1.0.5, so every
installed client kept being offered 1.0.5. Nothing went red anywhere -- the
release page looked correct and all 14 assets were present.

`test_published_but_pointer_stuck` is the regression test for exactly that
shape. Per AGENTS.md section 10 it must fail on the unfixed behaviour; run
`--run-xfail-regression` style verification by mutating `evaluate` to return
no problems and confirming the suite goes red (recorded in the PR body).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.check_latest_release import evaluate, newest_eligible  # noqa: E402

ASSETS = [
    {"name": "OpenWorker-windows-setup.exe"},
    {"name": "OpenWorker-windows-setup.exe.sig"},
    {"name": "OpenWorker-macos-arm64.app.tar.gz"},
    {"name": "OpenWorker-macos-arm64.app.tar.gz.sig"},
]


def rel(tag: str, created: str, *, draft: bool = False,
        prerelease: bool = False, assets: list[dict] | None = None,
        published: str | None = None) -> dict:
    return {
        "id": abs(hash(tag)) % 10_000_000,
        "tag_name": tag,
        "created_at": created,
        "published_at": published if published is not None else created,
        "draft": draft,
        "prerelease": prerelease,
        "assets": assets if assets is not None else ASSETS,
    }


def manifest(version: str) -> dict:
    return {
        "version": version,
        "platforms": {
            "windows-x86_64": {
                "url": "https://example/OpenWorker-windows-setup.exe",
            },
            "darwin-aarch64": {
                "url": "https://example/OpenWorker-macos-arm64.app.tar.gz",
            },
        },
    }


HEALTHY = [
    rel("v1.0.5", "2026-11-09T14:27:24Z"),
    rel("v1.0.7", "2026-12-01T10:27:32Z"),
]


def test_healthy_repository_has_no_problems():
    want, problems, unverified = evaluate(
        HEALTHY, {"tag_name": "v1.0.7"}, manifest("1.0.7"))
    assert want["tag_name"] == "v1.0.7"
    assert problems == []
    assert unverified == []


def test_published_but_pointer_stuck():
    """The 2026-12-02 defect: newest release published, /latest not moved."""
    want, problems, _ = evaluate(
        HEALTHY, {"tag_name": "v1.0.5"}, manifest("1.0.5"))
    assert want["tag_name"] == "v1.0.7"
    joined = " ".join(problems)
    assert "/releases/latest resolves to v1.0.5" in joined
    assert "v1.0.7" in joined
    # And the manifest drift is reported too, not masked by the first problem.
    assert any("latest.json" in p and "1.0.5" in p for p in problems)


def test_prerelease_is_never_expected_latest():
    """A newer prerelease must not be treated as what /latest should serve."""
    rels = [
        rel("v1.0.5", "2026-11-09T00:00:00Z"),
        rel("v1.0.8-rc1", "2026-12-03T00:00:00Z", prerelease=True),
    ]
    want = newest_eligible(rels)
    assert want["tag_name"] == "v1.0.5"


def test_draft_is_never_expected_latest():
    rels = [
        rel("v1.0.5", "2026-11-09T00:00:00Z"),
        rel("v1.0.7", "2026-12-01T00:00:00Z", draft=True),
    ]
    want = newest_eligible(rels)
    assert want["tag_name"] == "v1.0.5"


def test_no_published_releases_is_not_an_error():
    rels = [rel("v1.0.7", "2026-12-01T00:00:00Z", draft=True)]
    want, problems, unverified = evaluate(rels, None, manifest("1.0.7"))
    assert want is None
    assert problems == []
    assert unverified == []


def test_manifest_points_at_a_missing_asset():
    rels = [
        rel("v1.0.5", "2026-11-09T00:00:00Z"),
        rel("v1.0.7", "2026-12-01T00:00:00Z",
            assets=[{"name": "OpenWorker-windows-setup.exe"}]),
    ]
    man = manifest("1.0.7")
    want, problems, _ = evaluate(rels, {"tag_name": "v1.0.7"}, man)
    assert want["tag_name"] == "v1.0.7"
    assert any("darwin-aarch64" in p and "not an asset" in p for p in problems)


def test_unreadable_manifest_is_not_a_pointer_problem():
    """Regression for the bug this script had on its first live run.

    A CDN/DNS timeout while fetching latest.json was reported as a pointer
    defect, and main() then printed "fix: make v1.0.7 the latest release" --
    while /releases/latest already *was* v1.0.7. "I could not look" and "it is
    wrong" must stay distinguishable, or the check manufactures a wrong fix.
    """
    want, problems, unverified = evaluate(
        HEALTHY, {"tag_name": "v1.0.7"}, None, "URLError: timed out")
    assert want["tag_name"] == "v1.0.7"
    assert problems == []                      # pointer is fine; do not say otherwise
    assert len(unverified) == 1                # but say the check was degraded
    assert "latest.json" in unverified[0]
    assert "timed out" in unverified[0]        # carry the reason, not just a shrug


def test_pointer_drift_and_unreadable_manifest_are_both_reported():
    """They are different faults; reporting one must not hide the other."""
    want, problems, unverified = evaluate(
        HEALTHY, {"tag_name": "v1.0.5"}, None, "HTTP 503")
    assert want["tag_name"] == "v1.0.7"
    assert any("/releases/latest resolves to v1.0.5" in p for p in problems)
    assert any("latest.json" in u for u in unverified)


def test_newest_eligible_orders_by_created_at_not_tag():
    """v1.0.10 must beat v1.0.9 by date, not by string comparison."""
    rels = [
        rel("v1.0.9", "2026-12-02T00:00:00Z"),
        rel("v1.0.10", "2026-12-01T00:00:00Z"),
    ]
    assert newest_eligible(rels)["tag_name"] == "v1.0.9"


def test_newest_eligible_orders_by_created_at_not_published_at():
    """Pin the API's actual rule, which no real repo state currently exercises.

    GitHub's definition: "the most recent non-prerelease, non-draft release,
    sorted by the `created_at` attribute ... the date of the commit used for
    the release, and not the date when the release was drafted or published."

    On this repository both keys order identically today (v1.0.7 wins either
    way), so switching the key to `published_at` would pass every other test
    here and only disagree with GitHub after a backfilled or long-drafted
    release. That is a check with no discriminating power, so the two keys are
    made to disagree on purpose:

      v1.0.9  committed later  -> created_at newer   -> GitHub's answer
      v1.0.8  published later  -> published_at newer -> the wrong answer
    """
    rels = [
        rel("v1.0.8", "2026-11-09T00:00:00Z", published="2026-12-02T00:00:00Z"),
        rel("v1.0.9", "2026-12-01T00:00:00Z", published="2026-11-09T00:00:00Z"),
    ]
    assert newest_eligible(rels)["tag_name"] == "v1.0.9"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
