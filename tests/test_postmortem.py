"""The post-mortem assigns one cause per losing stretch, from the evidence."""
import numpy as np

from quorum.postmortem import closed_trades, diagnose, losing_stretch

KEY = "acc:BTC/USDT"


def trades(pnls, regimes=None, slippage=2.0, shifts=None):
    """Fills for a round trip per result: a buy tagged with the regime, a sell carrying the result."""
    fills, t = [], 0
    for i, pnl in enumerate(pnls):
        regime = regimes[i] if regimes else "noise"
        shift = shifts[i] if shifts else 0.05
        fills.append({"ts": t, "instrument_key": KEY, "side": "buy", "pnl": 0.0, "reason": "in",
                      "regime": regime, "shift": shift, "slippage_bps": slippage})
        fills.append({"ts": t + 1, "instrument_key": KEY, "side": "sell", "pnl": pnl, "reason": "out",
                      "slippage_bps": slippage})
        t += 2
    return list(reversed(fills))  # newest first, like the store


def noisy_history(n=120, seed=0):
    rng = np.random.default_rng(seed)
    return list(rng.normal(0.3, 2.0, n))


def test_closed_trades_know_their_entry_regime():
    t = closed_trades(trades([1.0, -2.0], regimes=["trend", "shock"]))
    assert [(x["pnl"], x["regime"]) for x in t] == [(1.0, "trend"), (-2.0, "shock")]


def test_short_trades_know_their_entry_regime_too():
    fills = [{"ts": 1, "instrument_key": "acc:EUR_USD", "side": "buy", "pnl": -0.4, "reason": "out"},
             {"ts": 0, "instrument_key": "acc:EUR_USD", "side": "sell", "pnl": 0.0, "reason": "in",
              "regime": "trend", "shift": 0.1}]
    assert closed_trades(fills)[0]["regime"] == "trend"


def test_the_stretch_starts_at_the_last_high():
    assert losing_stretch([5, -1, 3, -2, -2]) == [-2, -2]
    assert losing_stretch([1, 2, 3]) == []


def test_a_trader_at_its_high_has_nothing_to_explain():
    assert diagnose(trades([1, 2, 3]), 100)["category"] is None


def test_a_short_ordinary_losing_run_is_variance_and_nothing_changes():
    report = diagnose(trades(noisy_history() + [50.0, -1.0, -0.5, -1.5]), 100)  # a new high, then three small losses
    assert report["category"] == "A"
    assert "the strategy's parameters" in report["do_not_change"]


def test_books_out_of_line_with_the_exchange_come_first():
    report = diagnose(trades(noisy_history() + [-3, -3]), 100, paused_kind="reconcile")
    assert report["category"] == "D" and report["knowledge"]["rule"].startswith("Stop trading")


def test_expensive_fills_are_execution():
    report = diagnose(trades(noisy_history() + [50.0, -3, -3], slippage=40.0), 100)
    assert report["category"] == "C" and "40.0 bps" in " ".join(report["evidence"])


def test_losses_in_a_regime_it_always_loses_in_are_a_regime_problem():
    history = noisy_history(80)
    regimes = ["trend"] * 80
    for _ in range(10):  # it has lost in chop before
        history.append(-1.0)
        regimes.append("revert")
    history += [500.0]  # a clear new high, so the stretch is only what follows
    regimes += ["trend"]
    stretch = [-2.0] * 6
    report = diagnose(trades(history + stretch, regimes=regimes + ["revert"] * 6), 100)
    assert report["category"] == "B" and "revert" in report["hypotheses"][0]


def test_a_stretch_far_outside_its_own_history_is_not_called_luck():
    good = [1.0] * 100  # a trader that never lost
    report = diagnose(trades(good + [-4.0] * 8), 100)
    assert report["category"] == "B"
    assert any("too rare to be luck" in e for e in report["evidence"])


async def test_the_api_serves_a_traders_post_mortem(team):
    engine, _ = team
    bot = next(b for b in engine.bots.values() if b.is_trader)
    assert engine.postmortem(bot.id)["category"] is None
