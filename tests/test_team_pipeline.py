"""First-class pipeline orchestration on the team board.

A pipeline is an ordered chain of stage items: stage 0 is assigned at creation,
every later stage starts only when the stage before it reaches ``done`` — which,
with a reviewer staffed, is the reviewer's verdict (the verification gate chains
across stages). Tests cover the store state machine + auto-advance, the review
gate, cancel/manual-take edge cases, the lead tool surface, the wake digest and
the REST surfaces.
"""

from __future__ import annotations

import pytest

from coworker.teams import Actor, AuthorityError, BoardError, Role, TeamStore
from coworker.teams.tools import board_tools

USER = Actor(id="user", role=Role.USER)
LEAD = Actor(id="lead-1", role=Role.LEAD)
NIA = Actor(id="nia", role=Role.WORKER)
WEBB = Actor(id="webb", role=Role.WORKER)
REX = Actor(id="rex", role=Role.REVIEWER)
SPACE = "proj"

STAGES = [
    {"title": "Write login", "criteria": "tests pass", "assignee": "nia"},
    {"title": "Update docs", "criteria": "docs mention flows", "assignee": "webb"},
    {"title": "Release notes", "criteria": "notes drafted", "assignee": "nia"},
]


@pytest.fixture
def store(tmp_path):
    store = TeamStore(tmp_path / "teams.db")
    yield store
    store.close()


def _pipeline(store, stages=None, name="Ship login"):
    return store.create_pipeline(SPACE, LEAD, name=name, stages=stages or STAGES)


# --------------------------------------------------------------- creation


def test_create_pipeline_chains_stages_and_assigns_only_the_first(store):
    pipeline = _pipeline(store)
    assert pipeline["name"] == "Ship login"
    assert pipeline["status"] == "running"
    assert pipeline["current_stage"] == 0
    assert [stage["state"] for stage in pipeline["stages"]] == ["open"] * 3

    items = store.list_items(SPACE, LEAD)
    assert [item["title"] for item in items] == [
        "Write login",
        "Update docs",
        "Release notes",
    ]
    assert [item["state"] for item in items] == ["open"] * 3
    # Only stage 0 is assigned; later stages stay open + unassigned (they start
    # on advance, so their workers are not woken early).
    assert [item["assignee"] for item in items] == ["nia", "", ""]
    assert [item["criteria"] for item in items] == [
        "tests pass",
        "docs mention flows",
        "notes drafted",
    ]
    # The stages are chained as blocks links: #1 blocks #2 blocks #3.
    assert {"kind": "blocks", "item": 2} in items[0]["links"]
    assert {"kind": "blocked_by", "item": 1} in items[1]["links"]
    assert {"kind": "blocks", "item": 3} in items[1]["links"]
    # The creation event carries the stage spec (item ids + declared assignees).
    created = store.events(SPACE, kinds=["pipeline_created"])
    assert len(created) == 1
    assert created[0]["payload"]["name"] == "Ship login"
    assert [s["item"] for s in created[0]["payload"]["stages"]] == [1, 2, 3]
    assert created[0]["actor"] == "lead-1"


def test_create_pipeline_validation_and_authority(store):
    with pytest.raises(AuthorityError):
        store.create_pipeline(SPACE, NIA, name="x", stages=STAGES)
    with pytest.raises(BoardError, match="name"):
        store.create_pipeline(SPACE, LEAD, name="  ", stages=STAGES)
    with pytest.raises(BoardError, match="at least one stage"):
        store.create_pipeline(SPACE, LEAD, name="x", stages=[])
    with pytest.raises(BoardError, match="title"):
        store.create_pipeline(
            SPACE, LEAD, name="x", stages=[{"criteria": "c", "assignee": "nia"}]
        )
    with pytest.raises(BoardError, match="criteria"):
        store.create_pipeline(
            SPACE, LEAD, name="x", stages=[{"title": "t", "assignee": "nia"}]
        )
    with pytest.raises(BoardError, match="assignee"):
        store.create_pipeline(
            SPACE, LEAD, name="x", stages=[{"title": "t", "criteria": "c"}]
        )
    # Validation is up-front: a bad pipeline creates nothing at all.
    assert store.list_items(SPACE, LEAD) == []
    assert store.list_pipelines(SPACE) == []


def test_user_may_create_a_pipeline_too(store):
    pipeline = store.create_pipeline(
        SPACE,
        USER,
        name="User flow",
        stages=[{"title": "One", "criteria": "c", "assignee": "nia"}],
    )
    assert pipeline["status"] == "running"
    assert store.list_items(SPACE, LEAD)[0]["assignee"] == "nia"


# --------------------------------------------------------------- advance


