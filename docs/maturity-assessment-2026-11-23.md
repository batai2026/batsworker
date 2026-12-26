# OpenWorker 项目成熟度评估 — 2026-11-23

> **读这份文件前请先看这条（2026-11-29 补记）。**
>
> 本篇是当时的快照，其中**数字已经过期，不是错**，两者要分清：
>
> - 「7 条豁免 / 7 alive」在 2026-11-23 是**真的**。第 7 条是 picomatch 的
>   `GHSA-fc5q-39xc-vjpf`，它于 2026-11-26 被**删除**（上游已撤回该 advisory，
>   留着只会被 osv-scanner 报 "unused ignore"）。现为 **6 条**，
>   可核：`python scripts/check_suppressions.py --check-expiry 30` 输出
>   `6 suppression(s): 6 alive, 0 dead, 0 unmapped`。
> - 文中「+3 项过程性缺口」已于 2026-11-29 全部收口，见
>   [maturity-assessment-2026-11-29.md](maturity-assessment-2026-11-29.md) §二。
>
> 保留本篇的理由是**链路**：11-14 → 11-23 → 11-29 三期自评的分差（0.95 → 0.95 →
> 0.97）与"哪些判断被后一期推翻"本身是可审的记录。若要引用当期结论，引 11-29，
> 不要引本篇的数字。

> 评估对象：`batai2026/batsworker`（derived from `andrewyng/openworker` 0.2.1）
> 评估基线：本地定向回归 107 passed（Tauri ACL 三表 / 豁免台账 / TLS 信任 / shell 超时 / secrets / 批准完整性）+ 全仓静态核验
> 前次评估：2026-11-14 自评 **0.95 / 1.0**（见 [`maturity-assessment-2026-11-14.md`](maturity-assessment-2026-11-14.md)）
> 本评估独立验证，不照抄自评数字。

## 一、结论

**综合成熟度：0.95 / 1.0（Release Candidate）**

本轮独立核验确认：前两期自评（0.93 → 0.95）**没有虚高**。质量门禁真实存在且有判别力，文档声称的纪律大多能落回具体文件与测试；发现的缺口全部属于"过程性未收口"，无已知 P0/P1 缺陷、无阻断 1.0 的条目。

**与 11-14 自评的核心差异点：**

| 维度 | 11-14 自评 | 本次独立核验 | 变化 |
|---|---|---|---|
| 测试基线 | 2170+ 全过（引自 CI） | 本地定向 107 passed；CI 矩阵三平台仍为最强证据 | 持平 |
| 依赖安全 | 7 条豁免存续 | 实测 `check_suppressions.py`：7 alive / 0 dead / 0 unmapped | 持平 |
| CI 门禁 | 13 required checks | 逐项核对通过，且揭秘了"为何是这 13 个" | 持平 |
| 未收口项 | 3 项（真实环境验证类） | **+3 项过程性缺口**（见 §四） | 识别增多 |

## 二、得分卡（按维度）

| 维度 | 状态 | 关键证据 |
|---|---|---|
| CI 持续集成 | 0.98 | 3 平台 × 多解释器矩阵、13 项 required checks、`strict: true`、每 job 最小权限 `contents: read` |
| 测试与质量门禁 | 0.97 | 覆盖率门槛 82%、mypy ratchet、Ruff、三套套件（Python/GUI unit/e2e）、判别力自检（§10） |
| 依赖与供应链安全 | 0.96 | osv-scanner 全锁文件（1334 包）、豁免到期制、双向检查、44 action 全 SHA 钉选 |
| 发布流程 | 0.95 | 版本锁步（py/GUI/Rust 三处 1.0.6）、签名退化有文档、tag 对 tauri.conf.json 有断言 |
| 安全台账 | 0.95 | SECURITY.md 诚实披露（含缺口）、findings 台账状态回填、安全演练报告 |
| 工程纪律（AGENTS.md） | 0.97 | 证据门槛真实落地，引用文件全部存在，纪律被测试固化 |

## 三、亮点（超出一般开源项目之处）

1. **工程纪律有"证据门槛"且被测试固化**（罕见）。AGENTS.md 要求每条教训可核对，且引用的 13 个文件/脚本**全部真实存在**；纪律不是备忘录，是 CI 里的断言（`test_tauri_acl.py` 把"三表一致"变成双向断言；§5 文件系统树的纪律来自两次实际事故）。
2. **依赖豁免是"带到期日的债务"而非"永久沉默"**。7 条豁免全部有 `effectiveUntil`，到期→finding 重现→CI 转红；`check_suppressions.py` 实测通过；`osv-scanner.toml` 里一条"政策说明"长达 100 行，把"为什么豁免、何时会失效"写成了工程文档。
3. **CI 每个 job 的注释都在解释"为什么这么做"**——从 rust-cache 盐（镜像滚动防护）到 `--locked` 为什么是"承重墙"，到"push-delta 为何不能设 required"。这是可维护 CI 的稀缺信号。
4. **CI 门禁的"为什么没设某检查"也有文档**（branch-protection.md §43-59）：required check 的选择有推理，不是拍脑袋。
5. **posted-release 纪律**：版本在 pyproject / GUI package.json / tauri.conf.json 三处锁步，release.yml 有 tag≠config 版本失败断言；CHANGELOG 明说 1.0.x 的多分支历史"日期不可靠"，用 release tags 分组——对历史诚实。

