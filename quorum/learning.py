"""How the council learns whom to trust, and how to combine what it hears.

Every directional reading is a prediction. After `horizon_bars` it is scored
against what the price actually did. Each analyst keeps three records:

  * overall,
  * per market (an analyst who reads BTC well may read SOL badly),
  * per regime (trend, revert, noise or shock, from `state.measure`: trend tools shine in trends and
    mislead in noise).

Records are not plain hit counts. A call counts for more when the analyst was
confident and when the move that followed was large, and older calls fade
(`DECAY` per call), so an analyst who stopped working loses its vote within a
few hundred calls instead of coasting on old wins.

The vote weight in a given market and regime blends the two specific records,
each shrunk toward the analyst's overall record until it has enough history of
its own. A handful of lucky calls in one corner cannot dominate the vote.
Volatility warnings are scored on whether the move that followed was unusually large.

On top of the weighted vote, each market has a small online logistic
regression (`Blender`) that learns how to combine the analysts' readings into
the chance of a rise. It can learn what weights cannot: that two analysts
agreeing means more than either alone, or that one analyst is reliably wrong and
should be read backwards. Its own calls are scored like an analyst's, and it only
gets a say in the vote once it has proven itself on that market.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .bots import Consensus, Reading
from .state import REGIMES

NEUTRAL_BAND = 0.15
MIN_WEIGHT, MAX_WEIGHT = 0.2, 2.0
PRIOR = 5       # pseudo-calls at 50% for the overall record
SHRINK = 15     # pseudo-calls at the overall accuracy for each specific record
DECAY = 0.995   # each new call shrinks the weight of everything before it; half-life about 140 calls

LEARN_RATE = 0.05
L2 = 0.001
MIN_SAMPLES = 150   # outcomes the blender must have learned from before it may vote
MAX_SHARE = 0.6     # the most the blender's view can make up of the final vote
BLENDER = "blender"  # reputation name for the blender's own record


def call_weight(confidence: float, move: float, typical: float) -> float:
    """How much one scored call counts: more for confident calls and for calls on big moves."""
    size = min(2.0, 0.5 + abs(move) / typical) if typical > 0 else 1.0
    return (0.5 + 0.5 * max(0.0, min(1.0, confidence))) * size


@dataclass
class Prediction:
    analyst_id: str
    key: str
    kind: str
    direction: float
    price: float
    typical_move: float  # expected absolute move over the horizon, as a fraction
    due_ts: int
    regime: str | None = None
    confidence: float = 1.0


@dataclass
class Sample:
    """What the analysts said about one market on one bar, waiting for the outcome."""
    key: str
    features: dict[str, float]
    price: float
    typical_move: float
    due_ts: int
    predicted: float  # the blender's chance of a rise when the sample was taken


@dataclass
class Reputation:
    hits: int = 0            # raw counts, for showing the owner
    calls: int = 0
    history: list[int] = field(default_factory=list)  # last results, 1 = right
    w_hits: float = 0.0      # weighted and fading counts the accuracy is computed from
    w_calls: float = 0.0

    @property
    def accuracy(self) -> float:
        return (self.w_hits + PRIOR) / (self.w_calls + 2 * PRIOR)

    @property
    def weight(self) -> float:
        return weight_of(self.accuracy)

    def shrunk(self, toward: float) -> float:
        """Accuracy pulled toward `toward` until this record has history of its own."""
        return (self.w_hits + SHRINK * toward) / (self.w_calls + SHRINK)

    def record(self, hit: bool, weight: float = 1.0) -> None:
        hit = bool(hit)  # numpy booleans would leak numpy ints into JSON
        self.calls += 1
        self.hits += hit
        self.w_hits = self.w_hits * DECAY + weight * hit
        self.w_calls = self.w_calls * DECAY + weight
        self.history = (self.history + [int(hit)])[-40:]

    def to_dict(self) -> dict:
        return {"hits": self.hits, "calls": self.calls, "history": self.history,
                "w_hits": self.w_hits, "w_calls": self.w_calls,
                "accuracy": self.accuracy, "weight": self.weight}

    @classmethod
    def from_dict(cls, d: dict) -> Reputation:
        hits, calls = d.get("hits", 0), d.get("calls", 0)
        # Records saved before weighting existed start from their plain counts.
        return cls(hits, calls, list(d.get("history", [])),
                   float(d.get("w_hits", hits)), float(d.get("w_calls", calls)))


def weight_of(accuracy: float) -> float:
    return max(MIN_WEIGHT, min(MAX_WEIGHT, 1 + (accuracy - 0.5) * 6))


@dataclass
class Blender:
    """Online logistic regression: analysts' signed readings in, chance of a rise out."""
    weights: dict[str, float] = field(default_factory=dict)
    bias: float = 0.0
    seen: int = 0

    def predict(self, features: dict[str, float]) -> float:
        z = self.bias + sum(self.weights.get(k, 0.0) * v for k, v in features.items())
        return 1 / (1 + math.exp(-max(-30.0, min(30.0, z))))

    def learn(self, features: dict[str, float], rose: bool, importance: float = 1.0) -> None:
        error = (1.0 if rose else 0.0) - self.predict(features)
        step = LEARN_RATE * importance
        for k, v in features.items():
            w = self.weights.get(k, 0.0)
            self.weights[k] = w + step * (error * v - L2 * w)
        self.bias += step * error
        self.seen += 1

    def to_dict(self) -> dict:
        return {"weights": self.weights, "bias": self.bias, "seen": self.seen}

    @classmethod
    def from_dict(cls, d: dict) -> Blender:
        return cls(dict(d.get("weights", {})), float(d.get("bias", 0.0)), int(d.get("seen", 0)))


