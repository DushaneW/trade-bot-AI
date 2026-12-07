"""Stress tests for the deterministic risk layer: each one must end in a refusal or a halt."""
import time

import numpy as np
import pytest

from quorum.engine import MAX_ORDERS_PER_MINUTE
from quorum.ledger import Ledger
from quorum.models import Fill, Market, Mode, Side
from quorum.risk import RiskLimits, RiskManager, tail_loss, tail_room, vol_scale

KEY, OTHER = "acc:BTC/USDT", "acc:ETH/USDT"


def holding(qty, price, budget=100.0, key=KEY):
    led = Ledger(budget)
    led.apply(Fill("o", "b", key, Side.BUY, qty, price, 0.0, Mode.LIVE, "t"))
    return led


def test_no_new_entries_in_a_shock_but_exits_still_work():
    risk = RiskManager()
    led = holding(2, 10)
    entry = risk.review(Ledger(100.0), RiskLimits(), Market.CRYPTO, KEY, Side.BUY, 1, 10, 100, regime="shock")
    assert not entry.approved and "shock" in entry.reason
    exit_ = risk.review(led, RiskLimits(), Market.CRYPTO, KEY, Side.SELL, 2, 10, 100, regime="shock")
    assert exit_.qty == 2


def test_weekly_loss_pauses_until_next_week():
    kind, reason = RiskManager().check_bot(Ledger(100.0), RiskLimits(), 80, day_start=82, week_start=100)
    assert kind == "weekly" and "Weekly" in reason


def test_total_exposure_cannot_exceed_equity():
    led = Ledger(1000.0)
    for key, qty in (("a:X", 40), ("a:Y", 40)):  # 800 already out on forex shorts and longs
        led.apply(Fill("o", "b", key, Side.SELL if key == "a:Y" else Side.BUY, qty, 10, 0.0, Mode.LIVE, "t"))
    v = RiskManager().review(led, RiskLimits(max_position_pct=1.0), Market.FOREX, KEY, Side.SELL, 50, 10, 1000)
    assert v.qty * 10 == pytest.approx(200) and "total exposure" in v.reason


def test_tail_room_trims_an_entry_that_would_risk_more_than_the_daily_allowance():
    v = RiskManager().review(Ledger(100.0), RiskLimits(), Market.CRYPTO, KEY, Side.BUY, 4, 10, 100, tail_room=15)
    assert v.qty * 10 == pytest.approx(15) and "bad hour" in v.reason


def test_tail_loss_is_at_least_the_correlation_one_stress():
    rng = np.random.default_rng(0)
    returns = {KEY: rng.normal(0, 0.002, 500), OTHER: rng.normal(0, 0.002, 500)}  # unrelated in calm times
    loss = tail_loss({KEY: 100.0, OTHER: 100.0}, returns, horizon=60)
    stress = sum(100 * 3 * np.std(r) * np.sqrt(60) for r in returns.values())
    assert loss >= stress * 0.999  # in a panic both fall together, so diversification is not counted on


def test_tail_loss_sees_fat_tails_that_a_gaussian_would_miss():
    rng = np.random.default_rng(1)
    calm = rng.normal(0, 0.002, 500)
    crashy = calm.copy()
    crashy[::50] = -0.03  # ten crashes
    assert tail_loss({KEY: 100.0}, {KEY: crashy}) > tail_loss({KEY: 100.0}, {KEY: calm}) * 1.5


def test_tail_room_is_full_when_the_budget_holds_and_partial_when_not():
    rng = np.random.default_rng(2)
    returns = {KEY: rng.normal(0, 0.002, 500)}
    assert tail_room({}, returns, KEY, 10.0, budget=1000) == 10.0
    partial = tail_room({}, returns, KEY, 1000.0, budget=20)
    assert 0 < partial < 1000
    assert tail_loss({KEY: partial}, returns) == pytest.approx(20, rel=0.05)


def test_volatility_targeting():
    assert vol_scale(0.0) == 1.0              # normal volatility, normal size
    assert vol_scale(np.log(2)) == 0.5        # twice as violent, half the size
    assert vol_scale(np.log(10)) == 0.25      # never below a quarter
    assert vol_scale(-np.log(4)) == 1.25      # never above 1.25 in a quiet market
    assert vol_scale(None) == 1.0


