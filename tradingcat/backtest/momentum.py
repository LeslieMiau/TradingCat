"""Daily, long-only ETF and single-stock research replay. No broker dependencies."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from tradingcat.domain.models import AssetClass, Instrument, Market
from tradingcat.strategies.exits import MomentumExitPolicy, MomentumExitTracker


@dataclass(frozen=True, slots=True)
class MomentumBar:
    """Adjusted open/close for signals. Raw prices for cash flows and valuation."""

    timestamp: datetime
    open: float
    close: float
    volume: float
    raw_open: float
    raw_close: float
    raw_high: float
    raw_low: float
    dividend: float = 0.0  # Per pre-split share.
    split: float = 1.0
    quality: str = "real"


@dataclass
class _Pending:
    signal: date
    weights: dict[str, float]
    source: str
    base: float
    remaining: set[str]


@dataclass
class MomentumResult:
    cap: float
    daily: dict[date, float]
    trades: list[dict[str, Any]]
    active: dict[str, dict[str, Any]]
    fills: list[dict[str, Any]]
    skipped: list[dict[str, Any]]
    fees: float
    floating: float


Schedules = dict[str, dict[date, tuple[dict[str, float], str]]]


def _validate_schedules(
    schedules: Schedules, instruments: dict[str, Instrument]
) -> tuple[dict[str, str], set[str]]:
    owners: dict[str, str] = {}
    stock_models = set()
    for model, schedule in schedules.items():
        for weights, _ in schedule.values():
            if any(not 0 < w <= 1 for w in weights.values()) or sum(weights.values()) > 1:
                raise ValueError("expected long-only target weights")
            for symbol in weights:
                if owners.setdefault(symbol, model) != model:
                    raise ValueError("schedules cannot share instruments")
                if instruments[symbol].asset_class == AssetClass.STOCK:
                    stock_models.add(model)
                elif instruments[symbol].asset_class != AssetClass.ETF:
                    raise ValueError("only stock and ETF positions are supported")
    for model in stock_models:
        for weights, _ in schedules[model].values():
            if len(weights) > 1 or any(instruments[s].asset_class != AssetClass.STOCK for s in weights):
                raise ValueError("the stock schedule can hold only one stock")
    if len(stock_models) > 1:
        raise ValueError("expected at most one stock schedule")
    return owners, stock_models


def replay_momentum(
    *,
    calendar: Iterable[date],
    start: date,
    instruments: dict[str, Instrument],
    history: dict[str, dict[date, MomentumBar]],
    schedules: Schedules,
    fx: Callable[[str, date], float],
    costs: dict[str, float],
    capital: float,
    policy: MomentumExitPolicy | None = MomentumExitPolicy(),
    prior_close_sizing: bool = False,
    drawdown_filter: bool = False,
) -> MomentumResult:
    """Replay close-of-day target weights at subsequent local opens.

    Each schedule owns a disjoint basket. Use one stock schedule with at most
    one target. Empty targets mean cash, missing dates mean hold. Include
    pre-start signal dates for warm-up. FX must be known before each open,
    costs are one-way fractions and cash earns zero.
    """
    if not math.isfinite(capital) or capital <= 0:
        raise ValueError("capital must be positive and finite")
    owners, stock_models = _validate_schedules(schedules, instruments)
    for symbol in owners:
        if not math.isfinite(costs[symbol]) or costs[symbol] < 0:
            raise ValueError(f"invalid trading cost for {symbol}")
        lot = instruments[symbol].lot_size
        if not math.isfinite(lot) or lot <= 0:
            raise ValueError(f"invalid lot size for {symbol}")

    def rate_for(symbol: str, day: date) -> float:
        value = fx(symbol, day)
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"invalid exchange rate for {symbol} on {day}")
        return value

    result = MomentumResult(capital, {}, [], {}, [], [], 0.0, 0.0)
    active = result.active
    pending: dict[str, _Pending] = {}
    quantities: dict[str, float] = defaultdict(float)
    last: dict[str, float] = {}
    tracker: MomentumExitTracker | None = None
    cash = nav = peak = capital
    marked: dict[str, float] = {}
    previous = None
    for day in calendar:
        if previous is not None and day <= previous:
            raise ValueError("calendar must be strictly increasing")
        previous = day
        bars = {s: history[s][day] for s in owners if day in history[s]}
        for symbol, bar in bars.items():
            if not math.isfinite(bar.dividend) or bar.dividend < 0:
                raise ValueError(f"invalid dividend for {symbol} on {day}")
            if bar.timestamp.date() != day or bar.quality != "real" or not all(
                math.isfinite(p) and p > 0 for p in (bar.raw_open, bar.raw_close, bar.raw_high, bar.raw_low, bar.open, bar.close, bar.split, bar.volume)
            ):
                raise ValueError(f"invalid historical bar for {symbol} on {day}")
            if quantities[symbol] and (bar.dividend or bar.split != 1):
                payment = quantities[symbol] * bar.dividend * rate_for(symbol, day)
                cash += payment
                active[symbol]["income"] += payment
                quantities[symbol] *= bar.split

        for model in schedules:
            order = pending.get(model)
            if not order or day < start:
                continue
            stock = model in stock_models
            # Asia opens before the US. Never use a later US sale to replace
            # a stock at an earlier Asian open, even on the same calendar day.
            for symbol in sorted(order.remaining, key=lambda s: (instruments[s].market == Market.US, s in order.weights, s)):
                if symbol not in bars:
                    continue
                if stock and symbol in order.weights and any(
                    pos["model"] == model and name != symbol for name, pos in active.items()
                ):
                    continue
                bar = bars[symbol]
                instrument = instruments[symbol]
                rate = rate_for(symbol, day)
                price = bar.raw_open * rate
                basis = price
                if prior_close_sizing:
                    if symbol not in last or last[symbol] <= bar.dividend:
                        raise ValueError(f"missing valid prior close for {symbol} on {day}")
                    basis = (last[symbol] - bar.dividend) / bar.split * rate
                budget = order.weights.get(symbol, 0) * order.base
                lot = instrument.lot_size
                target = math.floor(budget / basis / lot) * lot
                delta = target - quantities[symbol]
                details = dict(signal=order.signal, date=day, symbol=symbol)
                if budget and not target:
                    result.skipped.append(dict(**details, reason="below_lot", budget=budget, one_lot=lot * price))
                if abs(delta) < 1e-7:
                    order.remaining.remove(symbol)
                    continue
                if instrument.market == Market.CN and bar.raw_high == bar.raw_low and symbol in last:
                    if (bar.raw_open - last[symbol]) * delta > 0:
                        result.skipped.append(dict(**details, reason="locked_limit", budget=budget, one_lot=lot * price))
                        continue
                if symbol not in active:
                    active[symbol] = dict(
                        model=model, symbol=symbol, source=order.source, signal=order.signal, entry=day,
                        entry_price=bar.raw_open, bought=0.0, sold=0.0, income=0.0, cost=0.0, fills=0,
                    )
                    if stock and policy:
                        tracker = MomentumExitTracker(entry=bar.open, policy=policy)
                position = active[symbol]
                gross = delta * price
                charge = abs(gross) * costs[symbol]
                cash -= gross + charge
                if not math.isfinite(cash) or cash < -1e-7:
                    raise ValueError(f"invalid cash balance after {symbol} on {day}")
                position["bought"] += max(gross, 0)
                position["sold"] += max(-gross, 0)
                position["cost"] += charge
                position["fills"] += 1
                result.fees += charge
                result.fills.append(dict(model=model, **details, shares=delta, raw_open=bar.raw_open,
                                         fx=rate, notional_cny=gross, cost_cny=charge))
                quantities[symbol] = target
                if not target:
                    pnl = position["sold"] + position["income"] - position["bought"] - position["cost"]
                    reason = tracker.reason if stock and tracker else None
                    result.trades.append(dict(
                        **position, exit=day, exit_price=bar.raw_open, pnl=pnl, net=pnl / position["bought"],
                        reason=reason or "rebalance", trigger=order.signal if reason else None,
                    ))
                    del active[symbol]
                    if stock:
                        tracker = None
                order.remaining.remove(symbol)

        last.update({s: b.raw_close for s, b in bars.items()})
        marked = {s: quantities[s] * last[s] * rate_for(s, day) for s in active}
        nav = cash + sum(marked.values())
        peak = max(peak, nav)
        if day >= start and any(day in values for values in history.values()):
            result.daily[day] = nav

        for model, schedule in schedules.items():
            held = {s for s, position in active.items() if position["model"] == model}
            if model in stock_models and tracker:
                symbol = next(iter(held))
                if tracker.reason:
                    continue  # A suspension or locked limit cannot cancel a pending exit.
                reason = tracker.observe(bars[symbol].close) if symbol in bars else None
                if reason:
                    pending[model] = _Pending(day, {}, reason, nav, held)
                    continue
            if day in schedule:
                weights, source = schedule[day]
                if drawdown_filter and nav <= 0.90 * peak:
                    weights = {s: w * 0.5 for s, w in weights.items() if nav > 0.85 * peak or s in held}
                pending[model] = _Pending(day, weights, source, nav, held | set(weights))

    realized = sum(trade["pnl"] for trade in result.trades)
    result.floating = sum(
        marked[s] + p["sold"] + p["income"] - p["bought"] - p["cost"]
        for s, p in active.items()
    )
    if not math.isclose(realized + result.floating, nav - capital, abs_tol=1e-4):
        raise ValueError("cash and positions do not reconcile")
    return result
