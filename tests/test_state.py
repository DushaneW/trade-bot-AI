"""The market state vector on processes whose answer is known."""
import math
from collections import Counter

import numpy as np
import pytest

from quorum.state import (
    MIN_BARS,
    NAMES,
    SHIFT_ALARM,
    classify,
    ewma_sigma,
    kalman_drift,
    measure,
    orthogonalise,
    variance_ratio,
    wasserstein,
)

N = 760


def candles(r: np.ndarray, seed: int = 0):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(r))
    spread = np.abs(r) + 0.001
    return close * (1 + spread), close * (1 - spread), close, rng.uniform(50, 150, len(r))


def random_walk(rng):
    return rng.normal(0, 0.002, N)


def trending(rng):
    e, r = rng.normal(0, 0.002, N), np.zeros(N)
    for i in range(1, N):
        r[i] = 0.3 * r[i - 1] + e[i]
    return r + 0.0006


def reverting(rng):
    x = np.zeros(N + 1)
    for i in range(1, N + 1):
        x[i] = 0.85 * x[i - 1] + rng.normal(0, 0.002)
    return np.diff(x)


def regimes(process, runs=30):
    return Counter(measure(*candles(process(np.random.default_rng(s)), s)).regime for s in range(runs))


def test_a_random_walk_is_noise_almost_always():
    assert regimes(random_walk)["noise"] >= 27  # a two-sided 5% test should rarely fire


def test_persistent_drifting_and_mean_reverting_markets_are_told_apart():
    assert regimes(trending)["trend"] >= 10 and regimes(trending)["revert"] == 0
    assert regimes(reverting)["revert"] >= 10 and regimes(reverting)["trend"] == 0


@pytest.mark.parametrize("damage", ["burst", "jumps"])
def test_violence_is_a_shock(damage):
    rng = np.random.default_rng(1)
    r = rng.normal(0, 0.002, N)
    if damage == "burst":
        r[-15:] = rng.normal(0, 0.012, 15)
    else:
        r[[-40, -20, -5]] = [-0.04, 0.035, -0.03]
    assert measure(*candles(r)).regime == "shock"


def test_too_little_history_says_nothing():
    assert measure(*candles(np.random.default_rng(0).normal(0, 0.002, MIN_BARS - 2))) is None


def test_variance_ratio_reads_memory():
    rng = np.random.default_rng(3)
    vr_rw, _ = variance_ratio(rng.normal(0, 1, 2000))
    assert vr_rw[-1] == pytest.approx(1.0, abs=0.25)
    _, z_rev = variance_ratio(reverting(rng))
    assert z_rev[-1] < 0


def test_ewma_sigma_tracks_a_volatility_jump():
    r = np.concatenate([np.full(200, 0.001), np.full(50, 0.01)])
    s = ewma_sigma(r * np.tile([1, -1], 125))
    assert s[150] == pytest.approx(0.001, rel=0.2) and s[-1] > 0.008


def test_kalman_drift_sees_a_slope_through_noise():
    rng = np.random.default_rng(5)
    up = np.cumsum(rng.normal(0.001, 0.002, 600))
    flat = np.cumsum(rng.normal(0, 0.002, 600))
    sigma = np.full(600, 0.002)
    assert kalman_drift(up, sigma)[-1] > 2
    assert abs(kalman_drift(flat, sigma)[-1]) < abs(kalman_drift(up, sigma)[-1])


def test_orthogonalised_columns_are_uncorrelated():
    rng = np.random.default_rng(2)
    a = rng.normal(size=500)
    cols = np.column_stack([a, a + 0.1 * rng.normal(size=500), rng.normal(size=500)])  # first two nearly identical
    out = orthogonalise(cols)
    corr = np.corrcoef(out.T)
    assert np.allclose(corr, np.eye(3), atol=1e-6)


def test_the_reported_vector_has_five_decorrelated_parts():
    state = measure(*candles(random_walk(np.random.default_rng(4))))
    assert len(state.orthogonal) == len(NAMES) == 5
    assert set(state.to_dict()) >= {"regime", "hurst", "sigma", "shift", "orthogonal"}


def test_shift_detector_rarely_fires_on_an_unchanged_fat_tailed_market():
    rng = np.random.default_rng(9)
    alarms = 0
    for _ in range(200):
        r = rng.standard_t(3, 759)
        s = r[:-120].std()
        alarms += wasserstein(r[-120:] / s, r[:-120] / s) > SHIFT_ALARM
    assert alarms / 200 < 0.02


def test_shift_detector_fires_when_the_distribution_changes():
    rng = np.random.default_rng(9)
    r = np.concatenate([rng.normal(0, 1, 640), rng.normal(0, 2.5, 120)])
    s = r[:-120].std()
    assert wasserstein(r[-120:] / s, r[:-120] / s) > SHIFT_ALARM


def test_classify_prefers_no_edge():
    assert classify(0.0, 1.9, 5.0, 0.0, 0.0) == "noise"   # not enough memory for a trend
    assert classify(0.0, 3.0, 1.0, 0.0, 0.0) == "noise"   # memory without drift
    assert classify(0.0, 3.0, 2.5, 0.0, 0.0) == "trend"
    assert classify(math.log(3), 3.0, 2.5, 0.0, 0.0) == "shock"  # violence overrides everything
