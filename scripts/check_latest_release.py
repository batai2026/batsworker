#!/usr/bin/env python
"""Assert that the shipped updater actually points at the newest release.

WHY THIS EXISTS
The release workflow publishes a *draft* and says "review, then publish by hand"
(.github/workflows/release.yml:8-9). Publishing by hand goes through a dialog
with a "Set as the latest release" checkbox, and on 2026-12-02 that box was left
unchecked for v1.0.7. The result is invisible in every direction:

  * the release page renders normally, with all 14 assets and a correct body;
  * `draft` is false and `prerelease` is false, so nothing looks wrong;
  * `softprops/action-gh-release` ran before the release was published, so the
    `make_latest` input it can carry was never applied either;
  * but `github.com/<repo>/releases/latest` still resolved to v1.0.5, and the
    updater manifest served to installed clients still said `"version": "1.0.5"`.

Every user who already had 1.0.5 installed kept being offered 1.0.5 -- a failed
upgrade with no red build, no failed check and no error anywhere. That is the
same shape as AGENTS.md section 8: a declaration that is only ever checked at
runtime, silently.

WHAT THIS CHECKS
Given the newest non-draft, non-prerelease release, assert that the endpoint the
app polls (`/releases/latest`) resolves to that same tag, and that the manifest
it serves carries that same version. The manifest's per-platform URLs must also
name assets that exist in that release. All three are things the client depends
on; any one drifting breaks upgrades.

Exit 0 when the pointer and the manifest agree. Exit 1 when they do not -- the
message names the release that should be latest and the PATCH that fixes it.
Exit 2 when the check could not be *completed*: no token, the API unreachable,
or the pointer is right but the served manifest could not be read (e.g. a CDN
timeout). Exit 2 must never be reported as a pointer defect -- on 2026-12-02 an
early version did exactly that, printing "set v1.0.7 as latest" while
`/releases/latest` already was v1.0.7. "I could not look" and "it is wrong" are
different answers, and only one of them has a fix command.

Usage:
    python scripts/check_latest_release.py
    python scripts/check_latest_release.py --repo owner/name
    python scripts/check_latest_release.py --dry-run   # print, never exit 1

This is meant to run on a schedule (release events finish long before a human
presses Publish), not as a PR gate: it reaches the network and depends on remote
state, so it can never be a required check.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"


def _token() -> str | None:
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok:
        return tok
    # Local use: reuse the credential helper git already has configured.
    try:
        r = subprocess.run(["git", "credential", "fill"],
                           input="protocol=https\nhost=github.com\n\n",
                           capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in r.stdout.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1]
    return None


def _get(url: str, token: str | None, *, raw: bool = False, attempts: int = 4):
    headers = {"Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": "openworker-latest-check"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    last: Exception | None = None
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=60) as resp:
                body = resp.read()
                return body if raw else json.loads(body)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise
            last = exc
        except Exception as exc:  # noqa: BLE001 - transport level
            last = exc
        if i + 1 < attempts:
            import time
            time.sleep(2 * (i + 1))
    raise last  # type: ignore[misc]


def newest_eligible(releases: list[dict]) -> dict | None:
    """The release GitHub *should* consider latest: newest non-draft, non-pre.

    Ordering by `created_at` is not a guess. The REST docs define it:

        "The latest release is the most recent non-prerelease, non-draft
         release, sorted by the `created_at` attribute. The `created_at`
         attribute is the date of the commit used for the release, and not
         the date when the release was drafted or published."

        -- github/docs, src/rest/data/fpt-2022-11-28/releases.json,
           description of GET /repos/{owner}/{repo}/releases/latest

    The parenthetical matters: in this repo a release is drafted when the tag
    is cut and published hours or weeks later, so `created_at` and
    `published_at` are far apart. Sorting by `published_at` gives the same
    answer on today's healthy repo, which is exactly why it would be a
    silent bug rather than a caught one.
    """
    live = [r for r in releases if not r.get("draft") and not r.get("prerelease")]
    if not live:
        return None
    live.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return live[0]


def evaluate(releases: list[dict], latest: dict | None,
             manifest: dict | None,
             manifest_error: str = "") -> tuple[dict | None, list[str], list[str]]:
    """Pure comparison: which release should be latest, and what is wrong.

    Kept free of network and I/O so a test can drive it with the exact broken
    shapes we have seen -- including "v1.0.7 published but /latest still v1.0.5".

    Returns ``(want, problems, unverified)``. The split matters more than it
    looks: ``problems`` are defects that deserve exit 1 and a fix command;
    ``unverified`` is "I could not look". Folding the second into the first is
    how a CDN timeout turns into "set v1.0.7 as latest" -- advice that is
    wrong, because the pointer was already correct. That happened on
    2026-12-02 while testing this script (AGENTS.md 10: a diagnostic unable to
    tell two failures apart is the same defect as a test unable to).
    """
    want = newest_eligible(releases)
    if want is None:
        return None, [], []

    problems: list[str] = []
    unverified: list[str] = []
    got = (latest or {}).get("tag_name")

    if got != want["tag_name"]:
        problems.append(
            f"/releases/latest resolves to {got}, but the newest published "
            f"release is {want['tag_name']} (id {want['id']}, "
            f"created {want['created_at']}). Installed clients are being offered "
            f"{got} and will not upgrade.")

    if manifest is None:
        # A 404 is the asset itself being gone -- a defect. Anything else
        # (DNS, timeout, TLS, CDN) means we learnt nothing, and concluding
        # "the pointer is wrong" from that is how the wrong fix gets applied.
        detail = f": {manifest_error}" if manifest_error else ""
        unverified.append(f"cannot read the served latest.json{detail}")
    else:
        expected = want["tag_name"].lstrip("v")
        if manifest.get("version") != expected:
            problems.append(
                f"served latest.json says version {manifest.get('version')!r}, "
                f"expected {expected!r}")
        have = {a.get("name") for a in want.get("assets", [])}
        for plat, info in sorted((manifest.get("platforms") or {}).items()):
            fname = str((info or {}).get("url", "")).rsplit("/", 1)[-1]
            if fname not in have:
                problems.append(
                    f"manifest platform {plat!r} points at {fname!r}, which is "
                    f"not an asset of {want['tag_name']}")

    return want, problems, unverified


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY",
                                                     "batai2026/batsworker"))
    ap.add_argument("--dry-run", action="store_true",
                    help="report drift but exit 0 (for local spinning)")
    args = ap.parse_args(argv)

    token = _token()
    try:
        releases = _get(f"{API}/repos/{args.repo}/releases?per_page=100", token)
        latest = _get(f"{API}/repos/{args.repo}/releases/latest", token)
    except urllib.error.HTTPError as exc:
        print(f"::error::cannot read releases for {args.repo}: HTTP {exc.code}")
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"::error::cannot reach GitHub API: {type(exc).__name__}: {exc}")
        return 2

    # The manifest is what clients actually download; fetch it the same way.
    # Distinguish "the asset is 404" (a real defect) from "the network refused"
    # (no information). Conflating them produced a confidently wrong fix
    # command on 2026-12-02 -- the pointer was already v1.0.7.
    man = None
    manifest_error = ""
    try:
        man = json.loads(_get(
            f"https://github.com/{args.repo}/releases/latest/download/latest.json",
            None, raw=True, attempts=3))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            print("::error::the served latest.json is 404 for the release "
                  "/releases/latest resolves to")
        else:
            manifest_error = f"HTTP {exc.code}"
        man = None
    except Exception as exc:  # noqa: BLE001 - transport level
        manifest_error = f"{type(exc).__name__}: {exc}"
        man = None

    want, problems, unverified = evaluate(releases, latest, man, manifest_error)

    if want is None:
        print("no published (non-draft, non-prerelease) release found")
        return 0  # nothing to point at yet

    for p in problems:
        print(f"::error::{p}")
    for u in unverified:
        print(f"::warning::{u}")

    if problems:
        print()
        print(f"fix: make {want['tag_name']} the latest release --")
        print("  curl -X PATCH -H 'Authorization: Bearer $GITHUB_TOKEN' \\")
        print(f"    {API}/repos/{args.repo}/releases/{want['id']} \\")
        print("    -d '{\"make_latest\":\"true\"}'")
        print()
        print("prevention: ensure-latest-release.yml backstops the checkbox --")
        print("it PATCHes make_latest=true on release published, so the pointer")
        print("is a workflow step, not a dialog the human must remember.")
        return 0 if args.dry_run else 1

    pointer = f"/releases/latest -> {want['tag_name']}"
    if unverified:
        # The pointer agrees, but the manifest could not be read, so the
        # client-visible half of the question is unanswered. Exit 2 means
        # "degraded", not "broken" -- see the docstring.
        print(f"ok: {pointer}; manifest NOT verified ({unverified[0]})")
        return 0 if args.dry_run else 2

    plat = len((man or {}).get("platforms") or {})
    print(f"ok: {pointer}; latest.json version {(man or {}).get('version')}; "
          f"{plat} platform(s) all present")
    return 0


if __name__ == "__main__":
    sys.exit(main())
