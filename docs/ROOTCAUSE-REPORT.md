# OpenWorker 1.0.7 "无响应" 完整根因诊断报告

**日期**: 2026-12-04
**现象**: 安装 1.0.7 安装包到 `D:\OpenWorker` 后启动，屏幕"无响应"；手工关闭进程、把 `D:\OpenWorker\dist` 改名为 `dist0` 后，再次启动正常（经历闪烁/加载后进入可用界面）。
**结论**: 这是一个由**前端 bundle 内一个未防护的 `sessionInbox[0]` 访问**在特定加载路径下崩掉 React 整棵渲染树导致的缺陷；"改名 dist"之所以能治好，是因为它切换到了另一条注入机制正常的前端加载路径。

---

## 一、现象背后的两条加载路径

`src-tauri/src/lib.rs` 启动时根据 `resource_dir()/dist/index.html` 是否存在决定 WebView 加载哪个 URL：

| 条件 | 加载路径 | 注入机制 |
|---|---|---|
| `dist/` 存在（安装包默认） | sidecar HTTP 托管 → `http://127.0.0.1:<随机端口>/` | **不可用**（见下） |
| `dist/` 缺失（改名后） | Tauri 内嵌 → `https://tauri.localhost/` | **正常** |

关键事实（实测）：
- **安装包里的 bundle 指纹是 `index-BzHHJwEP.js`**（在 `openworker-desktop.exe` 里命中 2 次），改名后的 `dist0` 与内嵌副本是**同一份** bundle（不是"新旧版本差异"问题）。
- 崩溃时，sidecar 日志显示：托管路径下前端加载了 `/index.html`、CSS、JS 后**再无任何 API 调用**；正常工作路径下 `/v1/health`、`/v1/sessions`、WebSocket 全部正常。
- 当前工作区 `E:\tworkspace\batsworker\surfaces\gui\dist` 里的 `index-NoGKQ6WI.js` 比安装包内嵌的**新**——即安装包打包时用的前端构建早于当前源码构建，但这**不是根因**（同一份 bundle 在同一台机器上一条路径崩、一条路径好）。

## 二、崩溃机制（完整实证链）

### 2.1 崩溃点精确定位

用无头 Edge + CDP 复现崩溃（静态服务器模拟 sidecar 托管旧 bundle），V8 报错：

```
Uncaught TypeError: Cannot read properties of undefined (reading '0')
    at MC (index-BzHHJwEP.js:61:30718)   ← 主界面组件 (App)
    at Mo (render) ← Hs ← ... ← 模块根
```

`<div id="root">` 保持空、`data-theme="light"` 已设置 → **React 在挂载前崩溃**，boot-shell 转圈永远停留 = "无响应"。

提取 bundle 崩溃点原文（压缩后）：

```js
... : xt[0]
    ? (0,z.jsx)(fi,{item:xt[0], onResolve:Tt, compact:!0})
    : void 0
```

`xt` 是 `useSessionInbox()` 钩子的返回 `sessionInbox`（压缩变量名）。**关键**：前面整个条件链（`!St && zn?.kind==='question' ? ... : xt[0] ? ...`）里，`xt[0]` 是**唯一未防护的数组下标访问**。

### 2.2 `sessionInbox` 为什么会变成 undefined（源码级）

三处代码无缝衔接成这条链：

**① `api.ts:1651-1656` — API 层不校验响应**
```ts
export async function getInbox(sessionId?: string, state?: string): Promise<InboxItem[]> {
  const q = new URLSearchParams();
  if (sessionId) q.set("session_id", sessionId);
  if (state) q.set("state", state);
  const res = await fetch(`${httpBase()}/v1/inbox?${q.toString()}`);
  return (await res.json()).items;   // ← 若响应 JSON 没有 items 字段 → undefined
}
```
**注意**：`fetch` 只在**网络层错误**（连接拒绝等）时 reject；**HTTP 401/403/500 不会 reject**，照样往下走 `.json()`。

**② `hooks/useSessionInbox.ts:56-58` — 把可能 undefined 的值直接塞进 state**
```ts
const load = () => {
  getInbox(sessionId, "pending")
    .then(setSessionInbox)          // ← .then 直接传响应；若响应是 {detail:...} 或 {}
                                    //   → setSessionInbox(undefined) → sessionInbox 变 undefined
    .catch(() => setSessionInbox([]));
  ...
};
```

**③ `App.tsx:1270` — 渲染时未防护地取下标**
```tsx
) : sessionInbox[0] ? (             // ← sessionInbox 若 undefined → 整树崩溃
  <InboxItemCard item={sessionInbox[0]} ... />
) : undefined
```

