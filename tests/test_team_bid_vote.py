"""Bids and votes — recorded opinion on the board, distinct from the verdict.

- BID: a worker offers to take an OPEN, UNASSIGNED item (note + estimate); one
  live bid per actor per item; the lead still assigns — a bid never changes state.
- VOTE: one approve/reject per actor on a live item, last vote wins; the
  review→done transition stays the only verdict (opinion ≠ verdict).
"""

from __future__ import annotations

import pytest

from coworker.teams import Actor, AuthorityError, BoardError, Role, TeamStore

LEAD = Actor(id="lead-1", role=Role.LEAD)
NIA = Actor(id="nia", role=Role.WORKER)
WEBB = Actor(id="webb", role=Role.WORKER)
REX = Actor(id="rex", role=Role.REVIEWER)
SPACE = "proj"


@pytest.fixture
def store(tmp_path):
    store = TeamStore(tmp_path / "teams.db")
    yield store
    store.close()


def _open_item(store, title="Harden auth"):
    item = store.create_item(SPACE, LEAD, title=title, criteria="tests pass")
    return item["id"]


# --------------------------------------------------------------------- bids


def test_worker_bids_on_open_unassigned_item(store):
    item_id = _open_item(store)
    store.bid(SPACE, NIA, item_id, note="I wrote the auth module", estimate="2h")
    bids = store.bids(SPACE, item_id)
    assert [b["actor"] for b in bids] == ["nia"]
    assert bids[0]["note"] == "I wrote the auth module"
    assert bids[0]["estimate"] == "2h"


def test_bid_requires_worker_role_and_content(store):
    item_id = _open_item(store)
    # leads/users assign directly; reviewers never take work
    with pytest.raises(AuthorityError):
        store.bid(SPACE, LEAD, item_id, note="mine")
    with pytest.raises(AuthorityError):
        store.bid(SPACE, REX, item_id, note="mine")
    with pytest.raises(BoardError, match="note or an estimate"):
        store.bid(SPACE, NIA, item_id)


def test_bid_refuses_assigned_or_non_open_items(store):
    item_id = _open_item(store)
    store.assign(SPACE, LEAD, item_id, "webb")
    with pytest.raises(BoardError, match="already assigned"):
        store.bid(SPACE, NIA, item_id, note="me too")

    other = store.create_item(SPACE, LEAD, title="Review-only", criteria="c")
    store.transition(SPACE, LEAD, other["id"], "in_progress")
    with pytest.raises(BoardError, match="only open items"):
        store.bid(SPACE, NIA, other["id"], note="late")


def test_rebid_replaces_the_offer(store):
    item_id = _open_item(store)
    store.bid(SPACE, NIA, item_id, note="first take", estimate="4h")
    store.bid(SPACE, NIA, item_id, note="revised", estimate="2h")
    bids = store.bids(SPACE, item_id)
    assert len(bids) == 1  # one live bid per actor
    assert bids[0]["note"] == "revised" and bids[0]["estimate"] == "2h"
    # a second bidder is a second row
    store.bid(SPACE, WEBB, item_id, note="also fine", estimate="3h")
    assert [b["actor"] for b in store.bids(SPACE, item_id)] == ["nia", "webb"]


def test_bid_wakes_the_lead_and_assignment_is_still_the_gate(store):
    item_id = _open_item(store)
    store.bid(SPACE, NIA, item_id, note="ready", estimate="1h")
    subs = store.subscribed_events(SPACE, "lead-1")
    assert any(e["kind"] == "item_bid" for e in subs)
    # the bid never changed state: the item is still open + unassigned
    item = store.get_item(SPACE, item_id)
    assert (item["state"], item["assignee"]) == ("open", "")
    # and the gate still applies: work starts when the lead assigns
    store.assign(SPACE, LEAD, item_id, "webb")
    with pytest.raises(BoardError, match="already assigned"):
        store.bid(SPACE, NIA, item_id, note="too late")


def test_bids_and_chain_survive_rebuild(store):
    item_id = _open_item(store)
    store.bid(SPACE, NIA, item_id, note="rev 1", estimate="2h")
    store.bid(SPACE, NIA, item_id, note="rev 2", estimate="1h")  # replaces
    store.bid(SPACE, WEBB, item_id, note="me too", estimate="3h")
    assert store.verify_chain(SPACE) > 0
    store.rebuild(SPACE)
    bids = store.bids(SPACE, item_id)
    assert [b["actor"] for b in bids] == ["nia", "webb"]
    assert bids[0]["note"] == "rev 2"


# --------------------------------------------------------------------- votes


def test_vote_tally_and_last_vote_wins(store):
    item_id = _open_item(store)
    store.transition(SPACE, LEAD, item_id, "in_progress")
    store.vote(SPACE, NIA, item_id, "approve", note="solid")
    store.vote(SPACE, WEBB, item_id, "reject", note="edge case")
    tally = store.votes(SPACE, item_id)
    assert (tally["approve"], tally["reject"]) == (1, 1)
    # nia changes her mind — last vote wins, still one row per actor
    store.vote(SPACE, NIA, item_id, "reject", note="actually")
    tally = store.votes(SPACE, item_id)
    assert (tally["approve"], tally["reject"]) == (0, 2)
    # entries order by the actor's latest vote: webb voted before nia's re-vote
    assert [e["actor"] for e in tally["entries"]] == ["webb", "nia"]
    assert tally["entries"][1]["note"] == "actually"


