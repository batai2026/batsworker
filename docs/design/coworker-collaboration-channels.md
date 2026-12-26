# Coworker collaboration channels

> Source: `coworker/tools/subagent.py` (subagents), `coworker/teams/`
> (board/journal/chat/CLI/MCP/tokens), `coworker/agents/` (persona surface),
> `coworker/server/` (REST `/v1/board`), `coworker/catalog.py` (capability
> expansion). This doc deliberately covers *how the pieces talk to each other*
> rather than re-deriving each subsystem — see
> [tools.md](tools.md), [teams.md](teams.md),
> [personas-and-skills.md](personas-and-skills.md),
> [agent-engine.md](agent-engine.md) for the subsystem details.

## What "coworker" means here

"coworker" is three different things in this project, and confusing them makes
the collaboration model hard to read:

| Name | What it is | Where |
|---|---|---|
| Product name | **OpenWorker** (shipped as 1.0.x) | repo `batai2026/batsworker`, workspace dir `openworker-0.2.1` |
| Python distribution package | **coworker** (editable-installed in `.venv`) | `import coworker` |
| Default persona | **cowork** — the workspace-bound "knowledge-work coworker" | `coworker/agents/cowork.py` |

A **persona** is an agent definition *without code*: a markdown file with YAML
frontmatter (`manifest.md`). The body is the system prompt; the frontmatter
declares capabilities. Personas never ship executable code — the deliberate
security property (see [personas-and-skills.md](personas-and-skills.md)). The
default persona is `cowork`; built-in families include `code`, the security
family (e.g. `dep-audit`, `appsec-worker`, `secrets-worker`), and the team
leads/workers (`swe-lead`, `devops-lead`, `devsecops-lead`, `triage-lead`,
`swe-worker`, and the other `*-worker` personas).

Tools are not granted by listing raw functions: a persona's frontmatter names
*capabilities*, and `catalog.py::expand()` resolves them into the concrete tool
set. "What can this persona touch" is auditable in one place
([tools.md](tools.md)).

## Collaboration channels at a glance

There are **three mutually independent ways** agents (and external harnesses)
collaborate. They share no machinery — each has its own transport, its own
authority model, and its own failure mode.

| Channel | Transport | Who talks | Authority | Use it for |
|---|---|---|---|---|
| 1. Subagent (`explore` / `delegate_parallel`) | in-process child `TurnEngine` | session agent → read-only child agents | child is PLAN-mode: no writes/shell, **no approval round-trips**; no recursion | broad multi-file research with fresh context; parallel fan-out |
| 2. Team (`lead`/`worker`, board/journal/chat) | hash-chained event log (SQLite) + @mention chat | lead persona ↔ worker personas (each own agent session) | role-filtered verbs; **store re-checks authority** — tool layer is convenience, store is enforcement | decomposable work needing audit trail + wake-up plumbing |
| 3. Open surface (`ocw` CLI / MCP / REST) | stdio MCP, direct SQLite, or HTTP `/v1/board` | any external harness (other agents, scripts, humans) ↔ the same board | per-actor Bearer token (`owb_`), server resolves identity; store is the gate | letting *external* coding agents join a team and claim items |

The rest of this doc walks each channel through the code.

---

## Channel 1 — Subagents (`explore`, `delegate_parallel`)

### What it is

`explore` and `delegate_parallel` are tools granted to sessions that carry the
`subagents` trait (`coworker/agents/base.py:46`). They spawn a **child
`TurnEngine`** (a full agent loop) over the same workspace, with a fresh
context window and a read-only tool slice. Only the child's final report comes
back; all its intermediate `grep`/`read_file` traffic stays out of the
caller's context.

### Deep walkthrough

`coworker/tools/subagent.py`:

1. **`build_explorer_engine`** (`:42`) builds the child engine:
   - `ToolRegistry` with the **read-only slice** of the Code agent's tools
     (`:52-66`): aisuite's `files` toolkit with `allow_write` unset (list/read
     only), our windowed `read_file`/`grep`/`git_log`/`git_status`/`git_diff`.
     The toolkit replacements are explicit (`replaced = {"search_files",
     "read_file", "read_file_lines"}`, `:55`).
   - A `PermissionEngine` in `Mode.PLAN` (`:67`) — **the permission engine
     hard-blocks writes and shell no matter what the child decides**. This is
     what makes `explore` safe to run with `requires_approval=False`
     ([permissions-and-approvals.md](permissions-and-approvals.md)).
   - `max_iterations=10` (`_CHILD_MAX_ITERATIONS`, `:39`) — bounded loops.
   - **No recursion**: the child registry does not include `explore` or
     `delegate_parallel` (`:10-11`).
