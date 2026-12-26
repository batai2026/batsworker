"""Unified subagent runtime (P0).

Owns spawning child ``TurnEngine`` runs for coding roles with:
- a fresh context window per child;
- narrowed tools + narrowed permissions (parent permission ∩ role allow-set);
- approval bridging: write/exec approvals from a child surface on the parent's
  approval card (annotated with the subagent origin), or inherited Auto mode;
- lifecycle: run ids, events, timeout, cancellation, concurrency limits, depth limit;
- a structured result contract (summary / changes / tests / findings / verdict / usage)
  plus output-size capping with artifact spill.

The module is intentionally import-light at top level: ``coworker.engine`` and the tool
builders are imported lazily inside functions so ``coworker.agents`` stays importable
without pulling the whole engine stack.
"""

from __future__ import annotations

import asyncio
import logging
import queue
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from ..permissions import Mode, PermissionEngine, READ_ONLY_MODES
from ..tools.registry import ToolRegistry
from .subagent_roles import (
    CODING_ROLES,
    ROLES,
    SubagentRole,
    build_role_tools,
)

logger = logging.getLogger("coworker.subagents")

# Global concurrency ceiling across all parent sessions in this process.
_GLOBAL_SLOTS = threading.BoundedSemaphore(8)

_WRITE_TOOL_NAMES = {
    "write_file",
    "replace_in_file",
    "edit_file",
    "apply_patch",
    "create_file",
    "delete_file",
}


@dataclass
class SubagentLimits:
    """Hard ceilings for subagent fan-out — the runaway guard rails."""

    max_depth: int = 1
    max_concurrent: int = 4  # per parent host
    max_subagents_per_call: int = 8
    default_timeout_s: int = 300
    max_output_chars: int = 8000


@dataclass
class SubagentEvent:
    """A progress event emitted by the runtime for a parent surface."""

    run_id: str
    role: str
    phase: str  # "started" | "finished"
    data: dict[str, Any] = field(default_factory=dict)


