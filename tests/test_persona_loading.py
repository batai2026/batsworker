"""Phase 2 gate — third-party persona loading (dir + git URL) and install-time consent."""

from __future__ import annotations

import pytest

from coworker.personas.loading import consent_summary
from coworker.personas.manifest import ManifestError, parse_manifest
from coworker.personas.registry import PersonaRegistry

THIRD_PARTY = """---
id: acme-ops
name: Acme Ops Coworker
icon: ops
tagline: Acme's ops worker
family: knowledge
workspace: deliverable
tools: [files, search, shell, todo]
connectors: [github]
mcp: [acme-pager]
recommended_models: [anthropic:claude-opus-4-8]
default_permission_mode: interactive
---
You are Acme's ops coworker.
"""


def _persona_dir(tmp_path, name="acme.md", text=THIRD_PARTY):
    d = tmp_path / "vendor"
    d.mkdir(exist_ok=True)
    (d / name).write_text(text, encoding="utf-8")
    return d


def test_consent_summary_lists_capabilities():
    m = parse_manifest(THIRD_PARTY)
    s = consent_summary(m)
    assert s["tools"] == ["files", "search", "shell", "todo"]
    assert set(s["risk"]) == {"read", "write_local", "exec"}
    assert s["connectors"] == ["github"] and s["mcp"] == ["acme-pager"]
    assert s["recommended_mode"] == "interactive"


def test_install_from_dir_lands_disabled_pending_consent(tmp_path):
    reg = PersonaRegistry(state_path=tmp_path / "personas.json")
    summaries = reg.install_from_dir(_persona_dir(tmp_path))
    assert [s["id"] for s in summaries] == ["acme-ops"]
    # Installed but NOT enabled / surfaced until the user approves.
    assert "acme-ops" in reg.ids()
    assert reg.is_enabled("acme-ops") is False
    assert reg.is_surfaced("acme-ops") is False
    assert "acme-ops" not in [e["name"] for e in reg.sidebar()]
    # The user approves → enable + surface.
    reg.set_enabled("acme-ops", True)
    reg.set_surfaced("acme-ops", True)
    assert "acme-ops" in [e["name"] for e in reg.sidebar()]
    assert reg.agent("acme-ops").requires_folder is False


def test_installed_persona_persists_across_restart(tmp_path):
    reg = PersonaRegistry(state_path=tmp_path / "personas.json")
    reg.install_from_dir(_persona_dir(tmp_path))
    reg.set_enabled("acme-ops", True)
    # A fresh registry reloads the installed persona (source persisted) + its state.
    reg2 = PersonaRegistry(state_path=tmp_path / "personas.json")
    assert "acme-ops" in reg2.ids() and reg2.is_enabled("acme-ops")


def test_install_from_git_uses_injected_clone(tmp_path):
    reg = PersonaRegistry(state_path=tmp_path / "personas.json")

    def fake_clone(url, dest):
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "acme.md").write_text(THIRD_PARTY, encoding="utf-8")

    summaries = reg.install_from_git(
        "https://example.com/acme/persona.git",
        cache_base=tmp_path / "cache",
        clone=fake_clone,
    )
    assert [s["id"] for s in summaries] == ["acme-ops"]
    assert "acme-ops" in reg.ids()


def test_install_from_git_forwards_refresh_and_force(tmp_path, monkeypatch):
    from coworker.personas import loading

    seen: dict = {}

    def fake_clone_repo(url, base, *, clone=None, refresh=True, force=False, **kw):
        seen.update(url=url, refresh=refresh, force=force)
        d = tmp_path / "bundle"
        d.mkdir(exist_ok=True)
        (d / "acme.md").write_text(THIRD_PARTY, encoding="utf-8")
        return d

    monkeypatch.setattr(loading, "clone_persona_repo", fake_clone_repo)
    reg = PersonaRegistry(state_path=tmp_path / "personas.json")
    summaries = reg.install_from_git(
        "https://example.com/acme/persona.git", refresh=False, force=True
    )
    assert seen == {
        "url": "https://example.com/acme/persona.git",
        "refresh": False,
        "force": True,
    }
    assert [s["id"] for s in summaries] == ["acme-ops"]


