"""Subagent access tokens — identity for external harnesses calling subagents.

A token binds server-side: actor, allowed subagent roles (default explore + reviewer),
the workspace it may run in, a permission ceiling (default readonly; write needs an
explicit `workspace_write` grant) and an optional expiry. Only the sha256 digest is
stored; the plaintext (`ows_…`) is shown once at mint time and can be revoked.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

_TOKEN_PREFIX = "ows_"
VALID_ROLES = ("explore", "implementer", "tester", "reviewer")
DEFAULT_ROLES = ("explore", "reviewer")
VALID_CEILINGS = ("readonly", "workspace_write")


class SubagentTokenError(ValueError):
    """Invalid token request (bad role, bad ceiling, missing actor)."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_ts(value: Any) -> Optional[datetime]:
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
    return dt


def _normalize_roles(raw: Any) -> list[str]:
    if raw is None:
        return list(DEFAULT_ROLES)
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.split(",") if part.strip()]
    if not isinstance(raw, (list, tuple)):
        raise SubagentTokenError("allowed_roles must be a list of role names")
    out: list[str] = []
    for item in raw:
        name = str(item).strip().lower()
        if name not in VALID_ROLES:
            raise SubagentTokenError(
                f"unknown subagent role {name!r}; valid: {list(VALID_ROLES)}"
            )
        if name not in out:
            out.append(name)
    if not out:
        raise SubagentTokenError("at least one role must be allowed")
    return out


class SubagentTokens:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()
        self._lock = threading.Lock()

    def mint(
        self,
        actor: str,
        *,
        allowed_roles: Optional[Any] = None,
        workspace: str = "",
        permission_ceiling: str = "readonly",
        label: str = "",
        expires_at: Optional[str] = None,
    ) -> str:
        actor = str(actor or "").strip()
        if not actor:
            raise SubagentTokenError("actor is required")
        roles = _normalize_roles(allowed_roles)
        ceiling = str(permission_ceiling or "readonly").strip().lower()
        if ceiling not in VALID_CEILINGS:
            raise SubagentTokenError(
                f"permission_ceiling must be one of {list(VALID_CEILINGS)}"
            )
        if expires_at is not None and _parse_ts(expires_at) is None:
            raise SubagentTokenError("expires_at must be an ISO-8601 timestamp")
        ws = ""
        if workspace:
            try:
                ws = str(Path(str(workspace)).expanduser().resolve())
            except (OSError, ValueError):
                ws = str(workspace)
        token = _TOKEN_PREFIX + secrets.token_urlsafe(32)
        entry: dict[str, Any] = {
            "prefix": token[:12],
            "digest": _digest(token),
            "actor": actor,
            "allowed_roles": roles,
            "workspace": ws,
            "permission_ceiling": ceiling,
            "label": str(label or ""),
            "created_ts": _now_iso(),
            "expires_at": str(expires_at) if expires_at else "",
        }
        with self._lock:
            entries = self._load()
            entries[entry["prefix"]] = entry
            self._save(entries)
        return token

    def resolve(self, token: str) -> Optional[dict[str, Any]]:
        """Return the token's entry if valid and unexpired, else None."""
        if not token or not str(token).startswith(_TOKEN_PREFIX):
            return None
        digest = _digest(token)
        with self._lock:
            entries = self._load()
        for entry in entries.values():
            if secrets.compare_digest(entry.get("digest", ""), digest):
                exp = _parse_ts(entry.get("expires_at"))
                if exp is not None and exp <= datetime.now(timezone.utc):
                    return None
                return dict(entry)
        return None

    def entries(self) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._load().values())
        return sorted(
            (
                {k: v for k, v in e.items() if k != "digest"}
                for e in items
            ),
            key=lambda e: e.get("created_ts", ""),
        )

    def revoke(self, prefix: str) -> int:
        prefix = (prefix or "").strip()
        if not prefix:
            return 0
        with self._lock:
            entries = self._load()
            keep = {
                key: entry
                for key, entry in entries.items()
                if not entry["prefix"].startswith(prefix)
            }
            removed = len(entries) - len(keep)
            if removed:
                self._save(keep)
            return removed

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, entries: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(entries, indent=2), encoding="utf-8")
        tmp.replace(self.path)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
