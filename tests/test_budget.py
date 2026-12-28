"""Budget guard (budget.py) — store accumulation, ceiling checks, engine stop."""

from pathlib import Path


from coworker.budget import BudgetGuard, BudgetStore
from coworker.engine import TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers.base import ProviderClient, TokenUsage, AssistantTurn
from coworker.tools.registry import ToolRegistry


class ScriptedProvider(ProviderClient):
    """Scripted chat provider reporting fixed token usage per call (inherits the
    base stream default: complete() → one final chunk)."""

    def __init__(self, turns):
        self._turns = list(turns)
        self.calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        return self._turns.pop(0)

    def capabilities(self, model):
        from coworker.providers.base import ModelCapabilities

        return ModelCapabilities()


def make_guard(tmp_path: Path, **limits) -> tuple[BudgetGuard, BudgetStore]:
    store = BudgetStore(tmp_path / "budget.json")
    return (
        BudgetGuard(store, session_id="s1", **limits),
        store,
    )


def test_store_accumulates(tmp_path):
    store = BudgetStore(tmp_path / "budget.json")
    store.record(session_id="s1", task_id="t1", tokens=100)
    store.record(session_id="s1", task_id="t1", tokens=50)
    store.record(session_id="s2", task_id=None, tokens=10)
    assert store.session_total("s1") == 150
    assert store.task_total("t1") == 150
    assert store.day_total() == 160
    assert store.session_total("s2") == 10


def test_store_records_by_model_history_and_session_totals(tmp_path):
    from coworker.budget import _today

    store = BudgetStore(tmp_path / "budget.json")
    store.record(session_id="s1", task_id=None, tokens=100, model="gpt-5.5")
    store.record(session_id="s2", task_id=None, tokens=50, model="claude-opus-4-8")
    store.record(session_id="s1", task_id=None, tokens=25, model="gpt-5.5")
    assert store.model_totals() == {"gpt-5.5": 125, "claude-opus-4-8": 50}
    assert store.session_totals() == {"s1": 125, "s2": 50}
    assert store.daily_history() == {_today(): 175}


def test_zero_and_negative_tokens_not_recorded(tmp_path):
    store = BudgetStore(tmp_path / "budget.json")
    store.record(session_id="s1", task_id=None, tokens=0)
    store.record(session_id="s1", task_id=None, tokens=-5)
    assert store.session_total("s1") == 0


def test_task_ceiling(tmp_path):
    guard, _ = make_guard(tmp_path, task_id="t1", task_limit=100)
    assert guard.check() is None
    guard.record(100)
    reason = guard.check()
    assert reason and "Task token budget" in reason


def test_session_ceiling(tmp_path):
    guard, _ = make_guard(tmp_path, session_limit=200)
    guard.record(200)
    reason = guard.check()
    assert reason and "Session token budget" in reason


def test_daily_ceiling(tmp_path):
    guard, _ = make_guard(tmp_path, daily_limit=300)
    guard.record(300)
    reason = guard.check()
    assert reason and "Daily token budget" in reason


def test_under_limit_returns_none(tmp_path):
    guard, _ = make_guard(
        tmp_path, task_id="t1", task_limit=1000, session_limit=1000, daily_limit=1000
    )
    guard.record(100)
    assert guard.check() is None


def test_broken_store_never_raises(tmp_path):
    guard, _ = make_guard(tmp_path)
    guard.store.path.write_text("NOT JSON", encoding="utf-8")
    guard.record(50)  # must not raise
    assert guard.check() is None  # corrupt file degrades to empty totals


# -- engine integration ----------------------------------------------------------


def _collect(engine, user_input):
    import asyncio

    async def _run():
        return [ev async for ev in engine.run(user_input)]

    return asyncio.run(_run())


def test_engine_stops_when_budget_exhausted(tmp_path):
    """Run 1 completes normally (100 tokens recorded, budget check passes because
    it's at the top of iteration 1 with 0 accrued). Run 2: the budget check at the
    top of the loop fires (100 ≥ 50) — TURN_END budget_exhausted, and the provider
    is never called for the second run."""
    provider = ScriptedProvider(
        [
            AssistantTurn(text="first", finish_reason="stop", usage=TokenUsage(input=60, output=40)),
            AssistantTurn(text="should never run", finish_reason="stop", usage=TokenUsage(input=60, output=40)),
        ]
    )
    registry = ToolRegistry()
    permissions = PermissionEngine(workspace_root=tmp_path)
    engine = TurnEngine(
        provider=provider,
        registry=registry,
        permissions=permissions,
        model="gpt-test",
        max_iterations=10,
    )
    engine.budget = BudgetGuard(
        BudgetStore(tmp_path / "budget.json"), session_id="s", session_limit=50
    )

    # Run 1: completes normally — the budget check at the top of iteration 1 sees
    # 0 accrued (recording happens after the model call).
    events1 = _collect(engine, "go")
    assert [e.type.name for e in events1][-1] == "TURN_END"
    assert provider.calls == 1

    # Run 2 (same session id): the guard trips before the model call.
    events2 = _collect(engine, "go again")
    end = next(e for e in events2 if e.type.name == "TURN_END")
    assert end.data["status"] == "budget_exhausted"
    assert provider.calls == 1  # never called for run 2


