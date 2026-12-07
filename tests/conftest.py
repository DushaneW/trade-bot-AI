"""Shared fixtures. Everything runs against a fake exchange (fake_exchange.py): no network, no keys."""
from __future__ import annotations

import numpy as np
import pytest
from fake_exchange import FakeExchange

from quorum import engine as engine_module
from quorum.bots import Series
from quorum.bus import Bus
from quorum.connectors import build
from quorum.engine import Engine
from quorum.models import Market
from quorum.security import Vault
from quorum.storage import Store

SYMBOLS = ["BTC/USDT", "ETH/USDT", "SOL/USDT"]


def series(close, spread: float = 0.002, volume: float = 100.0) -> Series:
    """A Series from closes, with highs and lows a little either side."""
    close = np.asarray(close, dtype=float)
    return Series(close * (1 + spread), close * (1 - spread), close, np.full(len(close), volume))


def trend(n: int = 300, start: float = 100.0, step: float = 0.002) -> np.ndarray:
    """A steady compounding trend; negative steps trend down."""
    return start * np.cumprod(np.full(n, 1 + step))


@pytest.fixture(autouse=True)
def fake_venue(monkeypatch):
    """Let accounts with venue "fake" connect to the fake exchange. Quorum itself knows only real venues."""
    def build_or_fake(account: dict, secrets: dict):
        if account["venue"] == "fake":
            return FakeExchange(Market(account["market"]))
        return build(account, secrets)
    monkeypatch.setattr(engine_module, "build", build_or_fake)


@pytest.fixture
def bus() -> Bus:
    return Bus(history=2000)


@pytest.fixture
async def engine(tmp_path, bus):
    """An engine with its loop stopped, so tests drive it step by step."""
    eng = Engine(Store(tmp_path / "q.db"), Vault(tmp_path), bus)
    await eng.start()
    eng._task.cancel()
    yield eng
    await eng.stop()


@pytest.fixture
async def team(engine):
    """A fake exchange account with the full team, the council running and prices loaded."""
    acc = await engine.add_account({"name": "Main account", "market": "crypto", "venue": "fake", "symbols": SYMBOLS})
    engine.create_team(acc.id, SYMBOLS, 400, ["trend_rider", "breakout"], "balanced")
    engine.start_council()
    await engine._tick_account(acc)
    # The fake exchange wanders into turbulence at random; order tests should not depend on the hour they run.
    engine.regime = {key: "noise" for key in engine.regime}
    return engine, acc
