# 多智能体与子智能体能力设计（编码类子智能体 · 外部 harness · 团队 reviewer）

> 状态：定稿（2026-12-26）。基于 `coworker/tools/subagent.py`、`coworker/agents/`、
> `coworker/teams/`、`coworker/mcp_server.py`、`coworker/server/routes/teams_board.py`、
> `coworker/personas/` 的现有实现编写。文档与代码不一致时以代码为准，并回改本文档。

## 0. 已拍板的决策（2026-12-26）

1. **写型子智能体默认审批**：非 Auto 模式把子智能体的写/执行审批**上抛父会话**（审批卡片标注子智能体来源）；Auto 模式继承父会话策略。
2. **外部 harness 写类任务**：令牌默认**只读**；写能力需显式授予 scope，且非 Auto 时在桌面端触发审批卡片。
3. **团队 reviewer 紧急 override**：只允许 `USER` 强制通过；`LEAD` 不能绕过已配备的 reviewer 直接标 `done`。

## 1. 目标与范围

在现有两条协作通道（只读子智能体、lead/worker 团队）之上补齐三块能力：

- **编码类子智能体**：`implementer` / `tester` / `reviewer` 可承担实现、验证、评审任务，权限从父会话收窄，产出结构化结果与 provenance。
- **外部 harness 调用子智能体**：通过 MCP / REST / CLI 提交子智能体任务并取回结果，身份与权限由服务端令牌约束。
- **团队独立 reviewer**：`Role.REVIEWER` 作为团队正式成员，承担 `review → done` 的独立裁决，实现职责分离。

沿用现有协作原则（`coworker-collaboration-channels.md`）：
协作经共享工件（报告、事件日志、看板 + 令牌），不靠跨代理直接函数调用；每个通道都有审批归属；失败显式上报，不静默。

## 2. 现状基线

| 能力 | 现状 | 位置 |
|---|---|---|
| `explore` | 只读研究子智能体：独立上下文、PLAN 模式硬阻断、无审批、≤10 轮、不递归、只回最终报告 | `coworker/tools/subagent.py` |
| `delegate_parallel` | 多任务并行扇出（默认 4 并发），按名聚合 `{ok, results, count}` | 同上 |
| 注册开关 | `agent.subagents and ws is not None` 时注册；`Agent` traits 在 `coworker/agents/base.py` | `coworker/agent.py` |
| 团队 | lead/worker，预生成空闲 worker 会话、事件溯源看板（哈希链）、journal、群聊 @唤醒、wake 预算 60/h、停滞摘要 | `coworker/teams/` |
| 角色与权限 | `Role` = `user` / `lead` / `worker` / `system`；`WORKER_TARGETS` 不含 `done`；store 二次校验 | `coworker/teams/model.py`、`store.py` |
| 开放面 | `ocw` CLI、`ocw board mcp`（stdio MCP）、REST `/v1/board/*` + `owb_` 令牌（绑定 actor + role） | `teams/{cli,mcp_server,tokens}.py`、`server/routes/teams_board.py` |
| 对外 MCP | `coworker/mcp_server.py` 暴露 sessions / artifacts / inbox / automations / board / audit / timeline | `coworker/mcp_server.py` |
| 角色体系 | persona manifest traits：`subagents`、`team: lead\|worker` 等；内置 swe-lead、swe-worker、test-worker 等 | `coworker/personas/builtin/` |

缺口：无写型子智能体；无统一 spawn 运行时（超时/取消/预算/并发/进度/结构化结果）；子智能体与团队割裂；无 reviewer 角色；开放面只能操作看板，不能提交子智能体任务。

## 3. 设计总览

```
父会话 / 主 agent
   │  spawn_subagent(role, task, ...)          （现有 explore / delegate_parallel 兼容）
   ▼
SubagentRunner（统一运行时，coworker/agents/subagent_runtime.py）
   ├─ SubagentSpec：role / 工具白名单 / 权限档 / 模型 / 超时 / 迭代 / 输出上限
   ├─ 权限收窄：父权限 ∩ 角色允许集；写/执行 → approval_bridge 上抛父会话
   ├─ 生命周期：run_id 事件流 / 取消级联 / 超时 / 预算 / 并发信号量 / 深度上限
   └─ 结构化结果：{status, summary, changes, tests, findings, artifacts, usage}

外部 harness ──MCP / REST / CLI──▶ 子智能体作业服务（coworker/subagents/）
   ├─ 令牌：actor + 允许角色 + workspace/space + 权限上限（默认只读）+ 过期
   ├─ 异步作业队列 → 复用 SubagentRunner；写任务触发桌面审批
   └─ 审计日志 + 结果持久化（TTL）

团队（coworker/teams/）
   lead ──assign──▶ worker ──review──▶ reviewer（Role.REVIEWER）
                                          ├─ 通过 → done（reviewer / user）
                                          ├─ 打回 → in_progress（reviewer / lead / user）
                                          └─ 紧急 override：仅 USER
```

## 4. 统一子智能体运行时

### 4.1 `SubagentSpec`（`coworker/agents/subagent_roles.py`）

| 字段 | 说明 |
|---|---|
| `role` | `explore` / `implementer` / `tester` / `reviewer` |
| `instructions` | 角色系统提示（编码类角色共用仓库约定：读 `AGENTS.md`、改前先查、最小 diff、跑测试） |
| `tool_builder` | 按角色构建受限工具集（见 §5 角色矩阵） |
| `permission_profile` | `readonly`（PLAN 硬阻断）/ `workspace_write`（写 + 受限 shell，需审批）/ `inherit`（收窄后的父权限） |
| `max_iterations` | 默认：explore 10；implementer/tester/reviewer 按任务规模设上限（建议 20） |
| `timeout_s` | 默认 300s，可按任务覆盖，硬上限由配置约束 |
| `model` / `model_settings` | 可覆盖；缺省继承父会话（复用 `ProviderRouter`） |
| `max_output_chars` | 回传上限（默认 8k），超出写 artifact 只回引用 |
| `depth` | 子智能体深度；默认 1（可配置到 2），外部作业固定 0 |

### 4.2 权限收窄与审批桥

- 子引擎权限 = **父会话权限 ∩ 角色允许集**；子智能体不能获得父会话没有的工具、网络、egress 或沙箱豁免。
- `readonly`（explore / reviewer）：子引擎运行在 PLAN 模式，`PermissionEngine` 硬阻断写入与 shell，无审批往返。
- `workspace_write`（implementer / tester）：非 Auto 模式下写/执行调用通过 `approval_bridge` 生成父会话审批卡片（带 `subagent` 来源标识：run_id、角色、目标路径/命令）；Auto 模式继承父策略。审批结果原样回传子引擎。
- 取消/超时后子引擎立即停止并释放审批等待；已产生的文件变更照常进入 checkpoints 与 provenance。

### 4.3 生命周期与治理

- `run_id` + 事件流：`SUBAGENT_STARTED` / `SUBAGENT_TOOL` / `SUBAGENT_FINISHED`（含状态、耗时、token 用量），经 `coworker/events.py` 推给 GUI 与父会话。
- 取消：父 turn 取消级联取消全部子 run；GUI 子任务卡片可单独取消。
- 超时：到点终止，结果 `status="timeout"` 并带已完成部分（partial）。
- 治理硬上限：会话级并发信号量默认 4、全局并发上限、最大深度默认 1、每父 turn 子智能体数量与 token 预算上限（复用 `budget.py` 思路）。
- 结构化结果契约：
  ```json
  {
    "status": "ok | partial | error | timeout | cancelled",
    "summary": "≤ max_output_chars 的结论",
    "changes": [{"path": "...", "kind": "modified|added|deleted"}],
    "tests": [{"cmd": "...", "status": "passed|failed|skipped", "output_ref": "..."}],
    "findings": [{"file": "...", "line": 0, "severity": "info|warn|error", "note": "..."}],
    "artifacts": ["..."],
    "usage": {"tokens": 0, "duration_ms": 0}
  }
  ```
- 失败显式：空报告、超时、权限拒绝都返回明确 `status`，不静默成功。
- provenance：子智能体产生的文件改动在 `provenance.py` 记录来源 run_id/角色。

### 4.4 工具面（`coworker/tools/subagent.py`）

- 保留 `explore` 与 `delegate_parallel`（内部迁移到 `SubagentRunner`，入参/返回结构向后兼容）。
- 新增 `spawn_subagent(role, task, files?, criteria?, timeout_s?, model?)`：`role` 受 persona trait `subagent_roles` 约束；编码类 persona（code、swe-worker、test-worker 等）默认开放 `implementer` / `tester` / `reviewer`；未声明的 persona 仅保留 `explore`。
- `delegate_parallel` 升级为可指定异构角色列表（缺省仍为 explore）。

