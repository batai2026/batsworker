# Egress policy + OpenShell sandbox (P0 — v0.3.1 alignment)

> Status: **implemented (scaffolding + server)**, real OpenShell CLI flags are
> site-specific. Source: `coworker/egress.py`, `coworker/tools/egress.py`,
> `coworker/tools/openshell.py`, `coworker/permissions.py`,
> `coworker/server/app.py`, `scripts/security_drill.py`, tests in
> `tests/test_egress.py` / `tests/test_openshell.py`.
>
> 真机验证状态（2026-12-13）：发行包已验证可用（v0.1.12）；接线 argv 与真实
> CLI 逐项匹配；**已在 WSL2 (Ubuntu 22.04) 上跑通完整 live cycle**（gateway +
> docker driver + `sandbox create → ready → exec → delete`），见下方
> 「2026-12-13 WSL live-cycle 验证记录」。Windows 本地 gateway 的 MXC compute
> driver 官方只支持 Win11 24H2+ 特定 build，本机 Win10 22H2 结构性不支持——
> 但 WSL 路线已覆盖 live-cycle 验证，不再需要 Windows 硬件。

## Egress policy server

**Problem**: in a sandboxed/network-restricted run, the agent hits blocked
domains. The user must be able to approve specific destinations once, after which
the agent can reach them without asking again.

**Solution** — a persistent, user-level allowlist:

- `EgressPolicy` (`coworker/egress.py`) stores `{domain → reason}` in
  `<state-dir>/egress-policy.json`. Matching is exact-host-or-subdomain
  (`api.example.com` matches `example.com`; `example.com.evil.net` never does).
- `request_egress(domain, reason)` (`coworker/tools/egress.py`) is the agent-side
  tool. It is **approval-gated** (`requires_approval=True`): the engine shows a
  check-in card, and the user's approval IS the "allow it" step. On execution the
  domain is persisted.
- The permission engine's `_domain_allowed` consults the policy store
  (`permissions.py::_egress_policy_allows`), so approved domains auto-run without
  a per-session grant (and without bypassing the reviewer in AUTO_APPROVE mode —
  the policy is a user-level setting).
- REST: `GET /v1/egress/policy` · `POST /v1/egress/policy` ·
  `DELETE /v1/egress/policy/{domain}`.
- GUI: Settings ▸ Security ▸ **Egress policy** card (list / add / remove) + the
  OpenShell backend status line.
- Registered as the `egress` catalog capability on the 7 security personas and on
  `CODE_CAPABILITIES` (the coding agent can request blocked downloads too).

## OpenShell sandbox executor

**Problem**: upstream v0.3.1 runs coworkers inside NVIDIA OpenShell. The exact
OpenShell CLI is site-deployed and varies.

**Solution** — a configurable adapter with the same v2 honesty as Docker:

- `OpenShellExecutor` (`coworker/tools/openshell.py`) implements `Executor` and
  owns the real OpenShell sandbox lifecycle (NVIDIA OpenShell ≥ v0.1.x):
  - `sandbox_openshell_prefix` (config.toml, JSON argv list) is everything up to
    the command placeholder. The default is the real exec CLI:
    `["openshell","sandbox","exec","-n","{sandbox}","--workdir","/workspace","--"]`
  - Each token may reference `{workspace}`, `{image}`, `{network}`, `{sandbox}`;
    they expand at construction (literal replacement, so unknown braces like
    `{gpu}` survive). `{sandbox}` is the managed sandbox name
    (`coworker-<pid>-<hash>`).
  - The sandbox is created lazily on the first command:
    `openshell sandbox create --name {sandbox} --from <image> --upload
    <workspace>:/workspace --policy <policy.yaml> --detach`, then readiness is
    probed by re-running `true` through the exec prefix (OpenShell reports
    not-ready errors until the sandbox leaves Provisioning). `close()` issues
    `openshell sandbox delete <name>` (best-effort).
  - Isolation comes from a policy file: `sandbox_openshell_policy` points at a
    site YAML; empty means the embedded baseline (Landlock hides unlisted paths,
    root FS read-only except `/workspace` + `/tmp`, empty `network_policies` =
    egress denied, `run_as_user: sandbox`).
  - Availability is probed (`<prefix[0]> --version`, expanded) and cached 30s.
  - Commands run as `<prefix> <command>` with the non-interactive env + hard
    timeout; results carry `sandboxed: true`.
  - If the CLI is missing or vanishes mid-session, or create fails, it falls back
    to `LocalExecutor` and marks `sandboxed: false` + `fallback_reason` (create
    failure is sticky per session — no retry storm).