def test_done_advances_the_next_stage_and_wakes_its_assignee(store):
    pipeline = _pipeline(store)
    # nia works stage 0 through review; the lead verifies (no reviewer staffed).
    store.transition(SPACE, NIA, 1, "in_progress")
    store.transition(SPACE, NIA, 1, "review")
    assert store.get_pipeline(SPACE, pipeline["pipeline_id"])["current_stage"] == 0
    store.transition(SPACE, LEAD, 1, "done")

    items = store.list_items(SPACE, LEAD)
    assert [item["state"] for item in items] == ["done", "open", "open"]
    assert [item["assignee"] for item in items] == ["nia", "webb", ""]
    view = store.get_pipeline(SPACE, pipeline["pipeline_id"])
    assert view["status"] == "running"
    assert view["current_stage"] == 1

    # The advance is a real event on the log, attributed to the pipeline itself —
    # and it lands in webb's feed (the existing wake plumbing delivers it).
    advances = store.events(SPACE, kinds=["pipeline_advanced"])
    assert len(advances) == 1
    advance = advances[0]
    assert advance["actor"] == "pipeline" and advance["actor_role"] == "system"
    assert advance["item_id"] == 2
    assert advance["payload"]["stage"] == 1
    assert advance["payload"]["stages"] == 3
    assert advance["payload"]["assignee"] == "webb"
    assert advance["payload"]["from_item"] == 1
    feed = store.feed_for(SPACE, "webb")
    assert any(e["kind"] == "pipeline_advanced" for e in feed)


def test_reviewer_gate_chains_across_every_stage(store):
    store.register_reviewer(SPACE, "rex")
    pipeline = _pipeline(store)

    # Stage 1: nia hands off to review; the lead cannot sign off — the reviewer owns
    # the verdict (separation of duties), so the gate holds the chain.
    store.transition(SPACE, NIA, 1, "in_progress")
    store.transition(SPACE, NIA, 1, "review")
    with pytest.raises(AuthorityError, match="reviewer is staffed"):
        store.transition(SPACE, LEAD, 1, "done")
    assert store.list_items(SPACE, LEAD)[1]["assignee"] == ""  # not advanced yet

    store.transition(SPACE, REX, 1, "done")
    assert store.list_items(SPACE, LEAD)[1]["assignee"] == "webb"

    # Stage 2 goes through the same gate.
    store.transition(SPACE, WEBB, 2, "in_progress")
    store.transition(SPACE, WEBB, 2, "review")
    with pytest.raises(AuthorityError, match="reviewer is staffed"):
        store.transition(SPACE, LEAD, 2, "done")
    store.transition(SPACE, REX, 2, "done")
    assert store.list_items(SPACE, LEAD)[2]["assignee"] == "nia"

    # Stage 3 completes the pipeline.
    store.transition(SPACE, NIA, 3, "in_progress")
    store.transition(SPACE, NIA, 3, "review")
    store.transition(SPACE, REX, 3, "done")
    view = store.get_pipeline(SPACE, pipeline["pipeline_id"])
    assert view["status"] == "done"
    assert view["current_stage"] is None
    assert [stage["state"] for stage in view["stages"]] == ["done"] * 3


def test_reviewer_reject_keeps_the_pipeline_on_the_same_stage(store):
    store.register_reviewer(SPACE, "rex")
    pipeline = _pipeline(store)
    store.transition(SPACE, NIA, 1, "in_progress")
    store.transition(SPACE, NIA, 1, "review")
    # Reviewer sends it back: no advance, the next stage stays untouched.
    store.transition(SPACE, REX, 1, "in_progress", comment="missing tests")
    assert store.get_pipeline(SPACE, pipeline["pipeline_id"])["current_stage"] == 0
    assert store.list_items(SPACE, LEAD)[1]["assignee"] == ""
    assert store.events(SPACE, kinds=["pipeline_advanced"]) == []


def test_canceled_stage_halts_the_pipeline(store):
    pipeline = _pipeline(store)
    store.transition(SPACE, LEAD, 1, "canceled")
    view = store.get_pipeline(SPACE, pipeline["pipeline_id"])
    assert view["status"] == "canceled"
    # The rest of the chain never starts.
    assert store.list_items(SPACE, LEAD)[1]["assignee"] == ""
    assert store.events(SPACE, kinds=["pipeline_advanced"]) == []
    # Reopening the stage puts the pipeline back to running.
    store.transition(SPACE, LEAD, 1, "open")
    assert store.get_pipeline(SPACE, pipeline["pipeline_id"])["status"] == "running"


