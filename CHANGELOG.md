# Changelog

All notable changes to OpenWorker are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Two naming notes before anything else:

- The product is **OpenWorker**, the repository is `batai2026/batsworker`, and the
  Python distribution is `coworker`. A release bumps all three in lockstep.
- Entries are grouped by the release that **first contains** a change. The 1.0.x line
  was developed on several parallel branches, so a commit's date is not a reliable
  guide to which installer carries it; the grouping here was checked against the
  release tags, not against commit order.

History before 1.0.0 is not reconstructed here. The project was developed inside the
upstream `aisuite` / `andrewyng/openworker` repositories, and inventing a narrative
from commit subjects would be worse than saying so. The `baseline-20261104` tag marks
where this fork's own release line starts.

## [1.0.9] — 2026-12-29

### Added

- **Multi-agent subagents P0–P2 landed** (`5530530`): the runtime, external
  jobs, dynamic teams and custom roles that make OpenWorker a team of agents
  instead of one.
- **Knowledge-work builtin roles** — researcher, writer, analyst — alongside
  the existing coding roles (`03bb23b`).
- **First-class team pipelines** (`0dab71c`): staged work items chained on the
  review gate; **bids + votes** record an opinion, a GUI pipeline view, and
  cross-team convergence (`c90e124`).
- **Sub-agent provenance and token usage flow back to the parent session**
  (`397e21e`); the GUI gained the board detail race fix, team staffing UI,
  subagent admin surface and run cancel (`9754ffa`).
- **Usage metering P1/P2**: session totals restore, `subagent_tokens` folded
  into GUI session totals, compaction before/after snapshots, and a
  cross-session usage panel (`f81157a`).
- **Interactive ceilings for sessions and days + read-only budget bars** in the
  usage popover (`f46f64f`); the usage meter shows the auto-compaction
  threshold, status colour and distance-to-compaction (`2b2d012`).
- **Media & voice**: `view_image` vision tool surface (`974a862`), video
  understanding via ffprobe/ffmpeg frames + offline transcription backend
  (`3a34f98`), and voice + media capabilities with a transcriber role in the
  catalog (`c59a1b2`).
- **Personas**: catalog install auto-trusts the entry key and
  `TrustedKeyStore.add` accepts inline key text (`8ed5fd8`); public key pinned
  in the GUI install with auto-refreshed git-clone cache (`a83e374`);
  subagent_roles templates carried through install snapshot and export zip
  (`cf7d40f`).
- **Token-usage meter enhancement plan** in `docs/design` (`00abe01`).

### Fixed

- **`test_token_usage.py` assertion caught up with the `subagent_tokens`
  payload** — the event usage always carries the field (0 when no sub-agents
  ran); the persisted message still omits it when 0 so older payloads stay
  byte-stable.

## [1.0.8] — 2026-12-13

### Security