**触发路径**：sidecar 托管路径下前端请求打到的 API 返回**非预期 JSON**（401 鉴权失败 `{"detail":"Unauthorized"}`、或请求端口错误落到别的服务返回 HTML/空对象）→ `.items` 为 undefined → `sessionInbox` 变 undefined → 下一次渲染 `sessionInbox[0]` 抛 TypeError → React 上下文中的错误无边界，**整棵渲染树卸载** → "无响应"。

### 2.3 决定性对照实验（铁证）

把安装包 bundle 拷贝到测试环境，仅把崩溃点一行替换为 `Array.isArray(xt)&&xt[0] ? ...`：

| 实验 | 结果 |
|---|---|
| 原 bundle + sidecar 风格 HTTP 托管 + 注入正确变量 | ❌ 崩溃，root 空，TypeError at `xt[0]` |
| 同 bundle，**仅**打 `Array.isArray` 补丁 | ✅ React 完整挂载：`<main class="app"><div class="sidebar ...">` 出现，title 正确，无异常 |

→ **崩溃的唯一来源就是这个未防护的 `xt[0]`**。注入的 `__COWORKER_HTTP__` 即使正确（指向能返回 `{items:[]}` 的 API），只要**有一次** inbox 轮询（每 4 秒一次，见 `useSessionInbox.ts:64`）拿到缺 `items` 的响应，就会崩。

## 三、为什么"改名 dist"后能用 —— 两条路径的注入差异

Tauri 的初始化脚本（`withGlobalTauri: true`，负责注入 `__TAURI__`、`__COWORKER_HTTP__`、`__COWORKER_API_TOKEN__` 等）**只对可信的自定义协议 origin（`tauri.localhost` / `tauri://`）生效**，对 `WebviewUrl::External` 的远程 http origin **不注入**。这是 Tauri 的安全设计：远程内容不允许拿到 IPC/内部 token。

- **dist 存在时**（sidecar 托管 `http://127.0.0.1:<port>`）→ 前端拿不到 `__COWORKER_HTTP__`/token → API base 落到默认开发端 `8765`（无服务）或转发到无 token 的 sidecar → 401/连不上 → inbox 轮询返回缺 `items` 的响应 → **`xt` undefined → 崩溃**。
- **dist 改名后**（`https://tauri.localhost/` 内嵌加载）→ 注入全部就位 → 前端直达真实 sidecar（`52788`），带 token → `/v1/inbox` 返回 `{items:[]}` → `sessionInbox` 保持数组 → `sessionInbox[0]` 为 undefined 走 `: undefined` 分支 → 不崩 → 正常可用。

（对照：AGENTS.md §8 记录过一个类似事故 —— capability 的 `local` 不匹配远程 http origin 导致全部命令被 ACL 拒绝。这次的注入差异是同族问题的另一个表现：**外部 http origin 在 Tauri 里是"二等公民"**，拿不到内嵌路径的注入与权限。）

## 四、结论（一句话回答"为什么"）

> **不是 dist 本身有问题，而是 dist 的存在把前端逼到了 sidecar HTTP 托管路径；该路径下 Tauri 不注入 `__COWORKER_HTTP__`/API token，前端对 sidecar/端口的访问全部失败，`sessionInbox` 轮询拿到缺 `items` 的错误响应后被置为 `undefined`，`App.tsx:1270` 的 `sessionInbox[0]` 未防护地崩溃掉整棵 React 树，于是"无响应"。改名 dist 后前端退回 Tauri 内嵌加载，注入正常、API 正常，`sessionInbox` 恒为数组，缺陷分支永远不会触发。**

这是一个**前端 bundle 里的健壮性 bug**（未防护数组下标 + 不校验 API 响应形状），加上**架构上"外部 origin 不注入"**共同引爆；安装包内嵌 bundle 比源码构建旧只是表象，不是原因。

---

## 五、修复建议（按优先级）

1. **源码层修复（根治）**，三选一或全做：
   - `App.tsx:1270`：`sessionInbox[0]` → `(sessionInbox?.length ? sessionInbox[0] : undefined)` 或直接 `sessionInbox?.[0]`；
   - `useSessionInbox.ts:56-58`：`.then((items) => setSessionInbox(Array.isArray(items) ? items : []))` —— 把"响应形状校验"收敛到钩子这一处；
   - `api.ts:1655-1656`：`getInbox` 内 `const body = await res.json(); return Array.isArray(body?.items) ? body.items : [];`
   - **附**：全仓搜其他 `[0]` 未防护访问（如 `projects[0]?.path` line 88 已用 `?.`，但需审计 `sessionInbox[0]` 这类）。
   - 补一个用 fake API 返回 `{}`/401 的 **vitest 单测**（`useSessionInbox.test.ts` 已有骨架），钉死"响应缺 items 不得把 state 置为 undefined"。这符合 AGENTS.md §2.1"手工清扫必须随附断言"。

