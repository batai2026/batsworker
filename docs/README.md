# OpenWorker design docs

This directory holds the design specs and decision logs behind OpenWorker's
subsystems. The docs were written against the **0.2.1b** snapshot by reading the
code: file paths, class names, enum values, and protocol messages quoted here
are the ones the shipped code actually uses. When a doc and the code disagree,
the code wins — then please fix the doc.

The code itself carries a second, finer-grained layer of documentation: dated
decision comments (`OPE-###` spec references, `owner ruling YYYY-MM-DD`,
`*-SPEC §n`). The curated index of those lives in
[design/decisions.md](design/decisions.md).

Also in this directory: [config.example.toml](config.example.toml) — a
commented example of the server-side config file (`coworker/config.py` parses
it; every key is optional).

## Reading order

New to the codebase? Read in roughly this order:

1. [**Architecture**](design/architecture.md) — processes, layers, module map, on-disk state.
2. [**Agent engine**](design/agent-engine.md) — the turn loop that drives everything.
3. [**Permissions & approvals**](design/permissions-and-approvals.md) — the safety model.
4. [**Server & auth**](design/server-and-auth.md) — how the GUI talks to the engine.

## Index

| Doc | What it covers |
|---|---|
| [architecture.md](design/architecture.md) | System overview, process model, module map, state-directory inventory |
| [agent-engine.md](design/agent-engine.md) | `TurnEngine` loop, streaming, tool-call orchestration, compaction, durable resume, steering |
| [permissions-and-approvals.md](design/permissions-and-approvals.md) | Permission modes, risk classes, hard floors, approval cards, the Auto-Approve reviewer |
| [server-and-auth.md](design/server-and-auth.md) | FastAPI sidecar, WebSocket protocol, REST surface, launch-token auth, Inbox parking |
| [model-providers.md](design/model-providers.md) | `ProviderClient` abstraction, canonical message format, provider registry, mid-session model switching |
| [tools.md](design/tools.md) | Tool registry, built-in tools, capability catalog, `request_tool` supply-chain gate, subagents |
| [connectors.md](design/connectors.md) | Connector descriptors, gateway & inbound allowlist, OAuth paths, Slack mention router, cloud relay |
| [mcp-client.md](design/mcp-client.md) | `mcpServers` config layering, server lifecycle, MCP tool bridging, OAuth 2.1 + DCR |
| [automation.md](design/automation.md) | Scheduler, scheduled tasks & runs, catch-up semantics, unattended runs and the Inbox |
| [standing-goals.md](design/standing-goals.md) | Event-triggered automations ("standing goals"): file/board/inbox conditions, edge + cooldown firing |
| [budget-guard.md](design/budget-guard.md) | Token budget guard: daily/session/task ceilings, graceful stop, opt-in |
| [token-usage-meter.md](design/token-usage-meter.md) | Token 用量显示条增强策划（2026-12-28）：阈值刻度/状态色/距压缩（已实施）、预算只读条（设计）、累计/子智能体/压缩可视化（P1） |
| [observability.md](design/observability.md) | Span-level traces (tool durations), OTLP/HTTP-JSON export, local-first |
| [rag.md](design/rag.md) | Local workspace RAG: chunking, embeddings, cosine search, incremental re-index |
| [browser-recording.md](design/browser-recording.md) | Browser recording → deterministic replay: capture agent tool calls, save as replay scripts |
| [sandbox.md](design/sandbox.md) | Docker-backed sandbox executor: isolation model, config, fallback, v1 boundaries |
| [harness-optimizations.md](design/harness-optimizations.md) | Engine-level optimizations: transient retry, tool result truncation, EGRESS rate limits |
| [harness-v2.md](design/harness-v2.md) | Delta batching, execution waves (file-path DAG), prompt cache stability audit |
| [reviewer-decoupling.md](design/reviewer-decoupling.md) | Reviewer model decoupling: config-driven second model for decorrelated Auto-Approve review |
| [compaction-quality.md](design/compaction-quality.md) | Compaction quality: section validation, checkpoint cross-reference, continuation contract |
| [mcp-server.md](design/mcp-server.md) | Full MCP server: sessions, artifacts, approvals, automations exposed to external agents |
| [multi-model.md](design/multi-model.md) | Multi-model routing: fast_model for utility calls, fallback chains, _select_model infrastructure |
| [memory.md](design/memory.md) | Memory store, injection modes, user rules, memory tools |
| [teams.md](design/teams.md) | Hash-chained board event log, journal, team chat, worker wake plumbing, `ocw` CLI & MCP server |
| [coworker-collaboration-channels.md](design/coworker-collaboration-channels.md) | How the pieces talk to each other: subagent `explore`/`delegate_parallel`, team board/journal/chat, `ocw`/MCP/REST open surface, and the rules that hold across all channels |
| [multi-agent-subagents.md](design/multi-agent-subagents.md) | 多智能体与子智能体能力设计（2026-12-26）：编码类子智能体运行时、外部 harness 子智能体作业、团队独立 reviewer 角色 |
| [personas-and-skills.md](design/personas-and-skills.md) | Persona manifests, install/consent lifecycle, skills |
| [checkpoints.md](design/checkpoints.md) | Turn-level file checkpoints ("time travel"), rollback semantics, storage layout |
| [persona-distribution.md](design/persona-distribution.md) | minisign-compatible bundle signing, install-time verification, trusted keys, community catalog |
| [desktop-app.md](design/desktop-app.md) | React SPA, Tauri shell, STT sidecar, packaging, auto-update, CI |
| [decisions.md](design/decisions.md) | Curated decision log harvested from in-code `OPE-###` / spec-reference comments |
| [openworker-design-zh.md](design/openworker-design-zh.md) | 整合版中文设计文档（上述全部内容的单文件中文版） |
| [user-manual-zh.md](user-manual-zh.md) | 用户手册（中文）：从快速上手到全部功能的操作指南 |
| [worklog-2026-10-01.md](archive/worklog-2026-10-01.md) | 工作总结：项目分析 · 设计文档 · GUI 中文化 · 质量护栏 · 本地编译（2026-09-27 → 10-01） |
| [worklog-2026-10-25.md](archive/worklog-2026-10-25.md) | 工作总结：登录差异 · 演示生成技能 · 浏览器面板 · 模板/插件市场 · 明文记忆 · PWA · 并行子代理 · 威胁模型闭环 · 雇佣落地页 |
| [worklog-2026-11-12.md](archive/worklog-2026-11-12.md) | 过程记录：`coworker/server/app.py` 路由拆分（P2 · 方案 A）——基线先行、11 个提交、6 条表面守卫、WS 帧矩阵 + 表驱动分发、8 个搬移缺陷复盘 |
| [extensions-and-marketplace.md](design/extensions-and-marketplace.md) | Extensions & marketplaces: demo→skill, browser panel, template/plugin marketplaces, plain-text memory, PWA, parallel subagents, threat model + finding closure, hire landing pages |
| [maturity-roadmap.md](design/maturity-roadmap.md) | Maturity roadmap: sandbox GUI, App.tsx split, Windows CI/test fixes, new-feature e2e, P2 follow-ups |
| [file-sandbox.md](design/file-sandbox.md) | Design proposal: routing file tools through the Docker sandbox (workspace-only, read-only root, no network) |
| [app-tsx-refactor.md](design/app-tsx-refactor.md) | App.tsx refactor: 16 extracted hooks, patterns, verification, remaining clusters |
| [egress-and-openshell.md](design/egress-and-openshell.md) | Egress policy server + OpenShell sandbox executor + container image (v0.3.1 alignment) |
| [maturity-assessment-2026-11-08.md](maturity-assessment-2026-11-08.md) | 项目成熟度评估报告（2026-11-08）：0.93/1.0，已完成项清单 + 剩余缺口 + 归档记录 |
| [maturity-assessment-2026-11-14.md](maturity-assessment-2026-11-14.md) | 项目成熟度评估报告（2026-11-14）：0.95/1.0，Windows GBK 解码崩溃修复（F-2f26082f）落到 26 个 `subprocess` 调用点 + GBK 字节回归测试 |
| [maturity-assessment-2026-11-23.md](maturity-assessment-2026-11-23.md) | 项目成熟度评估报告（2026-11-23）：0.95/1.0，独立核验前两期自评无虚高，并列出 3 项过程性未收口（已于 11-29 全部收口） |
| [maturity-assessment-2026-11-29.md](maturity-assessment-2026-11-29.md) | 项目成熟度评估报告（2026-11-29）：0.97/1.0，11-23 的 5 个缺口全部收口；发现并修复 CONTRIBUTING 的 `gate-stub` 命令本地必红（F-1e4351fd） |
| [swot-2026-12.md](design/swot-2026-12.md) | SWOT 分析（2026-12-12）：~0.9/1.0；finding 台账 1 open / 严重类全关闭、release 加固确认在 main、6 条 2027 到期豁免；发现里程碑文档镜像注册表归属漂移（ghcr 指向 andrewyng，实际 batai2026） |

