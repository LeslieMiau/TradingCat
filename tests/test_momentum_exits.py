import json
from dataclasses import FrozenInstanceError

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tradingcat.api.schemas import MomentumExitReviewPayload
from tradingcat.routes.research import router
from tradingcat.strategies.exits import MomentumExitPolicy, MomentumExitTracker


def test_stop_loss_includes_boundary_and_takes_precedence_after_gap():
    policy = MomentumExitPolicy()
    assert policy.evaluate(100, 92.01, 100) is None
    assert policy.evaluate(100, 92, 100) == "stop_loss"
    assert policy.evaluate(100, 89, 130) == "stop_loss"


def test_trailing_take_profit_arms_at_threshold_and_tracks_later_highs():
    policy = MomentumExitPolicy()
    assert policy.evaluate(100, 100, 114.99) is None
    assert policy.evaluate(100, 115, 110) is None
    assert policy.evaluate(100, 105.81, 115) is None
    assert policy.evaluate(100, 105.80, 115) == "trailing_take_profit"
    assert policy.evaluate(100, 110.40, 120) == "trailing_take_profit"
    assert policy.evaluate(50, 55.20, 60) == "trailing_take_profit"


def test_fixed_take_profit_uses_close_and_custom_thresholds():
    policy = MomentumExitPolicy(stop_loss=0.05, take_profit=0.20, trailing_drawdown=None)
    assert policy.evaluate(10, 11.99, 12) is None
    assert policy.evaluate(10, 12, 12) == "take_profit"
    assert policy.evaluate(10, 9.50, 10) == "stop_loss"


@pytest.mark.parametrize("field", ["entry", "close", "peak_close"])
@pytest.mark.parametrize("invalid", [0, -1, float("nan"), float("inf"), None, "10", True])
def test_invalid_price_cannot_trigger_exit(field, invalid):
    prices = {"entry": 100, "close": 80, "peak_close": 125}
    prices[field] = invalid
    with pytest.raises(ValueError, match=field):
        MomentumExitPolicy().evaluate(**prices)


@pytest.mark.parametrize("field", ["stop_loss", "take_profit", "trailing_drawdown"])
@pytest.mark.parametrize("invalid", [0, -0.01, float("nan"), float("inf"), True])
def test_invalid_exit_parameters(field, invalid):
    with pytest.raises(ValueError, match=field):
        MomentumExitPolicy(**{field: invalid})


@pytest.mark.parametrize("field", ["stop_loss", "trailing_drawdown"])
def test_drawdowns_cannot_require_a_nonpositive_price(field):
    with pytest.raises(ValueError, match=field):
        MomentumExitPolicy(**{field: 1})


def test_metadata_records_research_timing_and_immutable_parameters():
    policy = MomentumExitPolicy()
    with pytest.raises(FrozenInstanceError):
        policy.take_profit = 0.99
    assert json.loads(json.dumps(policy.metadata(), allow_nan=False)) == {
        "stop_loss": 0.08,
        "take_profit": 0.15,
        "trailing_drawdown": 0.08,
        "reference": "initial_entry",
        "evaluation": "daily_close",
        "execution": "next_tradable_open",
        "execution_mode": "research_only",
    }


def test_tracker_preserves_first_hit_and_resets_for_a_new_position():
    policy = MomentumExitPolicy()
    tracker = MomentumExitTracker(100, policy)
    assert tracker.observe(95) is None
    assert tracker.peak_close == 95
    assert tracker.observe(92) == "stop_loss"
    assert tracker.observe(150) == "stop_loss"
    assert tracker.peak_close == 95
    assert MomentumExitTracker(100, policy).observe(150) is None


def test_tracker_rejects_invalid_prices_without_corrupting_a_pending_position():
    with pytest.raises(ValueError, match="entry"):
        MomentumExitTracker(0, MomentumExitPolicy())
    tracker = MomentumExitTracker(100, MomentumExitPolicy(trailing_drawdown=None))
    assert tracker.observe(110) is None
    with pytest.raises(ValueError, match="close"):
        tracker.observe(float("inf"))
    assert tracker.peak_close == 110
    assert tracker.observe(115) == "take_profit"


@pytest.fixture(scope="module")
def research_client():
    api = FastAPI()
    api.include_router(router)
    with TestClient(api) as client:
        yield client


def test_research_review_stops_at_first_trigger_without_application_state(research_client):
    response = research_client.post("/research/momentum/exit-review", json={
        "entry": 100, "closes": [105, 115, 120, 110.4, 128, 88],
    })
    assert response.status_code == 200
    assert response.json() == {
        **MomentumExitPolicy().metadata(),
        "entry": 100,
        "peak_close": 120,
        "trigger_day": 4,
        "trigger_close": 110.4,
        "reason": "trailing_take_profit",
    }


def test_research_review_distinguishes_armed_from_triggered(research_client):
    review = research_client.post("/research/momentum/exit-review", json={"entry": 100, "closes": [115]}).json()
    assert review["peak_close"] == 115
    assert review["trigger_day"] is review["trigger_close"] is review["reason"] is None


@pytest.mark.parametrize("payload", [
    {"entry": 0, "closes": [100]},
    {"entry": 100, "closes": []},
    {"entry": 100, "closes": [90, -1]},
    {"entry": 100, "closes": [True]},
    {"entry": 100, "closes": [90], "side": "sell"},
])
def test_research_review_rejects_invalid_series_and_order_fields(research_client, payload):
    assert research_client.post("/research/momentum/exit-review", json=payload).status_code == 422


def test_research_review_rejects_nonfinite_values():
    with pytest.raises(ValueError):
        MomentumExitReviewPayload(entry=100, closes=[float("inf")])