2. **`explorer_tools.explore`** (`:86-126`):
   - Runs the child engine with `asyncio.run` (`:118`) — tools execute in a
     worker thread with no running loop.
   - Collects `ASSISTANT_MESSAGE` text as the report; a `TURN_END` status is
     surfaced, and a non-`completed` status appends a "report may be partial"
     note (`:122-125`).
   - An empty report returns `{"error": ...}` rather than a hollow success.
   - Metadata: `category="search"`, `risk_level="low"`,
     `requires_approval=False` (`:128-137`) — the low-risk metadata is what
     lets several `explore` calls in one assistant turn be eligible for the
     engine's **parallel execution**.
3. **`delegate_parallel_tool.delegate_parallel`** (`:176-249`): task chunking.
   - Validates the `subtasks` list (`:205-217`): must be non-empty, each item
     an object with a `name` and a `task`; missing names become
     `subtask-<i>`; empty tasks are rejected.
   - Runs the children in a `ThreadPoolExecutor` (`max_workers` default 4,
     set on the tool factory at `:182`) — each child's `asyncio.run` runs
     concurrently in its own worker
     thread, giving **true parallel fan-out** (the tools execute in worker
     threads without a running loop, so ThreadPool is the natural concurrency
     primitive).
   - Results come back keyed by subtask name, re-ordered to the *input* order
     (`as_completed` is unordered; `ordered = ...` at `:248`), with `count`.
   - Same metadata as `explore` (`:251-260`).

### Behavior notes

- **Approval-free by construction**: PLAN mode is enforced in the child's
  engine, not by the caller trusting itself. A prompt injection inside the
  child cannot escalate to writes/shell.
- **Parallelism is on the tool transport**: N explores in one turn run
  concurrently; each still burns a bounded amount (≤10 iterations) of a fresh
  context.
- **Failure shape**: a child that dies mid-run returns a partial-report note
  instead of failing the whole batch; an empty report is an error, not a mute
  step.

### When to use

- One session needs to answer several *self-contained* research questions
  ("audit the auth flow", "map the retry logic") without blowing its own
  context — `delegate_parallel`.
- A question spans many files ("where is X handled?") — `explore` beats reading
  files into the main context.
- A single known file: **read it yourself** — the tool docstring
  (`subagent.py:90-91`) says exactly this. Subagents cost a full engine turn;
  they are for breadth, not for one lookup.

---

## Channel 2 — Team orchestration (lead/worker)

### What it is

Teams is the multi-agent orchestration substrate
([teams.md](teams.md)): a **lead** persona decomposes work into board items,
**workers** (each its own agent session) claim and complete them, and the
whole record is tamper-evident.

### Deep walkthrough (what "相互调用" actually is here)

Agents do **not** call each other's functions. The collaboration substrate is
a **shared, append-only, hash-chained event log** (`teams.db`, keyed per
workspace = space) — `coworker/teams/store.py::TeamStore`. Board items are a
*projection*: `_apply`/`rebuild` fold events into the item list **in the same
transaction** as the append, so log and view cannot diverge
(`teams.md:13-23`).

The flow (`teams.md:44-59`):

1. The **lead** decomposes work: `propose_work_items` (create board items).
2. The lead staffs: `propose_team` — worker sessions are **pre-spawned but
   idle: zero tokens until first assignment**.
3. The lead assigns items. Wake plumbing keeps workers moving: the scheduler's
   `extra_tick` (automation), a rolling per-hour wake budget, staleness
   digests, and a check-in backstop in the manager — assigned-but-stale
   workers get nudged, not forgotten (`teams.md:51-54`).
4. Workers claim (`claim`) and complete items. **`WORKER_TARGETS`**: workers
   never mark items done — completion is the lead's/user's call
   (`model.py`, `teams.md:29-30`).

Two more stores complete the picture:

- **`journal.py::JournalStore`** (`journal.db`) — case-keyed knowledge that
  outlives boards (kinds `finding`/`evidence`/`decision`/`note`/`raw`, body
  capped at 16k, its own hash chain). A grant table governs sharing
  ("sharing rides assignment") (`teams.md:35-38`).
- **`chat.py::ChatStore`** (`chat.db`) — one group chat per team; an agent
  post wakes only **@mentioned** members (`chat.py:124` — mentions parsed
  from `@([\w.-]+)` in the text; `chat.py:8-11` — un-mentioned agent chatter
  wakes nobody, by design).

### Authority model

- **`tools.py` exposes role-filtered verb sets**: `LEAD_VERBS` include
  assign/link; `WORKER_VERBS` include claim.