- **The Rust side moved off two more advisory ranges.** `serde_json` 1.0.154 →
  1.0.157 in `surfaces/gui/src-tauri/Cargo.lock` closes RUSTSEC-2026-0649 and
  RUSTSEC-2026-0650 (`c877423`, #124). The lockfile diff is a version-only bump; no
  source change was needed.
- **The `glib` + `proc-macro-error` suppressions retired** with the `tauri 2.13`
  upgrade, and `glob` + `unzipper` accepted as no-legal-upgrade (F-9e551e7d,
  F-82406f86, #125; `d876cd7`, #123). Both moves are recorded in
  `docs/dependency-risk-register.md` with owners and decision points.

### Added

- **A vitest coverage gate, finally.** `npm test` now runs
  `vitest run --coverage` with floors measured from the real baseline (lines 30,
  statements 28, functions 20, branches 20 — every floor 2–5pt under the
  measured values, so a healthy suite does not flake). The guard was
  reverse-validated three ways: threshold loosened → 2 guard tests fail;
  the coverage section deleted → 3 fail; restore verified byte-identical
  (`4c218f8`). W5 in the 2026-12 SWOT is closed.
- **A keyboard shortcut for the right rail** — ⌘⇧B / Ctrl+Shift+B
  (`b244a69`, `82a910b`, #116).
- **The `uiPrefsStore` zustand slice**, completing the store migration 4/4, with the
  prefs UI reading it through the new selector (`f36874c`).
- **Real-CLI verification of OpenShell**, recorded 2026-12-12 (SWOT O2
  close-out; `390f716`). The lesson-ledger and SWOT re-assessments are in too
  (`d9668bb`, `f24b782`).

### Changed

- **React 19 landed.** `react` + `react-dom` → 19.3.1, together (they must
  move in lockstep; #96), and the JSX namespace usage migrated so the two
  typecheck (`5ffb52e`, `a881535`). This had been held back since the SWOT 2026-11
  analysis as the single biggest front-end risk; the migration is green on both
  vitest and the full suite.
- **`pytest-asyncio` fixture-loop deprecation warning silenced** by pinning
  `asyncio_default_fixture_loop_scope=function` (`45a6203`).
- **Six `uv` version floors raised** and the citations that rotted with them fixed
  (F-d9845d22, #122); the `httpx` floor capped at what the graph can actually
  satisfy (F-e017f4ff, #117). The two `httpx` Dependabot fixes (#106, #110)
  landed in this range too, and `scripts/check_dependency_declarations.py` now
  refuses a duplicate declaration across core and extras.
- **Dependency-bump groups**: `npm-minor-patch` → 7 packages (`8876fa0`),
  the `actions` group → 2 workflow updates (`f4cd05b`), and `sha2` in `/stt`
  → 0.11.3 (cargo-minor-patch; `8a0400e`).
- Dependabot `uv` updater was broken for this repo (every run failed
  `dependency_file_not_resolvable`) because `httpx` was declared in `dev` extras
  and in the core dependencies. Dropping the duplicate declaration — not
  excluding it from the group — fixed the updater; the fix is asserted in
  `tests/test_dependency_declarations.py` (F-ebc40b42, #106/#110).

### Fixed

- **A malformed inbox response no longer crashes the shell** (`3fe891b`, #113;
  F-02cf80e5): the response parser now treats a `null` payload as "no inbox"
  rather than dereferencing it. The security toolchain's dry-run probe landed in
  the same window (`670c034`, #115).
- **Cited version floors are checked, not trusted** (F-a3d4352e, #105) and the
  dependency-audit coverage note is asserted against the tree (F-ae857453, #104);
  the release updater pointer became a checked thing (F-5b1b0b72, `ed8c3bf`).
- **The 82% coverage threshold is guarded from silent deletion or loosening** —
  `tests/test_coverage_gate.py` (`7e26403`, mirror of the W5 vitest gate).
- **Suppressed advisories now carry an owner and a decision point**; a suppressed
  row with no owner fails every pytest run (`scripts/run_mutation.py`'s
  `suppression_owners` target, `dea4da1`, `819f7ea`; ST1 in the 2026-12 SWOT).
- The GHCR image-ref drift in the roadmap was fixed (`958d3ea`), and the changelog
  citer re-derivation recorded for the lessons ledger (#112, #114).

## [1.0.7] — 2026-12-01

### Security

- **Rust TLS stack moved off two advisory ranges.** `url` 2.5.9 and `cookie` 0.18.3 in
  `surfaces/gui/src-tauri/Cargo.lock` close RUSTSEC-2026-0592 and RUSTSEC-2026-0594
  (`ee9b324`, #74). The lockfile diff is 7 lines; no source change was needed.
- **`pypdf` floored at 7.1.1** (`<8`), up from the 6.21.4 floor, closing the
  malformed-PDF denial-of-service cluster carried over from 1.0.5 (`2507983`, #71).

### Added

- **A cold Rust build that actually runs.** `rust-cold.yml` rebuilds the `rust` job
  weekly (Mondays 04:00 UTC) with no `rust-cache` at all — no restore, no save, no
  `restore-keys` fallback. `ci.yml`'s `rust` job restores `target/` on every run, so a
  green there only proves "compiles given the cache"; the two-times-recorded failure
  mode (a cache carrying absolute MSVC paths onto a rolled runner image) could sit
  until an unrelated PR happened to miss the cache. Deliberately **not** a required
  check: it never runs on `pull_request`, and `check_branch_protection.py --offline`
  fails if a row for it is added (`a47e136`, #84; AGENTS.md §1.1).
- **`scripts/check_stale_branches.py`** decides whether a branch is merged by
  comparing **content** (tree hash) rather than ancestry. Squash-merges leave a branch
  permanently "unmerged" by `git branch --merged`, so the ancestry test both missed
  real cleanups and threatened to delete branches whose work had landed under a
  different commit (`c686c18`, #80).
- **`scripts/run_mutation.py`** and `verify_mutation_harness.py` bring the mutation
  runner in from a scratch directory and guard it (`6d753c2`, #98). A harness that reports
  the same verdict on pristine and mutated code is decorative; the guard asserts the
  mutated run actually differs. `ci.yml` runs it.

### Changed — CI gates

- **Every required check must be reachable from a push to `main`** (`651286`,
  #99). `scripts/check_branch_protection.py` grows `_reachable(workflow, job, event)`,
  which returns `None` for anything it cannot decide and **fails closed**; a required
  context that a push-to-main run can never produce is now a CI failure rather than a
  permanently-pending PR. Known boundary: it reads job-level `if:`, not step-level.
- **Strict "up to date before merge" is back on** (`bb0b58c`, #83), and
  `docs/branch-protection.md` is asserted against the live configuration instead of
  being hand-maintained (`c0c4ce4`, #82). The `suppression-register` job now also fails when
  an acceptance is **within 30 days of expiring** (`--check-expiry 30`, `76531b1`),
  closing the window in which a lapsed exemption was only noticed after the fact.
- **Dependabot gained a `uv` ecosystem entry**, and `scripts/check_lock_consistency.py`
  makes the paired `requirements-*.lock` re-export mandatory on the same PR
  (`8c2b5e7`, F-12b408df). Previously a Dependabot bump could edit `uv.lock` alone and
  leave CI installing the stale export — green, and testing the old dependency.
- **The full-backlog audit runs daily** (03:00 UTC) instead of weekly, and the
  `suppression-register` gate fails on an acceptance whose advisory was **withdrawn**
  rather than merely fixed (`9b96b9a`, `38d8b58`; #78, #79).

### Changed — build and packaging

- **`Dockerfile` installs from `requirements-build.lock`** with
  `--require-hashes --only-binary :all:`, instead of letting `pip install .` re-resolve
  from `pyproject.toml` version floors. The image now installs the same resolutions
  `release.yml` and both packaging scripts already use (F-2fe461f8).
- **`eval.yml` installs from the lockfile** like every other job (f957686), and the
  requirements lockfiles carry `--hash=sha256:` pins (F-c5e5c266).

### Changed — dependencies

- Front-end majors that had been held back: **TypeScript 5.9.3 → 7.0.2** (#60),
  **jsdom 25.0.1 → 31.0.1** (#61), **vitest 4.1.12 → 5.1.1** (#62), plus the
  re-landed Dependabot minor/patch batch on current `main` (#75) and the
  `cargo-minor-patch` group (#57).
- `uvicorn[standard]` floor raised `>=0.27` → `>=0.54.0`; the `uv-minor-patch` group
  bumped 9 packages. The `requirements-*.lock` exports were re-exported from the
  resulting `uv.lock` in the same series.
- `google/osv-scanner-action` bumped (#58).

### Added — assertions

Five changes in this release exist because a documented rule had no test behind it, so
the rule could not tell "still true" from "already false". Each replaces prose with an
executable check:

- `tests/test_shell_timeout.py` asserts the §1.2 timeout census — every `timeout=` in
  `tests/` must be classified (real subprocess / in-process wait / mock payload), and
  the headroom constant must clear the 2.3× rule against the measured contended spawn
  (#100, #90).
- The two CI-composition documents (`docs/branch-protection.md` and
  `CONTRIBUTING.md`) must name the same checks (#89).
- Every dated assessment must be indexed, and the index is guarded against drift (#88).
- The committed layered corpora must be the generator's output (#91), and `known_gap`
  must be present **iff** the two independent verdicts disagree.
- `CONTRIBUTING.md`'s `gate-stub` command now reproduces the job instead of failing.

### Fixed

- **Packaged builds can call the app's own commands again.** Tauri v2 needs every
  `#[tauri::command]` declared in three places (`generate_handler!`, `build.rs`'s
  `AppManifest::commands(&[…])`, and `capabilities/default.json`'s `allow-*` grants). At
  `v1.0.5` all three were incomplete: `build.rs` called bare `tauri_build::build()` so no
  `__app-acl__` manifest was generated at all, and the capability carried **0** `allow-*`
  grants and no `remote.urls`. The packaged build serves the SPA from
  `http://127.0.0.1:<random port>` (`bind("127.0.0.1:0")`), which a local-only capability
  never matches, so **every** command — core ones included — was denied at runtime with no
  error: "Select folder" silently did nothing, while the same code worked in a `--no-bundle`
  build that serves from `tauri://localhost`. Now 22 commands are declared in all three
  tables, the capability carries 23 `allow-*` grants plus a wildcard loopback
  `remote.urls` (the port changes on every launch, so a literal port breaks on relaunch),
  and `tests/test_tauri_acl.py` anchors the tables to the **source** rather than to each
  other — a command missing from all three tables used to compare 22 == 22 == 22 and pass
  (`92fa322`). This is the first release that can actually be operated as installed.
- `check_stale_branches.py` reports a clean repository as "nothing to delete" rather
  than erroring (#81).
- The consistency tests no longer require `uv` on `PATH` (the pytest jobs do not have
  it), which had made a green job depend on a local toolchain.
- `fix(docker)`/`fix(docs)` for the image install and the `gate-stub` reproduction
  above.

### Changed — documentation

- `docs/branch-protection.md` lists all 13 required checks, matching the live
  configuration read back from the API (#82; the same count is now asserted).
- The React 19 deferral is recorded as a decision with a date rather than an implicit
  "still on 18" (#85), and the two external-endpoint findings have a home in the repo
  (#86).
- The picomatch withdrawal is documented where the audit trail looks, next to the
  entry it retires (#76).

## [1.0.6] — 2026-11-19

### Added

- `CONTRIBUTING.md` — the commands CI actually runs, commit/branch conventions,
  the lockfile rules, how dependency upgrades are sized and verified, and the
  release version-bump checklist.
- Issue forms (bug report, feature request) and a pull request template under
  `.github/`. The bug form routes vulnerabilities to the private channel in
  `SECURITY.md` instead of a public issue, and the PR template asks for the
  per-suite commands behind "tests pass".

### Changed — dependency and supply-chain work

- `osv-scanner.toml` migrated from the deprecated `ignoreUntil` key to
  `effectiveUntil`, which removes the deprecation warning osv-scanner printed on
  every run. This couples the config to scanner >= 2.7.1, so the
  `dependency-audit.yml` workflow pins `osv-scanner-action` at v2.7.1
  (`32d3cd48`) in the same change; under 2.7.0 `effectiveUntil` is an unknown key
  and the whole config would be rejected.
- The accept-list is now one entry per advisory. Two entries were aliases of
  entries already listed (`RUSTSEC-2026-0429` for `GHSA-q7v9-x93c-xqv3`,
  `RUSTSEC-2024-0429` for `GHSA-wrw7-89jp-8q8g`), so they suppressed nothing and
  the "20 entries" overstated the accepted count: it is 18 distinct advisories.
  Verified by removing each entry in turn — the scanner re-reports exactly that
  advisory and nothing else.
- Dead acceptances are now caught in CI rather than by hand. `scripts/check_suppressions.py`
  reports every entry as alive, dead (the package is absent or already pinned past
  the advisory's fixed version) or unmapped (no id-to-package row exists), and
  exits non-zero on the latter two. It runs as the `suppression-register` job and
  is a required check on `main`.
- The expiry calendar lives in `docs/dependency-risk-register.md` and is generated
  from the config, so it cannot drift from it. A test compares the committed file
  with what `osv-scanner.toml` currently produces.

### Changed — documentation

- `docs/branch-protection.md` had drifted from the live configuration: it claimed
  12 required checks and listed 12, while `main` has required 13 since
  `suppression-register` was added. The table now lists `suppression-register`
  (5–10s on a PR), the headline and section heading both read 13, and a short note
  explains why that job *can* be required while `push-delta`, `code-scanning` and
  `full-backlog` cannot: it is guarded by `if: github.event_name != 'schedule'`, so
  it does report on pull requests. The `2 of 12` inside the canary quote was left
  verbatim — it is the API response from that moment, not a typo — with an
  annotation saying the set has since grown.

### Fixed — dependency and supply-chain work

- The generated register stamped the snapshot date and a "days left" column into
  the committed file while its drift test compared against a pinned date. The two
  could only agree on the day the file was written: from the next midnight the
  guard failed, and following the regeneration command in its own error message
  produced a file that could never match again. The generator now emits only what
  does not change daily (due date, advisory, package, justification); the live
  countdown stays in the checker's stdout, and two tests refuse the volatile
  shape if it comes back.

## [1.0.5] — 2026-11-09

### Changed — dependency and supply-chain work

- Replaced SheetJS (`xlsx`) with `exceljs` in the GUI, closing both reachable SheetJS
  advisories; the matching `osv-scanner.toml` accept-list entries were retired in the
  same release.
- Bumped `vite` / `vitest` / `postcss` to close 23 dev-toolchain advisories.
- Bumped the Rust TLS stack off yanked-adjacent advisory ranges, plus routine Rust
  patch bumps.
- Floored `pypdf` at 6.21.4 (`<7`) to close the malformed-PDF denial-of-service
  cluster.
- Added a dependency-audit workflow (`dependency-audit.yml`) built on `osv-scanner`
  and an accepted-risk file (`osv-scanner.toml`), so advisories are tracked instead of
  rediscovered by hand each quarter.

### Fixed

- **Windows: ask-user prompts could hang with no response.** Text-mode subprocess
  calls decoded output with the ANSI code page; on a zh-CN system the decode failed
  and the question never reached the UI.
- **Security, Cloud Posture, and Dependency Audit could not run at all.** A relative
  import in `coworker/catalog.py` climbed above the top-level package, so every such
  session failed to build its engine and silently dropped the user message. Fixed to
  `.security`, with a regression test.

## [1.0.4] — 2026-11-08

### Security

- **The updater no longer trusts a third-party release feed.** It reads only
  `github.com/batai2026/batsworker/releases/latest/download/latest.json`.
- **Update signing anchor rotated to this project's own minisign key**, so update
  payloads are verified against a key we control rather than the upstream project's.
- Local Windows builds can read the updater key from `.ocw-updater.env` instead of
  requiring CI-only secrets.

> Anything at or below 1.0.3 trusted the upstream feed and key. See
> [SECURITY.md](SECURITY.md#why-103-and-earlier-must-be-updated) for what to do.

## [1.0.3] — 2026-11-08

### Security

- Hardened the release pipeline and container image. GitHub Actions pinned to commit
  SHAs — those workflows hold the Apple certificate, the Authenticode PFX, and the
  Tauri updater key, so a moved tag was a path to signing-key theft. Added explicit
  least-privilege `GITHUB_TOKEN` permissions per workflow (the release job opts into
  `contents: write` locally). Routed `eval.yml`'s `workflow_dispatch` input through
  `env` instead of interpolating it into the shell, which was a command-injection
  path in a job holding provider API keys. The container image now runs as an
  unprivileged user instead of root, with a wider `.dockerignore`.
- Fixed a Windows Authenticode gate that could never evaluate true — a step-level
  `if` cannot read that step's own `env`, so `env.WINDOWS_CERTIFICATE` was always
  empty and installers were never signed even when the certificate secrets were
  configured. The presence check is now published as a job-level boolean.

## [1.0.2] — 2026-11-08

### Fixed

- Security, Cloud Posture, and Dependency Audit sessions failed to build their engine
  because of the relative import described under 1.0.5, silently dropping the user
  message with no reply and no visible error. Adds a regression test that exercises
  the capability-expansion path directly.

## [1.0.1] — 2026-11-08

### Fixed

- Windows GBK decoding crash that left questions unanswered: the prompt reached the
  backend, but the response was lost when decoding failed.

## [1.0.0] — 2026-11-08

First stable release (tag `v1.0.0`), containing the work built on top of
`baseline-20261104`:

- **Sessions:** fork and replay with a turn ledger; mid-turn steering over the
  websocket, applied at the next model-request boundary.
- **Plugins and consent:** a unified plugin manifest adapter; one install pipeline
  where connectors and MCP servers go through lifecycle consent; consent v2 requires
  explicit confirmation when a change widens permissions; every install, uninstall,
  and permission change is written to an append-only audit log.
- **Code mode (form B):** an `exec` tool behind a fail-closed sandbox with an approval
  bridge.
- **Evals:** a harness registry as the single source for evals and presets; a baseline
  gate (`--check-baseline`) with byte-deviation thresholds and exit code 3 on drift;
  deterministic golden cases wired into CI, with real-model matrix runs triggered
  manually.
- **Desktop sandbox:** capability checks for OpenShell (version probing, Docker
  Desktop host-networking) and prefix expansion of `{workspace}` / `{image}` /
  `{network}` onto real CLI flags.
- **GUI:** offline shell and first-run skeleton; session, active-session, and run
  state migrated to zustand slices behind hooks whose signatures and return shapes
  were held constant, so those migrations are behaviour-preserving.

## After 1.0.5

**Not** in the `v1.0.5` tag. Most of it is in `v1.0.5-rc1` (2026-11-12); the codepage
unification and the real-model eval baselines reached the mainline only after that.
Listed here so someone comparing a build against this file can tell where a fix came
from.

### Added

- Python dependency graph locked (`uv.lock`, `requirements-*.lock`); CI installs from
  the lockfiles instead of resolving fresh on every run.
- Python suite gated on measured coverage; a Rust CI job that compiles, lints, and
  tests the desktop shell and STT sidecar; the Docker image built on every PR with a
  test asserting state-directory isolation.
- The desktop shell serves the bundled UI from the sidecar, removing the dependency on
  a separately running dev server; the sidecar CLI surface is asserted at bundle time
  so packaging fails on drift.
- Real-model eval matrix across three providers, with per-cell baselines and the first
  green run recorded as a baseline.

### Fixed

- **Subprocess text decoding unified.** Every text-mode `subprocess` call now decodes as
  UTF-8 with `errors="replace"` in one place, so a non-UTF-8 code page cannot crash a
  prompt path.
- PDF inspection enforces its body size cap before base64 decoding, not only at the
  callers.
- Persona archives compare zip entry paths as paths instead of string prefixes.
- The egress allowlist refuses public suffixes and bare IPs.
- Docker keeps the state directory out of the agent's workspace root;
  `egress-policy.json` is treated as a protected setting.
- The server confines the SPA fallback to the `dist` root and lets the bundled UI load
  without the sidecar token header.
- `osv-scanner.toml` expiry dates use `ignoreUntil`.

[Unreleased]: https://github.com/batai2026/batsworker/compare/v1.0.5-rc1...HEAD
[1.0.5]: https://github.com/batai2026/batsworker/compare/v1.0.4...v1.0.5
[1.0.4]: https://github.com/batai2026/batsworker/compare/v1.0.3...v1.0.4
[1.0.3]: https://github.com/batai2026/batsworker/compare/v1.0.2...v1.0.3
[1.0.2]: https://github.com/batai2026/batsworker/compare/v1.0.1...v1.0.2
[1.0.1]: https://github.com/batai2026/batsworker/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/batai2026/batsworker/compare/baseline-20261104...v1.0.0
