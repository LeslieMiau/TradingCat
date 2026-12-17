from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock

import pytest

from tradingcat.domain.models import Bar, Instrument, Market, OrderSide
from tradingcat.repositories.market_data import HistoricalMarketDataRepository, InstrumentCatalogRepository
from tradingcat.services.market_data import MarketDataService
from tradingcat.strategies.simple import EquityMomentumStrategy


DAY = date(2026, 12, 11)


def _history(instrument, step=1, *, end=DAY, quality="real"):
    bars = []
    for offset in range(130, -1, -1):
        day = end - timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        price = 500 - step * offset
        bars.append(Bar(
            instrument=instrument, timestamp=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
            open=price, close=price, high=price, low=price, volume=1_000_000, quality=quality,
        ))
    return bars


@pytest.mark.parametrize("case", ["blackout", "declining", "empty", "suspended", "stale", "partial"])
def test_no_default_stock_when_no_eligible_signal(case):
    market = Mock(spec=MarketDataService)
    stock = Instrument(symbol="TEST", market=Market.US, suspended=case == "suspended")
    market.research_universe.return_value = [stock]
    bars = _history(stock, step=-1 if case == "declining" else 1, end=DAY - timedelta(days=20 if case == "stale" else 0))
    if case == "partial":
        bars = bars[-69:] + [bars[-1]]
    market.ensure_history.side_effect = lambda symbols, *args, **kw: {s: bars for s in symbols if case != "empty"}
    assert EquityMomentumStrategy(market).generate_signals(date(2026, 10, 2) if case == "blackout" else DAY) == []
    if case == "blackout":
        market.ensure_history.assert_not_called()


def test_momentum_ignores_synthetic_winners_and_exposes_research_exits():
    feed = Mock(spec=MarketDataService)
    first, second = [Instrument(symbol=s, market=Market.US) for s in ("REAL", "DEMO")]
    feed.research_universe.return_value = [first, second]
    feed.ensure_history.return_value = {
        "REAL": _history(first) + _history(first, -1, end=DAY + timedelta(days=3))[-1:],
        "DEMO": _history(second, 2, quality="synthetic"),
    }
    (signal,) = EquityMomentumStrategy(feed).generate_signals(DAY)
    assert signal.instrument == first
    assert signal.side == OrderSide.BUY and signal.target_weight == 0.08
    assert signal.metadata["current_price"] == 500
    assert signal.metadata["exit_policy"]["execution_mode"] == "research_only"
    assert signal.metadata["exit_policy"] == EquityMomentumStrategy.exit_policy.metadata()


def test_local_missing_symbol_does_not_receive_synthetic_prices(tmp_path):
    adapter = Mock()
    service = MarketDataService(adapter, InstrumentCatalogRepository(tmp_path), HistoricalMarketDataRepository(tmp_path))
    with service.local_history_only():
        assert service.ensure_history(["SPY"], DAY - timedelta(days=420), DAY, min_sessions=260) == {}
    adapter.fetch_bars.assert_not_called()


def test_cached_diagnostic_data_cannot_turn_into_a_real_momentum_signal(tmp_path):
    adapter = Mock()
    repository = HistoricalMarketDataRepository(tmp_path)
    catalog = InstrumentCatalogRepository(tmp_path)
    stock = Instrument(symbol="TEST", market=Market.US)
    catalog.save({"US:TEST": stock})
    repository.save_bars(stock, _history(stock, quality="synthetic"))
    service = MarketDataService(adapter, catalog, repository)
    with service.local_history_only():
        assert EquityMomentumStrategy(service).generate_signals(DAY) == []
    adapter.fetch_bars.assert_not_called()
    adapter.fetch_bars.return_value = []
    adapter.fetch_corporate_actions.return_value = []
    assert EquityMomentumStrategy(service).generate_signals(DAY) == []
    adapter.fetch_bars.assert_called_once()


def test_minimum_sessions_must_be_nonnegative(tmp_path):
    service = MarketDataService(Mock(), InstrumentCatalogRepository(tmp_path), HistoricalMarketDataRepository(tmp_path))
    with pytest.raises(ValueError, match="min_sessions"):
        service.ensure_history(["SPY"], DAY - timedelta(days=420), DAY, min_sessions=-1)
