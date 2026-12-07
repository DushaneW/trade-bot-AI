"""Does a trader have an edge? Formal answers from its closed trades.

Per-trade returns are log returns of the trader's equity, ln(1 + pnl / budget), so they add up over time and
their mean is the time-average (geometric) growth per trade, not the ensemble average a single lucky trade can
inflate. H0 is "no edge": the mean is zero. Everything here is a plain function of the returns, so it can be
checked by hand and runs the same live and in backtests.
"""
from __future__ import annotations

import math
from statistics import NormalDist

import numpy as np

EULER = 0.5772156649
MIN_TRADES = 30        # below this the distribution says too little to size on
KELLY_FRACTION = 0.25  # a quarter of full Kelly: full Kelly on estimated parameters overbets
_N = NormalDist()


def trade_returns(pnls: list[float], budget: float) -> np.ndarray:
    """Log returns of the trader's equity per closed trade, from realised results and its budget."""
    r = np.asarray(pnls, dtype=float) / max(budget, 1e-9)
    return np.log1p(np.clip(r, -0.999, None))


def describe(r: np.ndarray, trials: int = 1, seed: int = 0) -> dict:
    """The distribution of per-trade log returns and what it says about an edge.

    `trials` is how many strategy variants were tried to find this one (walk-forward grid size, say); the deflated
    Sharpe ratio corrects for picking the best of them.
    """
    n = len(r)
    if n < 2:
        return {"trades": n}
    mean, sd = float(r.mean()), float(r.std(ddof=1))
    skew = float(np.mean((r - mean) ** 3) / sd ** 3) if sd > 0 else 0.0
    kurt = float(np.mean((r - mean) ** 4) / sd ** 4) if sd > 0 else 3.0  # raw kurtosis, 3 for a Gaussian
    sharpe = mean / sd if sd > 0 else 0.0
    rng = np.random.default_rng(seed)
    boots = r[rng.integers(0, n, size=(2000, n))].mean(axis=1)
    low, high = (float(x) for x in np.quantile(boots, [0.025, 0.975]))
    return {
        "trades": n,
        "mean_log": mean,                       # time-average growth per trade
        "arithmetic": float(np.mean(np.expm1(r))),  # ensemble average per trade, always >= the geometric one
        "geometric": math.expm1(mean),
        "std": sd,
        "skew": skew,
        "kurtosis": kurt,
        "t_stat": sharpe * math.sqrt(n),
        "ci_low": low,
        "ci_high": high,
        "psr": probabilistic_sharpe(sharpe, n, skew, kurt),
        "dsr": deflated_sharpe(sharpe, n, skew, kurt, trials),
        "trades_needed": trades_needed(mean, sd),
        "kelly": kelly(mean, sd, n),
    }


def _sharpe_se(sharpe: float, n: int, skew: float, kurt: float) -> float:
    """Standard error of a per-trade Sharpe ratio under skewed, fat-tailed returns (Mertens)."""
    var = (1 - skew * sharpe + (kurt - 1) / 4 * sharpe ** 2) / max(n - 1, 1)
    return math.sqrt(max(var, 1e-12))


def probabilistic_sharpe(sharpe: float, n: int, skew: float, kurt: float, benchmark: float = 0.0) -> float:
    """Probability that the true per-trade Sharpe exceeds `benchmark` (Bailey and Lopez de Prado)."""
    return _N.cdf((sharpe - benchmark) / _sharpe_se(sharpe, n, skew, kurt))


def deflated_sharpe(sharpe: float, n: int, skew: float, kurt: float, trials: int) -> float:
    """Probabilistic Sharpe against the best Sharpe that `trials` variants with no edge would show by luck."""
    if trials <= 1:
        return probabilistic_sharpe(sharpe, n, skew, kurt)
    se = _sharpe_se(0.0, n, skew, kurt)
    expected_max = se * ((1 - EULER) * _N.inv_cdf(1 - 1 / trials) + EULER * _N.inv_cdf(1 - 1 / (trials * math.e)))
    return probabilistic_sharpe(sharpe, n, skew, kurt, expected_max)


def trades_needed(mean: float, sd: float, z: float = 1.96) -> int | None:
    """Independent trades needed for the mean to clear zero at 95%, if the mean and spread stay as measured."""
    if mean <= 0 or sd <= 0:
        return None
    return math.ceil((z * sd / mean) ** 2)


def kelly(mean: float, sd: float, n: int) -> float:
    """Fractional Kelly multiplier on the trader's current sizing, from the lower bound of its mean.

    Full Kelly for log returns is mean / variance. Using the mean minus one standard error (an 84% one-sided lower
    bound) and a quarter of the result leaves room for the estimate being wrong. Zero means: no proven edge.
    """
    if n < MIN_TRADES or sd <= 0:
        return 0.0
    lower = mean - sd / math.sqrt(n)
    return max(0.0, KELLY_FRACTION * lower / sd ** 2)


def size_multiplier(r: np.ndarray) -> float | None:
    """How the trader's record scales its entries once it has MIN_TRADES: Kelly within 0.25..1.25.

    None before that, so the caller falls back to the short-term form. A trader that has not shown an edge after
    30 trades keeps trading at a quarter size, to keep collecting evidence cheaply.
    """
    if len(r) < MIN_TRADES:
        return None
    return max(0.25, min(1.25, kelly(float(r.mean()), float(r.std(ddof=1)), len(r))))
