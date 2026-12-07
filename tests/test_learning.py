"""How the council learns whom to trust."""
import pytest

from quorum.bots import Reading
from quorum.learning import MAX_WEIGHT, MIN_WEIGHT, Council, Reputation, regime_of, weight_of

KEY, BAR = "acc:BTC/USDT", 60_000


def test_a_new_analyst_starts_neutral():
    rep = Reputation()
    assert rep.accuracy == 0.5
    assert rep.weight == 1.0


def test_weight_is_clamped():
    assert weight_of(1.0) == MAX_WEIGHT
    assert weight_of(0.0) == MIN_WEIGHT


def test_history_keeps_the_last_forty_calls():
    rep = Reputation()
    for i in range(50):
        rep.record(i % 2 == 0)
    assert rep.calls == 50 and len(rep.history) == 40
    assert Reputation.from_dict(rep.to_dict()).hits == rep.hits


def record_of(results: list[bool], weight: float = 1.0) -> Reputation:
    rep = Reputation()
    for hit in results:
        rep.record(hit, weight)
    return rep


def test_shrinkage_pulls_a_short_record_toward_the_overall_score():
    lucky = record_of([True] * 3)
    assert lucky.shrunk(0.5) < 0.7  # three right calls are not proof
    seasoned = record_of([i % 10 != 0 for i in range(100)])  # right nine times in ten
    assert seasoned.shrunk(0.5) > 0.8


def test_regime_threshold():
    assert regime_of(0.5) == "trend"
    assert regime_of(0.2) == "chop"


def test_calls_are_scored_after_the_horizon_per_market_and_regime():
    council = Council(horizon_bars=8)
    up = Reading("trend", 0.8, 0.9, "up")
    council.hear("vector", KEY, up, 100.0, ts=0, bar_ms=BAR, atr_frac=0.01, regime="trend")
    assert council.score({KEY: 105.0}, now=BAR * 7) == []  # not due yet
    assert council.score({KEY: 105.0}, now=BAR * 8) == [("vector", True)]
    assert council.rep("vector").hits == 1
    assert council.rep("vector", f"m:{KEY}").hits == 1
    assert council.rep("vector", "r:trend").hits == 1
    assert council.pending == []


def test_neutral_readings_are_not_predictions():
    council = Council()
    council.hear("x", KEY, Reading("trend", 0.05, 0.5, "flat"), 100.0, 0, BAR, 0.01)
    assert council.pending == []


def test_risk_warnings_are_judged_on_the_size_of_the_move():
    council = Council(horizon_bars=4)
    warn = Reading("risk", -1.0, 0.8, "wild")
    council.hear("seismo", KEY, warn, 100.0, 0, BAR, atr_frac=0.01)  # typical move 2% over 4 bars
    council.hear("seismo", "acc:ETH", warn, 100.0, 0, BAR, atr_frac=0.01)
    results = council.score({KEY: 95.0, "acc:ETH": 100.5}, now=BAR * 4)
    assert sorted(results) == [("seismo", False), ("seismo", True)]  # BTC moved 5%: right; ETH 0.5%: wrong


def test_consensus_weights_proven_analysts_more():
    council = Council()
    for _ in range(40):
        council.rep("good", f"m:{KEY}").record(True)
        council.rep("good").record(True)
        council.rep("bad", f"m:{KEY}").record(False)
        council.rep("bad").record(False)
    council.hear("good", KEY, Reading("trend", 1.0, 1.0, "up"), 100, 0, BAR, 0.01)
    council.hear("bad", KEY, Reading("trend", -1.0, 1.0, "down"), 100, 0, BAR, 0.01)
    vote = council.consensus(KEY, now=0, bar_ms=BAR)
    assert vote.direction > 0.5
    assert len(vote.voices) == 2


def test_stale_readings_drop_out_of_the_vote():
    council = Council(freshness_bars=3)
    council.hear("a", KEY, Reading("trend", 1.0, 1.0, "up"), 100, 0, BAR, 0.01)
    assert council.consensus(KEY, now=BAR * 4, bar_ms=BAR).voices == []


def test_risk_warnings_feed_risk_off_not_direction():
    council = Council()
    council.hear("seismo", KEY, Reading("risk", -1.0, 0.8, "wild"), 100, 0, BAR, 0.01)
    vote = council.consensus(KEY, now=0, bar_ms=BAR)
    assert vote.direction == 0.0
    assert vote.risk_off == pytest.approx(0.8)


