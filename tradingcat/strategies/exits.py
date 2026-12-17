"""End-of-day exit rules for long momentum positions in research replays."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from sys import float_info
from typing import Literal


ExitReason = Literal["stop_loss", "take_profit", "trailing_take_profit"]


def _require_positive(name: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite positive number")


def _at_most(value: float, threshold: float) -> bool:
    # Accommodate rounding in percentage arithmetic without assuming a tick size.
    return value <= threshold or math.isclose(value, threshold, rel_tol=4 * float_info.epsilon)


@dataclass(frozen=True, slots=True)
class MomentumExitPolicy:
    stop_loss: float = 0.08
    take_profit: float = 0.15
    trailing_drawdown: float | None = 0.08

    def __post_init__(self) -> None:
        _require_positive("take_profit", self.take_profit)
        _require_positive("stop_loss", self.stop_loss)
        if self.stop_loss >= 1:
            raise ValueError("stop_loss must be less than 1")
        if self.trailing_drawdown is not None:
            _require_positive("trailing_drawdown", self.trailing_drawdown)
            if self.trailing_drawdown >= 1:
                raise ValueError("trailing_drawdown must be less than 1")

    def evaluate(self, entry: float, close: float, peak_close: float) -> ExitReason | None:
        """Compare the original entry, today's close and peak close on the same adjusted basis.

        Callers track the peak since entry and handle any exit at the next tradable open.
        A gap through both thresholds is classified as a stop loss.
        """
        _require_positive("entry", entry)
        _require_positive("close", close)
        _require_positive("peak_close", peak_close)
        if _at_most(close, entry * (1 - self.stop_loss)):
            return "stop_loss"
        target = entry * (1 + self.take_profit)
        if self.trailing_drawdown is None:
            return "take_profit" if _at_most(target, close) else None
        peak = max(peak_close, close)
        if _at_most(target, peak) and _at_most(close, peak * (1 - self.trailing_drawdown)):
            return "trailing_take_profit"
        return None

    def metadata(self) -> dict[str, object]:
        return {
            "stop_loss": self.stop_loss,
            "take_profit": self.take_profit,
            "trailing_drawdown": self.trailing_drawdown,
            "reference": "initial_entry",
            "evaluation": "daily_close",
            "execution": "next_tradable_open",
            "execution_mode": "research_only",
        }


@dataclass(slots=True)
class MomentumExitTracker:
    """One holding period. Create a new tracker only after exiting and re-entering."""

    entry: float
    policy: MomentumExitPolicy
    peak_close: float | None = field(default=None, init=False)
    reason: ExitReason | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        _require_positive("entry", self.entry)

    def observe(self, close: float) -> ExitReason | None:
        """Latch the first trigger even when a later trading suspension delays the exit."""
        if self.reason is None:
            self.reason = self.policy.evaluate(self.entry, close, self.peak_close or close)
            self.peak_close = max(self.peak_close or close, close)
        return self.reason


def review_momentum_exit(entry: float, closes: list[float]) -> dict[str, object]:
    """Review one holding's daily closes in chronological order, stopping at the first trigger."""
    tracker = MomentumExitTracker(entry, MomentumExitPolicy())
    trigger_day = None
    trigger_close = None
    for day, close in enumerate(closes, start=1):
        if tracker.observe(close):
            trigger_day, trigger_close = day, close
            break
    return {
        **tracker.policy.metadata(),
        "entry": entry,
        "peak_close": tracker.peak_close,
        "trigger_day": trigger_day,
        "trigger_close": trigger_close,
        "reason": tracker.reason,
    }
