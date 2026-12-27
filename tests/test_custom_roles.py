"""P2 — custom subagent role templates: parse, bundle load, trait validation, spawn."""

from __future__ import annotations

import pytest

from coworker.agents.subagent_roles import (
    CODING_ROLES,
    ROLES,
    RoleTemplateError,
    load_role_templates,
    parse_role_template,
)
from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)


def _text_turn(text):
    return AssistantTurn(text=text, finish_reason="stop")


def _tool_turn(name, args, call_id="call_1"):
    return AssistantTurn(
        tool_calls=[ToolCall(id=call_id, name=name, arguments=args)],
        finish_reason="tool_calls",
    )


class ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self._turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        return self._turns.pop(0) if self._turns else _text_turn("(no scripted turn)")

    def capabilities(self, model):
        return ModelCapabilities()


TEMPLATE_BODY = """You are a documentation summarizer subagent. Read the docs and summarize
them. You cannot write files.
"""

VALID_TEMPLATE = (
    "---\n"
    "id: doc-summarizer\n"
    "name: Doc Summarizer\n"
    "description: Summarizes documentation\n"
    "permission_profile: readonly\n"
    "tools: [code_files, search]\n"
    "max_iterations: 8\n"
    "timeout_s: 120\n"
    "---\n"
    + TEMPLATE_BODY
)


def test_parse_role_template_valid():
    role = parse_role_template(VALID_TEMPLATE)
    assert role.name == "doc-summarizer"
    assert role.permission_profile == "readonly"
    assert role.capability_ids == ("code_files", "search")
    assert role.default_max_iterations == 8
    assert role.default_timeout_s == 120
    assert role.is_custom is True
    assert role.can_write is False
    assert "documentation summarizer" in role.instructions


@pytest.mark.parametrize(
    "text, match",
    [
        ("no frontmatter here", "frontmatter"),
        (
            "---\nid: x\npermission_profile: root\ntools: [search]\n---\nbody",
            "permission_profile",
        ),
        ("---\nid: x\ntools: [search]\n---\nbody", "permission_profile"),
        (
            "---\nid: x\npermission_profile: readonly\ntools: [nope]\n---\nbody",
            "unknown tool capability",
        ),
        (
            "---\nid: x\npermission_profile: readonly\n---\nbody",
            "declares no tools",
        ),
        (
            "---\nid: Bad Id\npermission_profile: readonly\ntools: [search]\n---\nbody",
            "valid lowercase",
        ),
        (
            "---\nid: x\npermission_profile: readonly\ntools: [search]\n---\n",
            "no body",
        ),
        (
            "---\nid: x\npermission_profile: readonly\ntools: [search]\nmax_iterations: many\n---\nbody",
            "must be integers",
        ),
    ],
)
def test_parse_role_template_rejects_bad_input(text, match):
    with pytest.raises(RoleTemplateError, match=match):
        parse_role_template(text)


def test_load_role_templates_from_bundle_dir(tmp_path):
    d = tmp_path / "subagent_roles"
    d.mkdir()
    (d / "doc-summarizer.md").write_text(VALID_TEMPLATE, encoding="utf-8")
    (d / "not-a-template.txt").write_text("ignored", encoding="utf-8")
    roles = load_role_templates(tmp_path)
    assert set(roles) == {"doc-summarizer"}
    assert load_role_templates(tmp_path / "missing") == {}


def test_role_tools_for_custom_template(tmp_path):
    role = parse_role_template(VALID_TEMPLATE)
    from coworker.agents.subagent_roles import build_role_tools

    tools = build_role_tools("doc-summarizer", workspace=tmp_path, role_registry={role.name: role})
    names = {getattr(t, "__name__", "") for t in tools}
    # catalog code_files capability: read + edit files; search: grep
    assert {"read_file", "grep"} <= names
    # readonly profile tools only — no shell
    assert "run_shell" not in names


def _write_bundle(tmp_path, *, roles_trait: str = "[explore, doc-summarizer]"):
    persona_dir = tmp_path / "docs-persona"
    (persona_dir / "subagent_roles").mkdir(parents=True)
    (persona_dir / "manifest.md").write_text(
        "---\n"
        "id: docs-persona\n"
        "name: Docs Persona\n"
        "requires_folder: true\n"
        "subagents: true\n"
        f"subagent_roles: {roles_trait}\n"
        "tools: [code_files, search]\n"
        "---\n"
        "You write documentation.\n",
        encoding="utf-8",
    )
    (persona_dir / "subagent_roles" / "doc-summarizer.md").write_text(
        VALID_TEMPLATE, encoding="utf-8"
    )
    return persona_dir


def test_bundle_manifest_loads_role_templates(tmp_path):
    from coworker.personas.manifest import load_manifest_file

    persona_dir = _write_bundle(tmp_path)
    m = load_manifest_file(persona_dir / "manifest.md")
    assert set(m.role_templates) == {"doc-summarizer"}
    agent = m.to_agent()
    assert agent.subagent_roles == ("explore", "doc-summarizer")
    assert len(agent.role_templates) == 1
    assert agent.role_templates[0].name == "doc-summarizer"


