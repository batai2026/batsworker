# OPENWORKER — batsoft/operworker 内网 CI 排障经验

> 何时何地：2026-12 在内网 Gitea（http://192.168.100.121:3030，Gitea 1.22.6 + act_runner 0.6.1，串行 capacity=1）把 operworker 完整 CI（lint/typecheck/pytest×2/gui-unit/gui-e2e + dependency-audit 全 job）跑绿，并根治了两个"看似网络故障、实为配置缺陷"的 flaky。
>
> 本文件只记教训与结论，不重复 workflow 细节；改动均已落在 `.github/workflows/*.yml` 与 `scripts/*`。

---

## 1. 环境事实（先记住这些，别重复踩坑）

- **凭据**：push/API 用 `batsoft:rsdn2134`；`rsdn`（不完整）会 401。
- **GitHub 全链路不可直连**。所有外网依赖必须走内网代理 `http://10.20.98.49:7890`，或用国内镜像：npmmirror（npm/py-build-standalone/cpython）、清华 PyPI、apt 走 archive/security.ubuntu.com。
- **sandbox 镜像**拉不到官方 python:3.12-slim，用 `docker.gitea.com/runner-images:ubuntu-latest` 顶替（持久化脚本 `/root/gitea/runner/ensure-sandbox-image.sh`）。
- **runner 串行**：capacity=1，job 按 task 顺序排队；看进度用 `docker logs gitea-runner | grep 'task [0-9]+'` 拿 task 号，task 号映射容器名 `GITEA-ACTIONS-TASK-{n}-...`。
- **状态查询**：`GET /api/v1/repos/{owner}/{repo}/commits/{sha}/status`（context+status+description）。注意 status 上报有延迟，"Waiting to run"≠没在跑。

## 2. 真正的根因与修复（按价值排序）

### 2.1 curl 8.x 不认大写 `HTTPS_PROXY`（本次最大教训）⭐
- **症状**：CI job 里 `curl -fsSL` 下载 python-build-standalone 的 cpython tar.gz 反复 `curl: (28) Connection timed out`（connect 阶段超时）；宿主 `curl -x http://10.20.98.49:7890 <同URL>` 却是 0.2s 200。一度误判为"CDN 故障/容器网络问题"，实际 CDN 全程可达。
- **真相**：runner 镜像里的 curl 8.18 对 **https URL 只认小写 `https_proxy`，忽略大写 `HTTPS_PROXY`**（对 http URL 大小写都行）。脚本只 export 了大写 → curl 直连 CDN → 容器无 IPv6/NAT 出口 → connect timeout。
- **复现**（fakeslack-repro 容器内）：
  - `export HTTPS_PROXY=...; curl <https url>` → (28) timeout
  - `export https_proxy=...; curl <https url>` → 200, 0.2s（或 60MB tar.gz 8.7s 下完）
- **修复**：`scripts/ci_setup_python.sh` + 两个 workflow 的每个联网 step 都**同时 export 大小写**：
  ```bash
  export HTTP_PROXY="${HTTP_PROXY:-http://10.20.98.49:7890}"
  export HTTPS_PROXY="${HTTPS_PROXY:-...}"
  export NO_PROXY="${NO_PROXY:-gitea,localhost,127.0.0.1,192.168.100.121}"
  export http_proxy="${http_proxy:-$HTTP_PROXY}"
  export https_proxy="${https_proxy:-$HTTPS_PROXY}"
  export no_proxy="${no_proxy:-$NO_PROXY}"
  ```
- **普适教训**：**"宿主通、容器不通"时，先怀疑环境变量/镜像差异，再怀疑网络**。判断 curl 是否真走了代理：对 https URL 分别用大写/小写 env 与显式 `-x` 做四宫格对照实验。
- **连带**：pip 认大写全球代理 env，所以 pip 一直没事；只有 curl 类的下载中招——排查顺序里优先覆盖 HTTP 客户端而不是怀疑 CDN。

### 2.2 workflow 的 `env:` 不进入 job 容器
- 在 workflow 顶层 `env: HTTP_PROXY=...` **不生效**（act_runner 不注入 container env）。必须在**每个需要联网的 step 的 `run:` 块内**显式 export（见 2.1 六行）。
- 这就是 suppression-register 的 pip install 曾直连清华源被 Connection reset 的根因；补上 export 后 1m40s 通过。

