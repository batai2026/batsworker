# Branch protection on `main`

What gates a merge, why each check is (or is not) in the required set, and how to
change it.

**This file is the source of truth for the gate, and it is checked rather than
trusted.** `scripts/check_branch_protection.py --offline` runs on every pull request
and fails when the table below disagrees with what the workflows can actually
report; `--live` reads the remote configuration back and fails on any difference.
`scripts/apply_branch_protection.py` builds the API payload *from this file*, so
the written gate and the described gate cannot say different things.

Last verified against the remote: **2026-11-28**.

## Current configuration

Classic branch protection (there are no rulesets -- `GET /repos/.../rulesets` returns
an empty list). Every value here was read back from the API on 2026-11-28, not from
the UI.

| setting | value |
|---|---|
| required checks | **13** (listed below) |
| strict (up to date before merge) | **true** |
| enforce admins | true |
| required linear history | false |
| force pushes / deletions | false / false |
| required PR reviews | none |

Repository-level settings that are not part of the protection object, but decide
what a merge does:

```
allow_auto_merge: true
delete_branch_on_merge: false
```

`delete_branch_on_merge: false` is why a merged branch lingers and has to be
removed by hand. `scripts/check_stale_branches.py` exists to make that removal
safe; the setting is recorded here so that turning it on is a visible edit rather
than a quiet improvement.

### The 13 required checks

| check | job time | on push | what it protects |
|---|---|---|---|
| `lint` | 0m09s | runs | ruff over `coworker tests scripts` |
| `typecheck` | 0m58s | runs | mypy ratchet (`tools/typecheck.py`) |
| `gate-stub` | 0m33s | runs | eval baseline (deterministic stub case) |
| `new-vulnerabilities / osv-scan` | 0m29s | replacement: `push-delta` | dependency delta — fails only on vulns the PR *adds* |
| `suppression-register` | 0m05s | runs | dead/stale `osv-scanner.toml` exemptions + expiry register drift |
| `gui-unit` | 0m32s | runs | vitest |
| `gui-unit-windows` | 1m25s | runs | vitest on Windows |
| `docker-image` | 1m01s | runs | image builds + isolation self-check |
| `rust` | 1m44s | runs | `cargo` build/test with `--locked` |
| `gui-e2e` | 4m10s | runs | Playwright |
| `pytest (3.15)` | 4m17s | runs | test suite on the shipped interpreter |
| `pytest (3.12)` | 5m14s | runs | test suite on the floor interpreter |
| `pytest-windows` | 12m50s | runs | test suite on Windows |

Wall clock is set by `pytest-windows` at ~13 min; every other job finishes inside
~5.5 min in parallel.

## Why these and not others

### Checks that must NOT be required

`push-delta`, `code-scanning` and `full-backlog` are in
`.github/workflows/dependency-audit.yml` but guarded by
`if: github.event_name == 'push'` / `== 'schedule'`. **A required check that never
reports on a pull request leaves the PR permanently pending** and blocks every
merge forever. They stay advisory on PRs by design. `push-delta` is the one of the
three that matters for a commit landing on `main`: it reports there, and the `on push`
column below is what keeps that claim honest. It is not required, so what it does on
a push is *report* (see "What covers a push to `main`" for what that does and does
not mean).

`suppression-register` sits in the same workflow but is guarded the other way —
`if: github.event_name != 'schedule'` — so it does report on pull requests, and is
therefore required. Its guard excludes only the scheduled cron, where the full backlog
scan already evaluates the same file.

`release-pointer` is the third guard shape: `if: github.event_name == 'schedule' ||
github.event_name == 'workflow_dispatch'`, added 2026-12-02. It reads *remote* state —
which release `github.com/<repo>/releases/latest` resolves to and what the served
`latest.json` says — none of which a pull request can change, so requiring it would
leave every PR pending forever. It is the only check that can catch the failure it
exists for: on 2026-12-02 v1.0.7 was published (draft false, prerelease false, all 14
assets present) while `/releases/latest` still served v1.0.5, because the
"Set as the latest release" box was left unchecked when the draft was published by
hand. Every installed 1.0.5 client was then correctly told it was up to date. No
build-time gate can see that — it is created after the build, by a human click.

### What covers a push to `main`

The `on push` column is not decoration. A required check that cannot run on a push
gives no signal at all for whatever lands on `main` — it only sees the PR. So each
row says either that the check itself reports on a push (`runs`) or which job stands
in for it (`replacement: <job id>`).

Exactly one required check cannot report on a push: `new-vulnerabilities / osv-scan`
is guarded `if: github.event_name == 'pull_request'` (`dependency-audit.yml:132`),
so it produces nothing when a commit lands on `main`. `push-delta` is what covers
that push: it scans the base tree and the pushed tree with the same scanner and the
same OSV data, and fails only on findings the push introduced
(`dependency-audit.yml:213–282`). It is deliberately *not* required — it never
reports on a PR, and requiring it would block every merge.