def test_canceling_the_next_stage_stops_the_advance(store):
    pipeline = _pipeline(store)
    store.transition(SPACE, LEAD, 2, "canceled")  # stage 2 canceled out of turn
    store.transition(SPACE, NIA, 1, "in_progress")
    store.transition(SPACE, NIA, 1, "review")
    store.transition(SPACE, LEAD, 1, "done")
    # Advance refused: the next stage is no longer open.
    assert store.events(SPACE, kinds=["pipeline_advanced"]) == []
    assert store.list_items(SPACE, LEAD)[1]["assignee"] == ""
    assert store.get_pipeline(SPACE, pipeline["pipeline_id"])["status"] == "canceled"


def test_manual_assignment_of_the_next_stage_is_not_overwritten(store):
    _pipeline(store)
    # The lead assigns stage 2 by hand ahead of the advance.
    store.assign(SPACE, LEAD, 2, "webb")
    store.transition(SPACE, NIA, 1, "in_progress")
    store.transition(SPACE, NIA, 1, "review")
    store.transition(SPACE, LEAD, 1, "done")
    # No advance event: the stage already has an assignee — left alone.
    assert store.events(SPACE, kinds=["pipeline_advanced"]) == []
    assert store.list_items(SPACE, LEAD)[1]["assignee"] == "webb"


def test_done_on_a_non_pipeline_item_is_unaffected(store):
    item = store.create_item(SPACE, LEAD, title="Solo", criteria="c")
    store.assign(SPACE, LEAD, item["id"], "nia")
    store.transition(SPACE, NIA, item["id"], "in_progress")
    store.transition(SPACE, NIA, item["id"], "review")
    store.transition(SPACE, LEAD, item["id"], "done")
    assert store.events(SPACE, kinds=["pipeline_advanced"]) == []
    assert store.list_pipelines(SPACE) == []


def test_list_pipelines_and_get_pipeline(store):
    first = _pipeline(store, name="First")
    second = _pipeline(
        store,
        name="Second",
        stages=[{"title": "Only", "criteria": "c", "assignee": "nia"}],
    )
    listed = store.list_pipelines(SPACE)
    assert [p["pipeline_id"] for p in listed] == [
        first["pipeline_id"],
        second["pipeline_id"],
    ]
    assert [p["name"] for p in listed] == ["First", "Second"]
    with pytest.raises(BoardError, match="no pipeline"):
        store.get_pipeline(SPACE, 9999)


def test_rebuild_and_chain_verify_keep_pipelines(store):
    pipeline = _pipeline(store)
    store.transition(SPACE, NIA, 1, "in_progress")
    store.transition(SPACE, NIA, 1, "review")
    store.transition(SPACE, LEAD, 1, "done")  # advances stage 2 to webb
    assert store.verify_chain(SPACE) > 0

    store.rebuild(SPACE)
    view = store.get_pipeline(SPACE, pipeline["pipeline_id"])
    assert view["status"] == "running"
    assert view["current_stage"] == 1
    assert store.list_items(SPACE, LEAD)[1]["assignee"] == "webb"


# --------------------------------------------------------------- tool layer


def test_lead_tool_surface_and_schema():
    from coworker.tools.registry import ToolRegistry

    store = TeamStore(":memory:")
    try:
        lead_tools = board_tools(store, space=SPACE, actor=LEAD)
        worker_tools = board_tools(store, space=SPACE, actor=NIA)
        lead_names = {tool.__name__ for tool in lead_tools}
        assert {"create_pipeline", "list_pipelines"} <= lead_names
        assert not ({"create_pipeline", "list_pipelines"} & {t.__name__ for t in worker_tools})

        # The explicit schema keeps the nested per-stage `title` (the auto-generator
        # strips dict keys named "title").
        registry = ToolRegistry()
        registry.register_all(lead_tools)
        schema = registry.get("create_pipeline").schema
        params = schema["function"]["parameters"]
        assert params["required"] == ["name", "stages"]
        stage_props = params["properties"]["stages"]["items"]["properties"]
        assert {"title", "criteria", "assignee"} <= set(stage_props)

        tools = {tool.__name__: tool for tool in lead_tools}
        created = tools["create_pipeline"](name="Via tool", stages=STAGES)
        assert created["status"] == "running", created
        listed = tools["list_pipelines"]()
        assert listed["pipelines"][0]["name"] == "Via tool"
    finally:
        store.close()


# --------------------------------------------------------------- manager / wake


@pytest.fixture
def manager(tmp_path, monkeypatch):
    from coworker.agents.base import Agent
    from coworker.server.manager import SessionManager

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "repo"
    ws.mkdir()
    m = SessionManager(data_dir=tmp_path / "data", workspace=str(ws))
    agents = {
        "swe-lead": Agent(name="swe-lead", title="Lead", system_prompt="p", team="lead"),
        "swe-worker": Agent(name="swe-worker", title="SWE", system_prompt="p", team="worker"),
        "code-reviewer": Agent(
            name="code-reviewer", title="Rev", system_prompt="p", team="reviewer"
        ),
    }
    monkeypatch.setattr(
        "coworker.server.manager_teams.get_agent", lambda name: agents[name]
    )
    yield m
    try:
        m.session_store.close()
    except Exception:
        pass


