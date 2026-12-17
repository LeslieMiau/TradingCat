from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock

from tradingcat.adapters.market import StaticMarketDataAdapter
from tradingcat.domain.models import AssetClass, Bar, Instrument, Market
from tradingcat.services.market_calendar import StaticHolidayCalendar
from tradingcat.services.market_data import MarketDataService
from tradingcat.strategies.simple import EtfRotationStrategy


AS_OF = date(2026, 12, 25)  # Exchange holiday, so the last close is Dec 24.
START = AS_OF - timedelta(days=420)


def _etf(symbol: str) -> Instrument:
    return Instrument(symbol=symbol, market=Market.US, asset_class=AssetClass.ETF)


def _sessions(instrument: Instrument, step: float) -> list[Bar]:
    bars = []
    for offset in range(421):
        day = START + timedelta(days=offset)
        if day.weekday() >= 5 or StaticHolidayCalendar.is_holiday(instrument.market, day):
            continue
        price = 100 + len(bars) * step
        bars.append(
            Bar(
                instrument=instrument,
                timestamp=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
                open=price,
                high=price,
                low=price,
                close=price,
                volume=1_000_000,
            )
        )
    return bars


def test_rotation_ranks_weekday_history_across_exchange_closures():
    market = Mock(spec=MarketDataService)
    etfs = [_etf(symbol) for symbol in ("IVV", "GLD", "TLT", "VTI")]
    market.research_universe.return_value = etfs
    history = {etf.symbol: _sessions(etf, step) for etf, step in zip(etfs, (0.1, 0.2, -0.1, 0.3), strict=True)}

    def load(symbols, start, end, *, min_sessions):
        assert min_sessions == 260
        return {s: [b for b in history[s] if start <= b.timestamp.date() <= end] for s in symbols}

    market.ensure_history.side_effect = load
    signals = EtfRotationStrategy(market).generate_signals(AS_OF)

    market.ensure_history.assert_called_once_with(list(history), START, AS_OF, min_sessions=260)
    assert [(s.instrument.symbol, s.target_weight) for s in signals] == [("VTI", 0.18), ("GLD", 0.15), ("IVV", 0.12)]
    assert all(s.metadata["signal_source"] == "historical_momentum_rotation" for s in signals)
    prices = history["VTI"]
    assert prices[-1].timestamp.date() == date(2026, 12, 24)
    assert signals[0].metadata["indicator_snapshot"]["momentum_252d"] == round(prices[-1].close / prices[-253].close - 1, 4)


def test_rotation_requires_260_valid_sessions_in_window_even_if_adapter_returns_extra_bars():
    market = Mock(spec=MarketDataService)
    etf = _etf("IVV")
    market.research_universe.return_value = [etf]
    bars = _sessions(etf, 0.1)
    future = bars[-1].model_copy(update={"timestamp": datetime(2026, 12, 28, tzinfo=UTC), "close": 9999.0})
    invalid = bars[-260].model_copy(update={"close": float("nan")})
    stale = bars[0].model_copy(update={"timestamp": bars[0].timestamp - timedelta(days=1)})
    market.ensure_history.return_value = {"IVV": [future, stale, invalid, *bars[-259:], bars[-1]]}
    strategy = EtfRotationStrategy(market)
    signals = strategy.generate_signals(AS_OF)
    assert signals == []  # Never replace the user's catalog with a hard-coded basket.

    market.ensure_history.return_value = {"IVV": [future, *bars[-260:]]}
    (signal,) = strategy.generate_signals(AS_OF)
    assert signal.instrument.symbol == "IVV"
    assert signal.metadata["current_price"] == round(bars[-1].close, 4)


def test_static_adapter_supplies_daily_bars_for_rotation_but_samples_long_research_periods():
    adapter = StaticMarketDataAdapter()
    instrument = _etf("IVV")
    assert len(adapter.fetch_bars(instrument, START, AS_OF)) >= 260
    assert len(adapter.fetch_bars(instrument, date(2025, 1, 1), AS_OF)) == 24


def test_online_rotation_refills_cache_that_has_only_240_sessions(tmp_path):
    from tradingcat.repositories.market_data import HistoricalMarketDataRepository, InstrumentCatalogRepository

    adapter = Mock()
    catalog = InstrumentCatalogRepository(tmp_path)
    history = HistoricalMarketDataRepository(tmp_path)
    ivv = _etf("IVV")
    catalog.save({"US:IVV": ivv})
    bars = _sessions(ivv, step=0.1)
    history.save_bars(ivv, bars[-240:])
    adapter.fetch_bars.return_value = bars
    adapter.fetch_corporate_actions.return_value = []
    service = MarketDataService(adapter, catalog, history)
    with service.local_history_only():
        assert EtfRotationStrategy(service).generate_signals(AS_OF) == []
    adapter.fetch_bars.assert_not_called()
    assert EtfRotationStrategy(service).generate_signals(AS_OF)[0].instrument.symbol == "IVV"
    assert EtfRotationStrategy(service).generate_signals(AS_OF)[0].instrument.symbol == "IVV"
    adapter.fetch_bars.assert_called_once_with(ivv, START, AS_OF)
