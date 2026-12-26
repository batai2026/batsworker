"""Subagent job store — durable records of external subagent jobs.

A job is created by an external harness (`POST /v1/subagents/jobs` or the MCP tool),
picked up by the in-process `SubagentService`, and finished with a structured result.
Records live in one JSON file under the server data dir and survive restarts; a TTL
cleanup drops old finished jobs.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

# Job lifecycle: queued → (pending_approval) → running → completed | failed | cancelled | denied
FINAL_STATUSES = ("completed", "failed", "cancelled", "denied")
ACTIVE_STATUSES = ("queued", "pending_approval", "running")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class JobStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()
        self._lock = threading.Lock()

    def create(
        self,
        *,
        token_prefix: str,
        actor: str,
        role: str,
        task: str,
        criteria: str = "",
        files: Optional[list[str]] = None,
        workspace: str = "",
        timeout_s: Optional[int] = None,
        status: str = "queued",
    ) -> dict[str, Any]:
        job: dict[str, Any] = {
            "job_id": uuid.uuid4().hex[:12],
            "token_prefix": token_prefix,
            "actor": actor,
            "role": role,
            "task": task,
            "criteria": criteria or "",
            "files": list(files or []),
            "workspace": workspace,
            "timeout_s": timeout_s,
            "status": status,
            "created_at": _now_iso(),
            "started_at": None,
            "finished_at": None,
            "approval_item_id": "",
            "cancel_requested": False,
            "error": "",
            "result": None,
        }
        with self._lock:
            jobs = self._load()
            jobs[job["job_id"]] = job
            self._save(jobs)
        return dict(job)

    def get(self, job_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            job = self._load().get(job_id)
        return dict(job) if job else None

    def update(self, job_id: str, **fields: Any) -> Optional[dict[str, Any]]:
        with self._lock:
            jobs = self._load()
            job = jobs.get(job_id)
            if job is None:
                return None
            job.update(fields)
            self._save(jobs)
            return dict(job)

    def list(
        self,
        *,
        token_prefix: Optional[str] = None,
        status: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            jobs = list(self._load().values())
        if token_prefix:
            jobs = [j for j in jobs if j.get("token_prefix") == token_prefix]
        if status:
            jobs = [j for j in jobs if j.get("status") == status]
        jobs.sort(key=lambda j: j.get("created_at") or "")
        return [dict(j) for j in jobs]

    def cleanup(self, ttl_seconds: float = 86400.0) -> int:
        """Remove finished jobs older than the TTL. Returns how many were removed."""
        cutoff = datetime.now(timezone.utc).timestamp() - ttl_seconds
        removed = 0
        with self._lock:
            jobs = self._load()
            keep: dict[str, dict[str, Any]] = {}
            for jid, job in jobs.items():
                if job.get("status") in FINAL_STATUSES:
                    ts = _epoch(job.get("finished_at") or job.get("created_at"))
                    if ts is not None and ts < cutoff:
                        removed += 1
                        continue
                keep[jid] = job
            if removed:
                self._save(keep)
        return removed

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, jobs: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(jobs, indent=2, default=str), encoding="utf-8")
        tmp.replace(self.path)


def _epoch(value: Any) -> Optional[float]:
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()