## 5. 编码类子智能体角色

| 角色 | 工具集 | 权限档 | 输出要点 |
|---|---|---|---|
| `explore`（现有） | 只读文件 / git / search | `readonly` | `summary`（研究报告） |
| `implementer` | 读 + 写文件 + git + 受限 shell | `workspace_write`（审批上抛） | `summary` + `changes` + `status` |
| `tester` | 读 + shell（仅验证命令，禁写源码） | `workspace_write`（审批上抛） | `tests[{cmd,status}]` + `summary` |
| `reviewer`（子智能体） | 读 + git diff + 只读测试命令 | `readonly`（不可改源码） | `verdict: pass\|reject` + `findings` |

- 编码角色提示词强调：先读仓库约定、最小改动、不越权改无关文件、测试失败如实上报、输出严格按契约。
- `reviewer` 子智能体与团队 `code-reviewer` persona 共用同一份评审指令与工具集定义，避免两套标准漂移。

## 6. 外部 harness 调用子智能体

### 6.1 新包 `coworker/subagents/`

- `tokens.py`：子智能体访问令牌（前缀 `ows_`，sha256 存储、明文仅签发时显示一次），绑定：
  `actor`、`allowed_roles`（默认 `["explore", "reviewer"]`）、`space/workspace`、`permission_ceiling`（默认 `readonly`；写需显式 `workspace_write`）、`expires_at`、`note`。支持吊销。
- `jobs.py`：作业模型 `{job_id, token_prefix, actor, role, task, status, created_at, started_at, finished_at, result, error}`；持久化到状态目录 `subagent_jobs/`，带 TTL 清理。
- `service.py`：在常驻 `openworker-server` 内复用 `SubagentRunner` 执行作业；并发上限、每令牌速率限制；外部作业 `depth=0`（禁止再派生子智能体）；写类作业在非 Auto 时生成桌面审批卡片，未批准保持 `pending_approval`，超时自动拒绝。
- `mcp_server.py`：stdio MCP，`ocw subagent mcp --url … --token … --space …`，工具：
  `subagent_submit(role, task, criteria?, timeout_s?)`、`subagent_status(job_id)`、`subagent_result(job_id)`、`subagent_cancel(job_id)`。

### 6.2 REST（`coworker/server/routes/subagents.py`）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/v1/subagents/jobs` | 提交作业，返回 `job_id` 与状态 |
| GET | `/v1/subagents/jobs` | 列出本令牌可见作业 |
| GET | `/v1/subagents/jobs/{id}` | 状态查询 |
| GET | `/v1/subagents/jobs/{id}/result` | 结构化结果 |
| POST | `/v1/subagents/jobs/{id}/cancel` | 取消 |

鉴权：`Authorization: Bearer ows_…`；身份与角色由服务端令牌解析，客户端不得自报；所有写操作由服务端再次校验权限上限与 workspace 归属。

### 6.3 CLI 与审计

- `ocw subagent token mint|list|revoke`、`ocw subagent run --role … --task …`（人类/脚本便捷入口）、`ocw subagent mcp`。
- 每次提交/开始/完成/取消/拒绝写审计日志（令牌前缀、角色、工作区、耗时、结果状态）；不记录任务正文以外的敏感信息。
- 结果与状态可由桌面端 GUI「设置 → 开放面」查看（令牌列表、scope、运行中作业、审批/拒绝/取消）。

## 7. 团队独立 reviewer

### 7.1 角色与状态机（`coworker/teams/model.py`、`store.py`）

- 新增 `Role.REVIEWER = "reviewer"`；`REVIEWER_VERBS = ("list_items", "transition", "comment", "journal_append", "journal_read")`。
- 迁移权限矩阵（`transition` 二次校验在 `TeamStore` 内）：

| 迁移 | USER | LEAD | REVIEWER | WORKER（本人项） |
|---|---|---|---|---|
| `review → done` | ✅ | ❌（有 reviewer 时） | ✅ | ❌ |
| `review → in_progress`（打回） | ✅ | ✅ | ✅ | ❌ |
| `in_progress → review` | ✅ | ✅ | ❌ | ✅ |
| assign / reassign / cancel | ✅ | ✅ | ❌ | ❌ |

- **职责分离**：reviewer 不得裁决自己实现/被指派的工作项（store 校验 actor 与 assignee/实现者不一致）；reviewer 工具集只读 + 测试执行，不能改源码，裁决只通过 board comment / transition 落账。
- **未配备 reviewer 的团队保持现有行为**（lead 复核 `review → done`），向后兼容。
- **紧急 override**：仅 `USER` 可强制通过（`review → done`）；`LEAD` 不能绕过已配备的 reviewer。
- `propose_team` / 组队选项支持 reviewer 槽位；worker 项进入 `review` 时唤醒 reviewer（复用现有 wake 管线与每小时预算），停滞摘要提醒待审项。

### 7.2 内置角色与开放面

- 新增内置 persona `coworker/personas/builtin/code-reviewer/`（`team: reviewer`，只读 + 测试工具集，推荐强模型），manifest 校验接受 `team: reviewer`。
- 开放面：
  - `BoardTokens.mint(..., role="reviewer")`；`ocw board token --role reviewer`。
  - `teams/mcp_server.py` 与 REST `/v1/board/*` 按角色暴露工具：reviewer 看到 `board_list` / `board_show` / `board_move`（仅 `review → done|in_progress`）/ `board_comment` / journal 读取与追加。
  - 外部 harness 可作为 reviewer 加入团队（与外部子智能体通道互补：前者是团队正式成员，后者是一次性作业）。
- GUI：看板显示 reviewer 徽标与裁决记录；组队界面可选 reviewer；审批/裁决动作按角色显示。

## 8. 安全与合规要点

- 权限只收窄不放大：子智能体、外部作业、reviewer 三处都做服务端二次校验，不信任模型自述或客户端自报身份。
- 令牌最小权限：默认只读 + 限定 workspace/space + 可过期 + 可吊销；明文仅签发时显示一次。
- 审批可追溯：子智能体来源、外部令牌前缀、reviewer actor 全部进入审计/provenance。
- 防失控：并发、深度、超时、预算、输出上限、外部作业禁止递归。
- 现有 egress / 沙箱 / 审批三套防线不被绕过。

## 9. 文件改动清单

### P0（编码类子智能体 + 统一运行时）
| 文件 | 改动 |
|---|---|
| `coworker/agents/subagent_runtime.py`（新） | `SubagentRunner`、事件流、取消/超时/预算/并发/深度、结果契约、approval_bridge |
| `coworker/agents/subagent_roles.py`（新） | 内置角色 spec（explore/implementer/tester/reviewer）、工具集构建、提示词 |
| `coworker/tools/subagent.py` | `explore` / `delegate_parallel` 迁移到运行时；新增 `spawn_subagent` |
| `coworker/agent.py` | 按 `agent.subagents` / `subagent_roles` 注册工具；传入权限模式与审批桥 |
| `coworker/agents/base.py`、`coworker/personas/manifest.py`、`registry.py` | 新增可选 `subagent_roles` trait 与校验 |
| `coworker/events.py` | 子智能体事件类型 |
| `coworker/permissions.py` | 子引擎权限交集推导、审批委托钩子 |
| `coworker/provenance.py` | 子智能体变更来源标记 |
| `coworker/server/`（manager + routes） | 广播子任务事件、取消接口、审批桥接 |
| GUI（`surfaces/gui/src/`） | 子任务卡片（角色/状态/取消）、审批卡片来源徽标 |
| `tests/test_subagent_runtime.py`（新）、`tests/test_subagent.py` | fake provider：角色、权限矩阵、超时、取消、并发、深度、输出截断、兼容性 |

### P1a（外部 harness 调用子智能体）
| 文件 | 改动 |
|---|---|
| `coworker/subagents/`（新包：`tokens.py`、`jobs.py`、`service.py`、`mcp_server.py`） | 令牌、作业队列、执行服务、MCP 工具 |
| `coworker/server/routes/subagents.py`（新）+ 路由注册 | REST 接口与令牌鉴权 |
| `coworker/server/manager_subagents.py`（新） | 作业与 `SubagentRunner` 桥接、审批、审计 |
| `coworker/teams/cli.py` 或新 `cli_subagent.py` | `ocw subagent token|run|mcp` |
| GUI 设置页 | 开放面令牌列表、运行中作业、审批/拒绝/取消 |
| `tests/test_subagent_jobs.py`（新） | 令牌 scope、越权 workspace 拒绝、写任务审批、MCP 工具列表、取消与 TTL |

