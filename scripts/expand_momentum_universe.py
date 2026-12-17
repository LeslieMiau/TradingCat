#!/usr/bin/env python3
"""Append the momentum research basket to a chosen JSON instrument catalog."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tradingcat.adapters.market import sample_instruments
from tradingcat.domain.models import AssetClass, Instrument, Market
from tradingcat.repositories.market_data import InstrumentCatalogRepository
from tradingcat.services.market_data import MOMENTUM_EXPANSION_TAG


def expansion_instruments() -> list[Instrument]:
    entries = [
        (Market.US, "AAPL", "Apple", 1),
        (Market.US, "MSFT", "Microsoft", 1),
        (Market.US, "AMZN", "Amazon", 1),
        (Market.US, "GOOGL", "Alphabet Class A", 1),
        (Market.US, "NVDA", "NVIDIA", 1),
        (Market.US, "JPM", "JPMorgan Chase", 1),
        (Market.US, "BAC", "Bank of America", 1),
        (Market.US, "JNJ", "Johnson & Johnson", 1),
        (Market.US, "PG", "Procter & Gamble", 1),
        (Market.US, "KO", "Coca-Cola", 1),
        (Market.US, "XOM", "Exxon Mobil", 1),
        (Market.US, "CVX", "Chevron", 1),
        (Market.US, "CAT", "Caterpillar", 1),
        (Market.US, "HD", "Home Depot", 1),
        (Market.US, "WMT", "Walmart", 1),
        (Market.CN, "600036", "招商银行", 100),
        (Market.CN, "601318", "中国平安", 100),
        (Market.CN, "000333", "美的集团", 100),
        (Market.CN, "000651", "格力电器", 100),
        (Market.CN, "600900", "长江电力", 100),
        (Market.HK, "0005", "汇丰控股", 400),
        (Market.HK, "1299", "友邦保险", 200),
        (Market.HK, "0939", "建设银行", 1000),
        (Market.HK, "0388", "香港交易所", 100),
        (Market.HK, "0941", "中国移动", 500),
    ]
    currency = {Market.US: "USD", Market.CN: "CNY", Market.HK: "HKD"}
    return [
        Instrument(
            symbol=symbol, market=market, asset_class=AssetClass.STOCK, name=name,
            currency=currency[market], lot_size=lot_size, liquidity_bucket="medium",
            tags=[MOMENTUM_EXPANSION_TAG],
        )
        for market, symbol, name, lot_size in entries
    ]


def expand_momentum_universe(data_dir: Path) -> dict[str, object]:
    repository = InstrumentCatalogRepository(data_dir)
    catalog = repository.load()
    if not catalog:
        # JsonStore returns its empty default on decoding errors. Avoid
        # overwriting a damaged catalog with a fresh bootstrap universe.
        path = data_dir / "instruments.json"
        if path.exists() and json.loads(path.read_text(encoding="utf-8")) != []:
            raise ValueError(f"Invalid instrument catalog: {path}")
        catalog = {f"{item.market.value}:{item.symbol}": item for item in sample_instruments()}
    added = []
    for item in expansion_instruments():
        key = f"{item.market.value}:{item.symbol}"
        if key not in catalog:
            catalog[key] = item
            added.append(key)
    if added:
        repository.save(catalog)
    return {"instrument_count": len(catalog), "added_count": len(added), "added": added}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True, help="Directory containing instruments.json")
    args = parser.parse_args()
    print(json.dumps(expand_momentum_universe(args.data_dir), ensure_ascii=False))


if __name__ == "__main__":
    main()
