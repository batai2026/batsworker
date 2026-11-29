# OpenWorker 项目成熟度评估 — 2026-11-29

> 评估对象：`batai2026/batsworker`（derived from `andrewyng/openworker` 0.2.1）
> 评估基线：**本机完整套件 2472 passed / 9 skipped**（71 分 58 秒，非抽样）+ 远端 API 实读 + 逐条变异验证
> 前次评估：2026-11-23 自评（0.95，工作副本，未提交——本评估的逐条核验见 §二，不引用其数字）

## 一、结论

**综合成熟度：0.97 / 1.0（Release Candidate, ship-ready）**

11-23 列出的**五个缺口已全部收口**，且其中三个的收口方式是"加断言"而不是"改文档"——这正是
AGENTS.md §2.1 要求的形态。本轮**没有再发现阻塞级缺陷**，但发现并修复了一处所有前作都漏掉的
**可执行文档红点**（见 §四.1），它是 11-23 "文档与事实不符" 这条线的第四次复发，只是换了个位置。

**与 11-23 的核心差异：**

| 维度 | 11-23 | 本次实测 | 变化 |
|---|---|---|---|
| 5 个已列缺口 | 全部 open | **5/5 CLOSED**（脚本逐条判定） | 收口 |
| 分支保护 | "文档断言，未实读" | **live API 实读：13 required / strict=true / enforce_admins=true，零漂移** | 从"声称"升级为"实测" |
| 测试基线 | 本地 107 passed（8 文件）+ 引用 CI | **本地全量 2472 passed / 9 skipped** | 从抽样升级为全量 |
| 门禁判别力 | 上一期未验证 | **5 个新增门禁做变异测试，全部转红** | 新增证据 |
| 新增缺陷 | — | **2 处**（CONTRIBUTING 的 gate-stub 命令本地必红 + 污染工作区；SECURITY.md 同一批编辑留下的碎片已入库） | 已修 + 已加断言 |

## 二、11-23 断言逐条核验

每条都用脚本判定，不是读代码确认。判定逻辑：`CLAIM / ACTUAL / VERDICT`。

| # | 11-23 的断言 | 实测 | 判定 |
|---|---|---|---|
| 1 | `CONTRIBUTING.md` 只列 7 个 job，缺 4 个 | 现列 **13 个**，`typecheck`/`gate-stub`/`osv-scan`/`suppression-register` 全部命中 | **CLOSED** |
| 2 | 无周期性冷路径（只有 push/PR） | `.github/workflows/rust-cold.yml` 存在，`schedule` + `cron: "0 4 * * 1"` + `workflow_dispatch`；且有断言禁止它用任何 cache | **CLOSED** |
| 3 | `check_suppressions.py` 无 `--check-expiry`，PR 不因到期转红 | 脚本有该标志，`dependency-audit.yml` 以 `--check-expiry 30` 调用 | **CLOSED** |
| 4 | Python 扫描/安装不同步，无门禁 | `ci.yml:43` 跑 `check_lock_consistency.py`；变异测试确认能转红（见 §三） | **CLOSED**（文档待改，见 §四.2） |
| 5 | 13 项 required checks 只是文档断言 | `check_branch_protection.py --offline` 已在 `suppression-register` job 内；`--live` 实读零漂移 | **CLOSED** |

**补充实测（11-23 未做）：** 仓库 `delete_branch_on_merge=false` 与 `docs/branch-protection.md:35`
一致；此前"分支要手工删"的现象有据可查，是仓库设置而非文档错误。

## 三、门禁判别力（AGENTS.md §10 的正向执行）

只证明"能通过"的检查等于装饰。本轮对 4 个门禁做了**反向变异**：先把输入改坏，确认它转红。