### P1b（团队独立 reviewer）
| 文件 | 改动 |
|---|---|
| `coworker/teams/model.py` | `Role.REVIEWER`、reviewer 迁移集合 |
| `coworker/teams/store.py` | 迁移权限矩阵、职责分离校验、有 reviewer 时 `review→done` 门禁 |
| `coworker/teams/tools.py` | `REVIEWER_VERBS`、角色过滤 |
| `coworker/teams/registry.py`、`server/manager_teams.py` | roster 纳入 reviewer、review 项唤醒、组队槽位、digest |
| `coworker/teams/tokens.py`、`mcp_server.py`、`cli.py`、`server/routes/teams_board.py` | reviewer 令牌与角色化工具/接口 |
| `coworker/personas/registry.py`、`manifest.py` | 接受 `team: reviewer` |
| `coworker/personas/builtin/code-reviewer/`（新）、`swe-lead` 提示词 | 内置评审 persona；lead 在有 reviewer 时走独立复核 |
| GUI 看板/组队组件 | reviewer 徽标、裁决记录、槽位选择 |
| `tests/test_teams_reviewer.py`（新） | 角色矩阵、职责分离、override 仅 USER、token/MCP 作用域 |

## 10. 分期计划

| 阶段 | 内容 | 估算 |
|---|---|---|
| **P0** | 统一运行时 + 编码类角色（explore 迁移 / implementer / tester / reviewer 子智能体）+ 权限桥 + GUI 卡片 + 测试 | 1.5–2 周 |
| **P1b** | 团队 `Role.REVIEWER` + `code-reviewer` persona + 看板/令牌/MCP + GUI + 测试 | 1–1.5 周 |
| **P1a** | 外部 harness 开放面（REST/MCP/CLI + 令牌 + 作业队列 + 审批） | 1–1.5 周 |

P1a 与 P1b 可并行，均依赖 P0 运行时。

## 11. 验收标准

1. **编码流水线**：主会话 spawn implementer 改代码 → tester 跑测试 → reviewer 审查；父上下文只收结构化结果，变更带 provenance。
2. **权限**：非 Auto 模式写操作弹出带子智能体标识的审批；子智能体无法获得父会话没有的工具/网络权限；只读角色硬阻断写入。
3. **失控保护**：超时、取消级联、深度/并发/预算上限生效，部分结果显式标注。
4. **外部 harness**：只读令牌经 MCP 提交 `explore`/`review` 任务并取回结果；未授权角色/工作区被拒；写任务触发桌面审批或凭显式 scope 执行；全程有审计。
5. **团队 reviewer**：worker 提交 review → reviewer 唤醒裁决 → 通过进 done / 打回进 in_progress；实现者不能自评；lead 不能绕过 reviewer 标 done（仅 USER 可 override）；无 reviewer 团队行为不变。
6. **指标**：子任务成功率、平均耗时、token 成本/任务、审批打断率、越权拦截数、审计可追溯性。

## 12. 后续（不在本期）

- 自定义子智能体模板与签名分发（复用 `personas/signing.py` 与 marketplace）。
- 更深编排（pipeline/review loop 一等公民、竞标/投票）。
- 动态团队扩缩容、跨团队协作、人工审批节点。
- 语音/富媒体任务与更多非编码角色（写作、数据分析）。

## 13. P0 实施记录（2026-12-26）

P0 已落地并通过测试：统一 `SubagentRunner` 运行时 + 编码类子智能体角色（explore / implementer / tester / reviewer）。

### 13.1 实际改动文件

| 文件 | 内容 |
|---|---|
| `coworker/agents/subagent_roles.py`（新） | `SubagentRole` 定义与四个内置角色（提示词、工具集、权限档、默认迭代/超时）；`normalize_roles`；`build_role_tools`（readonly / workspace / test 三档工具集） |
| `coworker/agents/subagent_runtime.py`（新） | `SubagentHost`、`SubagentLimits`、`SubagentRunner`、`_RecordingRegistry`、`_narrow_permissions`、审批桥（父 loop `run_coroutine_threadsafe`）、超时/取消/并发/深度/输出上限与 artifact 落盘、verdict/findings 解析、结果契约 |
| `coworker/tools/subagent.py` | 重写为运行时薄封装：保留 `build_explorer_engine` / `explorer_tools` / `delegate_parallel_tool` 兼容接口，新增 `spawn_subagent_tool`；`delegate_parallel` 支持子任务 `role` 与上限校验 |
| `coworker/agent.py` | 子智能体工具改在权限引擎之后注册；创建 `SubagentHost`（注入 permissions/approver/executor/allowed_roles）；注册 `spawn_subagent`；`engine.subagent_host` 挂载 |
| `coworker/engine.py` | `PermissionRequest.subagent` 字段；`PERMISSION_REQUIRED` 携带 `subagent:{run_id, role}`；`TurnEngine.run()` 绑定父 loop 并把运行时事件转成 `SUBAGENT_STARTED` / `SUBAGENT_FINISHED` 下发 |
| `coworker/events.py` | 新增 `SUBAGENT_STARTED` / `SUBAGENT_FINISHED` 事件类型 |
| `coworker/agents/base.py`、`coworker/agents/code.py` | `Agent.subagent_roles` trait；Code agent 默认开放全部四个编码角色 |
| `coworker/personas/manifest.py`、`registry.py` | 解析/校验 `subagent_roles`（`true` 或角色列表，未知角色报 `ManifestError`），经 `PersonaManifest` / `PersonaEntry` 透传到 `Agent` |
| `coworker/personas/builtin/{swe-worker,test-worker,change-worker,swe-lead}/manifest.md` | 声明 `subagent_roles: [explore, implementer, tester, reviewer]` |
| `surfaces/gui/src/{types.ts,hooks/useSessionConnect.ts,components/ApprovalCard.tsx,components/Transcript.tsx}`、`i18n/zh/cards.ts` | `subagent_started/finished` 事件处理、`subagent` 会话项卡片、审批卡片来源徽标（`approval-subagent`）、中文文案 |
| `tests/test_subagent_runtime.py`（新） | 13 项测试：角色/工具集收窄、权限交集不收窄、结构化结果、审批上抛与来源、无审批拒绝、reviewer verdict/findings、超时、深度/角色/空任务校验、输出上限 artifact、事件、引擎注册、manifest trait |

### 13.2 与设计稿的收敛与偏差

1. **reviewer 子智能体为只读静态评审**：P0 未给 reviewer 挂 shell（避免只读角色执行命令的权限歧义）；测试执行由 `tester` 角色承担。`verdict` 由报告末尾 `VERDICT: PASS|REJECT` 解析，`findings` 按 `- [severity] path:line — note` 行解析。
2. **审批继承**：写型角色在父会话非只读模式下继承父模式，写/执行审批经桥接上抛父会话卡片（payload 带 `subagent:{run_id, role}`）；子引擎未挂独立 Auto-Approve reviewer，因此父会话 `AUTO_APPROVE` 下的子智能体审批仍走父 approver 卡片（偏安全，不收窄也不放大权限）；父会话只读（DISCUSS/PLAN）时写型角色也被降为 PLAN。
3. **事件时机**：`SUBAGENT_STARTED` / `SUBAGENT_FINISHED` 由父 `TurnEngine.run()` 在工具波次结束后的下一个父事件处统一 drain 下发（非逐 token 实时）；`SubagentHost.cancel(run_id)` 已提供线程安全取消能力，服务端取消路由与 GUI 取消按钮留待 P1。
4. **provenance**：P0 在结果中返回 `changes` 与 `run_id`，并在审批事件/卡片携带 `subagent:{run_id, role}`；未写入父会话的 `provenance.SessionFiles`（留待 P1 与团队看板打通时统一处理）。
5. **预算**：`usage` 当前只含 `duration_ms`；token 计费未接入，由 `max_iterations`、`timeout_s`、并发（会话 4 / 全局 8）、深度（默认 1）、单次 `delegate_parallel` 上限 8 约束。
6. **工具注册范围**：所有 `subagents=True` 且带工作区的 persona 都会注册 `spawn_subagent`；可用角色由 `subagent_roles` 决定（未声明时仅 `explore`）。Code agent 与 swe/test/change-worker、swe-lead 已开放四个编码角色。

