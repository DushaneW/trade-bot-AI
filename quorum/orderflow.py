"""Order flow for the terminal: a tape of public trades per market, and the footprint built from it.

A footprint splits each candle into price levels and counts what traded at each one: volume that hit the bid
(sellers crossing the spread) and volume that lifted the ask (buyers crossing). Only the exchange's own trade
feed can say which side was the aggressor, so a footprint exists only for the stretch the tape has covered
without a gap. Bars before that, or straddling a gap, are drawn as plain candles.
"""
from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field

from .models import Candle, Trade

TAPE_MAX = 80_000      # trades kept per market; a busy BTC pair fills this in a few hours
TAPE_IDLE_S = 300      # a tape nobody has looked at for five minutes is dropped
IMBALANCE = 3.0        # ask at a level against bid one level below (or the reverse), the usual 3:1
BACKFILL_BARS = 3      # a new tape starts this many bars back, so the footprint is not empty on open
CATCH_UP_REQUESTS = 4  # trade requests per refresh while the tape is behind


@dataclass
class Tape:
    trades: deque[Trade] = field(default_factory=lambda: deque(maxlen=TAPE_MAX))
    covered_from: int | None = None   # first ms from which no trade is missing
    viewed: float = field(default_factory=time.time)
    _last_ts: int = -1
    _last_ids: set[str] = field(default_factory=set)

    @property
    def since(self) -> int | None:
        return self._last_ts if self._last_ts >= 0 else None

    def add(self, batch: list[Trade], limit_hit: bool) -> None:
        """Append a fetched batch, oldest first. `limit_hit` means the venue returned as many trades as it
        allows per request, so trades between the previous batch and this one may be missing."""
        fresh = [t for t in batch if t.ts > self._last_ts or (t.ts == self._last_ts and t.id not in self._last_ids)]
        if not fresh:
            return
        if self.covered_from is None or (limit_hit and batch[0].ts > self._last_ts):
            # The first batch, or a full one that starts after the last trade we had: anything in between may be
            # missing, so coverage restarts at the oldest trade we can vouch for.
            self.covered_from = fresh[0].ts
        self.trades.extend(fresh)
        if self.trades and self.trades[0].ts > self.covered_from:
            self.covered_from = self.trades[0].ts  # the oldest trades fell off the end
        newest = fresh[-1].ts
        if newest != self._last_ts:
            self._last_ids = set()
        self._last_ts = newest
        self._last_ids |= {t.id for t in fresh if t.ts == newest}


def nice_step(candles: list[Candle], rows: int = 10) -> float:
    """A round price step that splits a typical candle into about `rows` levels: 1, 2, 2.5 or 5 times 10^k."""
    ranges = sorted(c.high - c.low for c in candles[-60:] if c.high > c.low)
    if not ranges:
        return 0.0
    raw = ranges[len(ranges) // 2] / rows
    power = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * power:
            return m * power
    return 10 * power


def footprint(trades: list[Trade] | deque[Trade], bar_ms: int, step: float, covered_from: int | None,
              first_bar: int) -> dict[int, dict]:
    """Per bar start (ms): levels [[price, hit bid, lifted ask], ...] high to low, volume, delta, point of control
    and the levels where one side outweighed the other diagonally by IMBALANCE or more."""
    if covered_from is None or step <= 0 or bar_ms <= 0:
        return {}
    complete_from = math.ceil(covered_from / bar_ms) * bar_ms  # the first bar the tape saw from its open
    bars: dict[int, dict[float, list[float]]] = {}
    for t in trades:
        start = t.ts // bar_ms * bar_ms
        if start < complete_from or start < first_bar:
            continue
        level = round(math.floor(t.price / step + 1e-9) * step, 10)
        cell = bars.setdefault(start, {}).setdefault(level, [0.0, 0.0])
        cell[1 if t.buy else 0] += t.qty
    out = {}
    for start, levels in bars.items():
        rows = sorted(([p, b, a] for p, (b, a) in levels.items()), reverse=True)
        bid, ask = sum(r[1] for r in rows), sum(r[2] for r in rows)
        poc = max(rows, key=lambda r: r[1] + r[2])[0]
        buyers, sellers = [], []
        for i, (price, b, a) in enumerate(rows):
            below = rows[i + 1][1] if i + 1 < len(rows) else 0.0   # bid one level lower
            above = rows[i - 1][2] if i > 0 else 0.0               # ask one level higher
            if a > 0 and below > 0 and a >= IMBALANCE * below:
                buyers.append(price)
            if b > 0 and above > 0 and b >= IMBALANCE * above:
                sellers.append(price)
        out[start] = {"levels": rows, "volume": bid + ask, "delta": ask - bid, "poc": poc,
                      "buy_imbalance": buyers, "sell_imbalance": sellers}
    return out
