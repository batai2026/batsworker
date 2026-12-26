"""Subagent job service — executes external harness subagent jobs.

External harnesses submit jobs with an `ows_` token (REST / MCP / CLI). The service
validates the token's role allowlist, workspace binding and permission ceiling, applies a
per-token rate limit, and runs the job through the P0 `SubagentRunner` in a worker thread.

Write-capable roles (`implementer` / `tester`) additionally require the token's
`permission_ceiling == "workspace_write"`; unless the server is in an auto-approving
mode, the job parks as `pending_approval` behind a desktop Inbox approval card and times
out to a denial if nobody answers. Every submit / approval / finish is audited.
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..agents.subagent_roles import ROLES
from ..agents.subagent_runtime import SubagentHost, SubagentLimits, SubagentRunner
from ..permissions import Mode, PermissionEngine
from .jobs import FINAL_STATUSES, JobStore
from .tokens import VALID_ROLES, SubagentTokens

logger = logging.getLogger("coworker.subagents")

# Hidden internal session that owns approval cards for external subagent jobs. `__`-prefixed
# ids are hidden from the session list (same convention as other internal threads).
HARNESS_SESSION_ID = "__subagent_harness__"


class SubagentError(ValueError):
    """Invalid external subagent job request (mapped to HTTP 400)."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _allow_once(_request: Any) -> Any:
    """Approver for write jobs whose single human approval was already obtained."""
    from ..engine import ApprovalOutcome

    return ApprovalOutcome.ONCE


