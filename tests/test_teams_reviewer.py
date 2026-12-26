"""P1b — independent reviewer role on the team board (store, registry, tools, persona)."""

from __future__ import annotations

import pytest

from coworker.teams import Actor, AuthorityError, ItemState, Role, TeamStore, board_tools
from coworker.teams.registry import TeamRegistry, TeamWorker
from coworker.teams.tokens import BoardTokens

USER = Actor(id="user", role=Role.USER)
LEAD = Actor(id="lead-1", role=Role.LEAD, persona="swe-lead")
WORKER = Actor(id="swe-worker", role=Role.WORKER, persona="swe-worker")
REVIEWER = Actor(id="code-reviewer", role=Role.REVIEWER, persona="code-reviewer")
SPACE = "proj"


@pytest.fixture
def store(tmp_path):
    s = TeamStore(tmp_path / "teams.db")
    yield s
    s.close()


def _in_review(store, *, assignee: str = "swe-worker") -> int:
    item = store.create_item(SPACE, LEAD, title="Task", criteria="tests pass")
    store.assign(SPACE, LEAD, item["id"], assignee)
    worker = Actor(id=assignee, role=Role.WORKER, persona=assignee)
    store.transition(SPACE, worker, item["id"], "in_progress")
    store.transition(SPACE, worker, item["id"], "review", comment="ready for review")
    return item["id"]


# ------------------------------------------------------------------ store rules


def test_reviewer_pass_and_reject(store):
    store.register_reviewer(SPACE, REVIEWER.id)
    assert store.has_reviewer(SPACE)
    assert store.reviewers(SPACE) == {REVIEWER.id}

    item_pass = _in_review(store)
    done = store.transition(SPACE, REVIEWER, item_pass, "done", comment="LGTM")
    assert done["state"] == ItemState.DONE
    assert store.get_item(SPACE, item_pass)["state"] == "done"
    assert any(c["author"] == REVIEWER.id for c in store.comments(SPACE, item_pass))

    item_reject = _in_review(store)
    back = store.transition(
        SPACE, REVIEWER, item_reject, "in_progress", comment="fix edge case"
    )
    assert back["state"] == ItemState.IN_PROGRESS
    assert store.get_item(SPACE, item_reject)["state"] == "in_progress"


def test_reviewer_only_acts_on_review_items_and_valid_targets(store):
    item = store.create_item(SPACE, LEAD, title="Open item", criteria="c")
    # not in review yet → reviewer cannot move it
    with pytest.raises(AuthorityError, match="only act on items in review"):
        store.transition(SPACE, REVIEWER, item["id"], "in_progress")

    review_item = _in_review(store)
    # reviewers can only approve (done) or send back (in_progress)
    with pytest.raises(AuthorityError, match="reviewers may move"):
        store.transition(SPACE, REVIEWER, review_item, "canceled")


def test_reviewer_cannot_review_own_work(store):
    item = store.create_item(SPACE, LEAD, title="Own item", criteria="c")
    store.assign(SPACE, LEAD, item["id"], REVIEWER.id)
    # USER drives the item into review so the reviewer is also the assignee
    store.transition(SPACE, USER, item["id"], "in_progress")
    store.transition(SPACE, USER, item["id"], "review")
    with pytest.raises(AuthorityError, match="own work"):
        store.transition(SPACE, REVIEWER, item["id"], "done")


def test_lead_cannot_sign_off_when_reviewer_staffed_user_can_override(store):
    item = _in_review(store)
    store.register_reviewer(SPACE, REVIEWER.id)
    with pytest.raises(AuthorityError, match="reviewer is staffed"):
        store.transition(SPACE, LEAD, item, "done")

    # explicit user override still passes
    done = store.transition(SPACE, USER, item, "done", comment="user override")
    assert done["state"] == ItemState.DONE


def test_legacy_team_without_reviewer_keeps_lead_verification(store):
    item = _in_review(store)
    assert not store.has_reviewer(SPACE)
    done = store.transition(SPACE, LEAD, item, "done")
    assert done["state"] == ItemState.DONE


def test_reviewer_cannot_create_claim_assign_or_link(store):
    item = _in_review(store)
    with pytest.raises(AuthorityError):
        store.create_item(SPACE, REVIEWER, title="x", criteria="c")
    with pytest.raises(AuthorityError):
        store.claim(SPACE, REVIEWER, item)
    with pytest.raises(AuthorityError):
        store.assign(SPACE, REVIEWER, item, "swe-worker")
    other = store.create_item(SPACE, LEAD, title="other", criteria="c")
    with pytest.raises(AuthorityError):
        store.link(SPACE, REVIEWER, item, "blocks", other["id"])


def test_reviewer_sees_review_items_and_is_woken_by_review_handoff(store):
    store.register_reviewer(SPACE, REVIEWER.id)
    item = _in_review(store)
    # reviewer (not assignee) can list the item
    listed = store.list_items(SPACE, REVIEWER)
    assert any(it["id"] == item for it in listed)
    # feed carries the review hand-off (and everything about items in review)
    feed = store.feed_for(SPACE, REVIEWER.id)
    assert any(
        e["kind"] == "item_transitioned"
        and (e.get("payload") or {}).get("to") == "review"
        for e in feed
    )
    store.consume_feed(SPACE, REVIEWER.id, feed[-1]["seq"])
    assert store.feed_for(SPACE, REVIEWER.id) == []
    # a comment on the review item wakes the reviewer again
    store.comment(SPACE, LEAD, item, "please check edge case")
    again = store.feed_for(SPACE, REVIEWER.id)
    assert any(e["kind"] == "item_commented" for e in again)