- **The store re-checks authority under the verbs** — the tool layer is
  convenience, the store is enforcement (`teams.md:56-59`). So a worker that
  somehow gets a lead tool still cannot act as lead at the store level.
- Team eligibility flows from the persona manifest's `team: lead|worker`
  gate (`coworker/agents/base.py:50-52`; `personas-and-skills.md:21`). Solo
  personas are never team-staffable.

### When to use

- Work that decomposes into credibly independent items with an audit trail
  requirement (each item's assignment/completion is hash-locked next to it).
- Long-running or background work: workers idle at zero tokens until assigned.
- Anything needing the tamper-evident record, not just the outcome.

---

## Channel 3 — Open surface (external harnesses)

### What it is

The design goal (OPE-100) was to expose the board as an **open surface any
harness — including external coding agents — can join**. Three transports
touch the *same* board (`teams.md:61-72`):

### Deep walkthrough

**1. `ocw` CLI** (`coworker/teams/cli.py`) — `ocw board …` / `ocw journal …`.

Backing resolution order (`cli.py:7-13`):

1. `--url` + `--token` (or `OCW_BOARD_URL` / `OCW_BOARD_TOKEN`) — a remote
   board.
2. `--db DIR` — direct SQLite in that state dir (headless; you are the only
   writer).
3. A running local server, discovered via its sidecar token files — the CLI
   mints itself a local user token on first use. **Preferred over direct
   SQLite whenever a server is up**: two processes must never write one board
   file.
4. Direct SQLite on the default state dir (nothing else running).

**2. `ocw board mcp`** (`coworker/teams/mcp_server.py`) — serves the same
surface as an MCP server on **stdio**. MCP tools: `board_list`, `board_show`,
`board_create`, `board_claim`, `board_move`, `board_comment`, … (`mcp_server.py:46-102`).
This is the way to hand a board to an external coding agent: point the agent's
MCP config at `ocw board mcp --url … --token … --space …` and ask it to claim a
work item (`cli.py:15-17`).

**3. REST `/v1/board`** — with **per-actor Bearer tokens**
(`coworker/teams/tokens.py::BoardTokens`, `dialect.py::RemoteDialect`):

- `mint(actor, role, label)` returns the plaintext **once**; storage is
  hash-only (`sha256`), so the registry file leaking leaks no credentials; the
  token prefix is `owb_` (`tokens.py:26`) — greppable in configs, meaningless
  to guess. Revocation is per-token by display prefix (`tokens.py:9-11`).
- The token binds actor **and** role server-side: the client *never states its
  own identity*; a worker token cannot claim to be the lead (`tokens.py:4-7`).
- Authority falls to the store — same as in-app agents: *the token is identity,
  the store is the gate* (`tokens.py:6-7`).
- `dialect.py` abstracts the backing: `LocalDialect` (direct SQLite) vs
  `RemoteDialect` (HTTP over `/v1/board`) behind one `BoardDialect` interface,
  so the CLI/engine never care which transport is live (`teams.md:74-75`).
  A 401 surfaces as a specific, actionable error: "board token was not
  accepted (401) — mint one with `ocw board token` on the serving machine"
  (`dialect.py:334-336`).

### Explicitly NOT part of the open surface

- **Jira/Linear integrations are mirrors, not dialects**: they sync board
  state outward without ever becoming the system of record (`teams.md:76-77`).
- MCP servers under the *main* app session are a separate, richer surface
  (sessions, artifacts, approvals, automations) covered in
  [mcp-server.md](mcp-server.md); `ocw board mcp` is specifically the
  *board-only* stdio server for joining an existing team.

### When to use

- A different agent/CLI/script (or a human in a terminal) needs to read or
  drive the same board from outside the GUI.
- A second machine needs to participate (`--url` + token / `OCW_BOARD_*`).
- You want a headless process to be the *only* writer to a board file
  (`--db DIR`) with no server running.

---

## Cross-channel rules (things that hold in every channel)

1. **Authority is enforced twice**: tools/verbs are convenience, the
   underlying gate is authority. Subagents: PLAN-mode permission engine.
   Teams: store re-check under verbs. Open surface: server-side token
   resolution + store gate. No channel trusts the *caller's* self-description.
2. **No direct function calls between agents**: every channel goes through a
   shared artifact (report text, event log, board + token). Collaboration is
   by shared state, not by remote invocation — which is what makes the
   records auditable.
3. **Every channel has an approval story**: subagents need none (PLAN mode),
   team tools are role-gated, open surface requires a minted token. Nothing
   is "just open".
4. **Failure is explicit, not silent**: empty subagent report → error;
   worker done-marking → refused; bad token → 401 with a mint hint.