class Council:
    def __init__(self, horizon_bars: int = 8, freshness_bars: int = 3) -> None:
        self.horizon_bars = horizon_bars
        self.freshness_bars = freshness_bars
        # "aid" for the overall record, "aid|m:<key>" per market, "aid|r:<regime>" per regime
        self.reputation: dict[str, Reputation] = {}
        self.latest: dict[tuple[str, str], tuple[int, Reading]] = {}  # (analyst, key) -> (ts, reading)
        self.pending: list[Prediction] = []
        self.blenders: dict[str, Blender] = {}
        self.samples: list[Sample] = []

    def rep(self, analyst_id: str, context: str | None = None) -> Reputation:
        name = analyst_id if context is None else f"{analyst_id}|{context}"
        return self.reputation.setdefault(name, Reputation())

    def trust(self, analyst_id: str, key: str | None = None, regime: str | None = None) -> float:
        """Vote weight for this analyst in this market and regime."""
        overall = self.rep(analyst_id).accuracy
        specific = []
        if key is not None:
            specific.append(self.rep(analyst_id, f"m:{key}").shrunk(overall))
        if regime is not None:
            specific.append(self.rep(analyst_id, f"r:{regime}").shrunk(overall))
        return weight_of(sum(specific) / len(specific) if specific else overall)

    def profile(self, analyst_id: str) -> dict:
        """Where this analyst is reliable and where it is not, for the dashboard and the Chair."""
        overall = self.rep(analyst_id).accuracy
        markets, regimes = [], []
        for name, rep in self.reputation.items():
            if not name.startswith(f"{analyst_id}|") or rep.calls == 0:
                continue
            ctx = name.split("|", 1)[1]
            row = {"name": ctx[2:], "accuracy": rep.shrunk(overall), "calls": rep.calls}
            (markets if ctx.startswith("m:") else regimes).append(row)
        markets.sort(key=lambda r: -r["calls"])
        order = {name: i for i, name in enumerate(REGIMES)}
        return {"markets": markets, "regimes": sorted(regimes, key=lambda r: order.get(r["name"], len(order)))}

    # ------------------------------------------------------------------ hearing and scoring

    def hear(self, analyst_id: str, key: str, reading: Reading, price: float,
             ts: int, bar_ms: int, atr_frac: float, regime: str | None = None) -> None:
        self.latest[(analyst_id, key)] = (ts, reading)
        if abs(reading.direction) < NEUTRAL_BAND:
            return
        typical = atr_frac * math.sqrt(self.horizon_bars)
        self.pending.append(Prediction(analyst_id, key, reading.kind, reading.direction, price,
                                       typical, ts + bar_ms * self.horizon_bars, regime, reading.confidence))
        if len(self.pending) > 5000:
            del self.pending[:1000]

    def observe(self, key: str, price: float, ts: int, bar_ms: int, atr_frac: float) -> None:
        """Once per closed bar and market: remember what the analysts said, to teach the blender later."""
        features = self._features(key, ts, bar_ms)
        if not features:
            return
        blender = self.blenders.setdefault(key, Blender())
        self.samples.append(Sample(key, features, price, atr_frac * math.sqrt(self.horizon_bars),
                                   ts + bar_ms * self.horizon_bars, blender.predict(features)))
        if len(self.samples) > 5000:
            del self.samples[:1000]

    def score(self, prices: dict[str, float], now: int) -> list[tuple[str, bool]]:
        """Resolve predictions and samples that are due. Returns (analyst_id, hit) pairs."""
        done, keep = [], []
        for p in self.pending:
            if p.due_ts > now or p.key not in prices:
                keep.append(p)
                continue
            ret = prices[p.key] / p.price - 1
            if p.kind == "risk":
                big = abs(ret) > p.typical_move
                hit = big if p.direction < 0 else not big
                weight = 0.5 + 0.5 * p.confidence
            else:
                hit = ret * p.direction > 0
                weight = call_weight(p.confidence, ret, p.typical_move)
            self.rep(p.analyst_id).record(hit, weight)
            self.rep(p.analyst_id, f"m:{p.key}").record(hit, weight)
            if p.regime:
                self.rep(p.analyst_id, f"r:{p.regime}").record(hit, weight)
            done.append((p.analyst_id, bool(hit)))
        self.pending = keep

        waiting = []
        for s in self.samples:
            if s.due_ts > now or s.key not in prices:
                waiting.append(s)
                continue
            ret = prices[s.key] / s.price - 1
            importance = min(2.0, 0.5 + abs(ret) / s.typical_move) if s.typical_move > 0 else 1.0
            # Score the call it made back then, before learning from the answer.
            if abs(s.predicted - 0.5) > 0.02 and ret != 0:
                self.rep(BLENDER, f"m:{s.key}").record((s.predicted > 0.5) == (ret > 0), importance)
            self.blenders.setdefault(s.key, Blender()).learn(s.features, ret > 0, importance)
        self.samples = waiting
        return done

    # ------------------------------------------------------------------ the vote

    def _features(self, key: str, now: int, bar_ms: int) -> dict[str, float]:
        horizon = bar_ms * self.freshness_bars
        return {aid: r.direction * r.confidence for (aid, k), (ts, r) in self.latest.items()
                if k == key and now - ts <= horizon and r.kind != "risk"}

    def blender_share(self, key: str) -> float:
        """How much of the vote the blender has earned on this market: nothing until it has proven itself."""
        blender = self.blenders.get(key)
        record = self.reputation.get(f"{BLENDER}|m:{key}")
        if not blender or blender.seen < MIN_SAMPLES or not record or record.calls < MIN_SAMPLES // 2:
            return 0.0
        return max(0.0, min(MAX_SHARE, (record.accuracy - 0.5) * 4))

    def consensus(self, key: str, now: int, bar_ms: int, regime: str | None = None) -> Consensus:
        horizon = bar_ms * self.freshness_bars
        num = den = risk_num = risk_den = 0.0
        voices = []
        for (analyst_id, k), (ts, r) in self.latest.items():
            if k != key or now - ts > horizon:
                continue
            w = self.trust(analyst_id, key, regime)
            voices.append({"analyst": analyst_id, "kind": r.kind, "direction": r.direction,
                           "confidence": r.confidence, "weight": w, "note": r.note})
            if r.kind == "risk":
                risk_num += w * r.confidence * max(-r.direction, 0)
                risk_den += w
            else:
                num += w * r.confidence * r.direction
                den += w * r.confidence
        weighted = num / den if den else 0.0
        learned, share = None, 0.0
        blender = self.blenders.get(key)
        if blender and blender.seen:
            features = self._features(key, now, bar_ms)
            if features:
                learned = 2 * blender.predict(features) - 1
                share = self.blender_share(key)
        direction = weighted if learned is None else (1 - share) * weighted + share * learned
        return Consensus(
            direction=direction,
            risk_off=min(risk_num / risk_den, 1.0) if risk_den else 0.0,
            voices=voices,
            learned=learned,
            learned_share=share,
        )

    # ------------------------------------------------------------------ persistence

    def blender_state(self) -> dict:
        return {key: b.to_dict() for key, b in self.blenders.items()}

    def load_blenders(self, state: dict) -> None:
        self.blenders = {key: Blender.from_dict(d) for key, d in (state or {}).items()}
