"""Third-party persona loading + install-time capability consent.

A persona is loaded from a local directory or a git URL. Because a persona ships no executable
code (it only references vetted catalog capabilities, connectors, and MCP servers), "installing"
one is a light trust event: we compute a **consent summary** of what it will be able to do
(tools, risk classes, connectors, MCP, messaging, recommended mode) and the user approves that
before the persona is enabled. Loading never writes risk overrides or elevates any mode.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable

from .manifest import PersonaManifest


def consent_summary(m: PersonaManifest) -> dict:
    """What a persona will be able to do — shown at install for the user to approve."""
    from ..catalog import risk_summary

    return {
        "id": m.id,
        "name": m.name,
        "description": m.description,
        "tools": list(m.tools),
        "risk": sorted(rc.value for rc in risk_summary(m.tools)),
        # "all" | [connector ids] | [] — the consent screen shows the actual names,
        # never a bare "uses connectors" bit (OPE-93).
        "connectors": "all" if m.connectors is True else list(m.connectors or ()),
        "mcp": list(m.mcp),
        "messaging": m.messaging,
        # "lead" personas can create and direct worker coworkers — the consent
        # screen says that plainly (capability firebreak as a manifest fact).
        "team": m.team,
        "recommended_mode": m.default_permission_mode,
        "recommended_models": list(m.recommended_models),
        # Recommended connectors/MCP with reasons + tiers — the consent screen shows
        # these so the user knows what the coworker hopes to use (sharing v1).
        "recommends": [
            {"kind": r.kind, "ref": r.ref, "reason": r.reason, "tier": r.tier}
            for r in m.recommends
        ],
        "version": m.version,
        "source": m.source,
        "builtin": m.builtin,
    }


def capability_set(m: PersonaManifest) -> set[str]:
    """The persona's capability surface as a flat comparable set — used to decide
    whether an update GREW capabilities (which requires re-consent; a same-or-smaller
    update keeps the user's enabled state)."""
    caps = {f"tool:{t}" for t in m.tools}
    caps |= {f"mcp:{s}" for s in m.mcp}
    # Per-connector caps (OPE-93): an update that ADDS a connector must grow the set and
    # re-trigger consent — the old single "connectors" bit hid exactly that change.
    if m.connectors is True:
        caps.add("connectors:all")
    else:
        caps |= {f"connector:{c}" for c in m.connectors or ()}
    if m.messaging:
        caps.add("messaging")
    # An update that turns a solo persona into a lead/worker must re-consent —
    # team capability changes who the coworker can direct or be directed by.
    if m.team:
        caps.add(f"team:{m.team}")
    return caps


def git_clone(
    url: str, dest: Path
) -> None:  # pragma: no cover - exercised via injection
    """Shallow-clone a persona repo. Injectable so tests don't touch the network."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "clone", "--depth", "1", url, str(dest)],
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )


def git_remote_head(url: str) -> str | None:
    """The remote HEAD commit of `url` (`git ls-remote`) — the git analogue of an
    ETag: cheap, and enough to tell whether a cached clone is stale. None when the
    remote cannot be reached (the caller then keeps the cached copy)."""
    try:
        out = subprocess.run(
            ["git", "ls-remote", url, "HEAD"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    lines = (out.stdout or "").strip().splitlines()
    if not lines:
        return None
    parts = lines[0].split()
    return parts[0] if parts else None


def git_local_head(dest: Path) -> str | None:
    """The cached clone's HEAD commit, or None when it is not a git checkout."""
    try:
        out = subprocess.run(
            ["git", "-C", str(dest), "rev-parse", "HEAD"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return (out.stdout or "").strip() or None


def git_update(url: str, dest: Path) -> None:
    """Fast-forward a shallow cached clone to the remote HEAD (fetch + hard reset)."""
    subprocess.run(
        ["git", "-C", str(dest), "fetch", "--depth", "1", "origin", "HEAD"],
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    subprocess.run(
        ["git", "-C", str(dest), "reset", "--hard", "FETCH_HEAD"],
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


def cache_dir_for(url: str, base: Path) -> Path:
    """A stable cache directory for a git URL (sanitized last path segment + short hash).
    The slug is capped so a long repo name / local path URL cannot push the cache
    path past Windows' path-length limit."""
    import hashlib

    slug = url.rstrip("/").split("/")[-1].removesuffix(".git") or "persona"
    slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in slug)[:48] or "persona"
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
    return base / f"{slug}-{digest}"


def _force_rmtree(path: Path) -> None:
    """Remove a cached clone even when Windows marked git objects read-only."""
    import os
    import shutil
    import stat
    import sys

    def _clear(func, p, _exc) -> None:
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            func(p)
        except OSError:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_clear)
    else:  # pragma: no cover - py<3.12
        shutil.rmtree(path, onerror=_clear)


def clone_persona_repo(
    url: str,
    base: Path,
    *,
    clone: Callable[[str, Path], None] = git_clone,
    refresh: bool = True,
    force: bool = False,
    remote_head: Callable[[str], str | None] | None = None,
    local_head: Callable[[Path], str | None] | None = None,
    update: Callable[[str, Path], None] | None = None,
) -> Path:
    """Clone (or reuse) a persona repo under ``base`` and return its directory.

    Cache freshness: when a cached clone exists its HEAD is compared with the remote
    HEAD (``git ls-remote`` — the git analogue of an ETag) and the clone is updated
    when they differ. ``force`` re-clones unconditionally; ``refresh=False`` keeps the
    old use-the-cache behaviour. Any probe/update failure keeps the cached copy — a
    stale clone beats a failed install (and an offline re-install still works).
    """
    dest = cache_dir_for(url, base)
    if not dest.is_dir():
        clone(url, dest)
        return dest
    if force:
        _force_rmtree(dest)
        clone(url, dest)
        return dest
    if not refresh:
        return dest
    probe = remote_head or git_remote_head
    try:
        remote = probe(url)
        if remote is None:
            return dest
        local = (local_head or git_local_head)(dest)
        if local == remote:
            return dest
        (update or git_update)(url, dest)
    except Exception:
        return dest  # best-effort refresh: keep what we have on any failure
    return dest