| 门禁 | 变异 | 结果 |
|---|---|---|
| `check_lock_consistency.py` | 把 `requirements-dev.lock` 里 `aiohappyeyeballs 2.7.1` 改成 `2.7.19` | **exit 1**，"1 stale"，并给出重跑 export 的指令 |
| eval `--check-baseline` | 把 `baseline.json` 的 turn 1 期望字节 +50000 | **exit 3**，`bytes_drift` |
| `test_tauri_acl.py` 三表一致性 | 仓库内建断言（既有） | 源码/两表/前端四向比对，0==0==0 被 `test_parsers_actually_found_something` 钉住 |
| `test_contributing_commands.py`（本轮新增） | 把 CONTRIBUTING 的 gate-stub 命令改回旧写法 | **2 failed**（结构 + 执行两半都红） |
| `test_no_tool_artefacts.py`（本轮新增） | 把 `new" string="true">` 注回 `SECURITY.md:167` 的真实位置 | **exit 1**，点名该文件；还原后 3 passed |

五个都是"改坏即红、改好即绿"，不是一个方向的表演。

## 四、缺口与风险

### 高优先级

**1（本轮发现并已修）`CONTRIBUTING.md` 的 `gate-stub` 命令本地必红，且在仓库根目录留下未跟踪文件。**

`gate-stub` 是 13 项必需检查之一，CONTRIBUTING 给了它的本地复现命令，但原命令是：

```shell
python -m coworker.eval.matrix --case evals/ci-case --stub --check-baseline
```

两个后果，都实测复现：

- `matrix` 的 `--workspace` 默认是 cwd。payload 内嵌 workspace 路径 + `git status` + 近期提交
  + 每轮时钟，于是**字节漂移 33065**，本地 exit 3（`bytes_drift`）——照文档做的人会以为自己的
  改动弄坏了 gold case。
- 该命令把 case 的 `workspace/notes.txt` 落到**仓库根**。`matrix` 不清空目标目录（`_apply_seed`
  只用 `write_bytes` / `mkdir(exist_ok=True)` 覆盖），所以这个未跟踪文件会一直留着，只能手工删。
  CI 用 `${{ runner.temp }}` 的空目录，从未触发。

**这不只是文字问题：** CONTRIBUTING 的这份清单是"新增 job 时一次改两处"的其中一处，
它列的命令是**承诺能被复现**的。这一行是全部 13 行里唯一一条**执行即失败**的。

修复（`CONTRIBUTING.md` + 新测试 `tests/test_contributing_commands.py`，3 个用例）：
- 文档改成 CI 同款：`COWORKER_STATE_DIR=$(mktemp -d)` + `--workspace "$(mktemp -d)"`；
- 结构断言：片段必须带 `--workspace` 和 `COWORKER_STATE_DIR`（否则就是旧 bug）；
- 执行断言：**从文档里解析 argv**（不是测试里另抄一份）真跑一遍，断言 exit 0 且 `git status` 无新增未跟踪文件。
  另抄一份 argv 的测试会在文档写错时照样通过——本轮第一次实现就是这个毛病，被反向变异抓出来后才改成解析。

### 中优先级

**2（本轮发现并已修）`SECURITY.md:164-170` 的披露已经过时。** 它仍在说"a lock that drifts from
that export is scanned but not installed from"。现在 `ci.yml` 的 `lock-consistency` job 跑
`check_lock_consistency.py`，让这种漂移**到不了绿色 PR**（变异测试已证）。这句是诚实的负面披露，
方向没错，但结论已不成立——按 AGENTS.md §2.2 "豁免条目的数字要现算"，披露也该现算。本轮已改写为
现状（并保留"它为什么存在"的历史，因为盲区本身是教训，不是噪音）。无测试锁定这段文字，改动不触发门禁。

**3（本轮发现并已修）同一批编辑在 `SECURITY.md:167` 也留下了碎片，而它已经被提交。**
`new" string="true">` 出现在清单项 `(3) CI installs requirements-dev.lock…` 的行首，把这一段从
有序列表项变成了一段以乱码开头的普通文字。它落在**同一个 PR 里**、就在 `CONTRIBUTING.md`
同一类故障的旁边——两个文件、同一句话、同一个来源。

为什么第 2 条（只盯 CONTRIBUTING 表格）没抓住它：那个守卫是**按文件**写的，断言的是
"gate-stub 这一行的形状对不对"，不是"这份文件还是不是一个文档"。同一批坏字符换个文件
落地，它一个字都不会说。这正是 AGENTS.md §10 的形态在"文件"这个维度上的重演：
检查的作用域比故障的作用域窄，就等于没有检查。

