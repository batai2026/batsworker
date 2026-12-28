# Token 用量显示条增强策划

> 日期：2026-12-28
> 源：`surfaces/gui/src/usage.ts`、`surfaces/gui/src/components/Composer.tsx`（`UsageChip`）、
> `surfaces/gui/src/App.tsx`、`coworker/engine.py`（usage sidecar / `_session_tokens`）、
> `coworker/compaction.py`（`trigger_tokens`）、`coworker/budget.py`、
> `coworker/server/manager_settings.py`、`coworker/server/manager_scheduler.py`

## 0. 现状（as-is）

| 层 | 现状 |
|---|---|
| 数据 | 服务端在每条 assistant 消息与 `assistant_message` 事件上挂 `usage` sidecar：`{model, input, output, cache_read, cache_write}`（`coworker/engine.py`）。GUI `usage.ts` 按模型累计 `byModel`，`context` = **最近一轮 prompt 侧总量**（`input + cache_read + cache_write`，是"水位"不是求和）；刷新时 `usageFromMessages` 从 transcript 重建 |
| 组件 | `Composer.tsx` 的 `UsageChip`（底部栏，`data-testid="usage-chip"`）：`totalTokens>0` 才出现；收起态 = 数字或 12px 迷你进度条（仅当 `contextBar` 设置开且模型窗口已知）；点开 popover：`Context window` 条 + `9.8k of 200k · 5%` |
| 被冻结项 | `SHOW_SESSION_TOTALS = false`——会话累计/按模型明细（Uncached input / Cache reads / Cache writes / Output）代码仍在，但 owner 2026-08-24 叫停（"cache-read 求和读起来像账单"） |
| 服务端可用数据 | `model_context_windows`（`providers/matrix.py`）；`context_bar`（默认 **off**）；压缩参数 `compaction_threshold_pct`（默认 **0.8**）/ `compaction_cap_tokens`（默认 **250k**）/ `compaction_model`（已在 `/v1/settings`）；触发阈值 = `min(threshold_pct × window, cap)`；预算 `session_token_budget` / `daily_token_budget` **只在 config.toml**，未进 settings；`BudgetStore`（`budget.json`）有 `day_total()` / `session_total(sid)`；子智能体 tokens 已计入 `TurnEngine._session_tokens` 与 `budget.record`，**但不进 usage sidecar → chip 看不到** |
| 测试 | `surfaces/gui/src/usage.test.ts`（纯函数）、`e2e/usage-chip.spec.ts`（chip 出现 / 9.8k / popover 只有 context / 新会话重置 / contextBar 开关） |

## 1. 痛点

1. **只有"当前水位"，没有"累计消耗"**——用户不知道这次会话总共烧了多少（被 hold）。
2. **进度条没有阈值刻度与警示**：不知道离自动压缩（`min(0.8×window, 250k)`）还有多远，接近满也只是同一颜色。
3. **预算不可见**：config 里配了 session/daily 预算，GUI 无任何提示，直到 `budget_exhausted` 突然停。
4. **子智能体消耗不可见**：已进引擎累计，但 chip 只认消息 sidecar。
5. **压缩前后无解释**：transcript 有 compaction notice，但用量条不关联"压缩释放了多少"。
6. 细节：popover 只能点遮罩关（无 Esc）、tooltip 没写压缩阈值、多模型时看不出 `context` 属于哪个模型。

## 2. 分期方案

### P0 — 让现有条"会说话"（小，约 1.5–2 天）

#### 2.1 阈值刻度 + 状态色 + 距压缩（✅ 已实施 2026-12-28，commit `2b2d012`）

- **阈值来源**：`min(threshold_pct × context_window, cap_tokens)`，与服务端
  `coworker/compaction.py::trigger_tokens` 一致；参数取 `/v1/settings` 的
  `compaction_threshold_pct` / `compaction_cap_tokens`（默认 0.8 / 250_000）。
- **`usage.ts` 纯函数**：`triggerTokens(window, policy)`、`triggerPercent`（刻度位置 0–100）、
  `contextLevel(context, window, policy)`（`ok` / 达阈值 `warn` / ≥95% `danger`）、
  `tokensToCompaction(context, trigger)`、`DEFAULT_COMPACTION_POLICY`。
