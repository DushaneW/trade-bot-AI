"""The physical state of a market, measured from closed candles before any entry rule runs.

Five variables, each a different property of the price process, all computable in O(n) over the history:

  vol      ln(sigma_t / median sigma): how violent the market is against its own normal
  memory   Lo-MacKinlay variance-ratio z-score: > 0 persistent (trending), < 0 anti-persistent (reverting)
  drift    t-statistic of the slope from a local-linear-trend Kalman filter on log price
  tails    ln(observed / Gaussian-expected count of jumps beyond 4 sigma)
  impact   ln(Amihud illiquidity |r| / dollar volume, against its own median): how far price moves per unit traded

They are not independent by construction (a trending market is also persistent), so the reported vector is
orthogonalised: every variable is robust-standardised over the history, then Gram-Schmidt removes from each the
part explained by the ones before it, in the order above. What is left of `drift` is drift that persistence does
not already explain, and so on.

`classify` maps the raw measurements to a regime; `shift` compares the recent return distribution with the
longer history (1-Wasserstein distance) to catch a market that has changed character.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np

LAMBDA = 0.94      # EWMA decay for volatility (RiskMetrics)
VR_Q = 8           # variance-ratio horizon in bars
WINDOW = 240       # bars for the rolling statistics
JUMP_SIGMAS = 4.0
P_JUMP = 6.334e-5  # two-sided Gaussian tail beyond 4 sigma
RECENT = 120       # bars compared against the reference for distribution shift
# 1-Wasserstein distance between recent and reference returns, in standardised units. Under the null (same
# distribution, Student-t with 3 dof) the 99% quantile for these window sizes is about 0.25.
SHIFT_ALARM = 0.30  # the distribution has changed
SHIFT_SHOCK = 0.50  # changed so much that nothing learned before applies
MIN_BARS = 300
NAMES = ("vol", "memory", "drift", "tails", "impact")
REGIMES = ("trend", "revert", "noise", "shock")


@dataclass
class MarketState:
    regime: str
    vol: float        # raw ln(sigma / median sigma)
    memory: float     # raw variance-ratio z
    drift: float      # raw Kalman slope t-stat
    tails: float      # raw log jump ratio
    impact: float     # raw log Amihud ratio
    hurst: float      # implied by the variance ratio, for reading only
    sigma: float      # current per-bar volatility of log returns
    shift: float      # 1-Wasserstein distance between recent and reference returns
    orthogonal: tuple[float, ...]  # the decorrelated vector the regime model and the learning see

    def to_dict(self) -> dict:
        d = asdict(self)
        d["orthogonal"] = list(self.orthogonal)
        return d


def ewma_sigma(r: np.ndarray, lam: float = LAMBDA) -> np.ndarray:
    """sigma_t from sigma_t^2 = lam * sigma_{t-1}^2 + (1 - lam) * r_t^2, seeded with the sample variance."""
    out = np.empty_like(r)
    var = float(np.var(r[: min(len(r), 30)])) or 1e-12
    for i, x in enumerate(r):
        var = lam * var + (1 - lam) * x * x
        out[i] = var
    return np.sqrt(out)


def rolling_sum(x: np.ndarray, n: int) -> np.ndarray:
    """Sum of the last n values at each point (NaN until n values exist)."""
    c = np.concatenate([[0.0], np.cumsum(x)])
    out = np.full(len(x), np.nan)
    out[n - 1:] = c[n:] - c[:-n]
    return out


def variance_ratio(r: np.ndarray, q: int = VR_Q, n: int = WINDOW) -> tuple[np.ndarray, np.ndarray]:
    """Rolling Lo-MacKinlay variance ratio VR(q) and its homoskedastic z-statistic."""
    mu = rolling_sum(r, n) / n
    var1 = rolling_sum(r * r, n) / n - mu * mu
    rq = rolling_sum(r, q)  # overlapping q-bar returns
    rq = np.where(np.isnan(rq), 0.0, rq)
    m = n - q + 1
    varq = rolling_sum(rq * rq, m) / m - (q * mu) ** 2
    with np.errstate(invalid="ignore", divide="ignore"):
        vr = varq / (q * var1)
    se = math.sqrt(2 * (2 * q - 1) * (q - 1) / (3 * q * n))
    return vr, (vr - 1) / se


def kalman_drift(logp: np.ndarray, sigma: np.ndarray, slope_noise: float = 1e-3) -> np.ndarray:
    """t-statistic of the slope in a local-linear-trend model y_t = level_t + e, level' = level + slope.

    Measurement noise follows the EWMA sigma, so a noisy market needs a larger slope to look like a trend.
    """
    level, slope = logp[0], 0.0
    p00, p01, p11 = 1.0, 0.0, 1.0
    out = np.zeros(len(logp))
    for i in range(1, len(logp)):
        s2 = max(sigma[i - 1] ** 2, 1e-14)
        # predict
        level += slope
        p00, p01, p11 = p00 + 2 * p01 + p11 + 0.1 * s2, p01 + p11, p11 + slope_noise * s2
        # update with the new log price
        k_den = p00 + s2
        k0, k1 = p00 / k_den, p01 / k_den
        innov = logp[i] - level
        level += k0 * innov
        slope += k1 * innov
        p00, p01, p11 = (1 - k0) * p00, (1 - k0) * p01, p11 - k1 * p01
        out[i] = slope / math.sqrt(max(p11, 1e-18))
    return out


def jump_ratio(r: np.ndarray, sigma: np.ndarray, n: int = WINDOW) -> np.ndarray:
    """ln of jumps beyond 4 sigma (against the volatility before the jump) over what a Gaussian would give."""
    prior = np.concatenate([[sigma[0]], sigma[:-1]])
    jumps = (np.abs(r) > JUMP_SIGMAS * prior).astype(float)
    count = rolling_sum(jumps, n)
    expected = P_JUMP * n
    return np.log((count + 0.5) / (expected + 0.5))


def amihud(r: np.ndarray, dollar_volume: np.ndarray, span: int = 30) -> np.ndarray:
    """ln of the short EWMA of |r| / dollar volume against the long-run median of the same."""
    raw = np.abs(r) / np.maximum(dollar_volume, 1e-9)
    alpha = 2 / (span + 1)
    ew = np.empty_like(raw)
    acc = raw[0]
    for i, x in enumerate(raw):
        acc = alpha * x + (1 - alpha) * acc
        ew[i] = acc
    return np.log(np.maximum(ew, 1e-30) / max(float(np.median(raw[raw > 0])) if np.any(raw > 0) else 1e-30, 1e-30))


def robust_z(x: np.ndarray) -> np.ndarray:
    med = np.nanmedian(x)
    mad = np.nanmedian(np.abs(x - med)) * 1.4826
    return (x - med) / (mad if mad > 1e-12 else (np.nanstd(x) or 1.0))


def orthogonalise(columns: np.ndarray) -> np.ndarray:
    """Gram-Schmidt on standardised columns (bars x variables), in column order."""
    z = np.column_stack([robust_z(columns[:, j]) for j in range(columns.shape[1])])
    z = np.nan_to_num(z)
    z -= z.mean(axis=0)  # projections remove correlation only between mean-centred columns
    out = np.zeros_like(z)
    for j in range(z.shape[1]):
        v = z[:, j].copy()
        for k in range(j):
            u = out[:, k]
            denom = u @ u
            if denom > 1e-12:
                v -= (v @ u) / denom * u
        sd = v.std()
        out[:, j] = v / sd if sd > 1e-12 else v
    return out


def wasserstein(a: np.ndarray, b: np.ndarray, points: int = 64) -> float:
    """1-Wasserstein distance between two samples, from their quantile functions."""
    qs = (np.arange(points) + 0.5) / points
    return float(np.mean(np.abs(np.quantile(a, qs) - np.quantile(b, qs))))


def classify(vol: float, memory: float, drift: float, tails: float, shift: float) -> str:
    """Regime from the raw measurements. Thresholds are two-sided 95% where the variable has a null distribution."""
    if vol > math.log(2.5) or tails > math.log(20) or shift > SHIFT_SHOCK:
        return "shock"
    if memory > 2 and abs(drift) > 2:
        return "trend"
    if memory < -2:
        return "revert"
    return "noise"


def measure(high: np.ndarray, low: np.ndarray, close: np.ndarray, volume: np.ndarray) -> MarketState | None:
    """The market's state on the last closed bar, or None with too little history to say."""
    if len(close) < MIN_BARS:
        return None
    logp = np.log(close)
    r = np.diff(logp)
    sigma = ewma_sigma(r)
    vol_series = np.log(sigma / np.median(sigma))
    vr, vr_z = variance_ratio(r)
    drift_t = kalman_drift(logp[1:], sigma)
    tails = jump_ratio(r, sigma)
    impact = amihud(r, volume[1:] * close[1:])
    cols = np.column_stack([vol_series, vr_z, drift_t, tails, impact])
    usable = cols[WINDOW:]
    ortho = orthogonalise(usable)[-1] if len(usable) > 10 else np.zeros(len(NAMES))

    scale = np.std(r[:-RECENT]) or 1e-12
    shift = wasserstein(r[-RECENT:] / scale, r[:-RECENT] / scale)
    last_vr = float(vr[-1]) if np.isfinite(vr[-1]) and vr[-1] > 0 else 1.0
    raw = dict(vol=float(vol_series[-1]), memory=float(np.nan_to_num(vr_z[-1])), drift=float(drift_t[-1]),
               tails=float(tails[-1]), impact=float(impact[-1]))
    return MarketState(regime=classify(raw["vol"], raw["memory"], raw["drift"], raw["tails"], shift),
                       hurst=0.5 + math.log(last_vr) / (2 * math.log(VR_Q)), sigma=float(sigma[-1]), shift=shift,
                       orthogonal=tuple(round(float(x), 4) for x in ortho), **raw)