### 2.3 apt 源三阶段迭代：代理限速 → 直连被截断 → 国内镜像 ⭐
- **阶段 1（症状）**：gui-e2e 的 `apt-get update/install`（libnss3 等 + libllvm 依赖）走代理时 30-60MB 下载要 15-25min（代理向 archive.ubuntu.com 限速 ~33KB/s）。
- **阶段 2（试错，已废弃）**：80a0da3 对 `archive/security.ubuntu.com` 显式 `Acquire::http::Proxy::<host>=DIRECT`，其余走代理。小文件直连飞快，但大文件（>1MB 索引、32MB .deb）必被截断：外层出口对直连 80 端口大流量做 TCP 截断（`read (104) reset by peer` / `Remote end closed connection`），apt 报 `Hash Sum mismatch` 必挂。这是"直连被完整破坏"不是网不通：小文件 OK、同 URL 重试每次收到不同 SHA256。
- **阶段 3（终局，已采用）**：把 sources 换成内网代理可达的 `mirrors.aliyun.com`（sed 替换 sources.list.d/ubuntu.sources），收回 DIRECT。代理到 aliyun 网络可靠且快：~175KB/s（vs 直连 archive 被截断 / 代理到 archive 33KB/s），同文件多次下载 md5 一致。
- **预检**：选镜像前用一行 curl 验证三项：代理可达、含目标发行版 dist（Release 的 Origin/Label）、大文件重复下载 md5 一致（截断会异 md5）。
- **教训**：CI 里"慢而不挂"、"failure"、"直连快" 是三类不同问题。"小文件直连快" 不等于大文件可直连；任何网络优化都要用目标规模的文件验证（小文件验证速度，大文件验证完整性）。

### 2.4 偶发 e2e flaky（留档，勿过度修）
- gui-e2e 240 个测试偶发 1-2 个时序类失败（`reasoning.spec.ts:7` thinking-body 文本未及时出现、`rail-default.spec.ts:54` Settings heading 不可见等），重跑即绿（239+1 flaky）。**CPU 满载下的 5s 默认超时偏紧**，属资源竞争性 flaky，不是确定性 bug。教训：失败先看是不是"唯一失败+重跑即过"，避免为 flaky 改产品代码。

### 2.5 其它已沉淀
- **fake_slack fixture**：必须 `monkeypatch.delenv` 清掉代理 env，让 fake 连接直连 127.0.0.1。
- **lock 文件 CRLF**：`.gitattributes` 钉死 `requirements-*.lock text eol=crlf`，lock 本体保持 LF，防 git 换行告警。
- **下载脚本加固**：`--connect-timeout 30 --max-time 300 --retry 8 --retry-all-errors`（`scripts/ci_setup_python.sh`）。
- **cdk release source 容错**：「has been skipped」是 condition 分支的正常结果，不是失败。

## 3. Gitea 操作手册（API 与 CSRF）

### 3.1 网页 CSRF（无 API 时）
- API basic auth 只有 API session，**没有网页 CSRF**；网页动作（rerun/cancel/登录）需要网页 cookie。
- 登录：GET `/user/login` → 从 HTML 提取 `<input name="_csrf" value="...">` → POST `/user/login`（form-encoded）→ 303 成功，session cookie `i_like_gitea`。登录后 `_csrf` cookie 被清是正常。
- **每次操作前从目标页 HTML 的 `csrfToken: '...'` 变量重新取 token**（不在 cookie 里）。
- 单 job 重跑：`POST /{owner}/{repo}/actions/runs/{run}/jobs/{jobid}/rerun`，header `X-Csrf-Token:`，返回 `{}` 成功。
- 取消是 run 级（`.../runs/{run}/cancel`），会连成功 job 一起标 cancelled；**没有 job 级 cancel**。

### 3.2 运行日志
- job logs：`GET /{owner}/{repo}/actions/runs/{run}/jobs/{jobid}/logs`（cookie session）——排障第一现场。
- 阶段识别：grep 容器内 `ps aux`（`apt-get`、`npm run`、`sh -c` 对应测试阶段）；apt 进度用 `/var/lib/apt/lists/` 与 `/var/cache/apt/archives/partial/` 的字节增量判断死活。

## 4. 会话级教训（本会话特有）

- **`/tmp/operworker` 的 git 操作会被 wake interrupt 打断**：写文件/提交/推送这类多步命令一旦被新 wake 切走就半途而废（表现为"改了没提交、提交了没推送、写了文件没落盘"）。**对策**：① 尽量单命令原子完成（如 sed 一行改两行）；② 关键 git 操作用 `-q` 安静模式减少窗口；③ 每次 wake 后先复核 `git status`/`git log`/`grep` 再继续。
- 容器时钟可能比宿主慢很多（suspend 过不重同步），别用容器内 `date` 估算真实进度，以宿主时间 + 任务领取日志为准。
- 会话 scratch：`/root/OpenWorker/9ikymz3nqzn/` 放临时产物；repo 在 `/tmp/operworker`（该路径下部分工具无法直接读写，用 shell 处理）。