- **`UsageChip`**：进度条画阈值刻度线（收起态与 popover 内各一，`data-testid="usage-threshold-tick"`
  / `usage-threshold-tick-popover`）；填充色随状态（`bg-accent` / `bg-warnInk` / `bg-danger`）；
  popover 增加提示行 `Auto-compact at 160k — 150k tokens to go`（到阈值后为
  `Auto-compact threshold reached — the next round-trip compacts`）；tooltip 追加
  `· auto-compact at N tokens`。
- **`App.tsx`**：`loadSettings` 读取 compaction 两项并作为 `compaction` prop 传入 Composer。
- **i18n**：zh 词典新增 3 个 key（`auto-compact at {n} tokens` 等）。

#### 2.2 预算只读条（📋 设计完成，待实施）

**现状缺口（调查结论，实施前必须先补）：**

- `BudgetStore`（`<data-dir>/budget.json`）已有 `day_total()` / `session_total(sid)`，
  但 **交互式会话引擎没有挂 `BudgetGuard`**：全仓只有
  `manager_scheduler._run_scheduled_task` 在 `task.budget_tokens` 设置时挂
  `BudgetGuard(task_limit, daily_limit)`。因此：
  1. 交互式会话的每一轮都不调 `budget.record` → `BudgetStore` 里没有它们的消耗
     （`session_total(sid)` / `day_total()` 对普通对话恒为 0）；
  2. `config.session_token_budget` / `config.daily_token_budget` 这两个上限在交互式路径
     **目前不生效**（`docs/design/budget-guard.md` 的"Enforcement"描述与实际接线不符，待修）。
- `get_settings()` 未暴露 `session_token_budget` / `daily_token_budget`。

**设计：**

- 服务端
  1. `get_settings()` 增 `session_token_budget`、`daily_token_budget`（取自 `load_config()`，
     可为 `null`）。
  2. 新端点 `GET /v1/sessions/{session_id}/budget`（sidecar token）→
     `{"session_used": n, "daily_used": m}`（`manager.budget_store` 的 `session_total` /
     `day_total`）。
  3. **补接线**：交互式会话引擎在 `session_token_budget` / `daily_token_budget` 配置时
     挂 `BudgetGuard(session_limit, daily_limit)`（在 `get_engine` 组装后 attach，与
     `engine.budget` 既有挂法一致）。这一步让预算真正生效，也让 `BudgetStore` 有数——
     是只读条有真实数据的前提。上限为 `None` 时不挂 guard（行为与现在一致）。
- GUI
  1. `usage.ts` 增 `budgetFraction(used, limit)` / `budgetLevel(used, limit)`
     （≥80% warn，≥100% danger）。
  2. `UsageChip` popover 增「预算」区：**配置了对应上限才显示**——本会话（`session_used /
     session_token_budget`）与今日（`daily_used / daily_token_budget`）两条；条 + `已用 / 上限`。
  3. `App.tsx` 在会话切换与每轮结束后拉取 `/v1/sessions/{id}/budget`（与 board / artifacts
     的 `browserRefreshKey` 刷新周期一致），把结果作为 `budget` prop 传入 Composer。
- 边界：上限为 `null` → 不显示该条；两者都未配置 → 整个预算区不出现；无数据时按 0 显示。

### P1 — 恢复"累计 / 子智能体 / 压缩"视角（中，约 3–5 天）

- **会话累计明细（需重新提请 owner 批准）**：恢复 `SHOW_SESSION_TOTALS`，把「上下文占用」与
  「本会话累计」**并列两个数字 + 两段条**；popover 按模型拆分（代码已有：Uncached input /
  Cache reads / Cache writes / Output）+ **cache 命中率**；文案标注「累计含每轮重发的历史，
  不是账单」。
- **子智能体 tokens**：`_absorb_subagent_result` 已累加到 `_session_tokens`；在 usage payload
  或新事件里加 `subagent_tokens`，popover 显示「含子智能体 N」。
- **压缩可视化**：popover / compaction notice 显示「压缩前 X → 压缩后 Y，释放 Z」。
- **单轮增量**：transcript 每条 assistant 消息 hover 显示该轮 usage（或 popover 列最近 5 轮）。