# ------------------------------------------------------------- git cache freshness


def test_clone_cache_refreshes_when_remote_head_moved(tmp_path):
    from coworker.personas.loading import cache_dir_for, clone_persona_repo

    base = tmp_path / "cache"
    url = "https://gitea.example/team/persona.git"
    calls = {"clone": 0, "update": 0}

    def fake_clone(u, dest):
        calls["clone"] += 1
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "manifest.md").write_text("v1", encoding="utf-8")

    def fake_update(u, dest):
        calls["update"] += 1
        (dest / "manifest.md").write_text("v2", encoding="utf-8")

    dest = clone_persona_repo(url, base, clone=fake_clone)
    assert dest.is_dir() and calls["clone"] == 1
    assert dest == cache_dir_for(url, base)

    # Same remote HEAD → the cached clone is reused untouched
    clone_persona_repo(
        url,
        base,
        clone=fake_clone,
        remote_head=lambda u: "aaa",
        local_head=lambda d: "aaa",
        update=fake_update,
    )
    assert calls["update"] == 0

    # Remote moved → updated in place
    clone_persona_repo(
        url,
        base,
        clone=fake_clone,
        remote_head=lambda u: "bbb",
        local_head=lambda d: "aaa",
        update=fake_update,
    )
    assert calls["update"] == 1
    assert (dest / "manifest.md").read_text(encoding="utf-8") == "v2"


def test_clone_cache_keeps_cached_copy_when_remote_unreachable(tmp_path):
    from coworker.personas.loading import clone_persona_repo

    base = tmp_path / "cache"
    url = "https://gitea.example/team/persona.git"
    updated: list = []

    def fake_clone(u, dest):
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "manifest.md").write_text("v1", encoding="utf-8")

    dest = clone_persona_repo(url, base, clone=fake_clone)
    clone_persona_repo(
        url,
        base,
        clone=fake_clone,
        remote_head=lambda u: None,  # offline / unreachable
        local_head=lambda d: "aaa",
        update=lambda u, d: updated.append(d),
    )
    assert updated == []
    assert (dest / "manifest.md").read_text(encoding="utf-8") == "v1"


def test_clone_cache_force_reclones(tmp_path):
    from coworker.personas.loading import clone_persona_repo

    base = tmp_path / "cache"
    url = "https://gitea.example/team/persona.git"
    clones: list = []

    def fake_clone(u, dest):
        clones.append(dest)
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "manifest.md").write_text(f"clone-{len(clones)}", encoding="utf-8")

    dest = clone_persona_repo(url, base, clone=fake_clone)
    clone_persona_repo(url, base, clone=fake_clone, force=True)
    assert len(clones) == 2
    assert (dest / "manifest.md").read_text(encoding="utf-8") == "clone-2"


def test_clone_cache_refresh_false_skips_the_probe(tmp_path):
    from coworker.personas.loading import clone_persona_repo

    base = tmp_path / "cache"
    url = "https://gitea.example/team/persona.git"
    probed: list = []

    def fake_clone(u, dest):
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "manifest.md").write_text("v1", encoding="utf-8")

    clone_persona_repo(url, base, clone=fake_clone)
    clone_persona_repo(
        url,
        base,
        clone=fake_clone,
        refresh=False,
        remote_head=lambda u: probed.append(u) or "zzz",
        update=lambda u, d: None,
    )
    assert probed == []


