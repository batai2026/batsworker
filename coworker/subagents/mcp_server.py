"""`subagent-jobs` — the external subagent job surface as a stdio MCP server.

An external harness (any MCP client) runs `ocw subagent mcp --url … --token …`, and gets
four tools: subagent_submit / subagent_status / subagent_result / subagent_cancel. The
token binds identity, allowed roles, workspace and permission ceiling server-side; this
module is a thin HTTP client and holds no authority of its own.
"""

from __future__ import annotations

from typing import Any, Optional

from .client import SubagentClient


def build(client: SubagentClient):
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP(
        "subagent-jobs",
        instructions=(
            "External subagent jobs: submit a coding subagent task (explore / implementer"
            " / tester / reviewer, per what your token allows) in a bound workspace and"
            " read back its structured result. Jobs are asynchronous: submit returns a"
            " job_id; poll subagent_status / subagent_result until the status is final"
            " (completed / failed / cancelled / denied). Write roles require a"
            " workspace_write token and may wait on a human approval."
        ),
    )

    def _safe(fn, *args, **kwargs) -> Any:
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            return {"error": str(exc)}

    @mcp.tool()
    def subagent_submit(
        role: str,
        task: str,
        criteria: str = "",
        files: Optional[list[str]] = None,
        timeout_s: Optional[int] = None,
    ) -> Any:
        """Submit a subagent job. `role` must be allowed by your token (default token
        allows explore + reviewer). `task` is a self-contained task description;
        `criteria` optional acceptance criteria; `files` optional workspace-relative
        paths; `timeout_s` optional job timeout."""
        return _safe(
            client.submit,
            role,
            task,
            criteria=criteria or "",
            files=files or None,
            timeout_s=timeout_s,
        )

    @mcp.tool()
    def subagent_status(job_id: str) -> Any:
        """Get one job's status record (queued / pending_approval / running /
        completed / failed / cancelled / denied)."""
        return _safe(client.status, job_id)

    @mcp.tool()
    def subagent_result(job_id: str) -> Any:
        """Get a job's structured result (summary, changes, tests, findings, verdict,
        usage) plus job status and error."""
        return _safe(client.result, job_id)

    @mcp.tool()
    def subagent_cancel(job_id: str) -> Any:
        """Cancel a queued / pending-approval / running job."""
        return _safe(client.cancel, job_id)

    return mcp


def serve(url: str, token: str) -> None:
    build(SubagentClient(url, token)).run("stdio")