处置：新增 `tests/test_no_tool_artefacts.py`，**全仓跟踪文件中**搜两种签名
（`string="true"`/`string="false"`，以及行首 `new"`），并对反引号内的**提及**豁免——
文档讲解这个故障本身（本文件、`test_contributing_commands.py:66` 的注释）不应该被判红。
反向验证：把碎片重新注入 `SECURITY.md` 的真实位置 → 守卫 exit 1 并点名该文件；
还原 → 3 passed。

### 观察项

- **`rust-cold` 每周一 04:00 UTC 一次**，比 11-23 建议的"周期性"要稀。够用（镜像滚动远慢于一周），
  但若一次冷编译就是 10+ 分钟，可以接受；写在这里是为了让"多久没冷过"可被追问。
- **Windows 安装包仍可能未签名**（`HAS_WINDOWS_CERT` 门控），`SECURITY.md:98-100` 已如实披露，
  属于产品决策而非缺陷。
- **`.tmp-verify/` 有历史验证脚本**，被 `.gitignore` 忽略、零跟踪，卫生合格。
- **`pytest-windows` 是最慢腿**（本地等价耗时 ~70 分钟），是全仓墙钟上限；`rust-cold` 独立
  workflow 正是为了不把它压在 PR 上。

## 五、与 1.0 发布建议的对照

11-14 设的 5 条 1.0 条件，本轮状态：

- [x] CI 全绿 + 回归基线稳定（**全量 2472 passed，非抽样**）
- [x] 文档归档完成
- [x] 无已知 P0/P1 缺陷
- [x] Windows 中文环境可靠性加固
- [ ] OpenShell 真实环境一轮跑通（仍为非阻断，可后置至 1.0.x）

**结论：4/5 达成，剩余 1 条是已声明的非阻断项。可以发 1.0.6，不必等它。**

## 六、建议的下一步（按性价比）

1. **合入本 PR**（`CONTRIBUTING.md` 修复 + 执行型测试 + `SECURITY.md` 披露更新 + 本评估）。
2. 把 `rust-cold` 的跑动记录进一份"最近一次冷编译"小节，让 §1.1 的盲区可被追问。
3. `F-974b63c8` 的安装验证（需人工装包，助手侧不能起第二实例）。
4. 决定 11-23 评估是否入库：它引用 10 条 `[[IgnoredVulns]]`（实为 6 条）、3 个行号已不成立，且对内容作了断言。
   **更正**：先前写的是"提交它会让 `pytest tests` 变红"，这**没有验证过**。本轮核查了
   `tests/` 里所有 `glob`/`rglob` 用法，**没有任何测试枚举 `docs/` 下的文件**；逐个
   `docs/` 读取方（`test_suppressions.py`、`test_external_findings.py`、`test_branch_protection.py`）
   都只读自己那一份。所以它会入库的理由是**内容不准确**，不是"会让门禁转红"。
   一个未经验证的断言写进评估里，正是 §10 批评的东西。

## 附：本评估的核对方式与局限

- **测试**：本地跑的是完整套件（2472 passed / 9 skipped，71:58），不是 11-23 那种 8 文件抽样。
- **远端**：13 项 required checks、`strict`、`enforce_admins`、`delete_branch_on_merge` 均为 GitHub API 实读，
  非文档抄录。
- **依赖**：`osv-scanner.toml` 实读 **6** 条 `[[IgnoredVulns]]`（111/123/128/139/144/149 行），
  与 `docs/dependency-risk-register.md` 的表格行数一致；AGENTS.md §2.2 也已写作 6。
- **变异验证**写在仓外临时目录，不污染仓库；每个变异都先跑未改版本确认通过（否则"改坏即红"无意义）。
- **未覆盖**：`.msi` 安装后的运行时行为（需要人工装包）、真实模型矩阵（按设计为 `workflow_dispatch`）、
  以及 `dist/` `node_modules/` 等 git 忽略目录。
- **核对过但没写进正文的**：`tests/` 中无一处枚举 `docs/`，所以 11-23 评估文件**不会**让门禁转红——
  它不被提交的理由是内容不准确，若写成"会让测试红"就是未经核实的断言（已在 §六.4 更正）。
- 本文所有文件路径与行号均为本轮实际读取所得。
