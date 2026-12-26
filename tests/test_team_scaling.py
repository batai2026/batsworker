"""P2 — dynamic team staffing: registry members, manager add/remove, tools, REST."""

from __future__ import annotations

import pytest

from coworker.agents.base import Agent
from coworker.teams import Actor, AuthorityError, ItemState, Role
from coworker.teams.registry import TeamRegistry, TeamWorker

SPACE = "proj"


@pytest.fixture
def manager(tmp_path, monkeypatch):
    from coworker.server.manager import SessionManager

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "repo"
    ws.mkdir()
    m = SessionManager(data_dir=tmp_path / "data", workspace=str(ws))
    agents = {
        "swe-lead": Agent(
            name="swe-lead", title="Lead", system_prompt="p", team="lead"
        ),
        "swe-worker": Agent(
            name="swe-worker", title="SWE", system_prompt="p", team="worker"
        ),
        "code-reviewer": Agent(
            name="code-reviewer", title="Rev", system_prompt="p", team="reviewer"
        ),
        "cowork": Agent(name="cowork", title="Solo", system_prompt="p"),
    }
    monkeypatch.setattr("coworker.server.manager_teams.get_agent", lambda name: agents[name])
    yield m
    # best-effort teardown of the hidden scheduler
    try:
        m.session_store.close()
    except Exception:
        pass


def _lead_session(manager) -> str:
    from coworker.sessions import SessionRecord

    manager.session_store.save(
        SessionRecord(
            session_id="lead-sid",
            workspace=manager.default_workspace,
            model="m",
            mode="interactive",
            messages=[],
            agent="swe-lead",
        )
    )
    result = manager.create_team("lead-sid", [{"persona": "swe-worker", "name": "nia"}])
    assert result["approved"] is True, result
    return "lead-sid"


def _hand_off_to_review(manager, *, actor: str = "nia") -> int:
    space = manager.teams.for_lead_session("lead-sid").space
    item = manager.team_store.create_item(
        space, Actor(id="lead-1", role=Role.LEAD), title="Task", criteria="c"
    )
    manager.team_store.assign(space, Actor(id="lead-1", role=Role.LEAD), item["id"], actor)
    worker = Actor(id=actor, role=Role.WORKER, persona="swe-worker")
    manager.team_store.transition(space, worker, item["id"], "in_progress")
    manager.team_store.transition(space, worker, item["id"], "review")
    return item["id"]


# ------------------------------------------------------------------ registry


def test_registry_add_and_remove_member_persist(tmp_path):
    path = tmp_path / "teams.json"
    reg = TeamRegistry(path=path)
    team = reg.create(
        space=SPACE,
        lead_session="lead-s",
        lead_actor="lead-1",
        workers=[TeamWorker(actor="nia", persona="swe-worker", session_id="w-s")],
    )
    added = reg.add_member(
        team.team_id,
        TeamWorker(actor="rex", persona="code-reviewer", session_id="r-s"),
        role="reviewer",
    )
    assert added is not None
    assert [r.actor for r in added.reviewers] == ["rex"]

    reloaded = TeamRegistry(path=path)
    team2 = reloaded.get(team.team_id)
    assert team2 is not None
    assert [r.actor for r in team2.reviewers] == ["rex"]
    assert reloaded.for_reviewer_session("r-s") is not None

    removed = reg.remove_member(team.team_id, "rex")
    assert removed is not None and removed[2] == "reviewer"
    # re-instantiate: a registry loads its roster once at construction
    after = TeamRegistry(path=path)
    assert after.get(team.team_id).reviewers == []
    assert reg.remove_member(team.team_id, "ghost") is None


def test_registry_add_member_replaces_same_actor(tmp_path):
    reg = TeamRegistry(path=tmp_path / "teams.json")
    team = reg.create(space=SPACE, lead_session="l", lead_actor="lead-1", workers=[])
    reg.add_member(
        team.team_id, TeamWorker(actor="nia", persona="swe-worker", session_id="w1")
    )
    reg.add_member(
        team.team_id, TeamWorker(actor="nia", persona="swe-worker", session_id="w2")
    )
    assert len(team.workers) == 1
    assert team.workers[0].session_id == "w2"