### P2 — 长期（大，按需）

- 跨会话用量面板（按日 / 按模型 / 按 persona），数据可扩 `BudgetStore`（已有 daily/sessions
  账本）加 by_model 维度。
- 预警：接近阈值/预算时 composer 提示条或 toast。
- 多模态构成：context 中文本/图片/附件/工具结果占比（需分类估算）。

## 3. 交互 / 视觉草图

```
收起（contextBar on）：  [▮▮▮▮▮▮▯▯▯▯] 128k · 64%
收起（无窗口模型）：     12.4k in context
hover：Context window 64% full — 128k of 200k · auto-compact at 160k tokens

展开 popover：
┌ Context window ─────────────────────────┐
│ ▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮│▯▯▯▯▯▯  ← 阈值刻度线  │
│ 128k of 200k · 64% · 距自动压缩还剩 32k     │
├ 本会话累计（P1，需 owner）───────────────┤
│ GLM-5.2   Uncached 12k · Cache read 80k  │
│           Cache write 4k · Output 6k     │
│ 合计 102k tokens · cache 命中 83% · 含子智能体 8k │
├ 预算（配置了才显示，P0.2）─────────────────┤
│ 本会话  ▮▮▮▮▮▯▯▯▯▯ 102k / 500k           │
│ 今日    ▮▮▯▯▯▯▯▯▯▯ 210k / 2M             │
└──────────────────────────────────────────┘
```

## 4. 改动清单（按项）

| 项 | 文件 | 改动 | 状态 |
|---|---|---|---|
| P0.1 | `surfaces/gui/src/usage.ts` | `triggerTokens` / `triggerPercent` / `contextLevel` / `tokensToCompaction` / `DEFAULT_COMPACTION_POLICY` | ✅ |
| P0.1 | `surfaces/gui/src/components/Composer.tsx` | `UsageChip` 阈值刻度、状态色、距压缩提示行、tooltip 追加阈值 | ✅ |
| P0.1 | `surfaces/gui/src/App.tsx` | 读 `compaction_threshold_pct` / `compaction_cap_tokens` 传入 Composer | ✅ |
| P0.1 | `surfaces/gui/src/i18n/zh/shell.ts` | 3 个 zh key | ✅ |
| P0.1 | `surfaces/gui/src/usage.test.ts`、`e2e/usage-chip.spec.ts` | 纯函数测试 + e2e 阈值/刻度断言 | ✅ |
| P0.2 | `coworker/server/manager_settings.py` | `get_settings()` 增 `session_token_budget`、`daily_token_budget` | ✅ |
| P0.2 | `coworker/server/routes/sessions.py`（或新 route） | `GET /v1/sessions/{id}/budget` → `{session_used, daily_used}` | ✅ |
| P0.2 | `coworker/server/manager*.py`（get_engine 处） | 交互式会话按配置挂 `BudgetGuard(session_limit, daily_limit)` | ✅ |
| P0.2 | `surfaces/gui/src/usage.ts`、`Composer.tsx`、`App.tsx` | `budgetPercent` / `budgetLevel`；popover 预算区；`/budget` 拉取与传参 | ✅ |
| P0.2 | `surfaces/gui/src/i18n/zh/*`、测试 | zh key、单测、e2e | ✅ |
| P1 | `coworker/engine.py` | `_subagent_tokens` 累计 → usage sidecar `subagent_tokens`；`budget.record(..., model=)`；压缩前后估算与 COMPACTED 事件/notice 字段 | ✅ |
| P1 | `coworker/budget.py` | `record(..., model=None)` 的 `by_model` 累计；`model_totals` / `daily_history` / `session_totals` | ✅ |
| P1 | `surfaces/gui/src/components/Composer.tsx`、`usage.ts` | 恢复 `SHOW_SESSION_TOTALS` 明细；`cacheHitRate`；子智能体行；累计说明；「Usage history…」链接 | ✅ |
| P2 | `coworker/server/routes/observability.py`、`manager.py` | `GET /v1/usage/overview`（`manager.budget_overview`） | ✅ |
| P2 | `surfaces/gui/src/components/UsageSection.tsx`（新）、`SettingsView.tsx` | Settings ▸ Usage 面板（今日 / 按模型 / 按协作者 / 每日历史 / 会话）；`usage` 页签 | ✅ |

