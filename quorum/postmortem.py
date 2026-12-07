"""Why is a trader losing? One cause per losing stretch, with the numbers behind it.

Judges the decision process, not single outcomes: a losing trade that followed the rules is fine, and a run of
losses is only a problem when it is too long to be bad luck. Causes are checked from the most to the least
urgent, and the first that the evidence supports is the answer:

  D  data or implementation: the books disagree with the exchange, orders keep failing, prices stopped.
     Stop trading and fix it.
  C  execution: fills cost clearly more than the model assumes. Fix how orders are placed.
  B  regime: the losses came in market states where this trader has no edge, or the stretch is too long for
     its own history to explain. Filter that regime or trade it smaller.
  A  variance: a stretch this bad happens by chance more than 5% of the time with this trader's own trades.
     Change nothing.
"""
from __future__ import annotations

import numpy as np

from .state import SHIFT_ALARM
from .stats import trade_returns

ASSUMED_SLIPPAGE_BPS = 10.0  # what backtests charge a small order: half the spread plus a little impact
MIN_REGIME_TRADES = 5
BOOTSTRAPS = 4000


def closed_trades(fills: list[dict]) -> list[dict]:
    """Closed trades from fills (any order), each with its result and the regime it was entered in."""
    entries: dict[str, dict] = {}
    trades = []
    for f in sorted(fills, key=lambda f: f["ts"]):
        key = f["instrument_key"]
        if f.get("pnl"):
            entry = entries.get(key, {})
            trades.append({"ts": f["ts"], "key": key, "pnl": f["pnl"], "regime": entry.get("regime"),
                           "shift": entry.get("shift"), "reason": f["reason"]})
        else:  # opened or added to, long or short
            entries[key] = f
    return trades


def losing_stretch(pnls: list[float]) -> list[float]:
    """Results since the last equity peak; empty when the trader is at a peak."""
    curve = np.cumsum([0.0, *pnls])
    peak = int(np.argmax(curve))
    return list(pnls[peak:])


def chance_of_stretch(returns: np.ndarray, stretch: np.ndarray, seed: int = 0) -> float:
    """How often a run of len(stretch) trades drawn from this trader's own history loses at least as much."""
    rng = np.random.default_rng(seed)
    sums = returns[rng.integers(0, len(returns), size=(BOOTSTRAPS, len(stretch)))].sum(axis=1)
    return float(np.mean(sums <= stretch.sum()))


def diagnose(fills: list[dict], budget: float, errors: int = 0, paused_kind: str | None = None,
             stale: bool = False) -> dict:
    trades = closed_trades(fills)
    stretch = losing_stretch([t["pnl"] for t in trades])
    if not stretch or sum(stretch) >= 0:
        return {"category": None, "title": "No losing stretch", "evidence": [
            f"{len(trades)} closed trades and the trader is at its best result so far."]}
    lost = sum(stretch)
    stretch_trades = trades[-len(stretch):]
    evidence = [f"{len(stretch)} trades since the last high, {lost:+.2f} ({lost / budget:+.1%} of the budget)."]

    if paused_kind == "reconcile" or errors >= 3 or stale:
        if paused_kind == "reconcile":
            evidence.append("The exchange holds less than the books say.")
        if errors >= 3:
            evidence.append(f"{errors} failed orders in the last 24 hours.")
        if stale:
            evidence.append("No prices from the exchange for minutes.")
        return _verdict("D", evidence)

    slips = np.array([f["slippage_bps"] for f in fills[:30] if f.get("slippage_bps") is not None], dtype=float)
    if len(slips) >= 10:
        mean, se = slips.mean(), slips.std(ddof=1) / np.sqrt(len(slips))
        evidence.append(f"Fills cost {mean:.1f} bps against the decision price on average "
                        f"(model assumes {ASSUMED_SLIPPAGE_BPS:.0f}).")
        # A cost that never varies is the strongest evidence, not the absence of it.
        if mean > ASSUMED_SLIPPAGE_BPS and (se == 0 or (mean - ASSUMED_SLIPPAGE_BPS) / se > 2):
            return _verdict("C", evidence)

    history = trades[:-len(stretch)]
    by_regime: dict[str, list[float]] = {}
    for t in history:
        by_regime.setdefault(t["regime"] or "unknown", []).append(t["pnl"])
    losing_regimes = {r for r, p in by_regime.items() if len(p) >= MIN_REGIME_TRADES and np.mean(p) < 0}
    in_bad = [t for t in stretch_trades if (t["regime"] or "unknown") in losing_regimes]
    shifted = [t for t in stretch_trades if (t["shift"] or 0) > SHIFT_ALARM]
    if losing_regimes and len(in_bad) >= 0.6 * len(stretch_trades):
        evidence.append(f"{len(in_bad)} of {len(stretch_trades)} trades in the stretch were entered in "
                        f"{', '.join(sorted(losing_regimes))}, where this trader has lost money before.")
        return _verdict("B", evidence, regimes=sorted(losing_regimes))
    if len(shifted) >= 0.6 * len(stretch_trades):
        evidence.append(f"{len(shifted)} of {len(stretch_trades)} trades were entered after the market's return "
                        "distribution had shifted.")
        return _verdict("B", evidence)

    returns = trade_returns([t["pnl"] for t in trades], budget)
    chance = chance_of_stretch(returns, returns[-len(stretch):])
    evidence.append(f"Drawing {len(stretch)} trades at random from its own {len(trades)} gives a loss this large "
                    f"{chance:.0%} of the time.")
    if chance >= 0.05:
        return _verdict("A", evidence)
    evidence.append("That is too rare to be luck, and neither data, execution nor a known regime explains it.")
    return _verdict("B", evidence)


def _verdict(category: str, evidence: list[str], regimes: list[str] | None = None) -> dict:
    regime_text = " and ".join(regimes or []) or "the current market state"
    plans = {
        "A": ("Normal variance",
              ["the strategy's parameters", "the risk profile", "the budget"],
              ["Run a longer backtest and check this stretch sits inside its drawdown distribution."],
              {"rule": "Losing stretches inside the 95% Monte Carlo band are not a reason to change anything.",
               "context": "Judged on the trader's own trade distribution.",
               "invalidated_when": "The stretch leaves the band, or the edge statistics fall below zero."}),
        "B": ("The market changed",
              ["the entry rule itself, until the regime explanation is tested offline"],
              [f"Backtest with entries blocked in {regime_text} and compare.",
               "Walk-forward the same idea with the regime as a filter."],
              {"rule": f"This trader loses in {regime_text}; trade it smaller or not at all there.",
               "context": "From closed trades grouped by the regime at entry.",
               "invalidated_when": f"It shows a positive average in {regime_text} over 30 or more trades."}),
        "C": ("Execution costs too much",
              ["the signal", "the parameters"],
              ["Compare limit orders with market orders on this market with a small budget."],
              {"rule": "Fills cost clearly more than the backtest assumes.",
               "context": "Decision price against fill price over the last 30 fills.",
               "invalidated_when": "Average slippage returns under the assumed cost."}),
        "D": ("Data or software problem",
              ["anything about the strategy: the results are not trustworthy until this is fixed"],
              ["Find out why the books and the exchange disagree, or why orders fail, before trading again."],
              {"rule": "Stop trading while the books, the orders or the prices cannot be trusted.",
               "context": "Raised by reconciliation, order errors or missing prices.",
               "invalidated_when": "Reconciliation is clean and orders go through again."}),
    }
    title, keep, research, knowledge = plans[category]
    return {"category": category, "title": title, "evidence": evidence, "do_not_change": keep,
            "hypotheses": research[:2], "knowledge": knowledge}