## 四、缺口与风险（全部非阻断 1.0）

### 高优先级（建议尽快收口）

| # | 缺口 | 性质 | 证据 |
|---|---|---|---|
| 1 | **`CONTRIBUTING.md` "What CI runs" 只列 7 个 job，缺 `typecheck`、`gate-stub`、`new-vulnerabilities/osv-scan`、`suppression-register`** | 文档漂移，AGENTS.md §3.2 已指出且该文自述"两次发生"——这次是第三处 | `CONTRIBUTING.md:47-55` 无一命中这 4 个词；`docs/branch-protection.md` 却列全 13 项。**AGENTS.md §3.2 要求"新增 job 时一次改两处"，但这份清单是旧的** |
| 2 | **AGENTS.md §1.1 自曝的"周期性冷路径"仍在欠账**：无 `schedule` 触发 + cache-busting 的冷编译验证 job；`ci.yml:7` 仅 `[push, pull_request]` | 过程性——"镜像滚动后首次失败才暴露"的验证盲区仍在 | `ci.yml:7`、`docs/AGENTS.md §1.1`（自述未收口） |
| 3 | **AGENTS.md §2.3 披露的到期日历 PR 级缺口已确认未补**：`check_suppressions.py` 无 `--check-expiry`，PR 上无任何东西因日历到期而红 | 反馈延迟（最长 7 天），非安全漏洞 | `scripts/check_suppressions.py:31-35` 自述不验证 lapsed |

### 中优先级（已知、跟踪中）

| # | 缺口 | 性质 | 证据 |
|---|---|---|---|
| 4 | Python 依赖解析存在"扫码与安装不同步"：CI 装 `requirements-dev.lock`（uv export 手抄），扫描走 `uv.lock` | 供应链表层缺口，已被 SECURITY.md 诚实披露并靠 pyproject 地板约束兜底 | `SECURITY.md:164-170`、`dependabot.yml:14-19`（承认"Dependabot 会改 uv.lock 但不会重跑 export"） |
| 5 | `F-974b63c8`（已安装 1.0.5 二进制不信任内网 CA）仍在 `fixing`，修复脚本已并入 646a60b 但需安装验证 + finding 回填 | 运营缺口，PR #56 已合入 | finding 台账状态 `fixing`；`git log` 646a60b 已验证合并 |
| 6 | 真实环境验证单一：OpenShell 只在 fake-CLI 单测覆盖；真实模型矩阵仅 deepseek 单模型 | 前两期已列出的真实环境缺口，无变化 | `evals/ci-case/real-baseline.json`、`test_openshell.py` |

### 观察项（非缺陷，提示）

- **Windows 安装包仍可能无 Authenticode 签名**：`release.yml:168` 的签名步骤有 `HAS_WINDOWS_CERT` 门控，无该 secret 时降级为"SmartScreen 警告"。逻辑已修好（job 级布尔解决 step-if 陷阱），但"出厂默认未签名"是产品决策不是 bug——SECURITY.md:98-100 已如实披露。
- `.tmp-verify/` 在磁盘上有 382 个文件（CI 验证脚本、worklog），但被 `.gitignore` 忽略、零跟踪——卫生合格；只是历史账本都在工作区而非归档。
- `pytest-windows` 是矩阵最慢腿（~13 分钟），是全仓墙钟上限。AGENTS.md §1.1 曾论证过"钉 windows-2022 被实测回退"，当前为有据的取舍。

## 五、与 1.0 发布建议的对照

上一期（11-14）设的 1.0 条件，本轮核验如下：

- [x] CI 全绿 + 回归基线稳定
- [x] 文档归档完成
- [x] 无已知 P0/P1 缺陷
- [x] Windows 中文环境可靠性加固
- [ ] OpenShell 真实环境一轮跑通（非阻断，可后置到 1.0.x）

## 六、建议的下一步（按性价比排序）

1. **修 `CONTRIBUTING.md` 的 CI 清单**（改一行表 + 补 4 行）：这是唯一"文档与事实不符且已第三次发生"的点，AGENTS.md 自己都点了名。
2. **给 `scripts/check_suppressions.py` 补 `--check-expiry`** 并让 `suppression-register` 在临期 30 天时报警（AGENTS.md §2.3 自述的真实缺口，改动小）。
3. 把 `F-974b63c8` 收口：安装验证修复后的包 → finding 置 `fixed` 挂 PR #56（台账纪律 §3.1）。
4. 建立"周期性冷路径"job（schedule + cache-busting key）——工程量略大，可排入 1.1。

## 附：本评估的核对方式与局限

- 本地定向回归仅 8 个测试文件 107 passed（约 4 分钟），覆盖安全/纪律关键路径；**未跑完整 2170+ 套件**（需 ~46 分钟），完整套件证据以远端 CI 全绿为准。
- 分支保护配置的 13 项 required checks 为**文档断言**，未通过 GitHub API 实读核对（本地无 API token）；该配置可能有漂移，建议在 CI 内加一道"配置自检"（像 `test_suppressions.py` 那样把文档和实际配置钉在一起）。
- 未检查 `dist/`、`build/`、`node_modules/` 内容（git 忽略，非源码证据）。
- 所有引用文件、行号均为实际读取，非记忆。
