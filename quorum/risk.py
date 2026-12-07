"""Risk manager: the only path from a bot's intent to an order.

Every order is checked against the bot's own limits and the global kill
switch before it reaches a broker. Bots cannot bypass this.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np

from .ledger import Ledger
from .models import Market, Side
from .stats import size_multiplier, trade_returns

CORRELATED = 0.5  # return correlation from which two markets count as one bet for position limits


@dataclass
class RiskLimits:
    max_position_pct: float = 0.5   # share of bot equity in a single instrument
    stop_loss_pct: float = 0.04     # per-position loss that forces an exit
    trailing_stop_pct: float = 0.0  # 0 disables trailing
    max_drawdown_pct: float = 0.3   # bot pauses when equity falls this far below budget
    daily_loss_pct: float = 0.1     # bot pauses for the day after losing this much
    min_order_value: float = 5.0    # exchanges reject dust orders
    max_correlated_pct: float = 0.8  # this market plus look-alike markets, as a share of equity
    weekly_loss_pct: float = 0.18    # bot pauses until next week after losing this much since Monday
    max_gross_pct: float = 1.0       # all positions together, as a share of equity (no leverage)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> RiskLimits:
        known = cls.__dataclass_fields__
        return cls(**{k: float(v) for k, v in (data or {}).items() if k in known})


PROFILES: dict[str, dict] = {
    "careful": {"label": "Careful", "size": 0.7,
                "hint": "Small positions, 3% stop loss, pauses after a 20% drawdown.",
                "limits": RiskLimits(max_position_pct=0.35, stop_loss_pct=0.03, max_drawdown_pct=0.2,
                                     daily_loss_pct=0.06, max_correlated_pct=0.5, weekly_loss_pct=0.12)},
    "balanced": {"label": "Balanced", "size": 1.0,
                 "hint": "The defaults: 4% stop loss, half the budget per market at most.",
                 "limits": RiskLimits()},
    "bold": {"label": "Bold", "size": 1.3,
             "hint": "Bigger positions, 6% stop loss, pauses after a 40% drawdown.",
             "limits": RiskLimits(max_position_pct=0.8, stop_loss_pct=0.06, max_drawdown_pct=0.4,
                                  daily_loss_pct=0.15, max_correlated_pct=1.4, weekly_loss_pct=0.25)},
}


def conviction(direction: float) -> float:
    """Scale an entry by how strongly the council agrees: 0.75x when split, up to 1.25x when unanimous."""
    return 0.75 + 0.5 * min(abs(direction), 1.0)


def form(recent: list[float], budget: float) -> float:
    """Size multiplier from a trader's own last closed trades: up to 1.25x on a good run, down to 0.75x on a
    bad one, and never above 0.75x right after three losses in a row. Neutral until it has five results."""
    recent = recent[-FORM_TRADES:]
    if len(recent) < 5 or budget <= 0:
        return 1.0
    score = sum(recent) / (budget * 0.05)  # results measured against 5% of the budget
    multiplier = 1 + 0.25 * math.tanh(score)
    if all(r < 0 for r in recent[-3:]):
        multiplier = min(multiplier, 0.75)
    return multiplier


def record_scale(recent: list[float], budget: float) -> float:
    """Size multiplier from a trader's own record: fractional Kelly once it has 30 trades, its form before that."""
    kelly = size_multiplier(trade_returns(recent, budget))
    return kelly if kelly is not None else form(recent, budget)


@dataclass
class Verdict:
    qty: float
    reason: str | None = None  # set when the order was reduced or rejected

    @property
    def approved(self) -> bool:
        return self.qty > 0