### 13.3 验证结果

- `pytest tests/test_subagent_runtime.py tests/test_subagent.py tests/test_persona_manifest.py tests/test_persona_registry.py tests/test_builtin_personas.py -q`：**72 passed**。
- `ruff check`（全部改动 Python 文件）：**All checks passed**。
- GUI `tsc --noEmit`：**exit 0**（临时复用 `openworker-0.2.1` 的 `node_modules`，因本仓库 GUI 未安装依赖；vitest 在该 Node 环境因 undici 兼容问题无法启动，未作为验证依据）。

## 14. P1b 实施记录（2026-12-26）

P1b 已落地：团队独立 reviewer 角色（`Role.REVIEWER` + `team: reviewer` persona + 看板/令牌/MCP/REST/CLI/GUI 适配）。

### 14.1 实际改动文件

| 文件 | 内容 |
|---|---|
| `coworker/teams/model.py` | 新增 `Role.REVIEWER = "reviewer"`、`REVIEWER_TARGETS = {DONE, IN_PROGRESS}` |
| `coworker/teams/store.py` | 新增 `team_reviewers` 表与 `register_reviewer / unregister_reviewer / reviewers / has_reviewer`；`_check_transition_authority` 增加 reviewer 规则（仅 `review → done\|in_progress`、不得评审自己为 assignee 的项）与职责分离规则（board 配备 reviewer 后 `LEAD` 不能 `review→done`，仅 reviewer 或 `USER` 可）；`feed_for` 为 reviewer 投递 `review` 状态项的全部事件及所有进入 `review` 的转换事件 |
| `coworker/teams/registry.py` | `Team.reviewers` 字段（持久化/加载，兼容旧 teams.json）；`for_worker_session` 包含 reviewer，新增 `for_reviewer_session`；`create(..., reviewers=...)` |
| `coworker/teams/tools.py` | 新增 `REVIEWER_VERBS = ("list_items", "transition", "comment")`，按角色选择 verb 集 |
| `coworker/teams/journal.py` | reviewer 可读全部 case（同 user/lead 视图），不可 grant/revoke |
| `coworker/teams/cli.py` | `token mint --role` 增加 `reviewer` |
| `coworker/teams/mcp_server.py` | reviewer 专用 instructions；`board_create` / `board_claim` 对 reviewer 不注册（`board_assign/link/policy` 仍仅 lead/user）；`board_move` 说明补充 reviewer 语义 |
| `coworker/server/manager_teams.py` | `_team_tools_for` / `_chat_identity` 支持 reviewer（actor role=REVIEWER，看板绑定同一 actor id）；`team_options` 返回 `role` 字段并包含 reviewer persona；`create_team` 接受 `team: reviewer` 成员、预生成会话（`record.team.role = "reviewer"`）、向 `team_store` 注册 reviewer、返回 `reviewers` 列表与说明；`team_tick` 唤醒 reviewer；`_team_digest` 为 reviewer 生成 `[Reviewer]` 提示；`_roster_note` 展示 reviewer |
| `coworker/server/manager_sessions.py` | `_session_team_row` 对 reviewer 显示待审数量与 `review`/`idle` 状态 |
| `coworker/personas/manifest.py`、`registry.py`、`coworker/agents/base.py` | `VALID_TEAM` 增加 `reviewer`；reviewer persona 不在 solo 选择器显示（与 worker 一致）；`team` trait 注释更新 |
| `coworker/personas/builtin/code-reviewer/manifest.md`（新） | 内置独立评审 persona：`team: reviewer`、`ships: false`（与其它团队角色一致，发布版不列出，`OPENWORKER_UNSHIPPED=1` 可见）、只读工具集（`code_files, git, search, todo`）、`subagent_roles: [explore, reviewer]`、评审流程与 PASS/REJECT 裁决提示词 |
| `surfaces/gui/src/types.ts`、`App.tsx`、`components/Sidebar.tsx` | `team.role` 联合类型加入 `"reviewer"`；reviewer 会话与 worker 一样嵌套在 lead 下、不作为 lead 判断、看板 actor → 会话匹配包含 reviewer |
| `tests/test_teams_reviewer.py`（新） | 14 项测试：pass/reject、仅 review 项与合法目标、不得自评、有 reviewer 时 lead 不能签收/user 可 override、无 reviewer 团队保持旧行为、reviewer 不能 create/claim/assign/link、可见性与唤醒/评论唤醒、工具面按角色过滤、registry 持久化、reviewer 令牌、MCP reviewer 工具面、`code-reviewer` persona、`team: reviewer` 解析、`create_team` 预生成并注册 reviewer |

### 14.2 收敛与遗留

1. **`code-reviewer` 标记 `ships: false`**：与 swe-lead / swe-worker 等团队角色一致，发布构建的 persona 列表保持不变（否则 `test_release_lineup` 失败）；内测构建设 `OPENWORKER_UNSHIPPED=1` 可见。用户自行安装的 `team: reviewer` persona 同样可参与组队。
2. **reviewer 可见全板**：`list_items` 仅对 worker 做切片过滤，reviewer 拥有看板级只读视图（否则无法核对验收标准与链接项）；其写权限只有 `review→done/in_progress` 与评论两类，其余由 store 二次校验拒绝。
3. **职责分离校验**：reviewer 不得评审 `assignee == 自己的 actor id` 的项；因 reviewer 不能创建/认领/改派，creator 维度暂无意义。
4. **动态增删 reviewer**：当前仅在组队（`create_team`）时编入并注册到 `team_store`；运行中增删成员属 P2。
5. **GUI**：仅做了 `tsc` 类型层适配（reviewer 嵌套展示、lead 判定、actor 反查会话）；vitest 在该 Node 环境因 undici 兼容问题无法启动，未作为验证依据；看板中的 reviewer 徽标与裁决记录展示留待后续 UI 迭代。

### 14.3 验证结果

- `pytest tests/test_teams_reviewer.py tests/test_persona_registry.py tests/test_builtin_personas.py tests/test_team_open_surface.py -q`：**59 passed**；此前的团队/persona 全量组合（12 个测试文件，171 项）中唯一失败项 `test_release_lineup` 已通过 `ships: false` 修复并复测通过。
- `ruff check`（teams/、manager_teams、manager_sessions、ws_prompts、personas、agents/base、测试）：**All checks passed**。
- GUI `tsc --noEmit`：**exit 0**（临时复用 `openworker-0.2.1` 的 `node_modules` 并已清理链接）。

## 15. P1a 实施记录（2026-12-26）

P1a 已落地：外部 harness 通过 REST / MCP / CLI 提交子智能体作业（`ows_` 令牌 + 作业存储 + 审批 + 审计）。

### 15.1 实际改动文件