## Repository process

| Doc | What it covers |
|---|---|
| [lessons.md](lessons.md) | Tracked engineering-lessons ledger: mistakes we repeated twice, the evidence that proved each fix, and the assertion that keeps it closed. Mirrors the parts of the untracked local `AGENTS.md` that belong in the repo — checked against the tree by `tests/test_lessons_anchors.py` |
| [branch-protection.md](branch-protection.md) | What gates a merge on `main`: the 13 required checks, why push-only jobs are excluded, the `strict` tradeoff, and how to change it safely — checked against the remote by `scripts/check_branch_protection.py` |
| [security/external-findings.md](security/external-findings.md) | Two open findings that point at a host this repo does not own: the evidence, who owns the fix, the exact probe that proves it closed, and why they stay `open` here |
| [ROOTCAUSE-REPORT.md](ROOTCAUSE-REPORT.md) | 1.0.7 “无响应” (blank window) post-mortem + independent verification: the crash point and its fix (PR #113), plus a correction to the report's own 401 attribution — see `F-02cf80e5` / `F-ccd41385` |

## Related material elsewhere in the repo

- `reports/` — reviewer-model evaluation reports (Auto-Approve persona comparisons).
- `tests/corpora/` + `scripts/` — permission/risk decision-matrix eval corpora and tooling.
- `surfaces/gui/e2e/README.md` — the hermetic GUI end-to-end harness.