def test_clone_cache_real_git_refreshes_on_new_commit(tmp_path):
    """Real git: a second install from the same URL picks up a new commit."""
    import shutil
    import subprocess

    if shutil.which("git") is None:
        pytest.skip("git not available")

    from coworker.personas.loading import clone_persona_repo

    repo = tmp_path / "remote"
    repo.mkdir()

    def git(*args):
        subprocess.run(
            ["git", *args],
            cwd=str(repo),
            check=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (repo / "manifest.md").write_text("v1", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "v1")

    cache = tmp_path / "cache"
    url = str(repo)
    dest = clone_persona_repo(url, cache)
    assert (dest / "manifest.md").read_text(encoding="utf-8") == "v1"

    (repo / "manifest.md").write_text("v2", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "v2")
    dest = clone_persona_repo(url, cache)
    assert (dest / "manifest.md").read_text(encoding="utf-8") == "v2"

    # force=True re-clones even when the HEAD already matches
    dest = clone_persona_repo(url, cache, force=True)
    assert (dest / "manifest.md").read_text(encoding="utf-8") == "v2"


def test_invalid_third_party_manifest_fails_loud(tmp_path):
    bad = "---\nid: broken\ntools: [does_not_exist]\n---\nbody\n"
    reg = PersonaRegistry(state_path=tmp_path / "personas.json")
    with pytest.raises(ManifestError):
        reg.install_from_dir(_persona_dir(tmp_path, name="broken.md", text=bad))


def test_uninstall_removes_entry_state_and_snapshot(tmp_path):
    reg = PersonaRegistry(state_path=tmp_path / "personas.json")
    reg.install_from_dir(_persona_dir(tmp_path))
    reg.set_enabled("acme-ops", True)
    snap = reg.installed_dir / "acme-ops"
    assert snap.is_dir()

    reg.uninstall("acme-ops")
    assert "acme-ops" not in reg.ids()
    assert not snap.exists()
    # Gone for good — a fresh registry must not resurrect it from the snapshot area.
    reg2 = PersonaRegistry(state_path=tmp_path / "personas.json")
    assert "acme-ops" not in reg2.ids()


def test_uninstall_default_falls_back_to_cowork(tmp_path):
    reg = PersonaRegistry(state_path=tmp_path / "personas.json")
    reg.install_from_dir(_persona_dir(tmp_path))
    reg.set_default("acme-ops")
    reg.uninstall("acme-ops")
    assert reg.default_id() == "cowork"


def test_uninstall_refuses_builtins_and_unknown(tmp_path):
    reg = PersonaRegistry(state_path=tmp_path / "personas.json")
    with pytest.raises(ValueError):
        reg.uninstall("cowork")
    with pytest.raises(KeyError):
        reg.uninstall("ghost")


def test_install_snapshots_independently_of_source(tmp_path):
    # The snapshot must survive the user deleting/moving their source dir.
    import shutil

    reg = PersonaRegistry(state_path=tmp_path / "personas.json")
    src = _persona_dir(tmp_path)
    reg.install_from_dir(src)
    reg.set_enabled("acme-ops", True)
    shutil.rmtree(src)  # source gone
    reg2 = PersonaRegistry(state_path=tmp_path / "personas.json")
    assert "acme-ops" in reg2.ids() and reg2.is_enabled("acme-ops")
    assert reg2.agent("acme-ops").requires_folder is False


def test_adding_a_connector_grows_capabilities_and_forces_reconsent(tmp_path):
    """OPE-93: per-connector caps. An update that ADDS a connector is a new decision —
    the old single "connectors" bit made [github] -> [github, slack] look unchanged."""
    reg = PersonaRegistry(state_path=tmp_path / "personas.json")
    reg.install_from_dir(_persona_dir(tmp_path))
    reg.set_enabled("acme-ops", True)

    widened = THIRD_PARTY.replace("connectors: [github]", "connectors: [github, slack]")
    summaries = reg.install_from_dir(_persona_dir(tmp_path, text=widened))
    assert summaries[0]["replaces"]["capabilities_grew"] is True
    assert reg.is_enabled("acme-ops") is False  # re-consent required