class SubagentHost:
    """Per-parent-session shared context for subagent runs.

    Created by ``build_engine``; the parent ``TurnEngine`` binds its event loop at the
    start of each ``run()`` so tools executing in worker threads can schedule approval
    round-trips back onto the parent loop and drain progress events into the parent
    event stream.
    """

    def __init__(
        self,
        *,
        workspace: str | Path,
        provider: Any,
        model: str,
        model_settings: Optional[dict[str, Any]] = None,
        permissions: Optional[PermissionEngine] = None,
        approver: Optional[Callable[..., Any]] = None,
        executor: Any = None,
        limits: Optional[SubagentLimits] = None,
        allowed_roles: Optional[tuple[str, ...]] = None,
        extra_roles: Optional[tuple[Any, ...]] = None,
        event_sink: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        self.workspace = str(Path(workspace).resolve())
        self.provider = provider
        self.model = model
        self.model_settings = dict(model_settings or {})
        self.permissions = permissions
        self.approver = approver
        self.executor = executor
        self.limits = limits or SubagentLimits()
        # Role registry: builtin coding roles + any custom templates this persona ships
        # (P2). `allowed_roles` is filtered against it — a persona can never run a role
        # it did not declare.
        self.role_registry: dict[str, Any] = dict(ROLES)
        for role in extra_roles or ():
            name = getattr(role, "name", None)
            if name and name not in self.role_registry:
                self.role_registry[name] = role
        self.allowed_roles: tuple[str, ...] = tuple(
            normalize_allowed(allowed_roles, self.role_registry)
        )
        self.event_sink = event_sink
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self._session_slots = threading.BoundedSemaphore(
            max(1, int(self.limits.max_concurrent))
        )
        self._events: "queue.Queue[SubagentEvent]" = queue.Queue()
        self._runs: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    # -- parent-loop binding (called by TurnEngine.run) -------------------------
    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop

    # -- event plumbing ---------------------------------------------------------
    def emit(self, event: SubagentEvent) -> None:
        self._events.put(event)
        if self.event_sink is not None:
            try:
                self.event_sink(
                    {
                        "run_id": event.run_id,
                        "role": event.role,
                        "phase": event.phase,
                        **event.data,
                    }
                )
            except Exception:  # a bad sink must never break a subagent run
                logger.exception("subagent event_sink failed")

    def drain_events(self) -> list[SubagentEvent]:
        out: list[SubagentEvent] = []
        while True:
            try:
                out.append(self._events.get_nowait())
            except queue.Empty:
                break
        return out

    # -- cancellation -----------------------------------------------------------
    def register_run(
        self, run_id: str, loop: asyncio.AbstractEventLoop, task: "asyncio.Task[Any]"
    ) -> None:
        with self._lock:
            self._runs[run_id] = {"loop": loop, "task": task}

    def unregister_run(self, run_id: str) -> None:
        with self._lock:
            self._runs.pop(run_id, None)

    def cancel(self, run_id: str) -> bool:
        """Cancel an in-flight subagent run (thread-safe). Returns True if found."""
        with self._lock:
            entry = self._runs.get(run_id)
        if not entry:
            return False
        loop, task = entry.get("loop"), entry.get("task")
        if loop is None or task is None or loop.is_closed():
            return False
        try:
            loop.call_soon_threadsafe(task.cancel)
            return True
        except Exception:
            return False

    def cancel_all(self) -> int:
        with self._lock:
            ids = list(self._runs)
        return sum(1 for rid in ids if self.cancel(rid))


def normalize_allowed(
    roles: Optional[Any], registry: Optional[dict[str, "SubagentRole"]] = None
) -> tuple[str, ...]:
    """Allowed role names for a host, filtered against the host's role registry
    (builtin ROLES + any custom templates). Default is explore-only (never widens)."""
    valid = set(registry or ROLES)
    if roles is True:
        names = [r for r in CODING_ROLES if r in valid]
    elif not roles:
        names = []
    else:
        if isinstance(roles, str):
            roles = [roles]
        names = [str(r).strip().lower() for r in roles]
    out: list[str] = []
    for name in names:
        if name in valid and name not in out:
            out.append(name)
    if not out and "explore" in valid:
        out = ["explore"]
    return tuple(out)


class _RecordingRegistry(ToolRegistry):
    """Registry that records every executed call for result post-processing."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, dict[str, Any], Any]] = []
        self._rec_lock = threading.Lock()

    def execute(self, name: str, arguments: Optional[dict[str, Any]] = None) -> Any:
        result = super().execute(name, arguments)
        with self._rec_lock:
            self.calls.append((name, dict(arguments or {}), result))
        return result


def _narrow_permissions(
    parent: Optional[PermissionEngine],
    role: SubagentRole,
    child_tool_names: set[str],
) -> PermissionEngine:
    """Derive the child's PermissionEngine: parent permissions ∩ role allow-set.

    Never widens: the child inherits the parent's allowlists/roots/overrides verbatim
    (tool allowlists intersected with the child's actual tool names), and readonly
    roles are forced into PLAN mode regardless of the parent's mode.
    """
    if parent is None:
        mode = Mode.PLAN if not role.can_write else Mode.INTERACTIVE
        return PermissionEngine(
            workspace_root=Path("."),
            mode=mode,
        )
    if not role.can_write or parent.mode in READ_ONLY_MODES:
        mode = Mode.PLAN if not role.can_write else parent.mode
    else:
        mode = parent.mode
    return PermissionEngine(
        workspace_root=parent.workspace_root,
        mode=mode,
        allowed_commands=list(parent.allowed_commands),
        auto_allow_tools=set(parent.auto_allow_tools) & child_tool_names,
        session_allow_tools=set(parent.session_allow_tools) & child_tool_names,
        session_allow_commands=set(parent.session_allow_commands),
        allowed_domains=list(parent.allowed_domains),
        session_allow_domains=set(parent.session_allow_domains),
        session_readonly=parent.session_readonly,
        task_rules={k: set(v) for k, v in parent.task_rules.items()},
        risk_overrides=parent.risk_overrides,
        roots=parent.roots,
    )


def _parse_verdict(text: str) -> Optional[str]:
    matches = re.findall(r"VERDICT:\s*(PASS|REJECT)", text or "", flags=re.IGNORECASE)
    return matches[-1].lower() if matches else None


def _parse_findings(text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    pat = re.compile(
        r"^\s*-\s*\[(info|warn|error)\]\s*([^\s:]+)(?::(\d+))?\s*[—–-]\s*(.+)$",
        re.IGNORECASE,
    )
    for line in (text or "").splitlines():
        m = pat.match(line)
        if not m:
            continue
        out.append(
            {
                "severity": m.group(1).lower(),
                "file": m.group(2),
                "line": int(m.group(3)) if m.group(3) else None,
                "note": m.group(4).strip(),
            }
        )
        if len(out) >= 20:
            break
    return out


def _is_error_result(result: Any) -> bool:
    if isinstance(result, dict):
        if result.get("error"):
            return True
        if result.get("ok") is False:
            return True
    return False


def _derive_changes(calls: list[tuple[str, dict[str, Any], Any]]) -> list[dict[str, Any]]:
    changes: dict[str, dict[str, Any]] = {}
    for name, args, result in calls:
        if name not in _WRITE_TOOL_NAMES or _is_error_result(result):
            continue
        path = args.get("path") or args.get("file") or args.get("filename")
        if not path:
            continue
        kind = "deleted" if name == "delete_file" else "modified"
        changes[str(path)] = {"path": str(path), "kind": kind}
    return list(changes.values())


def _derive_tests(calls: list[tuple[str, dict[str, Any], Any]]) -> list[dict[str, Any]]:
    tests: list[dict[str, Any]] = []
    for name, args, result in calls:
        if name != "run_shell":
            continue
        cmd = args.get("command") or args.get("cmd") or ""
        exit_code = None
        if isinstance(result, dict):
            exit_code = result.get("exit_code", result.get("returncode"))
        failed = _is_error_result(result) or (
            exit_code not in (0, None) and exit_code is not False
        )
        tests.append(
            {
                "cmd": str(cmd),
                "status": "failed" if failed else "passed",
            }
        )
        if len(tests) >= 10:
            break
    return tests


class SubagentRunner:
    """Spawns and runs subagent children for one host."""

    def __init__(self, host: SubagentHost) -> None:
        self.host = host

    # -- single run -------------------------------------------------------------
    def run(
        self,
        role: str,
        task: str,
        *,
        name: str = "",
        files: Optional[list[str]] = None,
        criteria: Optional[str] = None,
        timeout_s: Optional[int] = None,
        model: Optional[str] = None,
        max_iterations: Optional[int] = None,
        depth: int = 1,
    ) -> dict[str, Any]:
        role_name = (role or "explore").strip().lower()
        spec = self.host.role_registry.get(role_name)
        if spec is None:
            return _error("unknown_role", f"unknown subagent role: {role!r}", role_name)
        if role_name not in self.host.allowed_roles:
            return _error(
                "role_not_allowed",
                f"role {role_name!r} is not enabled for this agent "
                f"(allowed: {', '.join(self.host.allowed_roles)})",
                role_name,
            )
        if depth > self.host.limits.max_depth:
            return _error(
                "max_depth",
                f"subagent depth {depth} exceeds limit {self.host.limits.max_depth}",
                role_name,
            )
        if not str(task or "").strip():
            return _error("invalid_task", "subagent task is empty", role_name)

        run_id = uuid.uuid4().hex[:12]
        label = name or role_name
        timeout = int(
            timeout_s
            or spec.default_timeout_s
            or self.host.limits.default_timeout_s
        )
        timeout = max(1, timeout)

        # Concurrency: session-level then global; fail fast as "busy" rather than hang.
        if not self.host._session_slots.acquire(timeout=min(5.0, float(timeout))):
            return _error("busy", "too many concurrent subagents in this session", role_name)
        acquired_global = False
        try:
            acquired_global = _GLOBAL_SLOTS.acquire(timeout=min(5.0, float(timeout)))
            if not acquired_global:
                return _error("busy", "too many concurrent subagents", role_name)
            return self._run_inner(
                run_id=run_id,
                role_name=role_name,
                spec=spec,
                task=task,
                label=label,
                files=files,
                criteria=criteria,
                timeout=timeout,
                model=model,
                max_iterations=max_iterations,
            )
        finally:
            if acquired_global:
                _GLOBAL_SLOTS.release()
            self.host._session_slots.release()

    def _run_inner(
        self,
        *,
        run_id: str,
        role_name: str,
        spec: SubagentRole,
        task: str,
        label: str,
        files: Optional[list[str]],
        criteria: Optional[str],
        timeout: int,
        model: Optional[str],
        max_iterations: Optional[int],
    ) -> dict[str, Any]:
        from ..engine import TurnEngine
        from ..tools.shell import LocalExecutor

        ws = self.host.workspace
        executor = None
        if spec.toolset in ("workspace", "test", "custom") and (
            spec.can_write or spec.toolset == "custom"
        ):
            # Builtin write roles and custom templates may need an executor (shell
            # capability availability decides whether it is actually used).
            executor = self.host.executor or LocalExecutor(cwd=ws)

        registry = _RecordingRegistry()
        registry.register_all(
            build_role_tools(
                role_name,
                workspace=ws,
                executor=executor,
                role_registry=self.host.role_registry,
            )
        )
        permissions = _narrow_permissions(
            self.host.permissions, spec, set(registry.names())
        )

        approver = None
        if spec.can_write and permissions.mode not in READ_ONLY_MODES:
            approver = self._make_approver(run_id, role_name)

        prompt = _build_task_prompt(task, files=files, criteria=criteria)
        engine = TurnEngine(
            provider=self.host.provider,
            registry=registry,
            permissions=permissions,
            model=model or self.host.model,
            instructions=spec.instructions,
            approver=approver,
            max_iterations=int(max_iterations or spec.default_max_iterations),
            model_settings=self.host.model_settings,
        )

        started = time.monotonic()
        self.host.emit(
            SubagentEvent(
                run_id=run_id,
                role=role_name,
                phase="started",
                data={"name": label, "task": task[:500]},
            )
        )

        async def _consume() -> tuple[str, str, str]:
            summary = ""
            status = "unknown"
            error = ""
            agen = engine.run(prompt)
            try:
                async for ev in agen:
                    et = getattr(ev, "type", None)
                    et_name = getattr(et, "value", str(et))
                    data = getattr(ev, "data", {}) or {}
                    if et_name == "assistant_message" and data.get("text"):
                        summary = str(data["text"])
                    elif et_name == "turn_end":
                        status = str(data.get("status", "unknown"))
                    elif et_name == "error":
                        error = str(data.get("error", ""))
            finally:
                try:
                    aclose = getattr(agen, "aclose", None)
                    if aclose is not None:
                        await aclose()
                except Exception:
                    pass
            return summary, status, error

        async def _main() -> tuple[str, str, str, str]:
            task_obj = asyncio.current_task()
            loop = asyncio.get_running_loop()
            if task_obj is not None:
                self.host.register_run(run_id, loop, task_obj)
            try:
                try:
                    summary, status, error = await asyncio.wait_for(
                        _consume(), timeout=timeout
                    )
                    return summary, status, error, "done"
                except asyncio.TimeoutError:
                    return "", "timeout", f"subagent timed out after {timeout}s", "timeout"
                except asyncio.CancelledError:
                    return "", "cancelled", "subagent cancelled", "cancelled"
            finally:
                self.host.unregister_run(run_id)

        try:
            summary, engine_status, error, outcome = asyncio.run(_main())
        except Exception as exc:  # pragma: no cover - defensive boundary
            logger.exception("subagent run %s crashed", run_id)
            summary, engine_status, error, outcome = "", "error", str(exc), "error"

        calls = list(registry.calls)
        changes = _derive_changes(calls)
        tests = _derive_tests(calls)
        findings = _parse_findings(summary) if role_name == "reviewer" else []
        verdict = _parse_verdict(summary) if role_name == "reviewer" else None

        artifacts: list[str] = []
        max_chars = int(self.host.limits.max_output_chars)
        if summary and len(summary) > max_chars:
            full_path = self._spill_report(run_id, summary)
            if full_path is not None:
                artifacts.append(str(full_path))
                summary = (
                    summary[:max_chars]
                    + f"\n…(truncated; full report: {full_path})"
                )
            else:
                summary = summary[:max_chars]

        duration_ms = int((time.monotonic() - started) * 1000)
        # Handoff facts for the PARENT session: the files this child run created (so
        # the parent's provenance/fetch-then-execute checks see them) and the tokens
        # it consumed (so the parent's session budget counts them).
        try:
            child_files = engine.provenance_snapshot()
        except Exception:
            child_files = {}
        try:
            child_tokens = int(engine.session_tokens)
        except Exception:
            child_tokens = 0

        ok = outcome == "done" and engine_status == "completed" and bool(summary.strip())
        result: dict[str, Any] = {
            "ok": ok,
            "status": "ok" if ok else _map_status(outcome, engine_status),
            "role": role_name,
            "run_id": run_id,
            "name": label,
            "summary": summary,
            "report": summary,  # back-compat with the original explore tool
            "changes": changes,
            "tests": tests,
            "findings": findings,
            "artifacts": artifacts,
            "usage": {"duration_ms": duration_ms, **({"tokens": child_tokens} if child_tokens else {})},
            "files": child_files,
        }
        if verdict is not None:
            result["verdict"] = verdict
        if error:
            result["error"] = error
        if outcome == "done" and engine_status != "completed":
            result["note"] = (
                f"{role_name} stopped early ({engine_status}); the report may be partial"
            )
        if outcome == "done" and not summary.strip() and not error:
            result["error"] = f"{role_name} produced no report (status: {engine_status})"
            result["ok"] = False
            result["status"] = "error"
        if outcome in ("timeout", "cancelled"):
            result["ok"] = False
            result["status"] = outcome
            result["error"] = error

        self.host.emit(
            SubagentEvent(
                run_id=run_id,
                role=role_name,
                phase="finished",
                data={
                    "name": label,
                    "status": result["status"],
                    "summary": result.get("summary", "")[:500],
                    "duration_ms": duration_ms,
                    "verdict": verdict,
                    **({"tokens": child_tokens} if child_tokens else {}),
                    **({"files": child_files} if child_files else {}),
                },
            )
        )
        return result

    # -- approval bridge --------------------------------------------------------
    def _make_approver(self, run_id: str, role: str):
        parent_approver = self.host.approver
        if parent_approver is None:
            return None
        host = self.host

        async def _bridge(request: Any):
            from ..engine import ApprovalOutcome

            try:
                setattr(request, "subagent", {"run_id": run_id, "role": role})
            except Exception:
                pass
            parent_loop = host.loop
            if parent_loop is not None and parent_loop.is_running():
                try:
                    fut = asyncio.run_coroutine_threadsafe(
                        parent_approver(request), parent_loop
                    )
                    return await asyncio.wrap_future(fut)
                except Exception:
                    logger.exception("subagent approval bridge failed")
                    return ApprovalOutcome.DENY
            try:
                return await parent_approver(request)
            except Exception:
                logger.exception("subagent approval call failed")
                return ApprovalOutcome.DENY

        return _bridge

    def _spill_report(self, run_id: str, text: str) -> Optional[Path]:
        try:
            from ..secrets import state_dir

            d = state_dir() / "subagents"
            d.mkdir(parents=True, exist_ok=True)
            p = d / f"{run_id}.md"
            p.write_text(text, encoding="utf-8")
            return p
        except Exception:
            logger.exception("failed to spill subagent report")
            return None


def _build_task_prompt(
    task: str, *, files: Optional[list[str]] = None, criteria: Optional[str] = None
) -> str:
    parts = [str(task).strip()]
    if files:
        parts.append("Relevant files:\n" + "\n".join(f"- {f}" for f in files))
    if criteria:
        parts.append("Acceptance criteria:\n" + str(criteria).strip())
    return "\n\n".join(parts)


def _map_status(outcome: str, engine_status: str) -> str:
    if outcome == "timeout":
        return "timeout"
    if outcome == "cancelled":
        return "cancelled"
    if outcome != "done":
        return "error"
    if engine_status == "completed":
        return "ok"
    if engine_status in ("error", "failed"):
        return "error"
    return "partial"


def _error(code: str, message: str, role: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "status": code,
        "error": message,
        "summary": "",
        "report": "",
        "changes": [],
        "tests": [],
        "findings": [],
        "artifacts": [],
        "usage": {"duration_ms": 0},
    }
    if role:
        out["role"] = role
    return out
