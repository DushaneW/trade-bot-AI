"""Backtests replay history through the live components. These tests pin the rules that keep them honest."""
import asyncio

import pytest

from quorum.backtest import (
    FEE,
    MIN_FOLD_BARS,
    WARMUP,
    BacktestSpec,
    _align,
    _grid,
    impact,
    record,
    run_backtest,
    run_walk_forward,
    simulate,
)
from quorum.connectors.sim import SimConnector
from quorum.models import Candle, Market


@pytest.fixture(scope="module")
def history():
    sim = SimConnector()
    return asyncio.run(_load(sim))


async def _load(sim):
    return {s: await sim.history(s, 900) for s in ("BTC/USDT", "ETH/USDT")}


def spec(strategy="breakout", **kw):
    return BacktestSpec(strategy, ["BTC/USDT", "ETH/USDT"], Market.CRYPTO, **kw)


@pytest.fixture(scope="module")
def tape(history):
    """Recording the council is the slow part, and the same for every trader: do it once."""
    return record(spec(), history)


def test_align_keeps_only_shared_timestamps():
    a = [Candle(t, 1, 1, 1, 1, 1) for t in (1, 2, 3)]
    b = [Candle(t, 1, 1, 1, 1, 1) for t in (2, 3, 4)]
    ts, data = _align({"a": a, "b": b})
    assert ts == [2, 3]
    assert [c.ts for c in data["a"]] == [2, 3]


def test_too_little_history_is_refused():
    short = {"X": [Candle(i, 1, 1, 1, 1, 1) for i in range(50)]}
    with pytest.raises(ValueError, match="need at least"):
        record(spec(), short)


def test_fills_happen_at_the_next_bars_open_with_fees_and_slippage(tape):
    result = simulate(spec(), tape)
    opens = {k: dict(zip(tape.ts, tape.arrays[k][0], strict=True)) for k in tape.keys}
    assert result["trade_log"], "the breakout trader should trade on this history"
    for t in result["trade_log"]:
        if "Stop loss" in t["reason"]:
            continue  # stops fill at the stop price, or worse on a gap
        i = tape.ts.index(t["ts"])
        k, o = t["symbol"], opens[t["symbol"]][t["ts"]]
        sigma = tape.sigmas[i - 1].get(k) or tape.sigmas[i].get(k) or 0.0
        cost = impact(t["qty"] * o, tape.arrays[k][4][i] * o, sigma)
        assert t["price"] == pytest.approx(o * (1 + (cost if t["side"] == "buy" else -cost)))
        assert t["fee"] == pytest.approx(t["qty"] * t["price"] * FEE)


def test_a_replay_matches_the_record_then_simulate_split(history, tape):
    whole = run_backtest(spec(), history)
    parts = simulate(spec(), tape)
    assert whole["return"] == pytest.approx(parts["return"])
    assert whole["trades"] == parts["trades"]


def test_simulating_a_stretch_starts_with_a_fresh_budget(tape):
    out = simulate(spec(budget=250), tape, start=400, end=600)
    assert out["bars"] == 200
    assert out["equity_curve"][0][1] == pytest.approx(250, rel=0.05)


def test_analysts_that_need_live_exchange_data_sit_backtests_out(tape):
    assert not {"funding", "open_interest", "order_book"} & set(tape.analysts)


def test_walk_forward_tunes_on_one_stretch_and_reports_the_next(history):
    result = run_walk_forward(spec(), history, folds=3)
    wf = result["walk_forward"]
    assert len(wf["folds"]) == 3
    assert wf["settings_tried"] == len(_grid("breakout")) == 9
    for fold in wf["folds"]:
        assert fold["train_start"] < fold["test_start"] < fold["test_end"]
        assert set(fold["params"]) == {"entry", "exit"}
    starts = [f["test_start"] for f in wf["folds"]]
    assert starts == sorted(starts)


def test_walk_forward_refuses_a_short_history(history):
    short = {k: v[: WARMUP + MIN_FOLD_BARS * 2] for k, v in history.items()}
    with pytest.raises(ValueError, match="Walk-forward needs"):
        run_walk_forward(spec(), short)