2. **打包层（缓解）**：`packaging/build_windows.ps1` 的 tauri build 前确保 `npm run build` 一定执行并验证 `frontendDist` 产物指纹已更新（本次安装包内嵌的 `index-BzHHJwEP.js` 比仓库当前 `index-NoGKQ6WI.js` 旧，说明打包时前端构建步骤可能未生效或在旧产物上打包）。

3. **架构层（可选，需评估）**：若要继续走 sidecar 托管 dist 的路径（`lib.rs:968` 注释说该设计是为避开 Tauri 2.11 内嵌服务器死锁），需在 sidecar 托管页面时**由 sidecar 自己把注入变量写进 index.html**（或用 URL 参数传递会话密钥），让外部 origin 也能拿到 API base 与 token。这是唯一能让"托管路径"和"内嵌路径"行为一致的方案。

## 六、验证记录（本次诊断的证据清单）

| # | 证据 | 结果 |
|---|---|---|
| 1 | 安装包 exe 内含 `index-BzHHJwEP.js`（2 处），不含 `index-NoGKQ6WI.js` | 安装包 bundle = 旧构建，与 dist0 同源 |
| 2 | 崩溃日志：托管路径无任何 `/v1/` API 调用 | 前端 API base/注入缺失 |
| 3 | 正常路径（改名后）：`/v1/health`、`/v1/workspaces/recent`、`/v1/sessions`、WS 全通 | 注入正常 |
| 4 | 无头 Edge + CDP 复现：`TypeError ... (reading '0')` at `MC (index-BzHHJwEP.js:61:30718)` | 崩溃点精确定位 |
| 5 | 提取 bundle：崩溃 = 未防护的 `xt[0]`（`xt`=sessionInbox） | 机制确认 |
| 6 | 补丁实验：仅 `Array.isArray(xt)&&xt[0]` → React 完整挂载 | **铁证：崩溃唯一来源即此项** |
| 7 | 源码链 `api.ts:1656` `.items` → `hooks/useSessionInbox.ts:57` `setSessionInbox` → `App.tsx:1270` `sessionInbox[0]` | 与 bundle 完全对应 |
| 8 | fetch 401 不 reject 的事实 | 「401 → `.items` undefined → state undefined」成立 |

**测试环境产物**（`C:\Users\Administrator\OpenWorker\32aa002e-5b2\`）：`serve_dist0.py`、`cdp_probe.mjs`、`patch_crash.py`（补丁实验）、`extract_mc.py`/`dump_mc.py`/`find_rC.py`（bundle 反查脚本）。测试服务器已停止（端口 8370）。

---

## 七、核对结论（2026-12-05 对 `main` @ `ed8c3bf` 逐条复核；2026-12-06 补记 #113 合并）

**总评：崩溃点的定位正确且已经取证，值得采信；但"为什么走了托管路径"这一段的主要论据与源码不符，结论里因此把两件事搅在了一起。**

复核方式：`git show origin/main:<path>` 直读源码，不依赖本报告的转述；下文行号按当时 `main`（`ed8c3bf`）重新取值，随 #113 变动的引用单独标注。

**处置状态**：崩溃点已修，PR [#113](https://github.com/batai2026/batsworker/pull/113) 于 2026-12-05 squash 合入 `main`（`3fe891b`），`F-02cf80e5` 置 `fixed`。"为什么内嵌路径上 token 会缺"仍未定位，`F-ccd41385` 继续挂着。

### 7.1 确认为真的部分

| 报告主张 | 核对结果 | 证据 |
|---|---|---|
| 崩溃点 = 未防护的数组下标 | ✅ 成立 | `App.tsx:1270`、`:1272` 两处裸取 `sessionInbox[0]`（`?:` 与 `item=` 各一次），全仓该变量的下标访问只此两处 |
| `api.ts` 不校验响应形状 | ✅ 成立 | `ed8c3bf:surfaces/gui/src/api.ts:1656` 直接 `return (await res.json()).items`（该行已由 #113 替换） |
| `fetch` 对 401 不 reject | ✅ 成立 | `api.ts:23-31` 的包装只补 header，**全程不检查 `res.ok`** |
| 401 的响应体形状 | ⚠️ 报告写 `{"detail":"Unauthorized"}`，**实际是 `{"error": …}`** | `coworker/server/app.py:88-91`。不影响结论（两种都没有 `items`），但引用不准确 |
| "崩溃唯一来源是 `xt[0]`" | ✅ 与代码形状一致 | 补 `Array.isArray` 后 React 完整挂载 |

### 7.2 需要更正的部分

**(1) 崩溃发生在哪条路径 —— 第三节把因果讲反了。**

`origin/main:surfaces/gui/src-tauri/src/lib.rs:917-925` 的注入脚本是**无条件**拼接的，`http` 与 `api_token` 都取自**真实 sidecar 端口**：

```rust
let port = free_port();
let api_token = launch_token();
let http = format!("http://127.0.0.1:{port}");
let inject = format!(
    "window.__COWORKER_HTTP__={http:?};…__COWORKER_API_TOKEN__={api_token:?};…");