# ------------------------------------------------------------------ manager flows


def test_add_reviewer_applies_separation_of_duties_immediately(manager):
    _lead_session(manager)
    space = manager.teams.for_lead_session("lead-sid").space
    item = _hand_off_to_review(manager)
    lead_actor = Actor(id="lead-1", role=Role.LEAD)

    # before a reviewer is staffed the lead may sign off (legacy behaviour)
    done = manager.team_store.transition(space, lead_actor, item, "done")
    assert done["state"] == ItemState.DONE

    # staff a reviewer on the running team
    result = manager.add_team_member("lead-sid", {"persona": "code-reviewer"})
    assert result["ok"] is True, result
    assert result["role"] == "reviewer"
    reviewer_actor = result["actor"]
    assert reviewer_actor in manager.team_store.reviewers(space)
    rec = manager.session_store.load(result["session_id"])
    assert rec.team["role"] == "reviewer"
    assert rec.team["lead_session"] == "lead-sid"
    assert manager.teams.for_reviewer_session(result["session_id"]) is not None

    # the reviewer session must exist and be hidden-team member (not surfaced)
    assert rec.session_id == result["session_id"]

    # separation of duties now applies: the lead cannot sign off
    item2 = _hand_off_to_review(manager)
    with pytest.raises(AuthorityError, match="reviewer is staffed"):
        manager.team_store.transition(space, lead_actor, item2, "done")


def test_remove_reviewer_restores_lead_verification(manager):
    _lead_session(manager)
    space = manager.teams.for_lead_session("lead-sid").space
    added = manager.add_team_member("lead-sid", {"persona": "code-reviewer", "name": "rex"})
    assert added["ok"] is True
    actor = added["actor"]
    sid = added["session_id"]

    result = manager.remove_team_member("lead-sid", actor)
    assert result["ok"] is True, result
    assert result["role"] == "reviewer"
    assert result["session_deleted"] is True
    assert manager.session_store.load(sid) is None
    assert actor not in manager.team_store.reviewers(space)
    assert manager.teams.for_reviewer_session(sid) is None

    # lead verification works again
    item = _hand_off_to_review(manager)
    done = manager.team_store.transition(
        space, Actor(id="lead-1", role=Role.LEAD), item, "done"
    )
    assert done["state"] == ItemState.DONE


def test_remove_worker_with_active_work_is_refused_then_allowed(manager):
    _lead_session(manager)
    space = manager.teams.for_lead_session("lead-sid").space
    lead_actor = Actor(id="lead-1", role=Role.LEAD)
    item = manager.team_store.create_item(space, lead_actor, title="Active", criteria="c")
    manager.team_store.assign(space, lead_actor, item["id"], "nia")
    worker = Actor(id="nia", role=Role.WORKER, persona="swe-worker")
    manager.team_store.transition(space, worker, item["id"], "in_progress")

    refused = manager.remove_team_member("lead-sid", "nia")
    assert refused["ok"] is False
    assert "reassign or cancel" in refused["error"]
    assert refused["items"] == [f"#{item['id']} Active"]
    # roster rolled back: nia is still on the team
    team = manager.teams.for_lead_session("lead-sid")
    assert any(w.actor == "nia" for w in team.workers)

    # after cancel, removal succeeds
    manager.team_store.transition(space, lead_actor, item["id"], "canceled")
    removed = manager.remove_team_member("lead-sid", "nia")
    assert removed["ok"] is True
    assert removed["role"] == "worker"
    team = manager.teams.for_lead_session("lead-sid")
    assert not any(w.actor == "nia" for w in team.workers)


def test_add_member_validation(manager):
    _lead_session(manager)
    solo = manager.add_team_member("lead-sid", {"persona": "cowork"})
    assert solo["ok"] is False and "not team-capable" in solo["error"]
    unknown = manager.add_team_member("lead-sid", {"persona": "ghost"})
    assert unknown["ok"] is False and "unknown coworker" in unknown["error"]
    bad_name = manager.add_team_member(
        "lead-sid", {"persona": "code-reviewer", "name": "no spaces!"}
    )
    assert bad_name["ok"] is False and "callname" in bad_name["error"]
    no_team = manager.add_team_member("other-sid", {"persona": "swe-worker"})
    assert no_team["ok"] is False and "no team" in no_team["error"]
    # duplicate callname gets suffixed, not rejected
    dup = manager.add_team_member("lead-sid", {"persona": "code-reviewer", "name": "nia"})
    assert dup["ok"] is True and dup["actor"] == "nia-2"


