"""P0 subagent runtime tests — roles, narrowed permissions, approval bridge, limits."""

from __future__ import annotations

import time

import pytest

from coworker.agents.subagent_roles import (
    CODING_ROLES,
    ROLES,
    build_role_tools,
    normalize_roles,
)
from coworker.agents.subagent_runtime import (
    SubagentHost,
    SubagentLimits,
    SubagentRunner,
    _narrow_permissions,
)
from coworker.engine import ApprovalOutcome
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.providers.base import TokenUsage
from coworker.tools.registry import ToolRegistry


def _text_turn(text):
    return AssistantTurn(
        text=text,
        finish_reason="stop",
        usage=TokenUsage(input=120, output=40),
    )


def _tool_turn(name, args, call_id="call_1"):
    return AssistantTurn(
        tool_calls=[ToolCall(id=call_id, name=name, arguments=args)],
        finish_reason="tool_calls",
        usage=TokenUsage(input=150, output=30),
    )


class ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self._turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


class SlowProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        time.sleep(1.5)
        return _text_turn("too late")

    def capabilities(self, model):
        return ModelCapabilities()


def _host(tmp_path, provider, *, permissions=None, approver=None, limits=None, roles=None):
    ws = tmp_path
    if permissions is None:
        permissions = PermissionEngine(workspace_root=ws, mode=Mode.INTERACTIVE)
    return SubagentHost(
        workspace=ws,
        provider=provider,
        model="gpt-5.5",
        permissions=permissions,
        approver=approver,
        allowed_roles=roles or CODING_ROLES,
        limits=limits or SubagentLimits(),
    )


def test_role_registry_and_normalize():
    assert set(ROLES) >= {"explore", "implementer", "tester", "reviewer"}
    assert ROLES["explore"].can_write is False
    assert ROLES["reviewer"].can_write is False
    assert ROLES["implementer"].can_write is True
    assert normalize_roles(True) == CODING_ROLES
    assert normalize_roles(None) == ("explore",)
    assert normalize_roles(["implementer", "bogus"]) == ("explore", "implementer")


