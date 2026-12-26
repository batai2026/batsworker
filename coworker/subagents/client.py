"""HTTP client for the external subagent job surface (used by the CLI and MCP server)."""

from __future__ import annotations

from typing import Any, Optional


class SubagentClient:
    def __init__(self, url: str, token: str, *, timeout: float = 30.0) -> None:
        self.url = str(url or "").rstrip("/")
        self.token = str(token or "")
        self.timeout = float(timeout)

    def _request(
        self, method: str, path: str, body: Optional[dict[str, Any]] = None
    ) -> Any:
        import httpx

        headers = {"Authorization": f"Bearer {self.token}"}
        resp = httpx.request(
            method,
            f"{self.url}{path}",
            headers=headers,
            json=body,
            timeout=self.timeout,
        )
        try:
            data = resp.json()
        except Exception:
            data = {"error": resp.text}
        if resp.status_code >= 400:
            detail = data.get("error") if isinstance(data, dict) else None
            raise RuntimeError(detail or f"HTTP {resp.status_code}")
        return data

    def submit(
        self,
        role: str,
        task: str,
        *,
        criteria: str = "",
        files: Optional[list[str]] = None,
        timeout_s: Optional[int] = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"role": role, "task": task}
        if criteria:
            body["criteria"] = criteria
        if files:
            body["files"] = list(files)
        if timeout_s:
            body["timeout_s"] = int(timeout_s)
        return self._request("POST", "/v1/subagents/jobs", body)

    def status(self, job_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/subagents/jobs/{job_id}")

    def result(self, job_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/subagents/jobs/{job_id}/result")

    def cancel(self, job_id: str) -> dict[str, Any]:
        return self._request("POST", f"/v1/subagents/jobs/{job_id}/cancel", {})

    def list_jobs(self, status: str = "") -> dict[str, Any]:
        path = "/v1/subagents/jobs"
        if status:
            path += f"?status={status}"
        return self._request("GET", path)