Both halves of that sentence used to be believed rather than checked. `--offline`
now derives push reachability from the same YAML it uses for the PR question: a
table that says `runs` for a check whose job is guarded off push fails, a
`replacement:` naming a job that does not exist fails, a replacement that itself
does not run on push fails, and a check with no `on push` cell at all fails.

Note what this does **not** claim: coverage of a push means the job runs and reports,
not that it blocks a direct push to `main`. Enforcing that is branch protection's
job — and with `enforce_admins: true` and `required_pull_request_reviews: null`,
an admin *can* still push to `main` directly, in which case `push-delta` reports
but blocks nothing.

`docker` and `Release` workflows trigger on `push` / tags only — nothing to
require on a PR.

This is not a rule to apply by hand: `--offline` derives it from the workflow YAML
in both directions. A job that can report on a PR but is not in the table fails the
check (a real gate left unenforced); a name in the table that no job produces fails
it too (a gate that never arrives, i.e. every PR pending forever).

### `required_linear_history` stays false

The repository setting `allow_squash_merge` is true and every merge since
2026-11-27 has been a squash (`(#74)` through `(#81)`), but linear history is a
different switch: it forbids *merge commits*, and `git log --merges` still carries
them from before that date (e.g. `d07710d`, `be1f7bb`). Leaving it false keeps the
history readable as it is; turning it on is a separate decision about how merges
should look, not a fix.

### `strict: true` — turned back on 2026-11-29

**This was `true` until 2026-11-18 or later, silently became `false`, and was turned
back on 2026-11-29.** The archived snapshot of the live configuration taken on
2026-11-18 recorded `strict: true` alongside these same 13 checks. Nothing recorded
when it changed or why, and nothing failed when it did -- which is the whole reason
this file is now checked against the remote instead of being believed (`F-5d6640f8`).

What the setting means: without it, the checks that pass are `this PR in isolation`,
not `main + this PR`. Two PRs that are each green could therefore merge into a broken
`main`, and neither PR's checks would have noticed. That is a real gap, not a
theoretical one.

The cost is real and is the reason it was off: with `strict: true`, merging one PR
marks every other open PR out of date, and each needs *Update branch* plus a ~13 min
re-run (wall clock is `pytest-windows`). It was turned on at a moment when the open PR
count was **zero**, so that cost was nothing to pay. A repo carrying several
long-lived PRs may reasonably decide otherwise -- that is a scheduling decision, and
it should be made by editing this row, not by flipping the switch in the UI where
nobody records it.

`--live` in `.github/workflows/dependency-audit.yml` is deliberately **not** run in
CI (the audit workflow has no admin token), so this row is checked by the offline half
only on every PR; `--live` is a local/audit-time check. The failure mode that
motivated all of this -- a setting drifting away with no signal -- is therefore
narrowed, not eliminated: it is still caught by whoever runs `--live`, plus the
observation that merge commits and stale-branch behaviour change visibly.

## How the gate was proven armed

Configuration read back through the API only proves what was *written*. To prove
it *bites*, a throwaway branch (`test/gate-canary`, PR #46) was pushed with one
deliberate `ruff` F401 violation:

```
mergeable_state: blocked
PUT /pulls/46/merge -> HTTP 405
{"message": "2 of 12 required status checks have not succeeded: 1 failing."}
```

The PR was then closed without merging and the branch deleted. The `2 of 12`
is `lint` failing plus `pytest-windows` still in progress at that moment — which
is also the reason a *pending* required check blocks: GitHub waits.

(The `12` in the quoted response is the required-check count *at the time of that
canary*; the set has since grown to 13 with `suppression-register`. The API message
is quoted verbatim rather than rewritten, so it is not a typo.)

## Changing this configuration

Edit the table and this file's `allow_auto_merge` / `delete_branch_on_merge` block,
then:

```
python scripts/check_branch_protection.py --offline   # doc vs workflows, no token
python scripts/check_branch_protection.py --live      # doc vs remote, needs a token
python scripts/apply_branch_protection.py             # dry run: what would change
python scripts/apply_branch_protection.py --apply --repo-flags
```

`apply_branch_protection.py` sends a **full-object `PUT`**: any field omitted is
reset to its default, so it restates every setting the document declares and
refuses to run if one is missing. It reads the remote back afterwards and exits
non-zero unless the result matches the document, because a `200` from the `PUT`
says only that the request was accepted.

`--repo-flags` is separate on purpose: `allow_auto_merge` and
`delete_branch_on_merge` are repository settings, not part of the protection
object, and live behind a different endpoint (`PATCH /repos/{owner}/{repo}`).

Check names must match the **job** name exactly, including any matrix expansion:

- `pytest (3.12)` — the matrix value is part of the context string
- `new-vulnerabilities / osv-scan` — the `/ osv-scan` comes from the reusable
  workflow called by the `new-vulnerabilities` job, and cannot be derived from
  this repo's YAML, which is why `--offline` accepts any documented name under the
  caller's prefix and `--live` is what pins the exact string
- `gate-stub` — the job id, since `eval.yml` sets no `name:` on it

A typo does not error; it silently makes a check that never reports, which blocks
every merge. `--offline` catches the "no job produces this name" half without a
token, and `--live` catches the rest.