def test_lead_tools_include_dynamic_staffing(manager):
    _lead_session(manager)
    record = manager.session_store.load("lead-sid")
    lead_agent = Agent(name="swe-lead", title="Lead", system_prompt="p", team="lead")
    tools = manager._team_tools_for("lead-sid", lead_agent, record, record.workspace)
    names = {getattr(t, "__name__", "") for t in tools}
    assert {"team_add_member", "team_remove_member", "steer_worker"} <= names

    worker_info = manager.session_store.load("lead-sid")  # lead's own record
    worker_agent = Agent(name="swe-worker", title="W", system_prompt="p", team="worker")
    worker_tools = manager._team_tools_for("lead-sid", worker_agent, worker_info, record.workspace)
    worker_names = {getattr(t, "__name__", "") for t in worker_tools}
    assert not ({"team_add_member", "team_remove_member"} & worker_names)


def test_lead_tools_round_trip(manager):
    _lead_session(manager)
    record = manager.session_store.load("lead-sid")
    lead_agent = Agent(name="swe-lead", title="Lead", system_prompt="p", team="lead")
    tools = {getattr(t, "__name__", ""): t for t in manager._team_tools_for(
        "lead-sid", lead_agent, record, record.workspace
    )}
    added = tools["team_add_member"](persona="code-reviewer", name="rex")
    assert added["ok"] is True
    removed = tools["team_remove_member"](actor=added["actor"])
    assert removed["ok"] is True


# ------------------------------------------------------------------ REST


def test_rest_team_member_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("COWORKER_API_TOKEN", "sidecar-secret")
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app
    from coworker.server.manager import SessionManager
    from coworker.sessions import SessionRecord

    agents = {
        "swe-lead": Agent(
            name="swe-lead", title="Lead", system_prompt="p", team="lead"
        ),
        "swe-worker": Agent(
            name="swe-worker", title="SWE", system_prompt="p", team="worker"
        ),
        "code-reviewer": Agent(
            name="code-reviewer", title="Rev", system_prompt="p", team="reviewer"
        ),
    }
    monkeypatch.setattr(
        "coworker.server.manager_teams.get_agent", lambda name: agents[name]
    )
    ws = tmp_path / "repo"
    ws.mkdir()
    m = SessionManager(data_dir=tmp_path / "data", workspace=str(ws))
    m.session_store.save(
        SessionRecord(
            session_id="lead-sid",
            workspace=m.default_workspace,
            model="m",
            mode="interactive",
            messages=[],
            agent="swe-lead",
        )
    )
    created = m.create_team("lead-sid", [{"persona": "swe-worker"}])
    assert created["approved"] is True

    headers = {"x-openworker-token": "sidecar-secret"}
    client = TestClient(create_app(m))
    try:
        added = client.post(
            "/v1/teams/lead-sid/members",
            headers=headers,
            json={"persona": "code-reviewer", "name": "rex"},
        )
        assert added.status_code == 200, added.text
        body = added.json()
        assert body["ok"] is True and body["role"] == "reviewer"
        actor = body["actor"]
        assert actor in m.team_store.reviewers(m.teams.for_lead_session("lead-sid").space)

        removed = client.delete(
            f"/v1/teams/lead-sid/members/{actor}", headers=headers
        )
        assert removed.status_code == 200, removed.text
        assert removed.json()["ok"] is True
        assert actor not in m.team_store.reviewers(
            m.teams.for_lead_session("lead-sid").space
        )

        # unknown lead session → structured error, not a 500
        missing = client.post(
            "/v1/teams/ghost/members", headers=headers, json={"persona": "swe-worker"}
        )
        assert missing.status_code == 200
        assert missing.json()["ok"] is False
    finally:
        client.close()