```

也就是说托管路径下前端**拿得到** token，API 也确实打到真实 sidecar——同一台机器上不存在"落到 8765 无服务"这一环。第三节那张"dist 存在 → 注入缺失 → base 落到 8765"的推论（`:96-99`）与 `lib.rs:922` 直接矛盾，应予撤销。

崩溃实际发生在**内嵌路径**（`WebviewUrl::App`，`lib.rs:1080`）。判别证据就在本报告自己的第六节：

- 证据 2（`:129`）明说托管路径**没有任何 `/v1/` 调用**；
- 证据 3（`:130`）说正常路径 `/v1/health`、`/v1/workspaces/recent`、`/v1/sessions` 全通。

若托管路径根本没发出过 `/v1/inbox` 请求，`sessionInbox` 就**不会**被置为 `undefined`，`sessionInbox[0]` 也就没有东西可崩。**证据 2 与崩溃机制互斥。**

自洽的次序是反过来：`/v1/inbox` 是在**内嵌**路径上被调用的。该路径的 Origin 为 `http(s)://tauri.localhost`（`coworker/server/auth.py:29-33` 的 `ALLOWED_ORIGIN_RE`），而 sidecar 令牌（`auth.py:57-64`）**只认 `x-openworker-token` 头**；一旦该头没带上，`/v1/inbox` 得 401 `{"error": …}` → `.items` 为 `undefined` → state 变 `undefined` → 下一帧 `sessionInbox[0]` 抛 TypeError → 整树卸载 → "无响应"。托管路径**之后**再无 `/v1/` 调用，是"界面已经崩了、没人再发请求"的**结果**，不是"注入缺失"的原因。

这与"改名 `dist` 即恢复"并不冲突：两条路径**共用同一份 frontendDist bundle**（证据 1），区别只在 origin/token。改名后重启，若这一次带上了 token，崩溃分支就不触发。

> **未收口**：为什么内嵌路径上 token 有时缺失（`launch_token()` 的生成/下发时机？窗口重建？），本次没有定位到。这才是本报告真正缺的那一环，第三节的推论把它填错了位置。
>
> 已立台账：**`F-ccd41385`**（本条更正）。`F-02cf80e5` 一度因 PR #113 尚未合入而从 `fixed` 改回 **`fixing`**（原先的 `fixed` 是记账过早）；#113 已于 2026-12-05 以 squash 合入 `main`（`3fe891b`），该 finding 随之回到 **`fixed`** 并挂上 PR 链接。

**(2) 行号以合并 #113 后的 `main`（`3fe891b`）为准。** 正文的 `api.ts:1651-1656` 已漂移；这一条按现行树重新取值：

| 引用 | 合并 #113 后 |
|---|---|
| `api.ts:1656` `.items` | 已不存在——被 `api.ts:1660-1661` 的 `Array.isArray` 防线取代 |
| `useSessionInbox.ts:56-58` | 路径也不对：文件一直位于 **`surfaces/gui/src/hooks/useSessionInbox.ts`**（`git log --follow` 显示它随 `73f994c` 的版本基线就在 `hooks/` 下），行号 `:57` `setSessionInbox`、`:58` `.catch(() => setSessionInbox([]))` 仍与正文一致 |
| `useSessionInbox.ts:60` `markUnattended` | 实为 `hooks/useSessionInbox.ts:60` |
| `useSessionInbox.ts:64` 4 秒轮询 | 实为 `hooks/useSessionInbox.ts:64` `setInterval(load, 4000)` |

正文其余行号按 `ed8c3bf` 取值，未随 #113 变动。