def test_role_toolsets_are_narrowed(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    ro_names = {getattr(t, "__name__", "") for t in build_role_tools("reviewer", workspace=tmp_path)}
    assert "write_file" not in ro_names and "run_shell" not in ro_names
    assert {"read_file", "grep", "git_diff"} <= ro_names
    impl_names = {getattr(t, "__name__", "") for t in build_role_tools("implementer", workspace=tmp_path)}
    assert "write_file" in impl_names
    # tester gets shell but no write tool
    from coworker.tools.shell import LocalExecutor

    ex = LocalExecutor(cwd=str(tmp_path))
    try:
        tester_names = {
            getattr(t, "__name__", "")
            for t in build_role_tools("tester", workspace=tmp_path, executor=ex)
        }
        assert "run_shell" in tester_names
        assert "write_file" not in tester_names
    finally:
        ex.close()


def test_narrow_permissions_never_widens(tmp_path):
    parent = PermissionEngine(
        workspace_root=tmp_path,
        mode=Mode.INTERACTIVE,
        auto_allow_tools={"read_file", "write_file"},
        allowed_commands=["pytest"],
        allowed_domains=["example.com"],
    )
    child_names = {"read_file", "grep"}
    ro = _narrow_permissions(parent, ROLES["reviewer"], child_names)
    assert ro.mode is Mode.PLAN
    # intersected with the child's actual tools: read_file kept, write_file dropped
    assert ro.auto_allow_tools == {"read_file"}
    assert ro.allowed_commands == ["pytest"]
    assert ro.allowed_domains == ["example.com"]

    impl = _narrow_permissions(parent, ROLES["implementer"], {"read_file", "write_file"})
    assert impl.mode is Mode.INTERACTIVE
    assert impl.auto_allow_tools == {"read_file", "write_file"}

    plan_parent = PermissionEngine(workspace_root=tmp_path, mode=Mode.PLAN)
    child = _narrow_permissions(plan_parent, ROLES["implementer"], {"write_file"})
    assert child.mode is Mode.PLAN  # parent read-only stays read-only


def test_explore_runner_structured_result(tmp_path):
    (tmp_path / "a.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
    provider = ScriptedProvider(
        [
            _tool_turn("grep", {"pattern": "answer"}),
            _text_turn("Found it: a.py:1 defines answer()."),
        ]
    )
    host = _host(tmp_path, provider)
    res = SubagentRunner(host).run("explore", "where is answer defined?")
    assert res["ok"] is True
    assert res["status"] == "ok"
    assert res["role"] == "explore"
    assert res["summary"] == res["report"]
    assert "a.py:1" in res["summary"]
    assert isinstance(res["usage"]["duration_ms"], int)


def test_implementer_write_requires_approval_with_origin(tmp_path):
    provider = ScriptedProvider(
        [
            _tool_turn("write_file", {"path": "new.txt", "content": "hello"}),
            _text_turn("Created new.txt."),
        ]
    )
    seen = []

    async def approver(req):
        seen.append(req)
        return ApprovalOutcome.ONCE

    host = _host(tmp_path, provider, approver=approver)
    res = SubagentRunner(host).run("implementer", "create new.txt")
    assert res["ok"] is True, res
    assert (tmp_path / "new.txt").read_text(encoding="utf-8") == "hello"
    assert res["changes"] == [{"path": "new.txt", "kind": "modified"}]
    assert len(seen) == 1
    assert seen[0].subagent == {"run_id": res["run_id"], "role": "implementer"}


def test_implementer_without_approver_is_denied(tmp_path):
    provider = ScriptedProvider(
        [
            _tool_turn("write_file", {"path": "evil.txt", "content": "x"}),
            _text_turn("Blocked, reporting only."),
        ]
    )
    host = _host(tmp_path, provider)  # approver=None → engine deny-all
    res = SubagentRunner(host).run("implementer", "create evil.txt")
    assert not (tmp_path / "evil.txt").exists()
    assert res["changes"] == []


def test_reviewer_parses_verdict_and_findings(tmp_path):
    provider = ScriptedProvider(
        [
            _text_turn(
                "- [warn] a.py:3 — missing edge-case test\n"
                "- [error] b.py — wrong return type\n"
                "VERDICT: REJECT"
            )
        ]
    )
    host = _host(tmp_path, provider)
    res = SubagentRunner(host).run("reviewer", "review the change")
    assert res["verdict"] == "reject"
    assert res["findings"][0] == {
        "severity": "warn",
        "file": "a.py",
        "line": 3,
        "note": "missing edge-case test",
    }
    assert len(res["findings"]) == 2


def test_runner_timeout(tmp_path):
    host = _host(tmp_path, SlowProvider(), limits=SubagentLimits(default_timeout_s=1))
    res = SubagentRunner(host).run("explore", "slow task", timeout_s=1)
    assert res["ok"] is False
    assert res["status"] == "timeout"


def test_runner_hands_back_files_and_tokens(tmp_path):
    """A finished child run hands its parent the files it created (provenance handoff)
    and the tokens it consumed (session budget) — in the result and the finished event."""
    provider = ScriptedProvider(
        [
            _tool_turn("write_file", {"path": "handoff.txt", "content": "handoff"}),
            _text_turn("Wrote handoff.txt and used some tokens."),
        ]
    )

    async def approver(req):
        return ApprovalOutcome.ONCE

    host = _host(tmp_path, provider, approver=approver)
    res = SubagentRunner(host).run("implementer", "create handoff.txt")
    assert res["ok"] is True, res
    # The result carries the handoff facts…
    assert res["usage"].get("tokens", 0) > 0
    assert res["files"], "the child's created-file provenance must be in the result"
    # …and so does the finished event the parent engine drains.
    finished = [e for e in host.drain_events() if e.phase == "finished"]
    assert finished, "a finished event must be emitted"
    assert finished[-1].data.get("tokens", 0) > 0
    assert finished[-1].data.get("files"), "created files must ride the finished event"


def test_parent_engine_absorbs_child_handoff(tmp_path):
    """The real drain path: a finished SubagentEvent's data is absorbed into the
    parent engine's provenance records and session token budget."""
    from coworker.engine import TurnEngine

    ws = tmp_path / "parent-ws"
    ws.mkdir()
    parent = TurnEngine(
        provider=ScriptedProvider([]),
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=ws, mode=Mode.INTERACTIVE),
        model="gpt-5.5",
    )
    before = parent.session_tokens
    child_file = tmp_path / "child-ws" / "made_by_child.py"
    child_file.parent.mkdir()
    child_file.write_text("x = 1\n", encoding="utf-8")
    parent._absorb_subagent_result(
        {"files": {str(child_file): "written"}, "tokens": 250}
    )
    assert parent.session_tokens == before + 250
    assert parent._subagent_tokens == 250  # cumulative level for the usage sidecar
    snap = parent.provenance_snapshot()
    assert any(p.endswith("made_by_child.py") for p in snap)

    # The usage sidecar reports the cumulative level (present only when > 0) — the
    # GUI folds it into the session totals.
    from coworker.engine import _assistant_message
    from coworker.providers.base import AssistantTurn, TokenUsage

    turn = AssistantTurn(
        text="hi", finish_reason="stop", usage=TokenUsage(input=10, output=5)
    )
    msg = _assistant_message(turn, model="gpt-5.5", subagent_tokens=250)
    assert msg["usage"]["subagent_tokens"] == 250
    assert "subagent_tokens" not in _assistant_message(turn, model="gpt-5.5")["usage"]
    # The safety triangle now sees it: running what the child created carries
    # agent-created provenance in the parent session (fetch-then-execute too,
    # for a "downloaded" origin).


def test_runner_rejects_depth_unknown_role_and_disallowed_role(tmp_path):
    host = _host(tmp_path, ScriptedProvider([]), roles=("explore",))
    runner = SubagentRunner(host)
    deep = runner.run("explore", "x", depth=2)
    assert deep["status"] == "max_depth"
    unknown = runner.run("wizard", "x")
    assert unknown["status"] == "unknown_role"
    disallowed = runner.run("implementer", "x")
    assert disallowed["status"] == "role_not_allowed"
    empty = runner.run("explore", "   ")
    assert empty["status"] == "invalid_task"


def test_output_cap_spills_artifact(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    long_text = "x" * 200
    host = _host(
        tmp_path,
        ScriptedProvider([_text_turn(long_text)]),
        limits=SubagentLimits(max_output_chars=50),
    )
    res = SubagentRunner(host).run("explore", "long report")
    assert res["ok"] is True
    assert len(res["artifacts"]) == 1
    assert "truncated" in res["summary"]
    from pathlib import Path

    artifact = Path(res["artifacts"][0])
    assert artifact.is_file()
    assert artifact.read_text(encoding="utf-8") == long_text


def test_host_emits_started_and_finished_events(tmp_path):
    host = _host(tmp_path, ScriptedProvider([_text_turn("report")]))
    SubagentRunner(host).run("explore", "task")
    phases = [e.phase for e in host.drain_events()]
    assert phases == ["started", "finished"]


def test_code_engine_registers_spawn_subagent_and_chat_does_not(tmp_path):
    from coworker.agent import build_engine
    from coworker.agents.chat import chat_agent
    from coworker.agents.code import code_agent

    class _Stub(ProviderClient):
        def complete(self, *, model, messages, tools=None, **settings):
            return _text_turn("ok")

        def capabilities(self, model):
            return ModelCapabilities()

    engine = build_engine(agent=code_agent(), workspace=tmp_path, provider=_Stub())
    try:
        names = engine.registry.names()
        assert {"explore", "delegate_parallel", "spawn_subagent"} <= set(names)
        assert getattr(engine, "subagent_host", None) is not None
        # code agent exposes the coding roles
        assert set(engine.subagent_host.allowed_roles) == set(CODING_ROLES)
    finally:
        engine.executor.close()

    chat = build_engine(agent=chat_agent(), provider=_Stub())
    assert "spawn_subagent" not in chat.registry.names()


def test_persona_manifest_subagent_roles_trait():
    from coworker.personas.manifest import ManifestError, parse_manifest

    text = (
        "---\n"
        "id: tester-persona\n"
        "name: Tester Persona\n"
        "subagents: true\n"
        "subagent_roles: [explore, implementer, tester]\n"
        "tools: [code_files, search]\n"
        "---\n"
        "You test code.\n"
    )
    m = parse_manifest(text)
    assert m.subagent_roles == ("explore", "implementer", "tester")
    agent = m.to_agent()
    assert agent.subagent_roles == ("explore", "implementer", "tester")

    bad = text.replace("tester]", "wizard]")
    with pytest.raises(ManifestError):
        parse_manifest(bad)