class SubagentService:
    def __init__(
        self,
        *,
        data_dir: str | Path,
        provider: Any,
        model: str = "gpt-5.6-sol",
        mode: Mode = Mode.INTERACTIVE,
        audit_store: Any = None,
        inbox: Any = None,
        session_store: Any = None,
        max_workers: int = 2,
        jobs_ttl_s: float = 86400.0,
        rate_limit_per_minute: int = 20,
        default_timeout_s: int = 300,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.provider = provider
        self.model = model
        self.mode = mode
        self.audit_store = audit_store
        self.inbox = inbox
        self.session_store = session_store
        self.tokens = SubagentTokens(self.data_dir / "subagent-tokens.json")
        self.jobs = JobStore(self.data_dir / "subagent_jobs.json")
        self.jobs_ttl_s = jobs_ttl_s
        self.rate_limit_per_minute = rate_limit_per_minute
        self.default_timeout_s = default_timeout_s
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, int(max_workers)), thread_name_prefix="subagent-job"
        )
        self._rate_lock = threading.Lock()
        self._rate: dict[str, list[float]] = {}
        self._running_lock = threading.Lock()
        self._running: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------ token admin
    def mint_token(
        self,
        actor: str,
        *,
        allowed_roles: Optional[Any] = None,
        workspace: str = "",
        permission_ceiling: str = "readonly",
        label: str = "",
        expires_at: Optional[str] = None,
    ) -> str:
        return self.tokens.mint(
            actor,
            allowed_roles=allowed_roles,
            workspace=workspace or "",
            permission_ceiling=permission_ceiling,
            label=label,
            expires_at=expires_at,
        )

    def list_tokens(self) -> list[dict[str, Any]]:
        return self.tokens.entries()

    def revoke_token(self, prefix: str) -> int:
        return self.tokens.revoke(prefix)

    # ------------------------------------------------------------------ submit
    def submit(
        self,
        entry: dict[str, Any],
        *,
        role: str,
        task: str,
        criteria: str = "",
        files: Optional[list[str]] = None,
        timeout_s: Optional[int] = None,
    ) -> dict[str, Any]:
        role_name = str(role or "").strip().lower()
        if role_name not in VALID_ROLES:
            raise SubagentError(
                f"unknown subagent role {role_name!r}; valid: {list(VALID_ROLES)}"
            )
        allowed = entry.get("allowed_roles") or []
        if role_name not in allowed:
            raise SubagentError(
                f"role {role_name!r} is not allowed for this token"
                f" (allowed: {', '.join(allowed)})"
            )
        task_text = str(task or "").strip()
        if not task_text:
            raise SubagentError("task is required")
        workspace = str(entry.get("workspace") or "").strip()
        if not workspace:
            raise SubagentError("this token has no workspace bound")
        if not Path(workspace).is_dir():
            raise SubagentError(f"bound workspace does not exist: {workspace}")
        timeout = int(timeout_s) if timeout_s else None
        if timeout is not None and timeout <= 0:
            raise SubagentError("timeout_s must be positive")
        self._check_rate(entry.get("prefix", ""))

        spec = ROLES[role_name]
        job_workspace = workspace
        files_list = [str(f) for f in (files or [])]

        # Permission ceiling: write-capable roles need an explicit workspace_write grant.
        if spec.can_write and entry.get("permission_ceiling") != "workspace_write":
            job = self.jobs.create(
                token_prefix=entry["prefix"],
                actor=entry.get("actor", ""),
                role=role_name,
                task=task_text,
                criteria=str(criteria or ""),
                files=files_list,
                workspace=job_workspace,
                timeout_s=timeout,
                status="denied",
            )
            job = self.jobs.update(
                job["job_id"],
                finished_at=_now_iso(),
                error=(
                    f"role {role_name!r} requires a workspace_write token "
                    "(this token is readonly)"
                ),
            ) or job
            self._audit("submitted", "denied", job, reason=job.get("error", ""))
            return job

        # Write roles under a non-auto mode park behind a desktop approval card.
        needs_approval = spec.can_write and self.mode not in (
            Mode.AUTO_APPROVE,
            Mode.BYPASS_APPROVALS,
        )
        job = self.jobs.create(
            token_prefix=entry["prefix"],
            actor=entry.get("actor", ""),
            role=role_name,
            task=task_text,
            criteria=str(criteria or ""),
            files=files_list,
            workspace=job_workspace,
            timeout_s=timeout,
            status="pending_approval" if needs_approval else "queued",
        )
        self._audit(
            "submitted",
            "pending_approval" if needs_approval else "queued",
            job,
        )
        try:
            self._executor.submit(self._execute_job, job["job_id"], needs_approval)
        except RuntimeError as exc:  # executor shut down
            job = self.jobs.update(
                job["job_id"], status="failed", finished_at=_now_iso(), error=str(exc)
            ) or job
        try:
            self.jobs.cleanup(self.jobs_ttl_s)
        except Exception:  # cleanup is best-effort
            logger.exception("subagent job cleanup failed")
        return self.jobs.get(job["job_id"]) or job

    # ------------------------------------------------------------------ queries
    def owned_job(self, job_id: str, entry: dict[str, Any]) -> Optional[dict[str, Any]]:
        job = self.jobs.get(job_id)
        if job is None:
            return None
        if job.get("token_prefix") != entry.get("prefix"):
            return None
        return job

    def list_jobs(
        self, entry: Optional[dict[str, Any]] = None, *, status: str = ""
    ) -> list[dict[str, Any]]:
        return self.jobs.list(
            token_prefix=(entry or {}).get("prefix") if entry is not None else None,
            status=status or None,
        )

    # ------------------------------------------------------------------ cancel
    def cancel(self, job_id: str, entry: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
        job = self.jobs.get(job_id)
        if job is None:
            return None
        if entry is not None and job.get("token_prefix") != entry.get("prefix"):
            return None
        status = job.get("status")
        if status in ("completed", "failed", "denied", "cancelled"):
            return job
        if status in ("queued", "pending_approval"):
            job = self.jobs.update(
                job_id,
                status="cancelled",
                finished_at=_now_iso(),
                error="cancelled",
                cancel_requested=True,
            ) or job
            aid = job.get("approval_item_id")
            if aid and self.inbox is not None:
                try:
                    self.inbox.resolve(aid, "deny")
                except Exception:
                    pass
            self._audit("cancelled", "cancelled", job)
            return job
        # running: flag + best-effort cancellation of the child turn
        job = self.jobs.update(job_id, cancel_requested=True) or job
        with self._running_lock:
            ent = self._running.get(job_id)
        if ent and ent.get("run_id"):
            try:
                ent["host"].cancel(ent["run_id"])
            except Exception:
                logger.exception("subagent job cancel failed")
        return self.jobs.get(job_id) or job

    # ------------------------------------------------------------------ execution
    def _execute_job(self, job_id: str, needs_approval: bool) -> None:
        try:
            job = self.jobs.get(job_id)
            if job is None or job.get("status") in FINAL_STATUSES:
                return
            if needs_approval:
                ok, item_id, reason = self._await_approval(job_id)
                if item_id:
                    self.jobs.update(job_id, approval_item_id=item_id)
                job = self.jobs.get(job_id)
                if job is None or job.get("status") == "cancelled":
                    return
                if not ok:
                    job = self.jobs.update(
                        job_id,
                        status="denied",
                        finished_at=_now_iso(),
                        error=reason or "denied by user",
                    )
                    self._audit("approval", "denied", job, reason=reason)
                    return
                self._audit("approval", "allow", self.jobs.get(job_id))

            job = self.jobs.get(job_id)
            if job is None or job.get("status") == "cancelled":
                return
            self.jobs.update(job_id, status="running", started_at=_now_iso())
            result = self._run_subagent(job)
            job = self.jobs.get(job_id) or job
            if result.get("status") == "cancelled":
                final = "cancelled"
            elif result.get("ok"):
                final = "completed"
            else:
                final = "failed"
            self.jobs.update(
                job_id,
                status=final,
                finished_at=_now_iso(),
                result=result,
                error=str(result.get("error") or ""),
            )
            self._audit(
                "finished",
                final,
                job,
                reason=str(result.get("error") or ""),
                result_preview=str(result.get("summary") or ""),
            )
        except Exception as exc:  # defensive boundary: never lose the job record
            logger.exception("subagent job %s crashed", job_id)
            try:
                job = self.jobs.update(
                    job_id,
                    status="failed",
                    finished_at=_now_iso(),
                    error=str(exc),
                )
                self._audit("finished", "failed", job, reason=str(exc))
            except Exception:
                pass

    def _run_subagent(self, job: dict[str, Any]) -> dict[str, Any]:
        ws = str(job["workspace"])
        role_name = str(job["role"])
        permissions = PermissionEngine(workspace_root=Path(ws), mode=self.mode)
        limits = SubagentLimits(max_depth=1, max_concurrent=2)
        run_holder: dict[str, Any] = {"host": None, "run_id": None}

        def _sink(evt: dict[str, Any]) -> None:
            if evt.get("phase") == "started" and evt.get("run_id"):
                rid = str(evt["run_id"])
                run_holder["run_id"] = rid
                with self._running_lock:
                    ent = self._running.get(job["job_id"])
                    if ent is not None:
                        ent["run_id"] = rid

        role = ROLES[role_name]
        host = SubagentHost(
            workspace=ws,
            provider=self.provider,
            model=self.model,
            model_settings=None,
            permissions=permissions,
            approver=_allow_once if role.can_write else None,
            limits=limits,
            allowed_roles=(role_name,),
            event_sink=_sink,
        )
        with self._running_lock:
            # Entries match the cancel path's contract: ent["host"] + ent["run_id"].
            self._running[job["job_id"]] = {"host": host, "run_id": None}
        try:
            return SubagentRunner(host).run(
                role_name,
                str(job["task"]),
                files=job.get("files") or None,
                criteria=job.get("criteria") or None,
                timeout_s=job.get("timeout_s") or self.default_timeout_s,
                depth=0,
            )
        finally:
            with self._running_lock:
                self._running.pop(job["job_id"], None)

    def _await_approval(self, job_id: str) -> tuple[bool, str, str]:
        job = self.jobs.get(job_id)
        if job is None:
            return False, "", "job disappeared"
        if self.inbox is None:
            return False, "", "approval surface unavailable"
        item_id = self._create_approval_item(job)
        timeout = float(job.get("timeout_s") or self.default_timeout_s or 300)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            current = self.jobs.get(job_id)
            if current is not None and (
                current.get("status") == "cancelled"
                or current.get("cancel_requested")
            ):
                try:
                    self.inbox.resolve(item_id, "deny")
                except Exception:
                    pass
                return False, item_id, "cancelled"
            item = self.inbox.get(item_id)
            if item is not None and getattr(item, "state", "") == "resolved":
                resolution = str(getattr(item, "resolution", "") or "").strip().lower()
                if resolution in ("allow", "always", "approved"):
                    return True, item_id, ""
                return False, item_id, f"denied by user ({resolution or 'no reason'})"
            time.sleep(0.05)
        try:
            self.inbox.resolve(item_id, "deny")
        except Exception:
            pass
        return False, item_id, f"approval timed out after {int(timeout)}s"

    def _create_approval_item(self, job: dict[str, Any]) -> str:
        sid = HARNESS_SESSION_ID
        if self.session_store is not None:
            try:
                existing = self.session_store.load(sid)
                if existing is None:
                    from ..sessions import SessionRecord

                    self.session_store.save(
                        SessionRecord(
                            session_id=sid,
                            workspace=str(job.get("workspace") or ""),
                            model=self.model or "gpt-5.6-sol",
                            mode="interactive",
                            messages=[],
                            agent="cowork",
                            title="Subagent jobs",
                        )
                    )
            except Exception:
                logger.exception("failed to create subagent approval session record")
        body = (
            f"Actor: {job.get('actor', '')} (token {job.get('token_prefix', '')})\n"
            f"Workspace: {job.get('workspace', '')}\n"
            f"Task: {str(job.get('task') or '')[:600]}"
        )
        item = self.inbox.add_approval(
            sid,
            f"Allow external subagent job ({job.get('role')})?",
            body=body,
            inbox="default",
            data={
                "subagent_job": job.get("job_id", ""),
                "role": job.get("role", ""),
                "actor": job.get("actor", ""),
                "workspace": job.get("workspace", ""),
            },
        )
        return item.id

    # ------------------------------------------------------------------ helpers
    def _check_rate(self, token_prefix: str) -> None:
        limit = int(self.rate_limit_per_minute or 0)
        if limit <= 0:
            return
        now = time.monotonic()
        with self._rate_lock:
            bucket = [t for t in self._rate.get(token_prefix, []) if now - t < 60.0]
            if len(bucket) >= limit:
                self._rate[token_prefix] = bucket
                raise SubagentError(
                    f"rate limit exceeded ({limit} jobs per minute for this token)"
                )
            bucket.append(now)
            self._rate[token_prefix] = bucket

    def _audit(
        self,
        stage: str,
        status: str,
        job: Optional[dict[str, Any]],
        *,
        reason: str = "",
        result_preview: str = "",
    ) -> None:
        if self.audit_store is None:
            return
        job = job or {}
        try:
            self.audit_store.append(
                {
                    "session_id": "",
                    "agent": "subagents",
                    "workspace": job.get("workspace", ""),
                    "connector": "subagents",
                    "tool": "subagent_job",
                    "stage": stage,
                    "status": status,
                    "approval": "",
                    "call_id": job.get("job_id", ""),
                    "arguments": {
                        "role": job.get("role", ""),
                        "actor": job.get("actor", ""),
                        "token": job.get("token_prefix", ""),
                    },
                    "result_preview": result_preview,
                    "reason": reason,
                }
            )
        except Exception:  # audit must never break a job
            logger.exception("subagent audit append failed")

    def close(self) -> None:
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