def test_bundle_rejects_undeclared_custom_role(tmp_path):
    from coworker.personas.manifest import ManifestError, load_manifest_file

    persona_dir = _write_bundle(tmp_path, roles_trait="[explore, wizard-role]")
    with pytest.raises(ManifestError, match="unknown subagent role"):
        load_manifest_file(persona_dir / "manifest.md")


def test_persona_registry_resolves_bundle(tmp_path):
    from coworker.personas.registry import PersonaRegistry

    persona_dir = _write_bundle(tmp_path)
    reg = PersonaRegistry(builtin_dir=persona_dir, state_path=tmp_path / "p.json")
    agent = reg.agent("docs-persona")
    assert agent.subagent_roles == ("explore", "doc-summarizer")
    assert agent.role_templates[0].name == "doc-summarizer"


def _build_engine(tmp_path, agent, provider):
    from coworker.agent import build_engine

    return build_engine(agent=agent, workspace=tmp_path / "repo", provider=provider)


def _custom_agent(tmp_path):
    from coworker.agents.base import Agent

    role = parse_role_template(VALID_TEMPLATE)
    return Agent(
        name="docs",
        title="Docs",
        system_prompt="p",
        requires_folder=True,
        subagents=True,
        subagent_roles=("explore", "doc-summarizer"),
        role_templates=(role,),
    )


def test_engine_spawns_custom_role(tmp_path):
    (tmp_path / "repo").mkdir(parents=True, exist_ok=True)
    (tmp_path / "repo" / "README.md").write_text("# hello\n", encoding="utf-8")
    provider = ScriptedProvider([_text_turn("Docs summarized: README.md:1 says hello.")])
    engine = _build_engine(tmp_path, _custom_agent(tmp_path), provider)
    try:
        names = engine.registry.names()
        assert "spawn_subagent" in names
        host = engine.subagent_host
        assert "doc-summarizer" in host.allowed_roles
        assert "doc-summarizer" in host.role_registry
        assert host.role_registry["doc-summarizer"].is_custom
        result = engine.registry.execute(
            "spawn_subagent",
            {"role": "doc-summarizer", "task": "summarize the docs"},
        )
        assert result["ok"] is True, result
        assert result["role"] == "doc-summarizer"
        assert "README.md:1" in result["summary"]
    finally:
        engine.executor.close()


def test_custom_readonly_role_cannot_write(tmp_path):
    (tmp_path / "repo").mkdir(parents=True, exist_ok=True)
    provider = ScriptedProvider(
        [
            _tool_turn("write_file", {"path": "evil.txt", "content": "x"}),
            _text_turn("blocked; reporting only."),
        ]
    )
    engine = _build_engine(tmp_path, _custom_agent(tmp_path), provider)
    try:
        result = engine.registry.execute(
            "spawn_subagent",
            {"role": "doc-summarizer", "task": "try to write"},
        )
        # the child runs in PLAN mode: the write tool call is hard-blocked, the child
        # still finishes with its report — but nothing was written.
        assert result["ok"] is True, result
        assert not (tmp_path / "repo" / "evil.txt").exists()
        assert result["changes"] == []
    finally:
        engine.executor.close()


def test_engine_rejects_undeclared_and_unknown_roles(tmp_path):
    (tmp_path / "repo").mkdir(parents=True, exist_ok=True)
    provider = ScriptedProvider([])
    engine = _build_engine(tmp_path, _custom_agent(tmp_path), provider)
    try:
        not_declared = engine.registry.execute(
            "spawn_subagent", {"role": "implementer", "task": "x"}
        )
        assert not_declared["ok"] is False
        assert not_declared["status"] == "role_not_allowed"
        unknown = engine.registry.execute(
            "spawn_subagent", {"role": "wizard", "task": "x"}
        )
        assert unknown["ok"] is False
        assert unknown["status"] in ("unknown_role", "role_not_allowed")
    finally:
        engine.executor.close()


def test_builtin_coding_roles_unaffected(tmp_path):
    """The P0 role registry is untouched by the custom-template machinery."""
    assert set(ROLES) >= set(CODING_ROLES)
    from coworker.agents.code import code_agent

    assert code_agent().role_templates == ()


# ---------------------------------------------- knowledge-work (non-coding) roles


def test_general_roles_exist_alongside_coding_roles():
    from coworker.agents.subagent_roles import GENERAL_ROLES

    assert GENERAL_ROLES == ("researcher", "writer", "analyst", "transcriber")
    assert set(GENERAL_ROLES) <= set(ROLES)
    # The coding registry is unchanged: general roles are additive.
    assert set(CODING_ROLES) & set(GENERAL_ROLES) == set()


