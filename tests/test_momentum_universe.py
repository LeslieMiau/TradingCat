import json

import pytest

from scripts.expand_momentum_universe import expand_momentum_universe
from tradingcat.adapters.market import StaticMarketDataAdapter
from tradingcat.config import AppConfig
from tradingcat.domain.models import Instrument, Market
from tradingcat.repositories.market_data import HistoricalMarketDataRepository, InstrumentCatalogRepository
from tradingcat.services.market_awareness import MarketAwarenessService
from tradingcat.services.market_data import MOMENTUM_EXPANSION_TAG, MarketDataService


def _service(path):
    return MarketDataService(
        adapter=StaticMarketDataAdapter(),
        instruments=InstrumentCatalogRepository(path),
        history=HistoricalMarketDataRepository(path),
    )


def test_expansion_preserves_all_existing_stocks_and_etfs(tmp_path):
    service = _service(tmp_path)
    original = service.research_universe()
    result = expand_momentum_universe(tmp_path)
    assert result["added_count"] == 25
    assert result["instrument_count"] == 39
    assert all(item in service.research_universe() for item in original)
    stocks = service.research_universe(asset_classes=["stock"])
    assert len(stocks) == 30
    assert len(service.research_universe(asset_classes=["etf"])) == 9
    added = [item for item in stocks if MOMENTUM_EXPANSION_TAG in item.tags]
    assert len(added) == 25
    assert all(item.avg_daily_dollar_volume_m is None for item in added)
    assert {item.symbol: item.lot_size for item in added if item.market == Market.HK} == {
        "0005": 400, "1299": 200, "0939": 1000, "0388": 100, "0941": 500,
    }
    assert sum(item.currency == "USD" and item.lot_size == 1 for item in added) == 15
    assert sum(item.currency == "CNY" and item.lot_size == 100 for item in added) == 5
    breadth = MarketAwarenessService(AppConfig(data_dir=tmp_path), service).breadth_universe(Market.HK)
    assert breadth["source"] == "persisted_catalog"
    assert set(breadth["symbols"]) == {"0700", "9988", "0005", "1299", "0939", "0388", "0941"}


def test_expansion_preserves_custom_selection_and_exclusions_and_is_idempotent(tmp_path):
    service = _service(tmp_path)
    overrides = [
        Instrument(symbol="AAPL", market=Market.US, enabled=False, tags=["mine"]),
        Instrument(symbol="NVDA", market=Market.US, tradable=False),
        Instrument(symbol="BAC", market=Market.US, liquidity_bucket="low"),
        Instrument(symbol="MSFT", market=Market.US, name="Custom MSFT"),
        Instrument(symbol="CUSTOM", market=Market.US),
    ]
    service.upsert_instruments(overrides)
    assert expand_momentum_universe(tmp_path)["added_count"] == 21
    repo = InstrumentCatalogRepository(tmp_path)
    first_version = repo.version_token()
    assert expand_momentum_universe(tmp_path)["added_count"] == 0
    assert repo.version_token() == first_version
    reloaded = _service(tmp_path)
    assert all(reloaded.get_instrument(item.symbol) == item for item in overrides)
    symbols = {item.symbol for item in reloaded.research_universe(asset_classes=["stock"])}
    assert {"MSFT", "CUSTOM", "KO", "0388", "000333"} <= symbols
    assert not {"AAPL", "NVDA", "BAC", "0700", "300308"} & symbols
    assert len(reloaded.research_universe(asset_classes=["etf"])) == 9
    breadth = MarketAwarenessService(AppConfig(data_dir=tmp_path), reloaded).breadth_universe(Market.US)
    assert {"MSFT", "CUSTOM", "KO"} <= set(breadth["symbols"])
    assert "SPY" not in breadth["symbols"]


def test_empty_directory_bootstraps_before_expansion(tmp_path):
    expand_momentum_universe(tmp_path)
    assert len(_service(tmp_path).research_universe()) == 39


def test_expansion_does_not_replace_malformed_catalog(tmp_path):
    path = tmp_path / "instruments.json"
    path.write_text("[{", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        expand_momentum_universe(tmp_path)
    assert path.read_text(encoding="utf-8") == "[{"