def test_vote_roles_and_validation(store):
    item_id = _open_item(store)
    store.vote(SPACE, NIA, item_id, "approve")
    store.vote(SPACE, REX, item_id, "approve")
    store.vote(SPACE, LEAD, item_id, "approve")
    store.vote(SPACE, Actor(id="user", role=Role.USER), item_id, "approve")
    assert store.votes(SPACE, item_id)["approve"] == 4
    with pytest.raises(BoardError, match="unknown vote choice"):
        store.vote(SPACE, NIA, item_id, "maybe")
    with pytest.raises(BoardError, match="settled"):
        store.assign(SPACE, LEAD, item_id, "nia")
        store.transition(SPACE, NIA, item_id, "in_progress")
        store.transition(SPACE, NIA, item_id, "review")
        store.transition(SPACE, LEAD, item_id, "done")
        store.vote(SPACE, NIA, item_id, "approve")


def test_votes_do_not_change_state_and_survive_rebuild(store):
    item_id = _open_item(store)
    store.transition(SPACE, LEAD, item_id, "in_progress")
    store.vote(SPACE, NIA, item_id, "approve")
    item = store.get_item(SPACE, item_id)
    assert item["state"] == "in_progress"  # opinion never transitions
    assert store.verify_chain(SPACE) > 0
    store.rebuild(SPACE)
    assert store.votes(SPACE, item_id)["approve"] == 1


def test_votes_and_bids_wake_the_lead_but_not_the_voter(store):
    item_id = _open_item(store)
    store.transition(SPACE, LEAD, item_id, "in_progress")
    store.vote(SPACE, NIA, item_id, "approve", note="yes")
    subs_lead = store.subscribed_events(SPACE, "lead-1")
    assert any(e["kind"] == "item_voted" for e in subs_lead)
    # the voter's own verbs never wake the voter
    assert not any(e["kind"] == "item_voted" for e in store.feed_for(SPACE, "nia"))


# --------------------------------------------------------------- tool layer


def test_tool_surface_bid_vote_votes_list_bids():
    from coworker.teams.tools import board_tools

    store = TeamStore(":memory:")
    try:
        lead_tools = {t.__name__: t for t in board_tools(store, space=SPACE, actor=LEAD)}
        worker_tools = {
            t.__name__: t for t in board_tools(store, space=SPACE, actor=NIA)
        }
        reviewer_tools = {
            t.__name__: t for t in board_tools(store, space=SPACE, actor=REX)
        }
        assert {"bid", "vote", "votes"} <= set(worker_tools)
        assert {"vote", "votes"} <= set(reviewer_tools)
        assert "list_bids" not in reviewer_tools  # bids are the lead's decision input
        assert {"vote", "votes", "list_bids"} <= set(lead_tools)
        assert "bid" not in lead_tools and "bid" not in reviewer_tools

        item_id = _open_item(store)
        assert worker_tools["bid"](item=item_id, note="fit", estimate="1h")["id"]
        bids = lead_tools["list_bids"](item=item_id)
        assert [b["actor"] for b in bids["bids"]] == ["nia"]
        assert worker_tools["vote"](item=item_id, choice="approve")["approve"] == 1
        assert lead_tools["votes"](item=item_id)["approve"] == 1
        # a reviewer can vote but never bid
        assert reviewer_tools["vote"](item=item_id, choice="reject")["reject"] == 1
        assert "error" in (reviewer_tools.get("bid") or {}) or "bid" not in reviewer_tools
    finally:
        store.close()


# --------------------------------------------------------------- REST surface


def test_rest_bid_and_vote_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app
    from coworker.server.manager import SessionManager

    m = SessionManager(data_dir=tmp_path / "data")
    client = TestClient(create_app(m))
    try:
        space = "proj"
        lead_token = m.board_tokens.mint("lead-1", "lead")
        worker_token = m.board_tokens.mint("nia", "worker")
        item = m.team_store.create_item(
            space, Actor(id="lead-1", role=Role.LEAD), title="T", criteria="c"
        )
        lead_auth = {"Authorization": f"Bearer {lead_token}"}
        worker_auth = {"Authorization": f"Bearer {worker_token}"}

        bid = client.post(
            "/v1/board/items/bid",
            headers=worker_auth,
            json={"space": space, "id": item["id"], "note": "fit", "estimate": "1h"},
        )
        assert bid.status_code == 200, bid.text
        bids = client.get(
            "/v1/board/items/bids",
            params={"space": space, "id": item["id"]},
            headers=lead_auth,
        )
        assert bids.status_code == 200
        assert [b["actor"] for b in bids.json()["bids"]] == ["nia"]

        vote = client.post(
            "/v1/board/items/vote",
            headers=worker_auth,
            json={"space": space, "id": item["id"], "choice": "approve", "note": "ok"},
        )
        assert vote.status_code == 200, vote.text
        votes = client.get(
            "/v1/board/items/votes",
            params={"space": space, "id": item["id"]},
            headers=lead_auth,
        )
        assert votes.status_code == 200
        assert votes.json()["approve"] == 1

        # a worker cannot bid on an assigned item (structured 400, not a 500)
        m.team_store.assign(space, Actor(id="lead-1", role=Role.LEAD), item["id"], "webb")
        late = client.post(
            "/v1/board/items/bid",
            headers=worker_auth,
            json={"space": space, "id": item["id"], "note": "late"},
        )
        assert late.status_code == 400
        assert "already assigned" in late.json()["error"]
    finally:
        client.close()
