# Engineering lessons (tracked mirror of the local ledger)

`AGENTS.md` at the repo root is this team's engineering-lessons ledger: what we got
wrong, repeated, and how it is guarded now. It is **deliberately not tracked** in git
(`.git/info/exclude`, entry `/AGENTS.md`, added at the owner's request on 2026-11-19),
so it does not travel with the repo and cannot be reviewed in a PR.

This file is the tracked counterpart. When a lesson in `AGENTS.md` earns its place under
that file's own admission threshold — the same mistake twice, not two stages of one
incident — the part that other people and CI need to see is written here, with evidence
that resolves **in this repository**: `path:line` that `git grep` can hit, or a PR / run
id that can be looked up. Numbers in prose are derived from the tree, never restated.

The entry below is the first such mirror. `AGENTS.md` §1.3 holds the longer version,
including the internal reasoning; this file holds the claims and the anchors.

---

## 1. A correct configuration does not prove the tool runs

**2026-12-05.** `AGENTS.md` §1.3. Evidence class: **file-level** for the guards,
**lookup-only** for the CI runs (they are not in this repo).

### What happened

`Dependabot Updates` failed on **every** `uv in /` run for three consecutive pushes to
`main` — commits dated 2026-11-30 (`05ae37c`), 2026-12-02 (`64d6dbf`) and 2026-12-03
(`5d8a48c`); finding `F-ebc40b42`, not a repo artefact. The practical
effect was that the repo received **no automated Python dependency PRs at all**, while
npm, cargo, docker and github-actions kept working. The reported error blamed
`project.dependencies[12]` being `"httpx*"`, but that line — `pyproject.toml:28` — is a
valid `httpx>=0.27`.

The first fix (PR #106, `4536c0a`) excluded `httpx` from the `uv-minor-patch` group,
citing GitHub's documented behaviour that excluded dependencies still get their own PR.
It shipped with a five-assertion test file, all green.

The second fix (PR #110, `9af5e8d`) deleted the duplicate bare `"httpx"` from the `dev`
extra. `httpx` was the only package declared twice in the manifest.

### The evidence that decides it

Two runs of the **same job name**, with the **same trigger event**, one commit apart.
This is the comparison `AGENTS.md` §10 demands (a `schedule`-triggered check must never be
diffed against a `push` one), and here it is satisfied rather than worked around:

| | `4536c0a` (the `exclude` fix) | `9af5e8d` (the duplicate-declaration fix) |
|---|---|---|
| run | `uv in /.`, id `47323355430` | `uv in /.`, id `47389038855` |
| event | `dynamic` | `dynamic` |
| conclusion | **failure** | **success** |
| `must be pep508` in log | 4 | **0** |
| `dependency_file_not_resolvable` | 2 | **0** |
| `Handled error whilst updating httpx` | 1 | **0** |
| `Adding dependencies as handled: (httpx)` | absent | present, **with httpx inside the group** |

Because job name, event and the surrounding workflow are held constant, the difference is
attributable to the commit. A check-colour-only reading would not have shown this: the
previous attempt's own CI was green, and the disproof only exists in the updater's log.

### Why the exclusion could not have worked

Not "it performed badly" — it is structurally unrelated. The failing run's log walks both
paths:

```
Detected existing ... exclude            <- httpx removed from the group, as configured
Updating httpx from 0.28.1 to 0.29.0     <- so it is updated as an individual dependency
Running command: uv lock --upgrade-package httpx==0.29.0
Handled error whilst updating httpx: dependency_file_not_resolvable
```

Grouped and ungrouped both end in the same `uv lock`. The exclusion changed the route,
not the destination.

### Why a green test did not catch it

The deleted test asserted the **shape of the configuration** ("every package declared
twice is excluded"), not the **effect on the tool** ("the updater completes"). Both can be
true while the tool fails every week. Notably, that file's docstring had already identified
the real cause — *"httpx is the only package declared twice"* — and then concluded "so
exclude it" instead of "so delete the duplicate". **Finding the root cause is not the same
as fixing it**, and a test can be perfectly faithful to a wrong conclusion.

This is the same failure as "string present ≠ semantics in effect", one level up: the
`exclude-patterns` key was present and correctly formed, and still could not let `httpx`
upgrade.

### The rule

- A fix to *a tool's* behaviour is verified only by that tool's next run. Language
  correctness, config schema validity, documented semantics, and a green test written
  against them are **none of them** evidence that the tool runs.
- Assertions must anchor on the **cause that was fixed** — here the declaration set in
  `pyproject.toml` — not on the configuration that explains it
  (`.github/dependabot.yml`). A config assertion can faithfully describe a wrong causal
  story.
- If the deciding run is not yet available, the finding stays `fixing`, not `fixed`, with
  the missing evidence named. This is what went wrong here first: the finding was marked
  `fixed` on the strength of a config argument, and had to be reopened.

### The guards that now exist

| assertion | anchor |
|---|---|
| No package may be declared more than once across `[project]` and extras | `tests/test_dependency_declarations.py:117` |
| `httpx` appears in exactly one place | `tests/test_dependency_declarations.py:121` |
| `.[dev]` still installs `httpx` through the core list (deleting the declaration changes nothing that gets installed) | `tests/test_dependency_declarations.py:134` |
| The parser found something, so an empty set cannot pass as `0 == 0` | `tests/test_dependency_declarations.py:163` |
| Mutation target committed, including "duplicate a *different* package" and "duplicate under the other separator" | `scripts/run_mutation.py:977` |
| No bare `httpx` in the `dev` extra, with the reason recorded in place | `pyproject.toml:59-63` |
| No `exclude-patterns` left in the uv group | `.github/dependabot.yml:90-97` (whole file: 0 matches) |

Mutation result: 3/3 mutants `caught`, 1 control `green`, 0 arms never landed, 0 files
un-restored (`python scripts/run_mutation.py --root . --only dependency_declarations`).

The "duplicate a different package" arm is deliberate. Without it the assertion degrades
into "`httpx` is not in two places", which is true today for reasons unrelated to the rule;
the property worth keeping is that **no** package is in two places.

### What is still unobserved

The next scheduled Monday cycle has not run yet, so long-term stability is not observed.
What is observed: both `uv in /` runs after `9af5e8d` succeeded and produced a real
dependency PR (#111, six updates).

That PR rewrites the `openai` floor from 1.0 to 3.61.0 — adopting the installed version as
the new floor. That is Dependabot's uv behaviour rather than anything introduced here, but
it means these PRs raise floors as a side effect and **need human review**; do not
auto-merge them.