def _lead_session(manager):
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
    created = manager.create_team(
        "lead-sid",
        [{"persona": "swe-worker", "name": "nia"}, {"persona": "swe-worker", "name": "webb"}],
    )
    assert created["approved"] is True, created
    return manager.teams.for_lead_session("lead-sid").space


def test_digest_announces_the_advance_to_the_new_assignee(manager):
    space = _lead_session(manager)
    team = manager.teams.for_lead_session("lead-sid")
    manager.team_store.create_pipeline(
        space,
        Actor(id="swe-lead:lead-sid", role=Role.LEAD),
        name="Ship login",
        stages=[
            {"title": "Write login", "criteria": "tests pass", "assignee": "nia"},
            {"title": "Update docs", "criteria": "docs mention flows", "assignee": "webb"},
        ],
    )
    nia = Actor(id="nia", role=Role.WORKER)
    lead = Actor(id="swe-lead:lead-sid", role=Role.LEAD)
    manager.team_store.transition(space, nia, 1, "in_progress")
    manager.team_store.transition(space, nia, 1, "review")
    manager.team_store.transition(space, lead, 1, "done")  # advances stage 2 to webb

    directs = manager.team_store.feed_for(space, "webb")
    message, rows = manager._team_digest(
        team, directs, [], None, is_lead=False, reader="webb"
    )
    assert "Ship login" in message
    assert "stage 2/2 starts now" in message
    assert "Update docs" in message
    assert "Done when: docs mention flows" in message
    assert any(row.get("kind") == "assigned" and row.get("assignee") == "webb" for row in rows)


def test_rest_pipeline_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("COWORKER_API_TOKEN", "sidecar-secret")
    from fastapi.testclient import TestClient

    from coworker.agents.base import Agent
    from coworker.server.app import create_app
    from coworker.server.manager import SessionManager
    from coworker.sessions import SessionRecord

    agents = {
        "swe-lead": Agent(name="swe-lead", title="Lead", system_prompt="p", team="lead"),
        "swe-worker": Agent(name="swe-worker", title="SWE", system_prompt="p", team="worker"),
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
    assert m.create_team("lead-sid", [{"persona": "swe-worker", "name": "nia"}])[
        "approved"
    ]
    headers = {"x-openworker-token": "sidecar-secret"}
    client = TestClient(create_app(m))
    try:
        # Session side (user): create + list.
        created = client.post(
            "/v1/sessions/lead-sid/pipelines",
            headers=headers,
            json={
                "name": "Ship login",
                "stages": [
                    {"title": "A", "criteria": "a done", "assignee": "nia"},
                    {"title": "B", "criteria": "b done", "assignee": "nia"},
                ],
            },
        )
        assert created.status_code == 200, created.text
        body = created.json()
        assert body["status"] == "running" and body["current_stage"] == 0
        listed = client.get("/v1/sessions/lead-sid/pipelines", headers=headers)
        assert listed.status_code == 200
        assert [p["name"] for p in listed.json()["pipelines"]] == ["Ship login"]
        bad = client.post(
            "/v1/sessions/lead-sid/pipelines", headers=headers, json={"name": "x"}
        )
        assert bad.status_code == 200 and "error" in bad.json()

        # Open board surface: a lead token can create/list; a worker token cannot.
        space = m._board_space("lead-sid")
        lead_token = m.board_tokens.mint("lead-1", "lead")
        worker_token = m.board_tokens.mint("nia", "worker")
        lead_auth = {"Authorization": f"Bearer {lead_token}"}
        board_created = client.post(
            "/v1/board/pipelines",
            headers=lead_auth,
            json={
                "space": space,
                "name": "Board flow",
                "stages": [{"title": "One", "criteria": "c", "assignee": "nia"}],
            },
        )
        assert board_created.status_code == 200, board_created.text
        board_list = client.get(
            "/v1/board/pipelines", params={"space": space}, headers=lead_auth
        )
        assert board_list.status_code == 200
        assert {p["name"] for p in board_list.json()["pipelines"]} == {
            "Ship login",
            "Board flow",
        }
        forbidden = client.post(
            "/v1/board/pipelines",
            headers={"Authorization": f"Bearer {worker_token}"},
            json={
                "space": space,
                "name": "Nope",
                "stages": [{"title": "One", "criteria": "c", "assignee": "nia"}],
            },
        )
        assert forbidden.status_code == 403
    finally:
        client.close()