async def test_a_burst_of_orders_trips_the_kill_switch(team):
    engine, acc = team
    rider = next(b for b in engine.bots.values() if b.config["strategy"] == "trend_rider")
    key = f"{acc.id}:BTC/USDT"
    for _ in range(40):  # a bug flipping in and out
        await engine._execute(rider, key, Side.BUY, 6 / engine.prices[key], "loop")
        await engine._execute(rider, key, Side.SELL, rider.ledger.position(key).qty, "loop")
    halts = [m["data"] for m in engine.bus.history if m["topic"] == "halt"]
    assert engine.risk.halted and "orders in a minute" in halts[-1]["reason"]
    fills = engine.store.fills(rider.id, 500)
    assert len(fills) <= 31  # nothing but forced exits got through after the breaker


async def test_repeated_order_failures_trip_the_kill_switch(team, monkeypatch):
    engine, acc = team
    rider = next(b for b in engine.bots.values() if b.config["strategy"] == "trend_rider")
    key = f"{acc.id}:BTC/USDT"

    async def down(*args):
        raise ConnectionError("exchange unreachable")
    monkeypatch.setattr(acc.connector, "market_order", down)
    for _ in range(5):
        await engine._execute(rider, key, Side.BUY, 6 / engine.prices[key], "try")
    assert engine.risk.halted
    assert "failed orders" in [m["data"] for m in engine.bus.history if m["topic"] == "halt"][-1]["reason"]


async def test_resuming_after_a_breaker_trip_lets_the_next_order_through(team, monkeypatch):
    engine, acc = team
    rider = next(b for b in engine.bots.values() if b.config["strategy"] == "trend_rider")
    key = f"{acc.id}:BTC/USDT"
    real = acc.connector.market_order

    async def down(*args, **kw):
        raise ConnectionError("exchange unreachable")
    monkeypatch.setattr(acc.connector, "market_order", down)
    for _ in range(5):
        await engine._execute(rider, key, Side.BUY, 6 / engine.prices[key], "try")
    assert engine.risk.halted
    monkeypatch.setattr(acc.connector, "market_order", real)
    await engine.halt(False)
    await engine._execute(rider, key, Side.BUY, 6 / engine.prices[key], "after resume")
    assert not engine.risk.halted and rider.ledger.position(key).is_open


async def test_starting_the_council_after_a_breaker_trip_also_clears_the_count(team, monkeypatch):
    engine, acc = team
    rider = next(b for b in engine.bots.values() if b.config["strategy"] == "trend_rider")
    key = f"{acc.id}:BTC/USDT"
    engine._failures.extend([time.monotonic()] * 5)
    await engine.halt(True, reason="Circuit breaker: 5 failed orders in five minutes")
    await engine.stop_council(close_positions=False)
    engine.start_council()
    await engine._execute(rider, key, Side.BUY, 6 / engine.prices[key], "after start")
    assert not engine.risk.halted and rider.ledger.position(key).is_open


async def test_an_exit_stopped_by_the_breaker_keeps_its_exchange_stop(team):
    engine, acc = team
    rider = next(b for b in engine.bots.values() if b.config["strategy"] == "trend_rider")
    key = f"{acc.id}:BTC/USDT"
    await engine._execute(rider, key, Side.BUY, 60 / engine.prices[key], "in")
    stop_id = rider.ledger.position(key).stop_id
    assert stop_id
    engine._orders.extend([time.monotonic()] * MAX_ORDERS_PER_MINUTE)
    await engine._execute(rider, key, Side.SELL, rider.ledger.position(key).qty, "strategy exit")
    assert engine.risk.halted and rider.ledger.position(key).stop_id == stop_id
    assert acc.connector.stops[stop_id]["status"] == "open"


async def test_the_chair_explains_a_tripped_breaker(engine):
    from quorum.lead import Lead

    lead = Lead(engine, engine.store, engine.vault, engine.bus)
    await lead.start()
    try:
        await engine.halt(True, reason="Circuit breaker: 31 orders in a minute")
        note = lead.history(5)[-1]["text"]
        assert note.startswith("Circuit breaker: 31 orders in a minute") and "Resume trading" in note
        await engine.halt(True)  # the owner's own kill switch needs no explanation
        assert lead.history(5)[-1]["text"] == note
    finally:
        await lead.stop()
