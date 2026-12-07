"""Edge statistics against values worked out by hand or known from theory."""
import math

import numpy as np
import pytest

from quorum.stats import (
    MIN_TRADES,
    deflated_sharpe,
    describe,
    kelly,
    probabilistic_sharpe,
    size_multiplier,
    trade_returns,
    trades_needed,
)


def test_trade_returns_are_log_returns_of_the_budget():
    r = trade_returns([10.0, -10.0], 100.0)
    assert r.tolist() == pytest.approx([math.log(1.1), math.log(0.9)])


def test_the_geometric_mean_never_exceeds_the_arithmetic_one():
    d = describe(trade_returns([50, -40, 50, -40, 50, -40], 100))
    assert d["arithmetic"] > 0 > d["geometric"]  # +50% then -40%: +5% on average, yet 1.5 x 0.6 = 0.9


def test_skew_and_kurtosis_of_a_known_sample():
    rng = np.random.default_rng(0)
    gaussian = describe(rng.normal(0.001, 0.01, 20000))
    assert gaussian["skew"] == pytest.approx(0, abs=0.05) and gaussian["kurtosis"] == pytest.approx(3, abs=0.15)
    fat = describe(rng.standard_t(4, 20000) * 0.01)
    assert fat["kurtosis"] > 5


def test_bootstrap_interval_covers_the_mean_and_shrinks_with_more_trades():
    rng = np.random.default_rng(1)
    small, large = describe(rng.normal(0.002, 0.01, 50)), describe(rng.normal(0.002, 0.01, 2000))
    for d in (small, large):
        assert d["ci_low"] < d["mean_log"] < d["ci_high"]
    assert (large["ci_high"] - large["ci_low"]) < (small["ci_high"] - small["ci_low"]) / 4


def test_probabilistic_sharpe_is_a_half_at_the_benchmark_and_rises_with_evidence():
    assert probabilistic_sharpe(0.0, 100, 0, 3) == pytest.approx(0.5)
    assert probabilistic_sharpe(0.2, 400, 0, 3) > probabilistic_sharpe(0.2, 50, 0, 3) > 0.5


def test_negative_skew_and_fat_tails_lower_confidence():
    assert probabilistic_sharpe(0.2, 100, -2, 10) < probabilistic_sharpe(0.2, 100, 0, 3)


def test_deflating_for_many_tries_lowers_confidence():
    assert deflated_sharpe(0.2, 200, 0, 3, trials=50) < deflated_sharpe(0.2, 200, 0, 3, trials=1)


def test_trades_needed_follows_the_square_rule():
    assert trades_needed(0.001, 0.01) == math.ceil((1.96 * 10) ** 2)  # 385
    assert trades_needed(-0.001, 0.01) is None


def test_kelly_is_zero_without_proof_and_a_quarter_of_full_kelly_otherwise():
    assert kelly(0.01, 0.02, MIN_TRADES - 1) == 0.0
    assert kelly(0.0001, 0.02, 100) == 0.0  # the lower bound is below zero
    n, mean, sd = 400, 0.004, 0.02
    assert kelly(mean, sd, n) == pytest.approx(0.25 * (mean - sd / 20) / sd ** 2)


def test_no_edge_after_thirty_trades_means_a_quarter_size():
    rng = np.random.default_rng(2)
    assert size_multiplier(rng.normal(0, 0.01, 10)) is None
    assert size_multiplier(rng.normal(0, 0.01, 60)) == 0.25
    assert size_multiplier(rng.normal(0.01, 0.01, 60)) == 1.25


def test_a_random_strategy_rarely_looks_significant():
    rng = np.random.default_rng(3)
    false_alarms = sum(describe(rng.normal(0, 0.01, 100), seed=i)["psr"] > 0.95 for i in range(200))
    assert false_alarms / 200 < 0.09  # about 5% expected
