"""Subagents cluster split out of manager.py (manager-split refactor).

Mixin methods only; shared state lives on the SessionManager facade (self.*).
"""

from __future__ import annotations

from typing import Any

from .manager_base import ManagerBase


class SubagentsMixin(ManagerBase):
    def subagent_service(self) -> Any:
        """Lazily construct the external subagent job service (P1a)."""
        svc = getattr(self, "_subagent_service", None)
        if svc is None:
            from ..subagents.service import SubagentService

            svc = SubagentService(
                data_dir=self.data_dir,
                provider=self.provider,
                model=self.model,
                mode=self.mode,
                audit_store=self.audit_store,
                inbox=self.inbox,
                session_store=self.session_store,
            )
            self._subagent_service = svc
        return svc