| 文件 | 内容 |
|---|---|
| `coworker/subagents/tokens.py`（新） | `SubagentTokens`：`ows_` 令牌（sha256 存储、明文仅签发时显示一次）；绑定 `actor`、`allowed_roles`（默认 `explore,reviewer`）、`workspace`、`permission_ceiling`（默认 `readonly`，写需显式 `workspace_write`）、`label`、`expires_at`；支持过期判定与按前缀吊销 |
| `coworker/subagents/jobs.py`（新） | `JobStore`：作业 JSON 持久化（`data_dir/subagent_jobs.json`）；字段 `job_id/token_prefix/actor/role/task/criteria/files/workspace/timeout_s/status/created_at/started_at/finished_at/approval_item_id/cancel_requested/error/result`；`cleanup(ttl)` 清理过期终态作业 |
| `coworker/subagents/service.py`（新） | `SubagentService`：提交校验（角色在令牌 allowlist、任务非空、工作区存在、每令牌每分钟限流）；写角色需 `workspace_write` 否则直接 `denied`；非 Auto 模式下写作业创建桌面 Inbox 审批卡（隐藏会话 `__subagent_harness__`），`pending_approval` 等待 `allow/deny`，超时自动拒绝；复用 `SubagentRunner` 在线程池执行（`depth=0`、审批已获准后内部写调用 `_allow_once`）；运行中取消通过 `SubagentHost.cancel(run_id)` 级联；每次提交/审批/完成/取消写审计（`connector=subagents, tool=subagent_job`） |
| `coworker/subagents/client.py`（新） | `SubagentClient`：REST 客户端（submit/status/result/cancel/list） |
| `coworker/subagents/mcp_server.py`（新） | stdio MCP 服务：`subagent_submit` / `subagent_status` / `subagent_result` / `subagent_cancel`（`ocw subagent mcp --url --token`） |
| `coworker/subagents/cli.py`（新） | `ocw subagent` 子命令：`token mint/list/revoke`（本地注册表，`--actor/--roles/--workspace/--scope/--label/--expires/--db`）、`run`（`--wait` 轮询终态）、`status`、`result`、`cancel`、`list`、`mcp`；`--url/--token` 或 `OCW_SUBAGENT_URL/OCW_SUBAGENT_TOKEN`，本地缺省自动发现 sidecar |
| `coworker/server/manager_subagents.py`（新）+ `manager.py` | `SubagentsMixin.subagent_service()` 懒构造服务（注入 `data_dir/provider/model/mode/audit_store/inbox/session_store`）；`manager.aclose()` 关闭执行器 |
| `coworker/server/routes/subagents.py`（新） | 外部接口（Bearer `ows_`）：`POST /v1/subagents/jobs`、`GET /v1/subagents/jobs`、`GET /v1/subagents/jobs/{id}`、`GET /v1/subagents/jobs/{id}/result`、`POST /v1/subagents/jobs/{id}/cancel`；本机管理接口（sidecar token）：`GET/POST /v1/subagents/tokens`、`POST /v1/subagents/tokens/revoke`、`GET /v1/subagents/admin/jobs` |
| `coworker/server/app.py` | 注册 subagents 路由；sidecar 中间件对 `/v1/subagents/jobs` 豁免（由 `ows_` bearer 令牌自行鉴权），管理接口仍受 sidecar token 保护 |
| `coworker/teams/cli.py` | `ocw` 解析器挂载 `add_subagent_parser(sub)` |
| `tests/test_subagent_jobs.py`（新） | 18 项测试：令牌签发/解析/过期/吊销/校验；explore 作业完成与审计；角色/工作区/任务校验；写角色需 `workspace_write`；写作业审批 allow → 完成并落盘、填满 `changes`；审批 deny / 超时 → `denied`；Auto 模式免审批运行；`pending_approval` 取消并关闭 Inbox 项；每令牌限流；JobStore TTL 清理；REST 鉴权边界（外部令牌 vs sidecar）、管理端点、作业生命周期与令牌隔离；写作业待审批可见且可取消；MCP 四个工具；CLI 解析与 token mint/list |

### 15.2 收敛与遗留

1. **写作业审批的实现**：复用桌面 Inbox 审批队列（`kind=approval`，挂在隐藏内部会话 `__subagent_harness__` 上，避免 Inbox 孤儿清理；`inbox.resolve("allow")` 放行、其余拒绝；超时自动 `deny`）。未新增独立的 GUI 设置页：令牌/作业管理目前经带 sidecar token 的 `/v1/subagents/tokens*`、`/v1/subagents/admin/jobs` 与 CLI 提供；设置页 UI 展示留待后续。
2. **Auto 语义**：以服务端 `SessionManager.mode` 为准（`AUTO_APPROVE` / `BYPASS_APPROVALS` 写作业免审批卡；其它模式必须人工批准）。单次人工批准后，作业内后续写/执行调用以 `ONCE` 自动转发给子引擎（仍受 PermissionEngine 硬下限拦截）。
3. **运行中取消**：通过 `SubagentHost.cancel(run_id)` 线程安全取消子 turn；未开始（queued / pending_approval）立即置 `cancelled` 并关闭 Inbox 项；若子 turn 已自然完成且 `ok=True`，竞态下最终状态以完成为准。
4. **外部作业禁止递归**：外部作业 `depth=0`，且角色工具集本身不含子智能体工具，无法再派生。
5. **TTL**：提交时顺带清理超过 24h 的终态作业（`jobs_ttl_s`）；未做后台定时清扫。
6. **审计**：使用现有 `AuditStore`（`connector=subagents`、`tool=subagent_job`、`call_id=job_id`），参数中只记录 role/actor/token prefix，不落任务正文。

### 15.3 验证结果

- `pytest tests/test_subagent_jobs.py tests/test_subagent_runtime.py -q`：**31 passed**。
- `ruff check`（subagents/、manager_subagents、routes/subagents、manager/app/teams.cli、测试）：**All checks passed**。

## 16. P2 实施记录（2026-12-26）

P2 已落地：动态团队扩缩容 + 自定义子智能体角色模板（随 persona 包分发）。

### 16.1 动态团队扩缩容

| 文件 | 内容 |
|---|---|
| `coworker/teams/registry.py` | `add_member(team_id, member, role)`（同 actor 替换后追加，持久化）、`remove_member(team_id, actor)` → `(team, member, role)` |
| `coworker/server/manager_teams.py` | `add_team_member(session_id, {persona, name?, model?, reason?})`：与 create_team 同源的 fail-closed 校验（`team: worker\|reviewer`、callname 唯一/合法）、预生成空闲会话、`set_team`、reviewer 额外注册到 `team_store` 并 `kick_team_tick()`（新 reviewer 立即接管待审项）；`remove_team_member(session_id, actor)`：worker 仍有 open/in_progress/blocked 项时拒绝并回滚 roster（返回待处理项清单），reviewer 移除同时 `unregister_reviewer`（职责分离自动解除），随后删除预生成会话；新增 lead 工具 `team_add_member` / `team_remove_member`（risk=medium，与 steer 同层注册） |
| `coworker/server/routes/teams_board.py` | `POST /v1/teams/{lead_session_id}/members`、`DELETE /v1/teams/{lead_session_id}/members/{actor}`（sidecar token，用户侧操作） |

语义决策：初始组队仍走 `propose_team` 审批门（成本决策）；运行中增删单个成员为 lead 权限动词（同 assign/steer 一层），用户经 REST 直接操作。

### 16.2 自定义子智能体角色模板

| 文件 | 内容 |
|---|---|
| `coworker/agents/subagent_roles.py` | `SubagentRole` 扩展 `capability_ids` / `source` / `is_custom`；`parse_role_template`（frontmatter-markdown：`id/name/description/permission_profile(必填: readonly\|workspace_write)/tools(目录能力 id，校验)/max_iterations/timeout_s`，正文即角色提示词；解析严格，坏模板 raise `RoleTemplateError`）；`load_role_templates(dir)` 加载 `<persona>/subagent_roles/*.md`；`build_role_tools` 自定义角色经 `catalog.expand` 展开（上下文缺失的能力跳过，与 persona 同规则） |
| `coworker/personas/manifest.py` | `PersonaManifest.role_templates`；`load_manifest_file` 先加载模板再解析 manifest（`subagent_roles` trait 可引用本包模板 id，未知 id 仍 `ManifestError`）；`to_agent()` 透传 |
| `coworker/agents/base.py`、`subagent_runtime.py`、`agent.py`、`tools/subagent.py` | `Agent.role_templates`；`SubagentHost.role_registry = 内置 ROLES ∪ 模板`，`allowed_roles` 按注册表过滤（persona 不能运行未声明的角色）；runner 按 host 注册表查角色；引擎装配传 `extra_roles` |

分发：模板随 persona 目录（bundle）一同安装/更新，复用现有 persona 安装同意与 `signing.py` 签名体系，模板本身不单独签名；内置四角色行为不变。

### 16.3 验证结果

- `pytest tests/test_custom_roles.py tests/test_team_scaling.py -q`：**27 passed**（模板解析/包加载/trait 校验/自定义角色 spawn 与只读硬阻断/未声明角色拒绝；registry 持久化、加 reviewer 即时职责分离、移除 reviewer 恢复 lead 验证、活跃 worker 拒绝移除+回滚、校验分支、lead 工具注册与往返、REST 成员端点）。
- 回归：`pytest tests/test_subagent_runtime.py tests/test_subagent.py tests/test_subagent_jobs.py tests/test_teams_reviewer.py tests/test_team_store.py tests/test_team_wake.py tests/test_team_open_surface.py tests/test_persona_manifest.py tests/test_persona_registry.py tests/test_builtin_personas.py -q`：**156 passed**。
- `ruff check`（全部 P2 改动文件）：**All checks passed**。

### 16.4 收敛与遗留

1. GUI 未加团队成员管理界面（REST/lead 工具已可用）；看板/团队面板的“添加成员”入口留待 UI 迭代。（后续已在 §17 补齐）
2. 移除成员会删除预生成会话（含其 Inbox 项清理）；worker 会话的 workspace 为 lead 真实项目目录，`delete_session` 的 scratch 清理不会触及。
3. §12 其余项（pipeline/review loop 一等编排、跨团队协作、人工审批节点、非编码角色）仍按后续排期。（pipeline 已在 §18 落地；人工审批经既有 USER 看板面覆盖；竞标/投票已在 §19 落地）