def test_profile_lists_markets_and_regimes_separately():
    council = Council()
    council.rep("a", f"m:{KEY}").record(True)
    council.rep("a", "r:chop").record(False)
    council.rep("a", "r:trend").record(True)
    prof = council.profile("a")
    assert [m["name"] for m in prof["markets"]] == [KEY]
    assert [r["name"] for r in prof["regimes"]] == ["trend", "chop"]


def test_recent_calls_outweigh_old_ones():
    turned_bad = record_of([True] * 300 + [False] * 150)
    always_ok = record_of([i % 2 == 0 for i in range(450)])
    assert turned_bad.hits > always_ok.hits  # more right calls in total
    assert turned_bad.accuracy < always_ok.accuracy  # but it is the one that stopped working


def test_confident_and_big_calls_count_more():
    from quorum.learning import call_weight

    assert call_weight(1.0, 0.02, 0.01) > call_weight(0.2, 0.02, 0.01)
    assert call_weight(0.8, 0.03, 0.01) > call_weight(0.8, 0.001, 0.01)
    assert call_weight(1.0, 1.0, 0.01) == 2.0  # capped


def test_a_confidently_wrong_analyst_falls_faster():
    loud = record_of([False] * 20, weight=2.0)
    timid = record_of([False] * 20, weight=0.5)
    assert loud.accuracy < timid.accuracy


def test_old_saved_records_load_without_weighted_counts():
    rep = Reputation.from_dict({"hits": 30, "calls": 40, "history": [1, 0]})
    assert (rep.w_hits, rep.w_calls) == (30.0, 40.0)
    assert Reputation.from_dict(rep.to_dict()).w_calls == 40.0


def teach(council: Council, rounds: int, seed: int = 1) -> float:
    """A market that rises or falls each step. "good" and "fair" call it right 70% of the time, "liar" wrong
    70%, "noise" at random. Returns how often the final vote pointed the right way over the last 200 rounds."""
    import random

    rng, price, right = random.Random(seed), 100.0, 0
    for i in range(rounds):
        t = i * BAR * 8
        up = rng.random() < 0.5
        good = 1.0 if up == (rng.random() < 0.7) else -1.0
        fair = 1.0 if up == (rng.random() < 0.7) else -1.0
        liar = -1.0 if up == (rng.random() < 0.7) else 1.0
        noise = rng.choice([-1.0, 1.0])
        for name, d in (("good", good), ("fair", fair), ("liar", liar), ("noise", noise)):
            council.hear(name, KEY, Reading("trend", d, 0.8, name), price, t, BAR, 0.01)
        council.observe(KEY, price, t, BAR, 0.01)
        vote = council.consensus(KEY, t, BAR)
        if i >= rounds - 200:
            right += (vote.direction > 0) == up
        price *= 1.01 if up else 0.99
        council.score({KEY: price}, t + BAR * 8)
    return right / 200


def test_the_blender_learns_to_read_a_liar_backwards():
    council = Council()
    teach(council, 1500)
    w = council.blenders[KEY].weights
    assert w["good"] > 0.3 and w["fair"] > 0.3 and w["liar"] < -0.3
    assert abs(w["noise"]) < 0.3


def test_the_blender_only_votes_once_it_has_proven_itself():
    from quorum.learning import MIN_SAMPLES

    council = Council()
    teach(council, MIN_SAMPLES - 10)
    assert council.blender_share(KEY) == 0.0
    teach(council, 1500, seed=2)
    assert council.blender_share(KEY) > 0.3


def test_learning_how_to_combine_beats_weighting_alone():
    from quorum import learning

    seeds = (1, 2, 3)
    with_blender = sum(teach(Council(), 1500, seed) for seed in seeds) / len(seeds)
    original = learning.MAX_SHARE
    learning.MAX_SHARE = 0.0  # the weighted vote on its own
    try:
        without = sum(teach(Council(), 1500, seed) for seed in seeds) / len(seeds)
    finally:
        learning.MAX_SHARE = original
    assert with_blender > without + 0.04  # the weighted vote lets the liar break ties the wrong way
    assert with_blender > 0.75


def test_blenders_survive_saving():
    from quorum.learning import Blender

    council = Council()
    teach(council, 300)
    again = Council()
    again.load_blenders(council.blender_state())
    assert again.blenders[KEY].weights == council.blenders[KEY].weights
    assert isinstance(again.blenders[KEY], Blender)