## 5. 约束与风险

- **不显示美元**：既有 owner 决定（成本客户端不可知），保持 tokens only。
- **`SHOW_SESSION_TOTALS`**：2026-08-24 owner 叫停后于 2026-12-28 在本轮（P1）经 owner
  要求恢复——popover 重新展示按模型累计 + cache 命中率 + 「非账单」文案，折叠态仍只写
  上下文用量。
- **诚实规则**：provider 未报 usage 时不计、不估算；估算（chars/4）只用于压缩触发。
- 性能：popover 仅打开时计算，`usage.ts` 纯函数 O(模型数)。
- 精度差异：`context` 是最近一轮 prompt 侧实测值；多模型切换时窗口按当前模型重算。
- P0.2 的 `BudgetGuard` 接线改变了"预算是否生效"的行为：只有在 config 明确配置了
  `session_token_budget` / `daily_token_budget` 时才挂（默认 `None` = 不挂，与现状一致）。

## 6. 验收标准

- 进度条出现阈值刻度，随 Settings 的 `compaction_threshold_pct` 变化；过阈值变色。
- 配了预算才出现预算条；超限时与 `budget_exhausted` 停轮可对应。
- 子智能体 token 数在累计中体现（若做 P1）。
- 现有 `usage-chip.spec.ts` 的语义不回归（或按新设计更新并写清）。

## 7. 实施记录

### 2026-12-28 — P0.1 阈值刻度 + 状态色 + 距压缩（`2b2d012`）

- `usage.ts` 新增 4 个纯函数 + `CompactionPolicy` / `DEFAULT_COMPACTION_POLICY`；
  `Composer.tsx` 的 `UsageChip` 渲染阈值刻度、状态色与距压缩提示；`App.tsx` 从
  `/v1/settings` 读 compaction 两项传入；zh i18n 3 个 key。
- 验证：`usage.test.ts` **11 passed**；全量 vitest **50 文件 / 249 tests**；`tsc` / `check_i18n`
  干净；`e2e/usage-chip.spec.ts` **3/3**（含 `Auto-compact at 160k — 150k tokens to go` 与
  阈值刻度断言）。
- 备注：e2e 断言更新——原 `popover 不含 "tokens"` 改为允许新的压缩提示行（`not.toContainText("tokens")`
  删除，保留 `Session totals` / `Uncached input` 不出现）。

### 2026-12-28 — P0.2 预算只读条（落地）

- **交互式 BudgetGuard 接线**：`manager.get_engine` 新增 `_attach_budget_guard(session_id, engine)`——
  config.toml 配置了 `session_token_budget` / `daily_token_budget` 时挂 `BudgetGuard(session_limit,
  daily_limit)`（缓存引擎路径同样调用，幂等）；`__run__` 前缀的定时任务会话保留 `_run_scheduled_task`
  挂的 guard（含 task_limit），不重复挂。两者都未配置 → 不挂（行为与现在一致）。
- **settings 暴露**：`get_settings()` 增 `session_token_budget` / `daily_token_budget`
  （config.toml 值，`null` = 未配置）。
- **新端点** `GET /v1/sessions/{id}/budget`（sidecar token）→ `{session_used, daily_used}`
  （`manager.session_budget`，读 `BudgetStore.session_total` / `day_total`——与 guard 停轮
  同源数字）。路由基线重生成 **245 routes**。
- **GUI**：`usage.ts` 增 `BudgetState` / `budgetPercent`（0–100 封顶）/ `budgetLevel`
  （80% warn / 100% danger，与 guard 停轮对应）；`UsageChip` popover 新增「预算」区
  （仅配置了上限才渲染）：本会话与今日两行（`已用 / 上限 · %` + 进度条，80%/100% 变色）。
  `App.tsx` 在 settings 读取上限，会话切换与每轮结束（browserRefreshKey/running）拉取
  `/v1/sessions/{id}/budget`，作为 `budget` prop 传入 Composer；无上限时 prop 为 undefined。
