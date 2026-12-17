from datetime import date, datetime, timedelta

import pytest

from tradingcat.backtest.momentum import MomentumBar, replay_momentum
from tradingcat.domain.models import AssetClass, Instrument, Market


D0, D1, D2, D3, D4 = [date(2026, 3, 2) + timedelta(days=i) for i in range(5)]
US = Instrument(symbol="US1", market=Market.US)
CN = Instrument(symbol="CN1", market=Market.CN, currency="CNY")
ETF = Instrument(symbol="ETF", market=Market.US, asset_class=AssetClass.ETF)


def _bar(day, price, close=None, *, multiplier=1, split=1, dividend=0, locked=False):
    close = price if close is None else close
    return MomentumBar(
        timestamp=datetime.combine(day, datetime.min.time()), open=price * multiplier,
        close=close * multiplier, raw_open=price, raw_close=close, volume=1000,
        raw_high=price if locked else max(price, close) + 1,
        raw_low=price if locked else min(price, close) - 1, split=split, dividend=dividend,
    )


def _replay(bars, targets, cost=0.0, **kwargs):
    return replay_momentum(
        calendar=[D0, D1, D2, D3, D4], start=D1, instruments={i.symbol: i for i in [US, CN, ETF]},
        history=bars, schedules={"test": {day: (weights, "test") for day, weights in targets.items()}},
        fx=lambda _, day: 1, costs={symbol: cost for symbol in bars}, capital=10_000, **kwargs,
    )


def test_exit_survives_rebalance_suspension_and_locked_limit():
    result = _replay(
        {"CN1": {D1: _bar(D1, 100, 92), D3: _bar(D3, 83, locked=True), D4: _bar(D4, 80)}},
        {D0: {"CN1": 0.08}, D1: {"CN1": 0.08}, D3: {"CN1": 0.08}}, cost=0.001,
    )
    trade, = result.trades
    assert (trade["trigger"], trade["exit"], trade["reason"]) == (D1, D4, "stop_loss")
    assert trade["pnl"] == pytest.approx(-161.44)
    assert result.skipped[0]["reason"] == "locked_limit"
    assert result.daily[D4] == pytest.approx(9838.56)
    assert not result.active


def test_trailing_exit_keeps_peak_after_partial_rebalance_and_exits_at_next_open():
    result = _replay(
        {"US1": {D1: _bar(D1, 100, 120), D2: _bar(D2, 119, 110), D3: _bar(D3, 106)}},
        {D0: {"US1": 0.08}, D1: {"US1": 0.08}, D2: {"US1": 0.08}},
    )
    trade, = result.trades
    assert (trade["trigger"], trade["exit"], trade["reason"]) == (D2, D3, "trailing_take_profit")
    assert [fill["shares"] for fill in result.fills] == [8, -2, -6]
    assert trade["pnl"] == 74


def test_switch_from_us_waits_until_asia_reopens_after_sale():
    result = _replay(
        {"US1": {D1: _bar(D1, 100), D2: _bar(D2, 101)},
         "CN1": {D2: _bar(D2, 10), D3: _bar(D3, 11)}},
        {D0: {"US1": 0.08}, D1: {"CN1": 0.08}},
    )
    assert [(f["symbol"], f["date"]) for f in result.fills] == [("US1", D1), ("US1", D2), ("CN1", D3)]
    assert result.active["CN1"]["entry_price"] == 11


def test_split_and_dividend_adjust_shares_and_income_without_false_stop():
    result = _replay(
        {"US1": {D1: _bar(D1, 100), D2: _bar(D2, 49, dividend=2, split=2, multiplier=100/49),
                 D3: _bar(D3, 50, multiplier=100/49)}},
        {D0: {"US1": 0.08}, D2: {}},
    )
    trade, = result.trades
    assert (trade["income"], trade["pnl"], trade["reason"]) == (16, 16, "rebalance")
    assert result.daily[D2] == 10_000 and result.daily[D3] == 10_016


def test_only_stocks_use_exit_policy_and_open_positions_are_marked_to_market():
    result = _replay({"ETF": {D1: _bar(D1, 100, 85), D2: _bar(D2, 85, 90)}}, {D0: {"ETF": 0.18}})
    assert not result.trades and len(result.fills) == 1
    assert result.floating == -180 and result.daily[D2] == 9820


def test_no_exit_fill_without_a_future_open():
    result = _replay({"US1": {D1: _bar(D1, 100, 80)}}, {D0: {"US1": 0.08}})
    assert not result.trades and result.floating == -160


@pytest.mark.parametrize("weights", [{"US1": -0.05}, {"US1": 1.5}, {"CN1": 0.05, "US1": 0.05}])
def test_invalid_position_targets_are_rejected(weights):
    with pytest.raises(ValueError):
        _replay({}, {D0: weights})