def test_general_role_tools_come_from_the_catalog(tmp_path):
    """researcher/writer/analyst declare catalog capabilities — the same expansion
    path (and the same write floor) custom templates use."""
    from coworker.agents.subagent_roles import build_role_tools

    researcher = build_role_tools("researcher", workspace=tmp_path)
    names = {getattr(t, "__name__", "") for t in researcher}
    assert {"read_file", "grep"} <= names  # files + search capabilities
    assert "run_shell" not in names  # readonly profile, no shell capability

    writer = build_role_tools("writer", workspace=tmp_path)
    writer_names = {getattr(t, "__name__", "") for t in writer}
    assert {"write_file", "read_file"} <= writer_names
    assert "todo_write" in writer_names  # files + todo
    assert "run_shell" not in writer_names

    # analyst's shell capability needs an executor; without one it is skipped
    analyst_no_exec = build_role_tools("analyst", workspace=tmp_path)
    assert "run_shell" not in {getattr(t, "__name__", "") for t in analyst_no_exec}
    analyst = build_role_tools("analyst", workspace=tmp_path, executor=object())
    analyst_names = {getattr(t, "__name__", "") for t in analyst}
    assert "run_shell" in analyst_names


def test_manifest_accepts_general_roles_for_a_non_coding_persona(tmp_path):
    """A writing/analysis persona declares subagents with the general roles — the
    manifest validates them the same way it validates coding roles."""
    from coworker.personas.manifest import parse_manifest

    m = parse_manifest(
        "---\n"
        "id: analyst-p\n"
        "name: Analyst\n"
        "tools: [files, search]\n"
        "subagents: true\n"
        "subagent_roles: [researcher, analyst]\n"
        "---\n"
        "You analyze data.\n"
    )
    assert m.subagents is True
    assert m.subagent_roles == ("researcher", "analyst")
    agent = m.to_agent()
    assert agent.subagent_roles == ("researcher", "analyst")


def test_manifest_still_rejects_unknown_roles(tmp_path):
    from coworker.personas.manifest import ManifestError, parse_manifest

    with pytest.raises(ManifestError, match="unknown subagent role"):
        parse_manifest(
            "---\n"
            "id: p\n"
            "name: P\n"
            "tools: [files]\n"
            "subagents: true\n"
            "subagent_roles: [writer, poet]\n"
            "---\n"
            "body\n"
        )


def test_non_coding_persona_spawns_a_general_role(tmp_path):
    """End-to-end: an analyst persona's engine spawns its declared `researcher`
    role and gets a grounded report back."""
    from coworker.agents.base import Agent
    from coworker.agent import build_engine

    (tmp_path / "repo").mkdir(parents=True, exist_ok=True)
    (tmp_path / "repo" / "notes.md").write_text(
        "Q3 revenue: 42 units.\n", encoding="utf-8"
    )
    provider = ScriptedProvider(
        [_text_turn("Research done: notes.md says Q3 revenue was 42 units.")]
    )
    agent = Agent(
        name="analyst-p",
        title="Analyst",
        system_prompt="p",
        requires_folder=True,
        subagents=True,
        subagent_roles=("researcher",),
    )
    engine = build_engine(agent=agent, workspace=tmp_path / "repo", provider=provider)
    try:
        host = engine.subagent_host
        assert host is not None
        assert set(host.allowed_roles) == {"researcher"}
        assert "researcher" in host.role_registry
        result = engine.registry.execute(
            "spawn_subagent",
            {"role": "researcher", "task": "What was Q3 revenue?"},
        )
        assert result["ok"] is True, result
        assert result["role"] == "researcher"
        assert "42 units" in result["summary"]
    finally:
        engine.executor.close()


def test_install_snapshot_keeps_role_templates_and_zip_round_trips(tmp_path):
    """A signed/distributed bundle carrying `subagent_roles/` must keep its role
    templates across the install snapshot AND the export→zip→import round trip."""
    from coworker.personas.registry import PersonaRegistry

    persona_dir = _write_bundle(tmp_path)
    installed = tmp_path / "installed"
    reg = PersonaRegistry(installed_dir=installed, state_path=tmp_path / "p.json")
    summaries = reg.install_from_dir(persona_dir)
    assert [s["id"] for s in summaries] == ["docs-persona"]
    snap = installed / "docs-persona"
    assert (snap / "subagent_roles" / "doc-summarizer.md").is_file()
    entry = reg.get("docs-persona")
    assert entry is not None and entry.manifest is not None
    assert set(entry.manifest.role_templates) == {"doc-summarizer"}
    assert reg.agent("docs-persona").subagent_roles == ("explore", "doc-summarizer")

    out = tmp_path / "shared"
    out.mkdir()
    exported = reg.export_persona("docs-persona", out)
    assert exported["ok"] is True
    reg2 = PersonaRegistry(
        installed_dir=tmp_path / "installed2", state_path=tmp_path / "p2.json"
    )
    with open(exported["path"], "rb") as fh:
        summaries2 = reg2.install_from_zip(fh.read(), "docs-persona.zip")
    assert [s["id"] for s in summaries2] == ["docs-persona"]
    entry2 = reg2.get("docs-persona")
    assert entry2 is not None and entry2.manifest is not None
    assert set(entry2.manifest.role_templates) == {"doc-summarizer"}