- 测试：`tests/test_budget.py` **15 passed**（新增 7 项：交互式引擎配置后挂 guard 且缓存
  路径幂等、默认不挂、daily-only、settings 暴露/为 null、`session_budget` 读数、REST 端点）；
  `usage.test.ts` **13 passed**（新增 `budgetPercent`/`budgetLevel`）；`PersonasTab.test.tsx`
  2 passed；`e2e/usage-chip.spec.ts` **3/3**（fixture 配置 20k/100k 上限，预算区渲染
  `17k of 20k · 85%` 与 `30k of 100k · 30%`）；路由基线 **245 routes**；ruff / tsc / i18n 全绿；
  `typecheck` ratchet **397 == 397**。

### 2026-12-28 — P1 会话累计恢复 + 子智能体 tokens + 压缩可视化（落地）

- **会话累计恢复**：`UsageChip` 的 `SHOW_SESSION_TOTALS` 开关移除（按 owner 要求恢复）——
  popover 重新展示「Session totals」按模型明细（Uncached input / Cache reads / Cache writes /
  Total input / Output），新增 **Cache hit rate**（`cacheHitRate`：cache_read / (input+cache_read+
  cache_write)）与累计说明（“Cumulative — every turn re-sends the history, so this is not a bill.”）；
  折叠态仍保持上下文用量（不展示累计）。
- **子智能体 tokens**：`TurnEngine._subagent_tokens` 累计子运行吸收的 tokens，作为 **level**
  写入 `assistant_message` 事件 payload 与持久化消息 usage sidecar 的 `subagent_tokens`（为 0 时
  省略，旧 payload 字节不变）；GUI `SessionUsage.subagent` 取最新值（缺省沿用旧值），popover
  在累计区下显示 `Subagent runs {n} tokens`（`data-testid="usage-subagent-row"`）。
- **压缩前后可视化**：`_compact_now` 在应用压缩前取 `before`（`_last_context_tokens` 或
  `estimate_tokens(outbound)`），应用后取 `after`，写入 `COMPACTED` 事件的
  `before_tokens / after_tokens / freed_tokens` 与持久化 notice 字段，并把
  ` (96k → 12k tokens, freed 84k)` 后缀拼入 notice 文本（live 与 reload 都可见）。
- **P2 跨会话用量面板**：`BudgetStore.record(..., model=)` 增 `by_model` 累计（引擎每轮传
  `model=self.model`），新增 `model_totals()` / `daily_history()` / `session_totals()`；
  `manager.budget_overview()` + `GET /v1/usage/overview`（路由基线 **246 routes**）；
  GUI 新增 Settings ▸ **Usage** 页签（`UsageSection.tsx`）：今日总量+日预算、按模型、
  按协作者（用 `/v1/sessions` 的 `agent` 将对账表聚合成 persona）、每日历史（最近 14 天）、
  会话 Top 10；用量 popover 新增「Usage history…」链接跳到该页签。
- 测试：`test_budget.py` **17 passed**（新增 by_model/history/session_totals、overview 与
  REST `/v1/usage/overview`）；`test_compaction_engine.py` 新增 `test_compacted_event_carries_before_after_numbers`；
  `test_subagent_runtime.py` 扩 `test_parent_engine_absorbs_child_handoff`（`_subagent_tokens` +
  `_assistant_message` sidecar）；三文件共 **43 passed**。`usage.test.ts` 新增 subagent level 与
  cacheHitRate 用例（**15 passed**）；全量 vitest **50 文件 / 253 tests**；`e2e/usage-chip.spec.ts`
  **4/4**（含 Settings ▸ Usage 面板）；`e2e/settings.spec.ts` **7/7**；ruff / tsc / i18n 全绿；
  `typecheck` ratchet **397 == 397**。

### P1/P2 遗留与说明

- `by_model` 只统计父会话每一轮的 provider usage（子智能体 tokens 有自己的 sidecar；
  知道子模型前不计入 by_model）；子智能体 tokens 通过 `Subagent runs` 行单独展示。
- 压缩前后数字是估算值（`compaction.estimate_tokens`，chars/4）；`before` 优先用上一轮实测
  prompt-side 总量。