## 17. 引擎侧小遗留：子智能体 provenance 与 token 用量回流（落地）

P2 §16.4 之外的引擎侧收尾：子智能体（P0 runtime）完成的运行此前只返回报告文本，
**它创建/下载的文件不进父会话的 provenance 记录**（父回合随后执行该文件时，取证链与
fetch-then-execute 地板看不到它），**它消耗的 token 也不计入父会话用量**（预算与上下文指标少计）。
本轮把这两类事实从子运行回传并吸收进父 `TurnEngine`。

### 17.1 数据流

| 层 | 改动 |
|---|---|
| `coworker/provenance.py` | `SessionFiles.snapshot() -> {resolved_path: origin_kind}`；`SessionFiles.adopt(files, step=)` 把子运行记录并入父会话（更新优先，后写覆盖）；`Origin`/`WRITTEN`/`DOWNLOADED` 词汇不变 |
| `coworker/agents/subagent_runtime.py` | 子运行收尾时取子引擎的 `provenance_snapshot()` 与 `session_tokens`，放入 `result["files"]`、`result["usage"]["tokens"]`，并随 `phase="finished"` 的 `SubagentEvent.data` 一起发出（仅非空时携带，不扰旧断言） |
| `coworker/engine.py` | 公开 `TurnEngine.session_tokens` 属性与 `provenance_snapshot()`；新增 `_absorb_subagent_result(data)`：把 `files` 的 `adopt(...)` 记入父 `_agent_files`（`step=self._step`），把 `tokens` 加到 `_session_tokens` 并经 `budget.record(...)` 记账（与 per-turn 记录同一 try/except 边界）；在 `run()` 的事件循环中，每 `drain` 到 `phase == "finished"` 的 `SubagentEvent` 先吸收再 `yield _subagent_event(se)` |

### 17.2 语义要点

- **失败/超时/取消的子运行也回传已产生的 facts**：`child_files` / `child_tokens` 在 `result` 构建前取（`engine.provenance_snapshot()`、`engine.session_tokens` 的当前值），不依赖 `ok`；子运行已写入并产生的 tokens 真实存在，必须计入。
- **不泄漏给模型**：`files` 与 `tokens` 仅用于回传/记账；`subagent_finished` 事件到 GUI 的 `useSessionConnect` 只取既有字段（`status/summary/verdict/duration_ms`），不展示路径。
- **失败安全**：`adopt`、`budget.record` 均包在 `try/except`（与 engine 既有边界注释一致）；子引擎未构造/参数异常时 `child_files={}`、`child_tokens=0`。
- **没有 provenance 自污染**：`adopt` 只把子记录合进父表，不改变子引擎自身记录；`step` 取父当前步，保证 `Match.steps_ago` 语义（“刚创建”）。

### 17.3 验证结果

- `pytest tests/test_subagent_runtime.py -q`：**15 passed**（新增 `test_runner_hands_back_files_and_tokens`：写文件子运行 → `result["files"]` 与 `usage["tokens"]` 非空、`finished` 事件携带同样字段；新增 `test_parent_engine_absorbs_child_handoff`：父 `TurnEngine._absorb_subagent_result` 后 `session_tokens` 增加、`provenance_snapshot()` 可见子创建文件）。
- 回归：`pytest tests/test_provenance.py tests/test_engine.py tests/test_budget.py tests/test_token_usage.py tests/test_subagent.py tests/test_subagent_jobs.py tests/test_approval_integrity.py -q`：**103 passed**。
- `ruff check coworker/engine.py coworker/provenance.py coworker/agents/subagent_runtime.py tests/test_subagent_runtime.py`：**All checks passed**。
- `python tools/typecheck.py`：无新增类型错误（ratchet 通过）。

### 17.4 收敛与遗留

1. `test_subagent_runtime.py` 的 `_text_turn`/`_tool_turn` 现在附带 `TokenUsage`（此前为 `None`），使 token 回流路径可测；断言 `duration_ms` 等既有字段不受影响。
2. 该 token 记账为**整数总 token 数**（input+output+cache_read+cache_write），不含 per-model 拆分的 sidecar；若要按模型归类消费，需要事件携带 per-model 明细（本轮未做）。
3. 子运行创建文件写入父 `SessionFiles` 后，父引擎的 read-before-write 仅按父自身的 read 记录判断（子读过的文件父不自动视为已读）——`adopt` 只合并“创建” provenance，不合并读记录，避免越权改写子运行的读上下文。

## 18. P3 实施记录：pipeline/review loop 一等编排

### 18.1 设计（与既有机制的关系）

- **流水线 = 阶段链，复用全部既有机制**：每个阶段是一个普通工作项（title + criteria + assignee），`blocks` 链连接；推进不是新状态机——阶段 `done` 是唯一推进信号，而 `done` 本身就是验证门（reviewer 在场时只有其裁决或 USER 能签收，P1b 的职责分离原样生效），所以门禁自动跨阶段串联。
- **第二个事实来源被拒绝**：流水线状态从阶段项的 state 派生（`running/done/canceled`），不另存字段；创建即快照阶段规约（item id、声明 assignee）进 `PIPELINE_CREATED` 事件，`PIPELINE_ADVANCED` 事件记录“哪一步、为何、交给谁”，链校验/rebuild 原样可用。
- **推进即指派**：`PIPELINE_ADVANCED` 复用 `ITEM_ASSIGNED` 的投影与 feed 语义（新指派的唤醒由既有管线送达），只是 actor 记为 `pipeline`（role=SYSTEM，不可 transition 任何项，仅记账身份）。

### 18.2 改动文件

| 文件 | 改动 |
|---|---|
| `coworker/teams/store.py` | `PIPELINE_CREATED`/`PIPELINE_ADVANCED` 事件与投影（`team_pipelines`/`team_pipeline_stages` 表，rebuild 参与重放）；`create_pipeline`（先验证全部阶段再创建，坏批次零创建；stages 链 blocks 链接；阶段 0 立即指派）；`get_pipeline`/`list_pipelines`（状态派生 + 当前阶段）；`_advance_pipeline`（done 时同锁推进下一阶段：仅当阶段 open+unassigned 且声明了 assignee）；`transition` 在 `→done` 时同事务调用推进 |
| `coworker/teams/tools.py` | lead 动词集 + `create_pipeline`（显式 schema，保留嵌套阶段 `title` 参数）/`list_pipelines`；`_CREATE_PIPELINE_SCHEMA` |
| `coworker/teams/dialect.py` | Protocol + Local + Remote 增加 `get_pipeline`/`create_pipeline`/`list_pipelines`（Remote 走 `/v1/board/pipeline(s)`） |
| `coworker/teams/mcp_server.py` | lead/user 角色新增 `board_create_pipeline`/`board_pipelines` MCP 工具 |
| `coworker/server/manager_teams.py` | `session_pipelines`/`create_session_pipeline`（用户侧，act as USER）；唤醒 digest 新增 `pipeline_advanced` 分支：新指派者收到可执行的 assignment 行（阶段号/名称/Done when），lead 收到进展行 |
| `coworker/server/routes/teams_board.py` | `GET/POST /v1/sessions/{id}/pipelines`（用户侧）；`GET /v1/board/pipelines`、`GET /v1/board/pipeline`、`POST /v1/board/pipelines`（开放面，lead/user 令牌可建，store 二次校验） |
| `coworker/teams/cli.py` | `ocw pipeline list [--id N]`、`ocw pipeline create NAME --stages <json|file>`（utf-8-sig 容忍 BOM；输出 ASCII 友好） |
| `tests/test_team_pipeline.py`（新） | 15 项测试 |
| `tests/test_team_board.py`、`tests/test_team_open_surface.py` | lead 工具集断言更新；CLI pipeline 命令测试 |
| `tests/data/route_inventory.txt` | 基线重生成（239 路由） |

### 18.3 验证结果

- `pytest tests/test_team_pipeline.py -q`：**15 passed**（创建校验/零创建、只指派阶段 0、done 推进+wake feed、reviewer 门禁跨阶段串联、打回不推进、取消阶段流水线停摆与恢复、手工指派不被覆盖、非流水线项不受影响、list/get、rebuild+链校验、工具面/schema、digest 播报、REST 用户侧与开放面 403）。
- 回归：`pytest tests/test_team_board.py tests/test_team_store.py tests/test_team_wake.py tests/test_teams_reviewer.py tests/test_team_scaling.py tests/test_team_open_surface.py tests/test_team_journal.py tests/test_route_inventory.py tests/test_manager_contract.py -q`：**122 passed**。
- `ruff check`：All checks passed；`python tools/typecheck.py`：ratchet 通过。

