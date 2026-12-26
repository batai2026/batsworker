"""P1a external subagent jobs — tokens, job service, approval, REST, MCP, CLI."""

from __future__ import annotations

import time

import pytest

from coworker.permissions import Mode
from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.subagents.jobs import FINAL_STATUSES, JobStore
from coworker.subagents.service import SubagentError
from coworker.subagents.tokens import SubagentTokenError, SubagentTokens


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


def _manager(tmp_path, provider, *, mode=Mode.INTERACTIVE):
    from coworker.server.manager import SessionManager

    root = tmp_path / "repo"
    root.mkdir(parents=True, exist_ok=True)
    return SessionManager(
        workspace=str(root),
        data_dir=tmp_path / "data",
        model="gpt-5.5",
        provider=provider,
        mode=mode,
    )


def _wait_job(svc, job_id, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = svc.jobs.get(job_id)
        if job and job["status"] in FINAL_STATUSES:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish: {svc.jobs.get(job_id)}")


def _wait_item(m, job_id, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for item in m.inbox.pending():
            if (item.data or {}).get("subagent_job") == job_id:
                return item
        time.sleep(0.05)
    raise AssertionError(f"no approval inbox item appeared for job {job_id}")


# ------------------------------------------------------------------ tokens


def test_tokens_mint_resolve_expire_revoke(tmp_path):
    tokens = SubagentTokens(tmp_path / "tokens.json")
    tok = tokens.mint(
        "harness-a",
        allowed_roles=["explore", "reviewer"],
        workspace=str(tmp_path),
        label="ci",
    )
    assert tok.startswith("ows_")
    entry = tokens.resolve(tok)
    assert entry is not None
    assert entry["actor"] == "harness-a"
    assert entry["allowed_roles"] == ["explore", "reviewer"]
    assert entry["permission_ceiling"] == "readonly"
    assert entry["workspace"] == str(tmp_path.resolve())
    # default roles are explore + reviewer
    default = tokens.resolve(tokens.mint("b", workspace=str(tmp_path)))
    assert default["allowed_roles"] == ["explore", "reviewer"]
    # wrong prefix / forged token
    assert tokens.resolve("owb_" + tok[4:]) is None
    # entries never expose the digest
    assert all("digest" not in e for e in tokens.entries())
    # expiry
    expired = tokens.mint(
        "c", workspace=str(tmp_path), expires_at="2000-01-01T00:00:00+00:00"
    )
    assert tokens.resolve(expired) is None
    # revoke by prefix
    assert tokens.revoke(tok[:12]) == 1
    assert tokens.resolve(tok) is None
    # validation
    with pytest.raises(SubagentTokenError):
        tokens.mint("x", allowed_roles=["wizard"])
    with pytest.raises(SubagentTokenError):
        tokens.mint("x", permission_ceiling="root", workspace=str(tmp_path))
    with pytest.raises(SubagentTokenError):
        tokens.mint("")


# ------------------------------------------------------------------ service


def test_explore_job_completes_and_is_audited(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    m = _manager(tmp_path, ScriptedProvider([_text_turn("answer lives in a.py:1")]))
    svc = m.subagent_service()
    tok = svc.mint_token(
        "harness", allowed_roles=["explore", "reviewer"], workspace=str(tmp_path / "repo")
    )
    entry = svc.tokens.resolve(tok)
    job = svc.submit(entry, role="explore", task="where is answer?", criteria="cite lines")
    assert job["status"] in ("queued", "running", "completed")
    final = _wait_job(svc, job["job_id"])
    assert final["status"] == "completed", final
    assert final["result"]["ok"] is True
    assert final["result"]["role"] == "explore"
    assert "a.py:1" in final["result"]["summary"]
    assert final["finished_at"]
    # audit trail: submit + finish
    rows = m.audit_store.list(connector="subagents", limit=20)
    stages = {r["stage"] for r in rows if r.get("call_id") == job["job_id"]}
    assert {"submitted", "finished"} <= stages
    assert any(r["status"] == "completed" for r in rows)


def test_submit_validation_roles_and_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    m = _manager(tmp_path, ScriptedProvider([]))
    svc = m.subagent_service()
    ws = str(tmp_path / "repo")
    entry = svc.tokens.resolve(
        svc.mint_token("h", allowed_roles=["explore"], workspace=ws)
    )
    with pytest.raises(SubagentError, match="not allowed"):
        svc.submit(entry, role="reviewer", task="x")
    with pytest.raises(SubagentError, match="unknown subagent role"):
        svc.submit(entry, role="wizard", task="x")
    with pytest.raises(SubagentError, match="task is required"):
        svc.submit(entry, role="explore", task="   ")
    with pytest.raises(SubagentError, match="timeout_s"):
        svc.submit(entry, role="explore", task="x", timeout_s=-1)

    no_ws = svc.tokens.resolve(svc.mint_token("h2", allowed_roles=["explore"]))
    with pytest.raises(SubagentError, match="no workspace"):
        svc.submit(no_ws, role="explore", task="x")

    missing = svc.tokens.resolve(
        svc.mint_token("h3", allowed_roles=["explore"], workspace=str(tmp_path / "nope"))
    )
    with pytest.raises(SubagentError, match="does not exist"):
        svc.submit(missing, role="explore", task="x")


def test_write_role_requires_workspace_write_ceiling(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    m = _manager(tmp_path, ScriptedProvider([]))
    svc = m.subagent_service()
    ws = str(tmp_path / "repo")
    tok = svc.mint_token("h", allowed_roles=["implementer"], workspace=ws)  # readonly
    job = svc.submit(svc.tokens.resolve(tok), role="implementer", task="create x")
    assert job["status"] == "denied"
    assert job["finished_at"]
    assert "workspace_write" in job["error"]
    assert not (tmp_path / "repo" / "x").exists()


def test_write_job_parks_for_approval_then_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    m = _manager(
        tmp_path,
        ScriptedProvider(
            [
                _tool_turn("write_file", {"path": "new.txt", "content": "hello"}),
                _text_turn("Created new.txt."),
            ]
        ),
    )
    svc = m.subagent_service()
    ws = str(tmp_path / "repo")
    tok = svc.mint_token(
        "h", allowed_roles=["implementer"], workspace=ws, permission_ceiling="workspace_write"
    )
    job = svc.submit(svc.tokens.resolve(tok), role="implementer", task="create new.txt")
    assert job["status"] == "pending_approval"
    item = _wait_item(m, job["job_id"])
    assert item.kind == "approval"
    assert item.session_id == "__subagent_harness__"
    assert m.session_store.load("__subagent_harness__") is not None
    assert m.inbox.resolve(item.id, "allow") is True
    final = _wait_job(svc, job["job_id"])
    assert final["status"] == "completed", final
    assert (tmp_path / "repo" / "new.txt").read_text(encoding="utf-8") == "hello"
    assert final["result"]["changes"] == [{"path": "new.txt", "kind": "modified"}]
    rows = m.audit_store.list(connector="subagents", limit=50)
    stages = {r["stage"] for r in rows if r.get("call_id") == job["job_id"]}
    assert {"submitted", "approval", "finished"} <= stages


def test_write_job_denied_when_approval_denied(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    m = _manager(tmp_path, ScriptedProvider([]))
    svc = m.subagent_service()
    ws = str(tmp_path / "repo")
    tok = svc.mint_token(
        "h", allowed_roles=["implementer"], workspace=ws, permission_ceiling="workspace_write"
    )
    job = svc.submit(svc.tokens.resolve(tok), role="implementer", task="create x")
    item = _wait_item(m, job["job_id"])
    m.inbox.resolve(item.id, "deny")
    final = _wait_job(svc, job["job_id"])
    assert final["status"] == "denied"
    assert "denied by user" in final["error"]


def test_write_job_approval_times_out(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    m = _manager(tmp_path, ScriptedProvider([]))
    svc = m.subagent_service()
    ws = str(tmp_path / "repo")
    tok = svc.mint_token(
        "h", allowed_roles=["implementer"], workspace=ws, permission_ceiling="workspace_write"
    )
    job = svc.submit(
        svc.tokens.resolve(tok), role="implementer", task="create x", timeout_s=1
    )
    final = _wait_job(svc, job["job_id"], timeout=10)
    assert final["status"] == "denied"
    assert "timed out" in final["error"]


def test_auto_mode_write_job_runs_without_approval_card(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    m = _manager(
        tmp_path,
        ScriptedProvider(
            [
                _tool_turn("write_file", {"path": "auto.txt", "content": "ok"}),
                _text_turn("done"),
            ]
        ),
        mode=Mode.AUTO_APPROVE,
    )
    svc = m.subagent_service()
    ws = str(tmp_path / "repo")
    tok = svc.mint_token(
        "h", allowed_roles=["implementer"], workspace=ws, permission_ceiling="workspace_write"
    )
    job = svc.submit(svc.tokens.resolve(tok), role="implementer", task="create auto.txt")
    assert job["status"] in ("queued", "running", "completed")
    final = _wait_job(svc, job["job_id"])
    assert final["status"] == "completed", final
    assert (tmp_path / "repo" / "auto.txt").read_text(encoding="utf-8") == "ok"
    assert m.inbox.pending() == []


def test_cancel_pending_approval_job(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    m = _manager(tmp_path, ScriptedProvider([]))
    svc = m.subagent_service()
    ws = str(tmp_path / "repo")
    tok = svc.mint_token(
        "h", allowed_roles=["implementer"], workspace=ws, permission_ceiling="workspace_write"
    )
    entry = svc.tokens.resolve(tok)
    job = svc.submit(entry, role="implementer", task="create x")
    item = _wait_item(m, job["job_id"])
    cancelled = svc.cancel(job["job_id"], entry)
    assert cancelled["status"] == "cancelled"
    deadline = time.time() + 5
    while time.time() < deadline and m.inbox.get(item.id).state != "resolved":
        time.sleep(0.05)
    assert m.inbox.get(item.id).state == "resolved"


def test_rate_limit_per_token(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    m = _manager(
        tmp_path,
        ScriptedProvider([_text_turn("r1"), _text_turn("r2")]),
    )
    svc = m.subagent_service()
    svc.rate_limit_per_minute = 2
    ws = str(tmp_path / "repo")
    entry = svc.tokens.resolve(
        svc.mint_token("h", allowed_roles=["explore"], workspace=ws)
    )
    svc.submit(entry, role="explore", task="one")
    svc.submit(entry, role="explore", task="two")
    with pytest.raises(SubagentError, match="rate limit"):
        svc.submit(entry, role="explore", task="three")


def test_job_store_ttl_cleanup(tmp_path):
    store = JobStore(tmp_path / "jobs.json")
    done = store.create(token_prefix="p", actor="a", role="explore", task="t", status="completed")
    store.update(done["job_id"], finished_at="2000-01-01T00:00:00+00:00")
    fresh = store.create(token_prefix="p", actor="a", role="explore", task="t2", status="running")
    assert store.cleanup(ttl_seconds=60) == 1
    assert store.get(done["job_id"]) is None
    assert store.get(fresh["job_id"]) is not None


# ------------------------------------------------------------------ REST


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("COWORKER_API_TOKEN", "sidecar-secret")
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app

    ws = tmp_path / "repo"
    ws.mkdir()
    manager = _manager(
        tmp_path,
        ScriptedProvider([_text_turn("rest report: b.py:2")]),
        # note: _manager uses tmp_path/"repo" as the workspace
    )
    app = create_app(manager)
    client = TestClient(app, base_url="http://subagents.test")
    yield client, manager, ws
    client.close()


def _sidecar():
    return {"x-openworker-token": "sidecar-secret"}


def test_rest_auth_boundaries(api):
    client, manager, ws = api
    # external endpoints require the ows_ bearer
    assert client.get("/v1/subagents/jobs").status_code == 401
    # the sidecar token is not a subagent token
    assert (
        client.get("/v1/subagents/jobs", headers={"Authorization": "Bearer sidecar-secret"})
        .status_code
        == 401
    )
    # admin endpoints require the sidecar token
    assert client.get("/v1/subagents/tokens").status_code == 401
    ok = client.get("/v1/subagents/tokens", headers=_sidecar())
    assert ok.status_code == 200 and ok.json() == {"tokens": []}


def test_rest_admin_mint_and_validation(api):
    client, manager, ws = api
    resp = client.post(
        "/v1/subagents/tokens",
        headers=_sidecar(),
        json={
            "actor": "harness",
            "roles": ["explore", "reviewer"],
            "workspace": str(ws),
            "label": "ci",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["token"].startswith("ows_")
    assert data["entry"]["allowed_roles"] == ["explore", "reviewer"]
    assert data["entry"]["permission_ceiling"] == "readonly"

    bad = client.post(
        "/v1/subagents/tokens",
        headers=_sidecar(),
        json={"actor": "x", "roles": ["wizard"], "workspace": str(ws)},
    )
    assert bad.status_code == 400
    listed = client.get("/v1/subagents/tokens", headers=_sidecar()).json()["tokens"]
    assert len(listed) == 1 and listed[0]["actor"] == "harness"


def test_rest_job_lifecycle_and_token_isolation(api):
    client, manager, ws = api
    tok_a = client.post(
        "/v1/subagents/tokens",
        headers=_sidecar(),
        json={"actor": "a", "roles": ["explore"], "workspace": str(ws)},
    ).json()["token"]
    tok_b = client.post(
        "/v1/subagents/tokens",
        headers=_sidecar(),
        json={"actor": "b", "roles": ["explore", "reviewer"], "workspace": str(ws)},
    ).json()["token"]
    a = {"Authorization": f"Bearer {tok_a}"}
    b = {"Authorization": f"Bearer {tok_b}"}

    submitted = client.post(
        "/v1/subagents/jobs", headers=a, json={"role": "explore", "task": "find b.py"}
    )
    assert submitted.status_code == 200, submitted.text
    job = submitted.json()
    job_id = job["job_id"]

    deadline = time.time() + 15
    while time.time() < deadline:
        cur = client.get(f"/v1/subagents/jobs/{job_id}", headers=a).json()
        if cur.get("status") in FINAL_STATUSES:
            break
        time.sleep(0.05)
    assert cur["status"] == "completed", cur
    result = client.get(f"/v1/subagents/jobs/{job_id}/result", headers=a).json()
    assert result["status"] == "completed"
    assert "b.py:2" in result["result"]["summary"]

    # isolation: token B cannot see token A's job
    assert client.get(f"/v1/subagents/jobs/{job_id}", headers=b).status_code == 404
    assert client.get(f"/v1/subagents/jobs/{job_id}/result", headers=b).status_code == 404
    assert client.get("/v1/subagents/jobs", headers=b).json()["jobs"] == []
    listed_a = client.get("/v1/subagents/jobs", headers=a).json()["jobs"]
    assert [j["job_id"] for j in listed_a] == [job_id]

    # role not allowed for this token → 400
    denied = client.post(
        "/v1/subagents/jobs", headers=a, json={"role": "implementer", "task": "x"}
    )
    assert denied.status_code == 400
    # missing task → 400
    assert (
        client.post("/v1/subagents/jobs", headers=a, json={"role": "explore"}).status_code
        == 400
    )


def test_rest_write_job_pending_approval_visible_and_cancellable(api):
    client, manager, ws = api
    tok = client.post(
        "/v1/subagents/tokens",
        headers=_sidecar(),
        json={
            "actor": "writer",
            "roles": ["implementer"],
            "workspace": str(ws),
            "scope": "workspace_write",
        },
    ).json()["token"]
    auth = {"Authorization": f"Bearer {tok}"}
    submitted = client.post(
        "/v1/subagents/jobs", headers=auth, json={"role": "implementer", "task": "x"}
    )
    assert submitted.status_code == 200, submitted.text
    job = submitted.json()
    assert job["status"] == "pending_approval"

    # the desktop admin listing sees pending jobs
    admin_jobs = client.get("/v1/subagents/admin/jobs", headers=_sidecar()).json()["jobs"]
    assert any(j["job_id"] == job["job_id"] for j in admin_jobs)

    cancelled = client.post(f"/v1/subagents/jobs/{job['job_id']}/cancel", headers=auth)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"


# ------------------------------------------------------------------ MCP + CLI


def test_mcp_tool_surface_lists_four_tools():
    import anyio

    from coworker.subagents.mcp_server import build

    class FakeClient:
        def __init__(self):
            self.calls = []

        def submit(self, role, task, **kw):
            self.calls.append(("submit", role, task, kw))
            return {"job_id": "j1", "status": "queued"}

        def status(self, job_id):
            return {"job_id": job_id, "status": "completed"}

        def result(self, job_id):
            return {"job_id": job_id, "status": "completed", "result": {"summary": "ok"}}

        def cancel(self, job_id):
            return {"job_id": job_id, "status": "cancelled"}

    fake = FakeClient()
    server = build(fake)
    names = {tool.name for tool in anyio.run(server.list_tools)}
    assert names == {
        "subagent_submit",
        "subagent_status",
        "subagent_result",
        "subagent_cancel",
    }
    anyio.run(
        lambda: server.call_tool("subagent_submit", {"role": "explore", "task": "hi"})
    )
    assert fake.calls and fake.calls[0][1] == "explore"
    assert fake.calls[0][2] == "hi"


def test_cli_parser_has_subagent_commands():
    from coworker.teams.cli import _parser

    args = _parser().parse_args(["subagent", "run", "--role", "explore", "--task", "hi"])
    assert args.cmd == "subagent-run"
    assert args.role == "explore"
    assert args.task == "hi"

    tok = _parser().parse_args(
        ["subagent", "token", "mint", "--actor", "harness", "--roles", "explore,reviewer"]
    )
    assert tok.cmd == "subagent-token" and tok.action == "mint"
    mcp = _parser().parse_args(["subagent", "mcp"])
    assert mcp.cmd == "subagent-mcp"


def test_cli_token_mint_and_list(tmp_path, capsys):
    from coworker.teams.cli import main

    db = tmp_path / "cfg"
    db.mkdir()
    rc = main(
        [
            "subagent",
            "token",
            "mint",
            "--actor",
            "harness",
            "--roles",
            "explore,reviewer",
            "--workspace",
            str(tmp_path),
            "--scope",
            "readonly",
            "--db",
            str(db),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert out and out[0].startswith("ows_")
    assert (db / "subagent-tokens.json").is_file()

    rc = main(["subagent", "token", "list", "--db", str(db), "--json"])
    assert rc == 0
    listed = capsys.readouterr().out
    assert "harness" in listed and "explore" in listed