**(3) 五-1 附项"审计其他未防护 `[0]` 访问"已做完**，结论见 7.3：全仓只有这一条会崩。

### 7.3 补做：同一族缺陷的真实范围（报告五-1 的"附"项）

对 `surfaces/gui/src/api.ts` 机械统计（正则 `return \(await res\.json\(\)\)\.(\w+)`），#113 合并前后各算一遍：

| 版本 | 命中总处数 | 无兜底 |
|---|---|---|
| `9af5e8d`（#113 前） | 26 | 3 —— `:1222` `.personas`、`:1656` `.items`、`:1765` `.unattended` |
| `3fe891b`（#113 后） | 25 | 2 —— `:1222` `.personas`、`:1770` `.unattended` |

现存的两种兜底形态：`?? []` 22 处（列表类接口的既定写法），`?? null` 1 处（`.dm_session`）。`getInbox` 已不在无兜底之列——它改成了 `Array.isArray(body?.items) ? body.items : []`（`api.ts:1661`），所以命中总数从 26 降到 25。

修复前那三处无兜底里，**只有一处会崩**。逐个追调用方（行号按 `ed8c3bf`）：
- `getPersonas` → `usePersonas.ts:23` 与 `Sidebar.tsx:286` 的 `personas?.find`、`InboxView.tsx:106/119`、`GalleryModal.tsx:73` 的 `ps.map`（包在 `.catch()` 里）→ 均不崩。
- `getUnattended` → `hooks/useSessionInbox.ts:60` `.then(markUnattended)`，之后被 `!unattended` 当 falsy 用 → 不崩。
- `getInbox` → `.then(setSessionInbox)` 无任何形状校验，下游是裸下标 → **崩**。

所以"只有 `getInbox` 会崩"不是运气：它是唯一一个把无兜底返回值直接接到裸下标上的。这条结论在修复后仍然成立——剩下的两处无兜底至今没有裸下标调用方。

### 7.4 修复（PR [#113](https://github.com/batai2026/batsworker/pull/113)，已合并 `3fe891b`）

修复点**放在 `api.ts` 边界**，而不是报告建议的 `useSessionInbox` 或只补 `App.tsx`：只要 `getInbox` 仍可能返回 `undefined`，将来任何新调用方都会重新踩坑。

| 文件 | 改动 |
|---|---|
| `api.ts:1656` → `api.ts:1660-1661` | 两行：`const body = await res.json();` / `return Array.isArray(body?.items) ? body.items : [];` |
| `App.tsx:1270` | `sessionInbox[0]` → `sessionInbox?.[0]`（纵深防御） |
| `api.inbox.test.ts`（新增） | 钉死"响应缺 `items` / 401 错误体时 `getInbox` 必须返回 `[]`" |

**验证**：

1. **反向验证（判别力）**：把 `api.ts` 的防线退回 `return (await res.json()).items;`，`npx vitest run src/api.inbox.test.ts` 5 个用例中 **4 个变红**，报错正是 `AssertionError: expected undefined to deeply equal []`——崩溃机制本身；第 5 个（"真实 payload 仍要透传"）是控制组，理应保持绿。逐字节还原后 **5 passed**，`sha256` 与还原前一致。没有这一步，"5 passed"只证明测试能跑。
2. **PR CI（合并前 head `bc1592`，`pull_request` 事件）**：31 个 check run —— **25 success、6 skipped、0 失败**。6 个 skipped 逐个核过 `if:`，均为事件门禁（`code-scanning`/`push-delta` 仅 `push`；`full-backlog`/`release-pointer` 仅 `schedule|workflow_dispatch`；`matrix-real` 仅 `workflow_dispatch`），在 `pull_request` 事件下本就不产生结果，**不是失败**。
3. **合并**：2026-12-05 以 squash 合入 `main`（`3fe891b`，提交信息带 `F-02cf80e5`），`origin/main` 上 `api.ts:1661` 与 `App.tsx:1270` 均已含该防线（`git grep` 核对）。

### 7.5 仍未做的事

- **注入差异的真正成因**（7.2 的"未收口"项）—— 本次唯一没答上来的问题，已立 **`F-ccd41385`** 追这条，连同上面那条更正一起。
- **"远端 origin 是否应该托管 SPA"的架构问题**（五-3）没有动。补 token 注入能消除症状，但让一个外部 http origin 持有 sidecar 令牌本身扩大了安全面，值得单独评估。
- `getPersonas` / `getUnattended` 两处无兜底**故意不改**：今天不崩，改动属于顺手扩张，不符合最小改动原则；判据留在 7.3，将来有人改调用方时能查到。
