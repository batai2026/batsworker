"""Subagent tools — `explore`, `delegate_parallel`, `spawn_subagent`.

P0: these are thin wrappers over ``coworker.agents.subagent_runtime`` (the unified
``SubagentRunner``). ``explore`` keeps its original read-only contract and return shape;
``delegate_parallel`` keeps its ``{ok, results, count}`` shape (and now accepts an
optional per-subtask ``role``); ``spawn_subagent`` exposes the coding roles
(``implementer`` / ``tester`` / ``reviewer``) gated by the persona's
``subagent_roles`` trait.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Optional

import aisuite as ai

from ..agents.subagent_roles import (
    EXPLORER_INSTRUCTIONS,
    ROLES,
    build_role_tools,
)
from ..agents.subagent_runtime import SubagentHost, SubagentRunner
from ..permissions import Mode, PermissionEngine
from ..tools.registry import ToolRegistry


def build_explorer_engine(
    *,
    workspace: str | Path,
    provider: Any,
    model: str,
    model_settings: Optional[dict[str, Any]] = None,
    max_iterations: int = 10,
):
    """Build the read-only explorer child engine (back-compat helper)."""
    from ..engine import TurnEngine

    ws = Path(workspace).resolve()
    registry = ToolRegistry()
    registry.register_all(build_role_tools("explore", workspace=ws))
    permissions = PermissionEngine(workspace_root=ws, mode=Mode.PLAN)
    return TurnEngine(
        provider=provider,
        registry=registry,
        permissions=permissions,
        model=model,
        instructions=EXPLORER_INSTRUCTIONS,
        max_iterations=max_iterations,
        model_settings=model_settings or {},
    )


def _ensure_host(
    host: Optional[SubagentHost],
    *,
    workspace: str | Path,
    provider: Any,
    model: str,
    model_settings: Optional[dict[str, Any]],
    allowed_roles: Optional[Any] = None,
    extra_roles: Optional[Any] = None,
) -> SubagentHost:
    if host is not None:
        return host
    ws = Path(workspace).resolve()
    return SubagentHost(
        workspace=ws,
        provider=provider,
        model=model,
        model_settings=model_settings or {},
        permissions=PermissionEngine(workspace_root=ws, mode=Mode.INTERACTIVE),
        allowed_roles=allowed_roles or ("explore",),
        extra_roles=tuple(extra_roles or ()),
    )


def explorer_tools(
    *,
    workspace: str | Path,
    provider: Any,
    model: str,
    model_settings: Optional[dict[str, Any]] = None,
    host: Optional[SubagentHost] = None,
    extra_roles: Optional[Any] = None,
) -> list:
    """The read-only `explore` tool (fresh-context research subagent)."""
    h = _ensure_host(
        host,
        workspace=workspace,
        provider=provider,
        model=model,
        model_settings=model_settings,
        allowed_roles=("explore",),
        extra_roles=extra_roles,
    )
    runner = SubagentRunner(h)

    def explore(task: str) -> dict[str, Any]:
        """Run a read-only research subagent with its own fresh context window.

        Use this for broad multi-file questions ("where is X handled?", "how does Y
        work?") that would otherwise burn your context on many file reads. The
        subagent searches and reads the workspace, then returns only its final report.

        Args:
            task: A self-contained research question. Be specific about what you want
                to know and where to look if you already have a hunch.
        """
        res = runner.run("explore", task)
        report = res.get("report") or res.get("summary") or ""
        if not report:
            return {"error": res.get("error") or "explorer produced no report"}
        out: dict[str, Any] = {"report": report}
        if res.get("note"):
            out["note"] = res["note"]
        return out

    return [
        ai.tool(
            explore,
            metadata=ai.ToolMetadata(
                category="search",
                risk_level="low",
                capabilities=["search"],
                requires_approval=False,
            ),
        )
    ]


def delegate_parallel_tool(
    *,
    workspace: str | Path,
    provider: Any,
    model: str,
    model_settings: Optional[dict[str, Any]] = None,
    host: Optional[SubagentHost] = None,
    allowed_roles: Optional[Any] = None,
    extra_roles: Optional[Any] = None,
) -> list:
    """The `delegate_parallel` tool — fan a big research/implementation job out."""
    h = _ensure_host(
        host,
        workspace=workspace,
        provider=provider,
        model=model,
        model_settings=model_settings,
        allowed_roles=allowed_roles or ("explore",),
        extra_roles=extra_roles,
    )
    runner = SubagentRunner(h)

    def delegate_parallel(subtasks: list) -> dict[str, Any]:
        """Run several subagents in parallel, each with its own fresh context window.

        Each subtask runs independently and returns only its final report; results come
        back keyed by subtask name. Good for chunking a large survey ("map every caller
        of X") or running independent checks. Subtasks may optionally name a `role`
        (explore/implementer/tester/reviewer) when enabled for this agent.

        Args:
            subtasks: List of {"name": str, "task": str, "role"?: str} objects.
                Each needs a short unique name and a self-contained task.
        """
        if not isinstance(subtasks, list) or not subtasks:
            return {"error": "subtasks must be a non-empty list of {name, task} objects"}
        normalized: list[tuple[str, str, str]] = []
        seen: set[str] = set()
        for item in subtasks:
            if not isinstance(item, dict):
                return {"error": "each subtask must be an object with name and task"}
            name = str(item.get("name") or "").strip()
            task = str(item.get("task") or "").strip()
            if not name or not task:
                return {"error": "each subtask needs a non-empty name and task"}
            if name in seen:
                return {"error": f"duplicate subtask name: {name}"}
            role = str(item.get("role") or "explore").strip().lower()
            if role not in ROLES:
                return {"error": f"unknown subagent role: {role}"}
            if role not in h.allowed_roles:
                return {
                    "error": f"role {role!r} is not enabled for this agent "
                    f"(allowed: {', '.join(h.allowed_roles)})"
                }
            seen.add(name)
            normalized.append((name, task, role))

        if len(normalized) > h.limits.max_subagents_per_call:
            return {
                "error": f"too many subtasks ({len(normalized)}); "
                f"max is {h.limits.max_subagents_per_call} per call"
            }

        results: dict[str, dict[str, Any]] = {}
        if len(normalized) == 1:
            name, task, role = normalized[0]
            results[name] = runner.run(role, task, name=name)
        else:
            with ThreadPoolExecutor(max_workers=min(4, len(normalized))) as pool:
                futures = {
                    pool.submit(runner.run, role, task, name=name): name
                    for name, task, role in normalized
                }
                for fut in as_completed(futures):
                    name = futures[fut]
                    try:
                        results[name] = fut.result()
                    except Exception as exc:  # pragma: no cover - defensive
                        results[name] = {
                            "ok": False,
                            "status": "error",
                            "error": str(exc),
                            "report": "",
                            "summary": "",
                        }

        ordered: dict[str, dict[str, Any]] = {}
        for name, _task, _role in normalized:
            res = results.get(name) or {
                "ok": False,
                "status": "error",
                "error": "subtask produced no result",
                "report": "",
                "summary": "",
            }
            entry: dict[str, Any] = {
                "report": res.get("report", ""),
                "status": res.get("status", "unknown"),
            }
            for key in (
                "summary",
                "changes",
                "tests",
                "findings",
                "verdict",
                "error",
                "note",
                "run_id",
                "usage",
                "artifacts",
            ):
                val = res.get(key)
                if val not in (None, [], ""):
                    entry[key] = val
            ordered[name] = entry
        return {"ok": True, "results": ordered, "count": len(ordered)}

    return [
        ai.tool(
            delegate_parallel,
            metadata=ai.ToolMetadata(
                category="search",
                risk_level="low",
                capabilities=["search"],
                requires_approval=False,
            ),
        )
    ]


def spawn_subagent_tool(
    *,
    workspace: str | Path,
    provider: Any,
    model: str,
    model_settings: Optional[dict[str, Any]] = None,
    host: Optional[SubagentHost] = None,
    allowed_roles: Optional[Any] = None,
    extra_roles: Optional[Any] = None,
) -> list:
    """The `spawn_subagent` tool — coding-role subagents with structured results."""
    h = _ensure_host(
        host,
        workspace=workspace,
        provider=provider,
        model=model,
        model_settings=model_settings,
        allowed_roles=allowed_roles or ("explore",),
        extra_roles=extra_roles,
    )
    runner = SubagentRunner(h)
    roles_desc = ", ".join(h.allowed_roles)

    def spawn_subagent(
        role: str,
        task: str,
        files: Optional[list[str]] = None,
        criteria: str = "",
        timeout_s: Optional[int] = None,
    ) -> dict[str, Any]:
        """Spawn a subagent with a specific coding role and fresh context.

        Roles available to this agent: """ + roles_desc + """.

        - explore: read-only research; returns a report.
        - implementer: edits files in the workspace (writes/exec may need approval).
        - tester: runs verification commands; returns test results.
        - reviewer: read-only code review; returns findings and VERDICT: PASS|REJECT.

        The subagent's final result is returned as a structured object
        (status, summary, changes, tests, findings, verdict, usage). Use this to keep
        your own context clean and to delegate scoped coding work.

        Args:
            role: One of the roles listed above.
            task: A self-contained task description for the subagent.
            files: Optional list of relevant file paths to point the subagent at.
            criteria: Optional acceptance criteria for the task.
            timeout_s: Optional timeout in seconds (defaults per role).
        """
        return runner.run(
            role,
            task,
            files=files,
            criteria=criteria or None,
            timeout_s=timeout_s,
        )

    return [
        ai.tool(
            spawn_subagent,
            metadata=ai.ToolMetadata(
                category="search",
                risk_level="low",
                capabilities=["search"],
                requires_approval=False,
            ),
        )
    ]