### 18.4 收敛与遗留

1. **人工审批节点**：流水线阶段进入 `review` 后，USER 经 GUI 看板/REST（`board_transition`，act as USER）即完成人工裁决——现有审批面已覆盖，无需新代码；若需要“必须人工签收”的阶段门（禁止 reviewer 自动通过），后续可在阶段规约加 `gate: user`。
2. 阶段打回（review→in_progress）与取消即停链：无自动重试/回退语义，与看板“打回即靠 assignee 消化”的原则一致。
3. GUI 看板尚未渲染流水线分组视图（阶段链的 blocks 链接与 pipeline 端点已就绪）；`create_pipeline` 工具/CLI/REST 三入口均已可用。（后续已在 §19.2 补齐）
4. 竞标/投票与跨团队协作仍按 §12 排期。（竞标/投票已在 §19.1 落地；跨团队协作收敛为既有开放面机制，见 §19.4）

## 19. 实施记录：竞标/投票 + GUI 流水线视图 + 跨团队协作收敛

### 19.1 竞标与投票（意见收集，区别于裁决状态机）

两个新事件沿用同一条哈希链日志与“投影”纪律，但**都不改变状态机**——裁决仍只有
`review→done`（transition）一条路，意见类动词只是把事实记在案上：

- **竞标（`item_bid`）**：worker 对 `open` 且未指派的项提交“我合适 + 预估”（note +
  estimate）；每个 worker 每项一份在席竞标（重投覆盖）；lead 在开放项上决策（assign 或
  claim 照旧）。lead 的订阅 allowlist 加 `item_bid`——竞标即决策类新闻，唤醒 lead。
- **投票（`item_voted`）**：任一团队成员（user/lead/reviewer/worker）对未结项投
  approve/reject + note，每人一票、后投覆盖；汇总（approve/reject 计数 + 逐条意见）
  从聚合表读出。投票**不是裁决**：review→done 仍由门禁持有者决定——职责分离与紧急
  override 语义原样生效。`item_voted` 同样进 lead 订阅（唤醒带实时 tally）。
- 投影纪律：`team_bids`/`team_votes` 聚合表由 `_apply` 折叠（每人每项一行，UPSERT），
  `rebuild()` 重放复现；`verify_chain` 不变。

| 面 | 改动 |
|---|---|
| `teams/store.py` | `bid`/`bids`、`vote`/`votes` + 两张聚合表 + 订阅 allowlist 扩展 |
| `teams/tools.py` | worker：`bid`/`vote`/`votes`；reviewer：`vote`/`votes`；lead：`vote`/`votes`/`list_bids` |
| `teams/dialect.py`、`mcp_server.py`、`routes/teams_board.py` | 同面同步：`POST /v1/board/items/bid`、`GET .../bids`、`POST .../vote`、`GET .../votes`；MCP `board_bid`（worker）/
`board_vote`/`board_votes`（全员）/`board_bids`（lead） |
| `server/manager_teams.py` | digest 新增 `item_bid`（含 estimate 与决策提示）与 `item_voted`（含实时 tally）分支 |

### 19.2 GUI 流水线分组视图

- `useBoard` 与 board 同周期拉取 `GET /v1/sessions/{id}/pipelines`（board 刷新即流水线刷新——
  done 推进会改链）；空数组不渲染。
- `BoardOverlay` 顶部新增流水线块：每个 pipeline 一张卡（名称 + 状态），阶段横排 chips
  （序号 + 标题 + state），**当前阶段高亮**、完成阶段划线；点击阶段 chip 复用 `openItem`
  在右侧详情面板打开该阶段的工作项（时间线/评论/裁决全量可见）。
- i18n 新 key 已入 zh 词典；e2e 兜底路由（无 pipelines 时 catch-all `{}` → `?? []`）保证
  既有 board 测试不受影响。

### 19.3 验证结果

- `pytest tests/test_team_bid_vote.py -q`：**12 passed**（竞标角色/内容/已指派/非 open 拒绝、
  重投覆盖、双竞标、lead 唤醒、指派仍是唯一开工门；投票 tally/后投覆盖/角色矩阵/maybe 拒绝/
  settled 拒绝、意见不改状态、rebuild 复现、voter 不自唤醒；工具面角色矩阵；REST 双端点 +
  结构化 400）。
- `pytest tests/test_team_pipeline.py tests/test_team_board.py tests/test_team_wake.py
  tests/test_teams_reviewer.py -q`：45 passed（回归，含 lead 工具集断言更新与 digest 分支）。
- GUI：`tsc` 0 错；`vitest` **243 passed**（useBoard mock 补 `sessionPipelines`）；`check_i18n`
  全部已译。
- `ruff` 全仓 All checks passed；`tools/typecheck.py` ratchet **397 == 397**（修掉 digest 新分支的
  `int(item_id)` None 传参后达标）；路由基线重生成 **244 routes**。

### 19.4 跨团队协作：收敛为既有开放面机制（不新增原语）

跨团队协作在现有架构下已有三条真实通道，本轮将其文档化收敛而非再造：

1. **开放面身份**（OPE-100）：另一团队的成员经 `ocw board token --actor … --role …` 加入
   本团队的 board 作 worker/reviewer——身份由令牌绑定、权威由 store 把关，与本地成员
   完全同权同责。竞标/投票对开放面成员原样可用（REST/MCP/CLI 全部同面）。
2. **journal case 跨板存活**：case 键控于 journal store 而非 board——两个团队对同一
   case 追加 finding/decision 即知识共享，case 生命周期不随 board 死亡。
3. **流水线阶段指派外部 actor**：`assign`/pipeline 阶段声明 accept 任意 actor id——
   把某阶段交给另一团队的代表（其以开放面身份工作）即可实现跨团队接力。

不做 `blocks` 跨 space 链接：状态机与投影视图均按 space 键控，跨 space 依赖会让两个
独立板的生命周期互相钩住；外部协作走开放面身份即可表达。

## 20. 实施记录：非编码 persona 的通用子智能体角色

### 20.1 设计

P2 的自定义角色模板机制（parse/bundle/trait 校验/registry 过滤）本就 persona 无关——
阻碍在于**内置角色全部是编码语境**（explore/implementer/tester/reviewer 的提示词与工具
面都围绕 repo），非编码 persona 即使声明 `subagents: true` 也只能拿到“代码探索者”。
本轮补上知识工作角色的内置集，与自定义模板同一条目录能力路径：

| 角色 | profile | 目录能力 | 提示词语境 |
|---|---|---|---|
| `researcher` | readonly | `files` + `search` | 本地资料调研：读/搜 workspace 材料，引用出处，不写文件 |
| `writer` | workspace_write | `files` + `todo` | 文档/报告/公告写作：先读材料再落笔，主张必须有源；写需审批 |
| `analyst` | workspace_write | `files` + `shell` | 数据分析：读数据文件、跑小脚本交叉验证、报告带可复现命令；不改源数据 |
| `transcriber` | workspace_write | `voice_local` + `voice` + `files` + `media` | 音频/视频转写：离线优先（`transcribe_audio_local`），云端需明确授权；视频可 `inspect_video`+`extract_frames` 看图、音轨转写 |

- `GENERAL_ROLES = ("researcher", "writer", "analyst", "transcriber")`：与 `CODING_ROLES` 并行、不相交；
  `manifest` 的 `subagent_roles` 校验集 = CODING + GENERAL + 本包自定义模板 id（懒导入，
  保持 manifest→agents 循环断开）。
- 三个角色用 `capability_ids` 声明工具（与自定义模板同路径）：catalog 的写地板、权限窄化、
  审批桥全部原样生效——`researcher` 在子引擎 PLAN 模式下写调用被硬阻断。
- 内置 persona 开箱示例：`creator`（插件创作）启用 `subagent_roles: [researcher, writer]`——
  调研现有 bundle/目录 + 撰写文档，而不是误用代码探索者。