class RiskManager:
    def __init__(self) -> None:
        self.halted = False  # global kill switch

    def check_bot(self, ledger: Ledger, limits: RiskLimits, equity: float,
                  day_start: float, week_start: float = 0.0) -> tuple[str, str] | None:
        """Return (kind, reason) when the bot must pause, else None.

        kind is "drawdown" (stays paused until the user resumes it), "weekly" (resumes on the next UTC week)
        or "daily" (resumes on the next UTC day).
        """
        if equity <= ledger.budget * (1 - limits.max_drawdown_pct):
            return "drawdown", f"Drawdown limit hit: equity {equity:.2f} of {ledger.budget:.2f} budget"
        if week_start > 0 and equity <= week_start * (1 - limits.weekly_loss_pct):
            return "weekly", f"Weekly loss limit hit: {equity - week_start:.2f} this week"
        if day_start > 0 and equity <= day_start * (1 - limits.daily_loss_pct):
            return "daily", f"Daily loss limit hit: {equity - day_start:.2f} today"
        return None

    def stop_triggered(self, ledger: Ledger, limits: RiskLimits, key: str, price: float) -> str | None:
        pos = ledger.position(key)
        if not pos.is_open or pos.avg_price <= 0:
            return None
        long = pos.qty > 0
        move = (price - pos.avg_price) / pos.avg_price * (1 if long else -1)
        if move <= -limits.stop_loss_pct:
            return f"Stop loss at {move:.1%}"
        if limits.trailing_stop_pct > 0:
            pos.peak_price = max(pos.peak_price, price) if long else min(pos.peak_price or price, price)
            retrace = (pos.peak_price - price) / pos.peak_price * (1 if long else -1)
            if move > 0 and retrace >= limits.trailing_stop_pct:
                return f"Trailing stop, {retrace:.1%} off the peak"
        return None

    def review(self, ledger: Ledger, limits: RiskLimits, market: Market,
               key: str, side: Side, qty: float, price: float, equity: float,
               correlated: float = 0.0, regime: str | None = None, tail_room: float | None = None) -> Verdict:
        """`correlated`: money already in other markets that move with this one, weighted by correlation.
        `tail_room`: how much more exposure the tail-loss budget allows (see `tail_room`), None when unknown."""
        if self.halted:
            return Verdict(0, "Kill switch is on")
        if qty <= 0 or price <= 0:
            return Verdict(0, "Invalid order size or price")

        pos = ledger.position(key)
        reducing = (pos.qty > 0 and side == Side.SELL) or (pos.qty < 0 and side == Side.BUY)
        if reducing:
            # Exits are always allowed, capped at the open size.
            return Verdict(min(qty, abs(pos.qty)))

        if side == Side.SELL and market != Market.FOREX:
            return Verdict(0, "Short selling is only enabled for forex")
        if regime == "shock":
            return Verdict(0, "Market in shock: no new entries until it settles")

        reason = None
        room = equity * limits.max_position_pct - ledger.exposure(key, price)
        if qty * price > room:
            qty = max(room, 0) / price
            reason = "Reduced to the position size limit"
        if correlated > 0:
            # BTC, ETH and SOL often move as one: three positions there are one big bet.
            shared = equity * limits.max_correlated_pct - ledger.exposure(key, price) - correlated
            if qty * price > shared:
                qty = max(shared, 0) / price
                room = min(room, max(shared, 0))
                reason = "Reduced: the trader already holds markets that move with this one"
        gross = sum(abs(p.qty) * p.avg_price for k, p in ledger.positions.items() if k != key and p.is_open)
        gross_room = equity * limits.max_gross_pct - gross - ledger.exposure(key, price)
        if qty * price > gross_room:
            qty = max(gross_room, 0) / price
            room = min(room, max(gross_room, 0))
            reason = "Reduced to the total exposure limit"
        if tail_room is not None and qty * price > tail_room:
            qty = max(tail_room, 0) / price
            room = min(room, max(tail_room, 0))
            reason = "Reduced: the expected loss in a bad hour would exceed the daily allowance"
        if side == Side.BUY and qty * price * 1.002 > ledger.cash:
            qty = max(ledger.cash / 1.002, 0) / price
            reason = "Reduced to available budget"
        if qty * price < limits.min_order_value:
            # Small budgets: a smaller-than-minimum idea becomes a minimum-size order, as long as the trader
            # can afford it and it still fits the position limit. Otherwise skip it.
            minimum = limits.min_order_value * 1.02
            affordable = side == Side.SELL or minimum * 1.002 <= ledger.cash
            if qty > 0 and affordable and minimum <= max(room, 0):
                return Verdict(minimum / price, "Raised to the exchange minimum")
            return Verdict(0, reason or "Below the exchange minimum and the budget can't cover it")
        return Verdict(qty, reason)


FORM_TRADES = 20    # the short-term form looks at this many of the latest closed trades
TAIL_HORIZON = 60   # bars ahead the tail-loss budget looks (an hour on one-minute candles)
TAIL_ALPHA = 0.975
STRESS_SIGMAS = 3.0


def vol_scale(vol: float | None) -> float:
    """Position multiplier for volatility targeting: median sigma over current sigma, kept within 0.25..1.25.

    `vol` is ln(sigma / median sigma) from `state.measure`.
    """
    if vol is None or not math.isfinite(vol):
        return 1.0
    return max(0.25, min(1.25, math.exp(-vol)))


def tail_loss(values: dict[str, float], returns: dict[str, np.ndarray], horizon: int = TAIL_HORIZON) -> float:
    """Loss in money over `horizon` bars that the book should survive: the larger of

    * expected shortfall at 97.5% from historical simulation of the joint one-bar returns, scaled by sqrt(horizon),
    * a stress move where every correlation goes to 1 and each market moves 3 sigma against its position.

    `values` are signed position values (negative for shorts); `returns` are log returns per market, aligned at the end.
    The sqrt scaling assumes independent bars and understates trending crashes; the stress term covers that case.
    """
    keys = [k for k, v in values.items() if v and k in returns and len(returns[k]) > 20]
    if not keys:
        return 0.0
    n = min(len(returns[k]) for k in keys)
    pnl = sum(values[k] * returns[k][-n:] for k in keys)
    worst = np.sort(pnl)[: max(1, int(round(n * (1 - TAIL_ALPHA))))]
    es = -float(worst.mean()) * math.sqrt(horizon)
    stress = sum(abs(values[k]) * STRESS_SIGMAS * float(np.std(returns[k][-n:])) * math.sqrt(horizon) for k in keys)
    return max(es, stress, 0.0)


def tail_room(values: dict[str, float], returns: dict[str, np.ndarray], key: str, extra: float,
              budget: float) -> float:
    """How much of a proposed `extra` (signed money) in `key` fits under the tail-loss `budget`."""
    before = tail_loss(values, returns)
    after = tail_loss({**values, key: values.get(key, 0.0) + extra}, returns)
    if after <= budget:
        return abs(extra)
    if after <= before:
        return abs(extra)
    return max(0.0, (budget - before) / (after - before)) * abs(extra)