def test_reviewer_board_tools_are_role_filtered(store):
    rev_names = {getattr(t, "__name__", "") for t in board_tools(store, space=SPACE, actor=REVIEWER)}
    assert {"list_items", "transition", "comment"} <= rev_names
    assert not ({"create_item", "claim", "assign", "link"} & rev_names)

    worker = Actor(id="w", role=Role.WORKER, persona="swe-worker")
    worker_names = {getattr(t, "__name__", "") for t in board_tools(store, space=SPACE, actor=worker)}
    assert "claim" in worker_names and "create_item" in worker_names
    assert "assign" not in worker_names

    lead_names = {getattr(t, "__name__", "") for t in board_tools(store, space=SPACE, actor=LEAD)}
    assert {"assign", "create_item", "transition"} <= lead_names


# ------------------------------------------------------------- registry / tokens


def test_team_registry_tracks_reviewers(tmp_path):
    path = tmp_path / "teams.json"
    reg = TeamRegistry(path=path)
    team = reg.create(
        space=SPACE,
        lead_session="lead-s",
        lead_actor="lead-1",
        workers=[TeamWorker(actor="swe-worker", persona="swe-worker", session_id="w-s")],
        reviewers=[
            TeamWorker(actor="code-reviewer", persona="code-reviewer", session_id="r-s")
        ],
    )
    found = reg.for_reviewer_session("r-s")
    assert found is not None and found[0].team_id == team.team_id
    assert reg.for_worker_session("r-s")[1].actor == "code-reviewer"
    assert [r.actor for r in reg.for_lead_session("lead-s").reviewers] == ["code-reviewer"]

    reloaded = TeamRegistry(path=path)
    team2 = reloaded.for_lead_session("lead-s")
    assert team2 is not None and [r.session_id for r in team2.reviewers] == ["r-s"]


def test_board_token_reviewer_role(tmp_path):
    tokens = BoardTokens(tmp_path / "tokens.json")
    token = tokens.mint("code-reviewer", "reviewer")
    actor = tokens.resolve(token)
    assert actor is not None and actor.id == "code-reviewer"
    assert actor.role is Role.REVIEWER


def test_mcp_reviewer_tool_surface_is_role_scoped(tmp_path):
    import anyio

    from coworker.teams.dialect import LocalDialect, local_dialect
    from coworker.teams.mcp_server import build

    lead = local_dialect(tmp_path, actor="lead-1", role="lead")
    reviewer = Actor(id="code-reviewer", role=Role.REVIEWER, persona="code-reviewer")
    server = build(
        LocalDialect(lead.store, lead.journal, reviewer), space="proj"
    )
    names = {tool.name for tool in anyio.run(server.list_tools)}
    assert {"board_list", "board_show", "board_move", "board_comment"} <= names
    assert "board_create" not in names and "board_claim" not in names
    assert "board_assign" not in names and "board_link" not in names


# ------------------------------------------------------------------- personas


def test_code_reviewer_persona_is_team_reviewer(tmp_path):
    from coworker.personas.registry import PersonaRegistry

    reg = PersonaRegistry(state_path=tmp_path / "personas.json")
    entry = reg.get("code-reviewer")
    assert entry is not None
    assert entry.manifest is not None and entry.manifest.team == "reviewer"
    assert entry.subagents is True
    agent = reg.agent("code-reviewer")
    assert agent.team == "reviewer"
    # purpose-built team members are not surfaced in the solo new-session picker
    assert entry.default_surfaced is False


def test_team_trait_accepts_reviewer():
    from coworker.personas.manifest import parse_manifest

    m = parse_manifest(
        "---\nid: r\nname: R\nteam: reviewer\ntools: [search]\n---\nReview body.\n"
    )
    assert m.team == "reviewer"
    assert m.to_agent().team == "reviewer"


# -------------------------------------------------------------- create_team flow


def test_create_team_prespawns_reviewer_and_registers_it(tmp_path, monkeypatch):
    from coworker.agents.base import Agent
    from coworker.server.manager import SessionManager
    from coworker.sessions import SessionRecord

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "repo"
    ws.mkdir()
    m = SessionManager(data_dir=tmp_path / "data", workspace=str(ws))
    agents = {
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
    result = m.create_team(
        "lead-sid",
        [{"persona": "swe-worker"}, {"persona": "code-reviewer"}],
    )
    assert result["approved"] is True, result
    assert [w["actor"] for w in result["workers"]] == ["swe-worker"]
    assert [r["actor"] for r in result["reviewers"]] == ["code-reviewer"]

    rev = result["reviewers"][0]
    rec = m.session_store.load(rev["session_id"])
    assert rec is not None and rec.team["role"] == "reviewer"
    assert rec.team["lead_session"] == "lead-sid"
    found = m.teams.for_reviewer_session(rev["session_id"])
    assert found is not None
    space = found[0].space
    assert rev["actor"] in m.team_store.reviewers(space)

    # the reviewer session's board tools are role-filtered
    from coworker.agents.base import Agent as _Agent

    rev_agent = _Agent(
        name="code-reviewer", title="Rev", system_prompt="p", team="reviewer"
    )
    tools = m._team_tools_for(rev["session_id"], rev_agent, rec, rec.workspace)
    names = {getattr(t, "__name__", "") for t in tools}
    assert {"list_items", "transition", "comment"} <= names
    assert not ({"create_item", "claim", "assign"} & names)
