"""External subagent job surface — `/v1/subagents/jobs` (+ sidecar token admin).

Two audiences, one service:

* The external surface (`/v1/subagents/jobs*`) is bearer-token authenticated per
  request: `Authorization: Bearer ows_…`. Identity, allowed roles, workspace and the
  permission ceiling are bound server-side by the token (never client-asserted), and the
  job service re-validates every field.
* The local admin endpoints (`/v1/subagents/tokens*`, `/v1/subagents/admin/jobs`) ride
  the machine-local sidecar token like the rest of `/v1` (the app middleware gates them)
  and are what the desktop CLI / settings UI use to mint, list and revoke tokens.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from ...subagents.service import SubagentError
from ..manager import SessionManager


def _bearer(request: Request) -> str:
    auth = (
        request.headers.get("authorization")
        or request.headers.get("Authorization")
        or ""
    )
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def _public(job: dict[str, Any]) -> dict[str, Any]:
    out = dict(job)
    out.pop("approval_item_id", None)
    return out


def build_subagents_router(manager: SessionManager) -> APIRouter:
    router = APIRouter()

    def _entry(request: Request) -> dict[str, Any]:
        token = _bearer(request)
        if not token:
            raise HTTPException(
                status_code=401,
                detail=(
                    "subagent token required (Authorization: Bearer ows_…) — mint one"
                    " with `ocw subagent token mint` on the serving machine"
                ),
            )
        svc = manager.subagent_service()
        entry = svc.tokens.resolve(token)
        if entry is None:
            raise HTTPException(
                status_code=401, detail="invalid or expired subagent token"
            )
        return entry

    # ------------------------------------------------------------ external: jobs
    @router.post("/v1/subagents/jobs")
    def submit_job(request: Request, body: dict | None = None):
        entry = _entry(request)
        svc = manager.subagent_service()
        body = body or {}
        files = body.get("files")
        if files is not None and not isinstance(files, list):
            raise HTTPException(status_code=400, detail="files must be a list of paths")
        timeout_s = body.get("timeout_s")
        if timeout_s is not None:
            try:
                timeout_s = int(timeout_s)
            except (TypeError, ValueError):
                raise HTTPException(
                    status_code=400, detail="timeout_s must be an integer"
                )
        try:
            job = svc.submit(
                entry,
                role=str(body.get("role") or "explore"),
                task=str(body.get("task") or ""),
                criteria=str(body.get("criteria") or ""),
                files=files,
                timeout_s=timeout_s,
            )
        except SubagentError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return _public(job)

    @router.get("/v1/subagents/jobs")
    def list_jobs(request: Request, status: str = ""):
        entry = _entry(request)
        svc = manager.subagent_service()
        return {"jobs": [_public(j) for j in svc.list_jobs(entry, status=status)]}

    @router.get("/v1/subagents/jobs/{job_id}")
    def get_job(request: Request, job_id: str):
        entry = _entry(request)
        svc = manager.subagent_service()
        job = svc.owned_job(job_id, entry)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return _public(job)

    @router.get("/v1/subagents/jobs/{job_id}/result")
    def get_result(request: Request, job_id: str):
        entry = _entry(request)
        svc = manager.subagent_service()
        job = svc.owned_job(job_id, entry)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return {
            "job_id": job["job_id"],
            "status": job.get("status"),
            "role": job.get("role"),
            "result": job.get("result"),
            "error": job.get("error", ""),
        }

    @router.post("/v1/subagents/jobs/{job_id}/cancel")
    def cancel_job(request: Request, job_id: str):
        entry = _entry(request)
        svc = manager.subagent_service()
        job = svc.cancel(job_id, entry)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return _public(job)

    # --------------------------------------------------- local admin: tokens/jobs
    @router.get("/v1/subagents/tokens")
    def list_tokens():
        return {"tokens": manager.subagent_service().list_tokens()}

    @router.post("/v1/subagents/tokens")
    def mint_token(body: dict | None = None):
        svc = manager.subagent_service()
        body = body or {}
        roles = body.get("roles")
        if roles is None:
            roles = body.get("allowed_roles")
        try:
            token = svc.mint_token(
                str(body.get("actor") or ""),
                allowed_roles=roles,
                workspace=str(body.get("workspace") or ""),
                permission_ceiling=str(
                    body.get("permission_ceiling") or body.get("scope") or "readonly"
                ),
                label=str(body.get("label") or ""),
                expires_at=body.get("expires_at") or None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        entry = svc.tokens.resolve(token) or {}
        return {
            "token": token,
            "entry": {k: v for k, v in entry.items() if k != "digest"},
        }

    @router.post("/v1/subagents/tokens/revoke")
    def revoke_token(body: dict | None = None):
        prefix = str((body or {}).get("prefix") or "")
        return {"revoked": manager.subagent_service().revoke_token(prefix)}

    @router.get("/v1/subagents/admin/jobs")
    def admin_jobs(status: str = ""):
        jobs = manager.subagent_service().list_jobs(None, status=status)
        return {"jobs": [_public(j) for j in jobs]}

    # Local admin cancel: the settings UI cancels any job (the bearer route above
    # is ownership-scoped for external callers; `entry=None` is the admin pass).
    @router.post("/v1/subagents/admin/jobs/{job_id}/cancel")
    def admin_cancel_job(job_id: str):
        svc = manager.subagent_service()
        job = svc.cancel(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return _public(job)

    return router