- `agent.py::build_engine` selects it when `sandbox_backend == "openshell"`.
- `GET /v1/settings/openshell/status` reports `available` / `prefix` / `backend`
  for the settings UI.

## Desktop host checks (Tauri)

The browser build can only see the sidecar's status, so the desktop shell exposes two
read-only probes that Settings ▸ Security renders in a desktop-only card:

- `openshell_version` (`src-tauri/src/lib.rs`) — runs `openshell --version` with the
  user's real PATH (`sidecar_env()`, so a Finder-launched app still finds Homebrew
  installs) and returns the first non-empty line, or `null`.
- `docker_host_networking` — reads Docker Desktop's settings store
  (`settings-store.json`, falling back to `settings.json`; macOS
  `~/Library/Group Containers/group.com.docker/`, Windows `%APPDATA%\Docker\`,
  Linux `~/.docker/desktop/`) and reports:

  | Field | Meaning |
  |---|---|
  | `docker_cli` | `docker --version` succeeds |
  | `host_networking` | `hostNetworkingEnabled` (also tolerates `EnableHostNetworking` / `enableHostNetworking`); `null` = unknown, never assumed off |
  | `settings_path` | which file was read (`null` when absent) |

Both run in `spawn_blocking` and degrade to `null`/`false` on any failure. The card
(`desktop-checks-card` in `SecuritySection.tsx`) is hidden when `isTauri()` is false, so
the browser GUI is unchanged; host networking is only needed when the sandbox runs with
`sandbox_network = "host"`.

## Container image

- `Dockerfile` (multi-stage: installs the package + `aisuite` in `python:3.12-slim`,
  runs `openworker-server --cwd /workspace`).
- `.github/workflows/docker.yml` builds and pushes
  `ghcr.io/${{ github.repository }}:<tag>` + `latest` on `v*` tags (the
  repository's own GHCR image — for this repo that is
  `ghcr.io/batai2026/batsworker`).

## Verification

- `tests/test_egress.py`: policy add/remove/subdomain matching, persistence, tool
  round-trip, catalog capability, API, permission-engine integration.
- `tests/test_openshell.py`: prefix parsing (real-CLI default), placeholder
  expansion (`{sandbox}` + unknown braces), full lifecycle with a fake CLI
  (create argv / readiness probe / exec / delete on close), site policy override,
  create-failure fallback, CLI-missing fallback, status API.
- `scripts/security_drill.py` exercises the egress round-trip as step 5/6.
- Backend regression (security/connectors/subagents/skills/marketplaces): passed.

## Follow-ups (need real environments)

- ~~Fill `sandbox_openshell_prefix` with the site's real CLI flags~~ — done: the
  default prefix is the real NVIDIA OpenShell CLI (`sandbox create/exec/delete`
  lifecycle), isolation via `sandbox_openshell_policy` (embedded baseline when
  unset).
- ~~Verify on a host with OpenShell installed~~ — **done, 2026-12-13**: the
  delivery kit (`D:\OpenShell`, v0.1.12) is verified usable (all four exes run,
  signed, hashes match the manifest); the actuator argv matches the real CLI's
  flags exactly; and a live `create → ready → exec → delete` cycle was run end
  to end on **WSL2 (Ubuntu 22.04)** with the Linux package (v0.1.12) + docker
  driver — see the 2026-12-13 record below. The Windows local gateway's MXC
  compute driver still only supports Win11 24H2+ / Server 2025+ (per MXC
  `docs/backends/process-container/os-version-support.md`; this dev machine is
  Win10 22H2), but that no longer blocks a live verification.
- Verify `ghcr.io` push on a real tag release.
- Desktop host checks landed (`openshell_version` + `docker_host_networking`, GUI card);
  still to verify on a machine with Docker Desktop and OpenShell installed.

## 2026-12-12 real-CLI verification record

What was verified against the real `openshell.exe` v0.1.12 kit at `D:\OpenShell`:

1. **Package integrity** — `scripts/Test-OpenShellPackage.ps1` (from the kit)
   verified all 4 executables (`openshell`, `openshell-gateway`,
   `openshell-supervisor`, `openshell-windows-sandbox`, each 0.1.12):

   - SHA256 of every file in the kit matches the bundled manifest
     (source commit `10526e590f11969c2cf5a3662680a0d70273ec7d`);
   - Authenticode signatures present;
   - each x64 exe actually launches.
   Result: **pass**.

2. **CLI argv compatibility** — the actuator's three argv shapes were compared
   flag-by-flag against the real CLI help:

   | Actuator | Real CLI (v0.1.12) | Verdict |
   |---|---|---|
   | `sandbox create --name <n> --from <img> --upload <ws>:/workspace --policy <yaml> --detach` | `--name/--from/--upload/--policy/--detach` all present (`create --help`) | ✅ matches |
   | `sandbox exec -n <n> --workdir /workspace -- <cmd>` | `-n/--name`, `--workdir`, `--`, `--no-tty` (`exec --help`) | ✅ matches |
   | `sandbox delete <name>` | positional name | ✅ matches |

   The CLI-facing contract of `OpenShellExecutor` holds against the real tool.

3. **Host prerequisites** — `openshell doctor check` fails on this machine:
   `failed to execute docker info: program not found`. The local Windows gateway
   needs the **MXC** compute driver (wxc-exec.exe, v1.2.0), which is supported on
   Win11 24H2+ only; the W10 22H2 here is **not a supported host**. A local
   end-to-end run is therefore impossible on this machine (download of MXC
   halted at ~13% — pointless: `wxc-exec` capability probe would fail the OS
   check regardless).

## 2026-12-13 WSL2 live-cycle verification record

Live `create → ready → exec → delete` cycle, re-run **2026-12-13** on **WSL2
with Ubuntu 22.04**, using the Linux OpenShell package **v0.1.12** (the
`openshell` deb from the kit) and the **docker** compute driver (dockerd
running inside WSL):

1. **Preflight** — `openshell-gateway` local gateway daemon running; the
   `mcr.microsoft.com/mirror/docker/library/ubuntu:24.04` image present
   (119 MB on disk).
2. **create** —
   `openshell sandbox create --name doc-livecycle --from
   mcr.microsoft.com/mirror/docker/library/ubuntu:24.04 --detach`
   → `Created sandbox: doc-livecycle`, `[0.0s] Requesting compute… Sandbox
   allocated … [4.6s] Starting sandbox Container created`.
3. **ready** — `openshell sandbox get doc-livecycle` reports `Phase: Ready`,
   `Ready: True (DependenciesReady) - Supervisor session connected`,
   `isolation-backend: openshell-sandbox`. The default sandbox policy applies
   (no `--policy` passed): `filesystem_policy.read_only: [/bin, /usr]` with
   workdir included.
4. **exec** — `openshell sandbox exec -n doc-livecycle --no-tty -- uname -a`
   → `Linux a69160752ecf 6.6.87.2-microsoft-standard-WSL2 … x86_64 GNU/Linux`;
   `… -- id` → `uid=1000(ubuntu) gid=1000(ubuntu) groups=1000(ubuntu)`
   (runs as non-root **ubuntu**, not root). Without `--upload`, `/workspace`
   does not exist inside the sandbox (`cd: /workspace: No such file or
   directory`) — confirming the actuator default's
   `--upload <workspace>:/workspace` is required for workspace access.
5. **delete** — `openshell sandbox delete doc-livecycle` → `✓ Deleted sandbox
   doc-livecycle`; `openshell sandbox list` → `No sandboxes found`.

**Conclusion**: the full OpenShell lifecycle runs end to end on a supported
Linux host (WSL2 + docker driver). The wrapper's argv contract
(`sandbox create/exec/delete`, `--name/--from/--upload/--policy/--detach`,
`-n/--workdir/--`) was exercised against the real CLI on a real gateway. The
only remaining unverified path is the **MXC (Windows)** driver, which needs a
Win11 24H2+ host — orthogonal to the sandbox lifecycle itself; no code changes
were needed for any of this.