def test_impact_follows_the_square_root_law():
    from quorum.backtest import HALF_SPREAD, MAX_IMPACT

    base = impact(1_000, 1_000_000, 0.002) - HALF_SPREAD
    assert impact(4_000, 1_000_000, 0.002) - HALF_SPREAD == pytest.approx(2 * base)  # 4x the order, 2x the impact
    assert impact(1_000, 1_000_000, 0.004) - HALF_SPREAD == pytest.approx(2 * base)  # twice as volatile, twice
    assert impact(1_000, 0, 0.002) == MAX_IMPACT  # no volume at all: assume the worst


def test_random_entries_enter_about_as_often_as_asked_and_hold_for_the_set_time():
    from quorum.backtest import RandomEntries
    from quorum.bots import Consensus, PositionView
    from tests.conftest import series, trend

    coin = RandomEntries(chance=0.2, hold=3, size=0.4, seed=1)
    s = series(trend(100))
    entries = sum(coin.decide(s, PositionView(0, 0), Consensus()) is not None for _ in range(2000))
    assert 300 < entries < 500
    held = [coin.decide(s, PositionView(1, 100), Consensus()) for _ in range(3)]
    assert held[:2] == [None, None] and held[2].exit


def test_audit_rejects_a_loser_and_explains_why(tape):
    from quorum.backtest import audit

    loser = simulate(spec("mean_reverter"), tape, params={"entry_z": 0.5, "exit_z": 3.0})
    verdict = audit(spec("mean_reverter"), tape, loser)
    if loser["return"] <= 0:
        assert verdict["verdict"] == "reject" and "loses money after costs" in verdict["reasons"]
    assert 0 < verdict["p_value"] <= 1
    assert {n["param"] for n in verdict["sensitivity"]} == {"window", "entry_z", "exit_z"}


def test_the_audit_counts_every_trade_not_just_the_logged_ones(tape):
    result = simulate(spec("mean_reverter"), tape, params={"entry_z": 0.5, "exit_z": 0.1})
    assert len(result["pnls"]) == result["closed_trades"]
    assert result["entries"] + result["closed_trades"] >= result["trades"]
    if result["trades"] <= 200:
        assert result["entries"] == sum(1 for t in result["trade_log"] if t["pnl"] == 0)


def test_audit_never_clears_a_strategy_for_real_money(tape):
    from quorum.backtest import audit

    for strategy in ("breakout", "trend_rider", "council"):
        result = simulate(spec(strategy), tape)
        assert audit(spec(strategy), tape, result)["verdict"] in {"reject", "rebuild", "testnet"}


def test_walk_forward_leaves_an_embargo_before_each_test(history):
    from quorum.backtest import EMBARGO

    result = run_walk_forward(spec(), history, folds=3)
    bar = result["bar_ms"]
    for fold in result["walk_forward"]["folds"]:
        assert (fold["test_start"] - fold["train_end"]) // bar >= EMBARGO + 1


def test_a_trailing_stop_fills_at_its_own_level_not_at_the_stop_loss():
    from quorum.backtest import RandomEntries

    # Flat, then a climb to 130, then one bar that dips to 120: the trailing stop at 5% off the peak fires.
    prices = [100.0] * 110 + [100 + 3 * i for i in range(1, 11)] + [130.0] * 3
    candles = [Candle(i * 60_000, p, p * 1.001, p * 0.999, p, 1e9) for i, p in enumerate(prices)]
    candles.append(Candle(len(prices) * 60_000, 130.0, 130.0, 120.0, 121.0, 1e9))
    candles += [Candle((len(prices) + 1 + i) * 60_000, 121.0, 121.0, 121.0, 121.0, 1e9) for i in range(3)]
    s = BacktestSpec("breakout", ["X"], Market.CRYPTO, limits={"trailing_stop_pct": 0.05, "stop_loss_pct": 0.5})
    t = record(s, {"X": candles})
    result = simulate(s, t, trader=RandomEntries(1.0, 10_000, 0.5, 0))
    stop = next(x for x in result["trade_log"] if x["reason"].startswith("Trailing"))
    assert stop["price"] == pytest.approx(130 * 0.95, rel=0.002)
