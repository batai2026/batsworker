# Engineering lessons (tracked mirror of the local ledger)

`AGENTS.md` at the repo root is this team's engineering-lessons ledger: what we got
wrong, repeated, and how it is guarded now. It is **deliberately not tracked** in git — an
`/AGENTS.md` entry in the local exclude file, added at the owner's request on 2026-11-19 —
so it does not travel with the repo and cannot be reviewed in a PR.

This file is the tracked counterpart. When a lesson in `AGENTS.md` earns its place under
that file's own admission threshold — the same mistake twice, not two stages of one
incident — the part other people and CI need to see is written here, with evidence that
resolves **in this repository**: `path:line` that `git grep` can hit, or a PR / run id
that can be looked up. Numbers in prose are derived from the tree, never restated.

The entry below is the first such mirror. `AGENTS.md` §1.3 holds the longer version,
including the internal reasoning; this file holds the claims and the anchors.

---

## 1. A green run only counts if it is the run that would have failed

**2026-12-05.** `AGENTS.md` §1.3. Evidence class: **file-level** for the guards,
**lookup-only** for the CI runs (they are not in this repo).

### What happened

The `uv` Dependabot updater failed on four consecutive runs between 2026-11-30 and
2026-12-04, always with the same signature (finding `F-ebc40b42`):

```
Updating httpx from 0.28.1 to 0.29.0
Running command: pyenv exec uv lock --upgrade-package httpx==0.29.0
Handled error whilst updating httpx: dependency_file_not_resolvable
  configuration error: `project.dependencies[12]` must be pep508
  GIVEN VALUE: "httpx*"
```

`project.dependencies[12]` **is** the httpx line — it is index 12 of the 20 core
dependencies, and it is a valid declaration. The `*` is a value the uv adapter synthesised
before handing the manifest to `uv lock`. Two fixes were shipped:

| | commit | what it changed |
|---|---|---|
| PR #106 | `4536c0a` | excluded `httpx` from the `uv-minor-patch` group |
| PR #110 | `9af5e8d` | deleted the duplicate bare `"httpx"` under the `dev` extra |

The final state is correct. **What went wrong is what each intermediate green proved.**

### Lesson A: an exclusion that works can still move the failure instead of fixing it

The exclusion was correct, and it functioned exactly as documented. The proof is the group
job's own handled list on the 2026-12-04 run — `openai`, `anthropic`, `fastapi`, `pypdf`,
`boto3`, `typer`, and **no `httpx`** — plus zero `Updating httpx` lines in that job.

But excluding a dependency from a group does not stop Dependabot updating it; it moves it
into its own job. Before the exclusion there was **one** uv run per cycle. After it there
were **two**, and the second one failed:

| 2026-12-04, commit `4536c0a` | job | result |
|---|---|---|
| run `47323361434` | `uv in / for openai, anthropic, pypdf, boto3` (the group) | **success** — httpx absent |
| run `47323355430` | `uv in /.` (the split-out single update) | **failure** — same `httpx*` error |

So the day the fix landed there was a green check with the word `uv` in it, and
Dependabot was still broken. Anyone reading the group job — the one that had been red for
four days — would see it turn green and conclude the incident was over.

This is the same shape as `AGENTS.md` §1.1 and §10: **a check going green says nothing if
it is not the check that was failing.** An exclusion redistributes work between checks, so
"the failing check is now green" is the *expected* observation even when the defect is
untouched. The question to ask is never "did the red check turn green" but "did the work
that was failing complete".

### Lesson B: the same job, before and after, is the evidence — and it was available

The decisive comparison is one job, one step, one dependency:

| | `64d6dbf` (2026-12-01, run `46765128980`) | `9af5e8d` (2026-12-04, run `47389049876`) |
|---|---|---|
| job | `uv in / for openai, anthropic, pypdf, boto3` | same job |
| event | `dynamic` | `dynamic` |
| step | `Updating httpx from 0.28.1 to 0.29.0` → `uv lock --upgrade-package httpx==0.29.0` | identical |
| outcome | `Handled error whilst updating httpx`; `must be pep508`; `Skipping httpx in group`; run fails | `git commit -m "Updating httpx"`; run succeeds; PR #111 carries httpx 0.29.0 |

Same job, same step, same command, differing only in the commit. That is the controlled
comparison `AGENTS.md` §10 asks for, and it is what the finding should have waited for.