- **新增 vetted catalog 能力**（平台封闭目录的正确扩展方式）：
  - `media`（READ）：`inspect_media` —— 音频/图片/视频文件的纯本地元数据（WAV 时长/
    采样率，PNG/GIF/JPEG 尺寸，mp3/ogg/flac/matroska 魔数；无法廉价解析的格式诚实降级），
    纯标准库、零新依赖、零字节外发；**`view_image`（vision）** —— 把 workspace 内的图片
    （png/jpeg/gif/webp，≤5MB）读入模型上下文（返回 `_image_url` data-URL sidecar，引擎
    提升为紧跟在 tool 结果后的 user vision 消息，base64 不进入 tool 文本）；非 vision 模型
    由既有 `_outbound_messages` 能力检查自动降级为占位符；路径安全同 read_file（含 state-dir 拒绝）；
    **`inspect_video` / `extract_frames`（视频，§20.5）** —— ffprobe 元数据 + ffmpeg 等距抽帧
    （`_image_urls` → 一条多图 vision 消息），缺 ffmpeg/ffprobe 时 fail-closed。
  - `voice`（READ + EGRESS）：`transcribe_audio` —— 经配置的 OpenAI 兼容端点转写音频
    （mp3/mp4/mpeg/mpga/m4a/wav/webm，≤25MB）。复用聊天 provider 的同一条 key 解析
    （env → SecretStore `provider:openai`）、兼容端点 `base_url` 与 net-trust 证书链；
    无 key 时 fail-closed。**设计上即出口**：音频内容上传到该端点——这是 catalog 里
    唯一以“把用户内容送出机器”为目的的工具，风险类标注 EGRESS 并在工具描述与角色
    提示词（“UPLOADS”）双重明示。桌面壳的听写是另一回事：whisper-rs 本地
    录音不上传，与本工具无关。
  - `voice_local`（READ，§20.5）：`transcribe_audio_local` —— 完全离线转写，按序探测
    本机 whisper 后端（faster-whisper / openai-whisper / whisper.cpp CLI），全部缺席时
    fail-closed；与 `voice` 分属两个能力，只要本地的 persona 可只声明 `voice_local`。

### 20.2 改动文件

| 文件 | 改动 |
|---|---|
| `coworker/agents/subagent_roles.py` | 三个通用角色的提示词 + ROLES 注册（capability_ids 声明）+ `GENERAL_ROLES` |
| `coworker/personas/manifest.py` | `subagent_roles` 校验集加入 GENERAL_ROLES（懒导入 shim） |
| `coworker/personas/builtin/creator/manifest.md` | `subagent_roles: [researcher, writer]` |
| `coworker/tools/media.py`（新） | `inspect_media`：WAV/PNG/GIF/JPEG 元数据 + 魔数降级；**`view_image`**：vision 读图（`_image_url` sidecar）；**`inspect_video`/`extract_frames`**：ffprobe 元数据 + ffmpeg 抽帧（`_image_urls`）；路径安全与 read_file 同契约（workspace 相对 + roots + state-dir 拒绝） |
| `coworker/engine.py` | `_record_result` 提升 `_image_url`/`_image_urls` sidecar：从 tool 结果中移除并在其后追一条 user vision 消息（Anthropic 折叠进同一 user 消息的 tool_result 之后，OpenAI 作为下一轮 user）；非 vision 模型经 `_outbound_messages` 既有能力检查降级占位符 |
| `coworker/tools/voice.py`（新） | `transcribe_audio`：OpenAI 兼容转写（格式/大小预检、无 key fail-closed、`base_url` 兼容网关、net-trust 证书）；**`transcribe_audio_local`**：离线后端分派（faster-whisper → openai-whisper → whisper-cli） |
| `coworker/catalog.py` | 新增 `media`（READ）、`voice`（READ+EGRESS）与 `voice_local`（READ）三个 vetted 能力 |
| `tests/test_custom_roles.py` | 5 项新测试 |
| `tests/test_builtin_personas.py` | creator 断言补 `subagent_roles` |
| `tests/test_media_voice.py`（新） | 18 项测试 |
| `tests/test_video_local.py`（新） | 18 项测试 |

### 20.3 验证结果

- `pytest tests/test_custom_roles.py tests/test_builtin_personas.py -q`：**30 passed**
  （GENERAL_ROLES 存在且与 CODING 不相交；researcher/writer/analyst 的目录能力展开与
  写地板；analyst 无 executor 时 shell 能力跳过；非编码 persona 的 manifest 声明通过、
  未知角色仍报错；creator traits 断言；端到端：analyst persona 的引擎 spawn `researcher`
  得到带出处报告且 allowed_roles 过滤生效）。
- `pytest tests/test_media_voice.py -q`：**18 passed**（WAV/PNG 元数据、未知格式诚实降级、
  路径安全含多 root 与 state 语义、EGRESS 风险类、无 key fail-closed、不支持格式/超大文件
  拒绝、fake client 转写与 language 提示、transcriber 工具面、catalog expand、meeting persona
  的 manifest 声明、端到端引擎 spawn transcriber；**vision**：`view_image` 返回 data-URL
  sidecar、非图片/越界/state-dir 拒绝、`_record_result` 提升为 vision 消息且 base64 不进
  tool 文本、Anthropic 折叠后 tool_result 在前 image 块在后）。
- 回归：`pytest tests/test_subagent_runtime.py tests/test_subagent.py tests/test_subagent_jobs.py
  tests/test_persona_manifest.py tests/test_persona_registry.py tests/test_persona_loading.py -q`：
  **95 passed**。
- `ruff check`：All checks passed；`tools/typecheck.py`：ratchet 通过。

### 20.4 收敛与遗留

1. 通用角色用 catalog 既有能力组合（files/search/shell/todo），未新增 catalog 条目——平台
   能力目录保持封闭（OPE-93 语义）。
2. 语音/富媒体任务：`media`（含 vision `view_image` 与视频 `inspect_video`/`extract_frames`）
   /`voice`（云端）/`voice_local`（离线）能力与 `transcriber` 角色已在本节落地，详见 §20.5。
3. 自定义模板的签名分发（marketplace 渠道）仍按 §12 排期：模板随 persona bundle 走
   `signing.py` 签名体系的现状不变。

### 20.5 视频理解与本地离线转写

- **视频理解（`media` 能力扩展，仍 READ）**：`inspect_video`（ffprobe → 时长/分辨率/fps/
  编解码器/是否有音轨）与 `extract_frames`（ffmpeg 在 [start,end] 内等距抽最多 12 帧，JPEG
  缩到 max_width，返回 `_image_urls` sidecar）。引擎的 `_record_result` 把 `_image_urls` 提升为
  一条带 N 个 image 部分的 user vision 消息（复用 view_image 的视觉通路，非 vision 模型
  自动降级占位符）。两个工具都 fail-closed：ffprobe/ffmpeg 不在 PATH 时返回可操作的错误
  提示；抽帧结果超总量上限（≈12M data-URL 字符）时要求减帧/缩小宽度。路径安全同 read_file
  （workspace 相对 + roots + state-dir 拒绝）；子进程参数以列表传递（无 shell），带超时。
- **本地离线转写（新能力 `voice_local`，READ）**：`transcribe_audio_local` 按序探测本机
  已安装的后端——`faster-whisper`（Python 包）→ `openai-whisper`（Python 包）→ `whisper.cpp`
  CLI（`whisper-cli`，需 `OPENWORKER_WHISPER_MODEL` 指向 ggml 模型文件）——全部缺席时 fail-closed
  并给出安装指引。模型名/路径由 `OPENWORKER_WHISPER_MODEL` 或工具参数 `model` 指定（默认
  `base`）。零字节外发，与 `voice`（云端，EGRESS）分属两个能力——只要本地的 persona 可以只声明
  `voice_local`。
- `transcriber` 角色的 `capability_ids` 扩为 `voice_local + voice + files + media`（离线优先，
  提示词已更新为“优先 transcribe_audio_local，cloud 需明确授权”）。
- 验证：`pytest tests/test_video_local.py tests/test_media_voice.py -q`：**36 passed**
  （ffprobe 元数据解析、无 ffprobe/ffmpeg 的 fail-closed、抽帧等距/上限/区间、ffmpeg 无输出
  报错、多图 vision 消息提升、`voice_local` READ 分类、无后端 fail-closed、三个后端
  逐一分派与参数、whisper.cpp 缺模型报错、transcriber 角色能力集）。本机真实 ffmpeg 端到端
  冒烟（testsrc 生成的 2s mp4：inspect 返回 320x240/h264/10fps，抽 3 帧均得到 data-URL JPEG）。
  回归：custom_roles/builtin_personas/persona_manifest/engine **78 passed**；
  `ruff` 全绿；`typecheck` ratchet **397 == 397**（subprocess.run 改显式 encoding/errors
  参数后无新增）。