# -- interactive sessions: guard wiring, settings payload, budget endpoint -------


def _configure(tmp_path, monkeypatch, toml: str = ""):
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    if toml:
        (state / "config.toml").write_text(toml, encoding="utf-8")
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    from coworker.server.manager import SessionManager

    return SessionManager(data_dir=tmp_path / "data")


def test_interactive_engine_gets_a_budget_guard_when_configured(tmp_path, monkeypatch):
    mgr = _configure(
        tmp_path,
        monkeypatch,
        "session_token_budget = 500\ndaily_token_budget = 5000\n",
    )
    engine = mgr.get_engine("budget-sess", agent="cowork", workspace=str(tmp_path))
    assert engine is not None
    guard = engine.budget
    assert isinstance(guard, BudgetGuard)
    assert guard.session_id == "budget-sess"
    assert guard.session_limit == 500 and guard.daily_limit == 5000
    # cached engine path keeps a single guard (idempotent attach)
    again = mgr.get_engine("budget-sess", agent="cowork", workspace=str(tmp_path))
    assert again is engine and again.budget is guard


def test_interactive_engine_has_no_guard_by_default(tmp_path, monkeypatch):
    mgr = _configure(tmp_path, monkeypatch)  # config.toml has no budgets
    engine = mgr.get_engine("plain-sess", agent="cowork", workspace=str(tmp_path))
    assert engine is not None
    assert engine.budget is None


def test_daily_only_budget_sets_only_the_daily_limit(tmp_path, monkeypatch):
    mgr = _configure(tmp_path, monkeypatch, "daily_token_budget = 9000\n")
    engine = mgr.get_engine("daily-sess", agent="cowork", workspace=str(tmp_path))
    assert engine is not None
    assert engine.budget is not None
    assert engine.budget.daily_limit == 9000 and engine.budget.session_limit is None


def test_settings_exposes_budget_ceilings(tmp_path, monkeypatch):
    mgr = _configure(
        tmp_path, monkeypatch, "session_token_budget = 700\ndaily_token_budget = 8000\n"
    )
    s = mgr.get_settings()
    assert s["session_token_budget"] == 700
    assert s["daily_token_budget"] == 8000


def test_settings_budget_ceilings_are_null_when_unset(tmp_path, monkeypatch):
    mgr = _configure(tmp_path, monkeypatch)
    s = mgr.get_settings()
    assert s["session_token_budget"] is None
    assert s["daily_token_budget"] is None


def test_session_budget_reports_store_usage(tmp_path, monkeypatch):
    mgr = _configure(tmp_path, monkeypatch)
    mgr.budget_store.record(session_id="s1", task_id=None, tokens=120)
    mgr.budget_store.record(session_id="s2", task_id=None, tokens=30)
    assert mgr.session_budget("s1") == {"session_used": 120, "daily_used": 150}
    assert mgr.session_budget("nope") == {"session_used": 0, "daily_used": 150}


def test_rest_session_budget_endpoint(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app

    mgr = _configure(tmp_path, monkeypatch)
    mgr.budget_store.record(session_id="s1", task_id=None, tokens=250)
    client = TestClient(create_app(mgr))
    try:
        r = client.get("/v1/sessions/s1/budget")
        assert r.status_code == 200, r.text
        assert r.json() == {"session_used": 250, "daily_used": 250}
    finally:
        client.close()


def test_budget_overview_and_usage_endpoint(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app

    mgr = _configure(
        tmp_path,
        monkeypatch,
        "session_token_budget = 700\ndaily_token_budget = 8000\n",
    )
    mgr.budget_store.record(session_id="s1", task_id=None, tokens=120, model="gpt-5.5")
    mgr.budget_store.record(session_id="s2", task_id=None, tokens=30, model="gpt-5.5")
    ov = mgr.budget_overview()
    assert ov["today"] == 150
    assert ov["sessions"] == {"s1": 120, "s2": 30}
    assert ov["by_model"] == {"gpt-5.5": 150}
    assert list(ov["daily"].values()) == [150]
    assert ov["session_token_budget"] == 700 and ov["daily_token_budget"] == 8000

    client = TestClient(create_app(mgr))
    try:
        r = client.get("/v1/usage/overview")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["today"] == 150
        assert body["by_model"]["gpt-5.5"] == 150
        assert body["sessions"]["s1"] == 120
    finally:
        client.close()