There is a second, subtler pair, and it is worth spelling out because it looks just as
good and is not. The *other* run at `9af5e8d` — `uv in /.`, run `47389038855` — is also
`success`, and it is `success` for a reason that is invisible from its own log: **it ran
zero `uv lock` commands**, because `httpx` was already in its handled list by then. That
run's `success` is indistinguishable from "succeeded because there was nothing to fix", and
it only becomes evidence once you put it next to the group job's handled list and see
*who* did the work. Read alone, it is a green tick that proves nothing — the same failure
mode as Lesson A, one level down.

So the pair in the table above is the one to trust, and the rule generalises: before
crediting a green run, find the line in it that shows the work was done. A `success` with
no `uv lock` in it is not a weak signal, it is a zero signal.

### Why a green test did not catch it

The deleted test asserted the **shape of the configuration** ("every package declared twice
is excluded"), not the **effect on the tool** ("the updater completes"). Both can be true
while the updater fails every week — and that is exactly what happened: the config
assertion was correct about a package the exclusion then moved, rather than fixed.

Worse, that file's docstring had already identified the real cause — *"httpx is the only
package declared twice"* — and then concluded "so exclude it" instead of "so delete the
duplicate". **Finding the root cause is not the same as acting on it**, and a test can be
perfectly faithful to a wrong conclusion.

### The rule

- A fix to *a tool's* behaviour is verified only by that tool's next run doing the work.
  Language correctness, config schema validity, documented semantics, and a green test
  written against them are **none of them** evidence.
- Anchor assertions on the **cause that was fixed** — here the declaration set — not on
  the configuration that explains it. A config assertion can faithfully describe a wrong
  causal story.
- When a fix **moves** work between checks rather than removing it, the old failing check
  is expected to go green. Compare the **same job**, and confirm it actually did the work.
- If the deciding run is not yet available, the finding stays `fixing`, not `fixed`, with
  the missing evidence named. This went wrong twice on this finding — once marked `fixed`
  on a config argument, once on a green run that had done nothing.

### The guards that now exist

| assertion | anchor |
|---|---|
| No package may be declared more than once across `[project]` and its extras | `tests/test_dependency_declarations.py`:117 |
| `httpx` appears in exactly one place | `tests/test_dependency_declarations.py`:121 |
| `.[dev]` still installs `httpx` through the core list, so deleting the declaration removes nothing | `tests/test_dependency_declarations.py`:134 |
| The parser found something, so an empty set cannot pass as `0 == 0` | `tests/test_dependency_declarations.py`:163 |
| Mutation target committed, including "duplicate a *different* package" and "duplicate under the other separator" | `scripts/run_mutation.py`:1112 |
| The reason is recorded where the declaration used to be | `pyproject.toml`:68 |

Mutation result, re-run on this branch: 3/3 mutants `caught`, 1 control `green`, 0 arms
never landed, 0 files un-restored (`python scripts/run_mutation.py --root . --only
dependency_declarations`).

The "duplicate a different package" arm is deliberate. Without it the assertion degrades
into "`httpx` is not in two places", which is true today for reasons unrelated to the rule;
the property worth keeping is that **no** package is in two places.

### What is still unobserved

The next scheduled Monday cycle has not run, so long-term stability is not observed. What
*is* observed is the job above completing the upgrade that used to kill the run.

### A side effect worth knowing before merging Dependabot's uv PRs

Dependabot's uv adapter rewrites version **floors** to the version it installs, not just
the lockfile. PR #111 moves the `openai` floor from `1.0` to `3.61.0` and `anthropic` from
`0.40` to `2.16.0` — a jump no dependency policy chose. These PRs therefore need human
review and must not be auto-merged.

They also go red, and the red is correct. PR #111 moves a floor that `SECURITY.md` quotes,
so `tests/test_version_floors.py` refuses the merge until that sentence moves with it — the
message names both versions and is the reason the check exists. Verified locally by
applying PR #111's floor changes to a scratch copy: 4 tests fail, the first naming the
floor it wants and the floor it found.

The versions are deliberately **not** restated here. They are the pair that was true on
2026-12-04; the check reads them from `pyproject.toml` and `SECURITY.md` at run time, and
writing them down would make this paragraph wrong the moment either moves — which is the
defect the whole section is about. A floor move and the prose that cites it are one change,
not two.
