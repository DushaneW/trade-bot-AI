"""The engine: one event loop that feeds markets to bots and orders to brokers.

Per account, on every new closed bar:
  1. analysts read the market and publish signals on the bus,
  2. the council scores old predictions and rebuilds consensus,
  3. traders decide; their intents pass the risk manager; fills are booked.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

import numpy as np

from . import indicators as ta
from .bots import ANALYSTS, STRATEGIES, TRADERS, Analyst, PositionView, Series, Trader
from .bus import Bus
from .connectors import Connector, KeyCheck, build
from .connectors.base import StopState
from .learning import Council, Reputation
from .ledger import Ledger
from .models import Fill, Market, Mode, Side, Signal, new_id, now_ms
from .orderflow import BACKFILL_BARS, CATCH_UP_REQUESTS, TAPE_IDLE_S, Tape, footprint, nice_step
from .postmortem import diagnose
from .risk import CORRELATED, PROFILES, RiskLimits, RiskManager, conviction, record_scale, tail_room, vol_scale
from .security import Vault, mask
from .state import MarketState, measure
from .stats import describe, trade_returns
from .storage import Store

log = logging.getLogger(__name__)

EQUITY_EVERY_S = 10
MAX_ORDERS_PER_MINUTE = 30  # more than this is a loop, not trading: trip the kill switch
MAX_FAILURES = 5            # failed orders within five minutes that trip it too
TAIL_BARS = 500             # history the tail-loss check simulates from
RECONCILE_S = 300           # how often the books are compared with the exchange
RECONCILE_TOLERANCE = 0.02  # fees taken in the coin and rounding leave the exchange slightly short
STALE_AFTER_S = 180   # no market data for this long counts as an outage
STOP_CHECK_S = 20     # how often resting exchange stops are looked up
STOP_MARGIN = 0.005   # the exchange stop sits this much past the trader's own stop: a backup, not a rival
STOP_RETRY_S = 300    # after a refused stop, wait this long before trying again
HISTORY_BARS = 760   # enough for multi-timeframe analysts
WINDOW_BARS = 220    # what most strategies look at
PAPER_REMOVED = ("Paper trading was removed in this version. This trader now places real orders, so it was "
                 "paused. Check its budget, then press Resume.")


class ConfigError(ValueError):
    """Raised for user-correctable configuration problems; surfaced as HTTP 400."""


@dataclass
class AccountRuntime:
    record: dict[str, Any]
    connector: Connector
    status: KeyCheck | None = None
    last_poll: float = 0.0
    last_stop_check: float = 0.0
    last_reconcile: float = 0.0
    last_data: float = 0.0  # wall-clock time of the last successful market data fetch
    error: str | None = None

    @property
    def id(self) -> str:
        return self.record["id"]

    @property
    def market(self) -> Market:
        return Market(self.record["market"])

    def public(self) -> dict:
        r = self.record
        return {
            "id": r["id"], "name": r["name"], "market": r["market"], "venue": r["venue"],
            "symbols": r["symbols"], "key_hint": r.get("key_hint", ""),
            "status": None if not self.status else {
                "ok": self.status.ok, "can_trade": self.status.can_trade,
                "can_withdraw": self.status.can_withdraw, "message": self.status.message,
                "balance": self.status.balance_quote,
            },
            "error": self.error,
            "data_age": round(time.time() - self.last_data) if self.last_data else None,
        }

    def stale(self, now: float | None = None) -> bool:
        """True when prices have not arrived for a while, so decisions run on old data."""
        if not self.last_data:
            return False
        limit = max(STALE_AFTER_S, self.connector.poll_seconds * 3)
        return (now or time.time()) - self.last_data > limit


@dataclass
class BotRuntime:
    config: dict[str, Any]
    strategy: Analyst | Trader
    ledger: Ledger | None = None
    limits: RiskLimits = field(default_factory=RiskLimits)
    paused_reason: str | None = None
    paused_kind: str | None = None
    day: str = ""
    day_start: float = 0.0
    week: str = ""
    week_start: float = 0.0
    last_action: str = ""

    @property
    def id(self) -> str:
        return self.config["id"]

    @property
    def is_trader(self) -> bool:
        return self.strategy.role == "trader"

    @property
    def keys(self) -> list[str]:
        return [f"{self.config['account_id']}:{s}" for s in self.config["symbols"]]

    @property
    def mode(self) -> Mode:
        return Mode.LIVE

    @property
    def size_mult(self) -> float:
        return float(self.config.get("size_mult", 1.0))

    @property
    def active(self) -> bool:
        return self.config.get("enabled", True) and self.paused_reason is None


class Engine:
    def __init__(self, store: Store, vault: Vault, bus: Bus) -> None:
        self.store, self.vault, self.bus = store, vault, bus
        self.risk = RiskManager()
        self.council = Council()
        self.accounts: dict[str, AccountRuntime] = {}
        self.tapes: dict[str, Tape] = {}  # trade tapes for markets open in the terminal
        self.bots: dict[str, BotRuntime] = {}
        self.series: dict[str, Series] = {}
        self.prices: dict[str, float] = {}
        self.bar_ms: dict[str, int] = {}
        self.last_bar: dict[str, int] = {}
        self._task: asyncio.Task | None = None
        self._last_equity = 0.0
        self.running = False  # the owner's go signal; until then nothing analyses or trades
        self.regime: dict[str, str] = {}  # key -> "trend" | "revert" | "noise" | "shock", refreshed every bar
        self.market_state: dict[str, MarketState | None] = {}
        self.last_said: dict[str, dict[str, Any]] = {}  # bot id -> latest thing it said or did
        self.correlation: dict[str, dict[tuple[str, str], float]] = {}  # account id -> pairwise return correlation
        self.exchange_stops = True  # keep a backup stop resting on the exchange for every open position
        self._stop_errors: dict[tuple[str, str], tuple[str, float]] = {}
        self._orders: deque[float] = deque()
        self._edge_cache: dict[tuple, dict] = {}
        self._failures: deque[float] = deque()
        self.skipped: list[str] = []  # saved bots whose strategy plugin is missing
        bus.subscribe("*", self._remember)

    def _remember(self, msg: dict) -> None:
        d, topic = msg["data"], msg["topic"]
        if topic == "signal":
            bot, text = d["source"], f"{d['instrument_key'].split(':', 1)[1]}: {d['note']}"
        elif topic == "fill":
            verb = "Bought" if d["side"] == "buy" else "Sold"
            bot, text = d["bot_id"], f"{verb} {d['instrument_key'].split(':', 1)[1]} at {d['price']:.6g}. {d['reason']}"
        elif topic == "rejected":
            bot, text = d["bot"], f"Order refused: {d['reason']}"
        elif topic == "bot" and d.get("event") == "paused":
            bot, text = d["bot"], f"Paused: {d['reason']}"
        elif topic == "stop" and d.get("event") == "placed":
            symbol = d["key"].split(":", 1)[1]
            bot, text = d["bot"], f"Backup stop for {symbol} resting on the exchange at {d['price']:.6g}"
        else:
            return
        self.last_said[bot] = {"ts": msg["ts"], "text": text, "topic": topic}

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        """Load saved state. Nothing trades until the owner starts the council."""
        for rec in self.store.accounts():
            try:
                await self._mount_account(rec)
            except ValueError as exc:  # saved by an older version: the simulator or a testnet account
                log.warning("Skipping account %s: %s", rec["id"], exc)
        for aid, data in self.store.reputations().items():
            self.council.reputation[aid] = Reputation.from_dict(data)
        self.council.load_blenders(self.store.setting("council_blenders", {}))
        self.exchange_stops = bool(self.store.setting("exchange_stops", True))
        for cfg in self.store.bots():
            if cfg["strategy"] not in STRATEGIES:
                # A strategy plugin was removed. Keep the record so restoring the file brings the bot back.
                log.warning("Skipping bot %s: strategy %r is not installed", cfg["id"], cfg["strategy"])
                self.skipped.append(cfg.get("name") or cfg["id"])
                continue
            if cfg["account_id"] not in self.accounts:
                log.warning("Skipping bot %s: its account was not loaded", cfg["id"])
                self.skipped.append(cfg.get("name") or cfg["id"])
                continue
            self._mount_bot(cfg)
        self._hire_new_analysts()
        self.running = bool(self.store.setting("council_running", False)) and bool(self.bots)
        self._task = asyncio.create_task(self._run(), name="quorum-engine")

    def start_council(self) -> None:
        if not any(b.is_trader for b in self.bots.values()):
            raise ConfigError("There is no team yet. Finish the setup with the Chair first")
        self.running = True
        self._release_kill_switch()
        self.store.set_setting("council_running", True)
        self.bus.publish("council", {"running": True})

    async def stop_council(self, close_positions: bool) -> None:
        """Stop analysis and new trades. Open positions keep their stop losses unless closed here."""
        if close_positions:
            for bot in list(self.bots.values()):
                await self.close_positions(bot.id, "Council stopped by owner")
        self.running = False
        self.store.set_setting("council_running", False)
        self.bus.publish("council", {"running": False, "closed": close_positions})

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._persist()
        for acc in self.accounts.values():
            await acc.connector.close()

    def create_team(self, account_id: str, symbols: list[str], budget: float,
                    traders: list[str] | None = None, profile: str = "balanced") -> list[BotRuntime]:
        """Assemble the council on one account: every analyst, the chosen traders, budget split evenly."""
        if self.bots:
            raise ConfigError("A team already exists")
        traders = [t for t in (traders or list(TRADERS)) if t in TRADERS]
        if not traders:
            raise ConfigError("Pick at least one trader")
        share = round(budget / len(traders), 2)
        floor = self.min_trader_budget(account_id, symbols)
        if share < floor:
            raise ConfigError(f"{share:g} per trader is too little: each needs at least {floor:g} to place orders "
                              "above the exchange minimum. Pick fewer traders or raise the budget")
        market = self.accounts[account_id].market.value
        created = [self.create_bot({"strategy": k, "account_id": account_id, "symbols": symbols})
                   for k, cls in ANALYSTS.items() if market in cls.markets]
        for key in traders:
            created.append(self.create_bot({"strategy": key, "account_id": account_id, "symbols": symbols,
                                             "budget": share, "profile": profile}))
        return created

    def _hire_new_analysts(self) -> None:
        """Analysts added in an update or as a plugin join every team that already exists."""
        for acc_id, acc in self.accounts.items():
            team = [b for b in self.bots.values() if b.config["account_id"] == acc_id]
            if not any(not b.is_trader for b in team):
                continue  # no team on this account yet; setup will hire everyone
            have = {b.config["strategy"] for b in team}
            symbols = sorted({s for b in team for s in b.config["symbols"]})
            for key, cls in ANALYSTS.items():
                if key not in have and acc.market.value in cls.markets:
                    bot = self.create_bot({"strategy": key, "account_id": acc_id, "symbols": symbols})
                    log.info("Hired new analyst %s on %s", bot.config["name"], acc_id)

    def min_order_value(self, account_id: str, symbol: str) -> float:
        """The larger of our own floor and what the exchange accepts, with a little headroom."""
        acc = self.accounts.get(account_id)
        venue_min = acc.connector.min_order_value(symbol) if acc else 0.0
        return max(RiskLimits().min_order_value, venue_min * 1.1)

    def min_trader_budget(self, account_id: str, symbols: list[str]) -> float:
        """A trader must afford a few minimum orders, otherwise every entry gets refused."""
        worst = max((self.min_order_value(account_id, s) for s in symbols), default=RiskLimits().min_order_value)
        return round(worst * 3, 2)

    # ------------------------------------------------------------------ accounts

    async def _mount_account(self, rec: dict) -> AccountRuntime:
        secrets = self.vault.open(rec.get("secrets", ""))
        acc = AccountRuntime(rec, build(rec, secrets))
        self.accounts[acc.id] = acc
        await self.check_account(acc.id)
        return acc

    def set_account_symbols(self, account_id: str, symbols: list[str]) -> None:
        acc = self.accounts[account_id]
        clean = [s.strip() for s in symbols if s.strip()]
        if not clean:
            raise ConfigError("Pick at least one market")
        acc.record["symbols"] = clean
        self.store.save_account(acc.record)

    async def add_account(self, data: dict, require_ok: bool = False) -> AccountRuntime:
        market = data.get("market")
        if market not in {m.value for m in Market}:
            raise ConfigError("Choose crypto, stocks or forex")
        symbols = [s.strip() for s in data.get("symbols", []) if s.strip()]
        if not symbols:
            raise ConfigError("Add at least one symbol to watch")
        secrets = {k: str(data[k]).strip() for k in ("api_key", "secret", "password", "account_id", "host", "port",
                                                     "client_id") if data.get(k)}
        rec = {
            "id": new_id("acc"), "name": data.get("name") or data["venue"].title(),
            "market": market, "venue": data["venue"], "sandbox": False,
            "secrets": self.vault.seal(secrets) if secrets else "",
            "symbols": symbols, "created": now_ms(),
        }
        try:
            acc = await self._mount_account(rec)
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        if require_ok and not (acc.status and acc.status.ok):
            # Do not keep a half-connected account around; the owner fixes the key and tries again.
            self.accounts.pop(acc.id, None)
            await acc.connector.close()
            raise ConfigError(acc.status.message if acc.status else "The account did not respond")
        rec["key_hint"] = mask(secrets.get("api_key", ""))
        self.store.save_account(rec)
        self.bus.publish("account", {"event": "added", "account": acc.public()})
        return acc

    async def check_account(self, account_id: str) -> KeyCheck:
        acc = self.accounts[account_id]
        try:
            acc.status = await acc.connector.check()
            acc.error = None if acc.status.ok else acc.status.message
        except Exception as exc:
            log.exception("Account check failed for %s", account_id)
            acc.status = KeyCheck(False, False, None, str(exc))
            acc.error = str(exc)
        return acc.status

    async def remove_account(self, account_id: str) -> None:
        if any(b.config["account_id"] == account_id for b in self.bots.values()):
            raise ConfigError("Delete or move the bots using this account first")
        acc = self.accounts.pop(account_id)
        await acc.connector.close()
        self.store.delete_account(account_id)

    # ------------------------------------------------------------------ bots

    def _mount_bot(self, cfg: dict) -> BotRuntime:
        cls = STRATEGIES[cfg["strategy"]]
        bot = BotRuntime(cfg, cls(cfg.get("params")), limits=RiskLimits.from_dict(cfg.get("limits")))
        if bot.is_trader:
            state = cfg.get("ledger")
            if cfg.get("mode") == "paper":
                # Saved by an older version. Its paper positions never existed on the exchange, so start clean
                # and make the owner look before this trader places its first real order.
                state = None
                cfg["enabled"] = False
                cfg.pop("mode")
                self.last_said[bot.id] = {"ts": now_ms(), "text": PAPER_REMOVED, "topic": "bot"}
            bot.ledger = Ledger.from_state(state) if state else Ledger(float(cfg["budget"]))
            # Where today and this week started, so a restart does not hand out a fresh loss allowance.
            periods = cfg.get("periods") or {}
            bot.day, bot.day_start = periods.get("day", ""), float(periods.get("day_start", 0.0))
            bot.week, bot.week_start = periods.get("week", ""), float(periods.get("week_start", 0.0))
        self.bots[bot.id] = bot
        return bot

    def create_bot(self, data: dict) -> BotRuntime:
        strategy = data.get("strategy")
        if strategy not in STRATEGIES:
            raise ConfigError(f"Unknown strategy: {strategy}")
        account_id = data.get("account_id")
        if account_id not in self.accounts:
            raise ConfigError("Pick an account for this bot")
        allowed = set(self.accounts[account_id].record["symbols"])
        symbols = [s for s in data.get("symbols", []) if s in allowed]
        if not symbols:
            raise ConfigError("Pick at least one symbol the account watches")
        cls = STRATEGIES[strategy]
        cfg = {
            "id": new_id("bot"),
            "name": self._unique_name(str(data.get("name") or cls.persona).strip()[:40]),
            "strategy": strategy,
            "account_id": account_id,
            "symbols": symbols,
            "params": {k: float(v) for k, v in (data.get("params") or {}).items() if k in cls.defaults},
            "enabled": True,
            "created": now_ms(),
        }
        if cls.role == "trader":
            self._require_tradable(account_id)
            budget = float(data.get("budget") or 0)
            if budget <= 0:
                raise ConfigError("Give the trader a budget above zero")
            profile = data.get("profile") or "balanced"
            if profile not in PROFILES:
                raise ConfigError(f"Unknown risk profile: {profile}")
            base = PROFILES[profile]["limits"].to_dict()
            cfg["budget"] = budget
            cfg["profile"] = profile
            cfg["size_mult"] = PROFILES[profile]["size"]
            cfg["limits"] = RiskLimits.from_dict({**base, **(data.get("limits") or {})}).to_dict()
        bot = self._mount_bot(cfg)
        self._save_bot(bot)
        self.bus.publish("bot", {"event": "created", "bot": bot.id, "name": cfg["name"]})
        return bot

    def _unique_name(self, name: str) -> str:
        taken = {b.config["name"] for b in self.bots.values()}
        if name not in taken:
            return name
        n = 2
        while f"{name} {n}" in taken:
            n += 1
        return f"{name} {n}"

    def update_bot(self, bot_id: str, data: dict) -> BotRuntime:
        bot = self.bots[bot_id]
        if "name" in data and str(data["name"]).strip():
            bot.config["name"] = str(data["name"]).strip()[:40]
        if "enabled" in data:
            bot.config["enabled"] = bool(data["enabled"])
            if data["enabled"]:
                bot.paused_reason = bot.paused_kind = None
        if "profile" in data and bot.is_trader:
            profile = str(data["profile"])
            if profile not in PROFILES:
                raise ConfigError(f"Unknown risk profile: {profile}")
            bot.limits = PROFILES[profile]["limits"]
            bot.config.update(profile=profile, size_mult=PROFILES[profile]["size"], limits=bot.limits.to_dict())
        if "limits" in data and bot.is_trader:
            bot.limits = RiskLimits.from_dict({**bot.limits.to_dict(), **data["limits"]})
            bot.config["limits"] = bot.limits.to_dict()
        if "budget" in data and bot.is_trader:
            self._set_budget(bot, float(data["budget"]))
        self._save_bot(bot)
        self.bus.publish("bot", {"event": "updated", "bot": bot.id, "name": bot.config["name"]})
        return bot

    def _require_tradable(self, account_id: str) -> None:
        """Traders place real orders, so their account must be verified, able to trade and unable to withdraw."""
        st = self.accounts[account_id].status
        if not st or not st.ok or not st.can_trade:
            raise ConfigError("This account's key isn't verified for trading. "
                              "Check the connection on the Accounts page")
        if st.can_withdraw:
            raise ConfigError("This account's key can withdraw funds. Create a trade-only key")

    def _set_budget(self, bot: BotRuntime, budget: float) -> None:
        assert bot.ledger is not None
        if budget <= 0:
            raise ConfigError("Budget must be above zero")
        delta = budget - bot.ledger.budget
        if bot.ledger.cash + delta < 0:
            raise ConfigError("Budget cannot go below the money already in open positions")
        bot.ledger.budget = budget
        bot.ledger.cash += delta
        bot.config["budget"] = budget

    def delete_bot(self, bot_id: str) -> None:
        bot = self.bots[bot_id]
        if bot.ledger and any(p.is_open for p in bot.ledger.positions.values()):
            raise ConfigError("This trader still holds positions on the exchange. Close them first")
        del self.bots[bot_id]
        self.store.delete_bot(bot_id)
        self.bus.publish("bot", {"event": "deleted", "bot": bot_id})

    async def close_positions(self, bot_id: str, reason: str = "Closed by user") -> None:
        bot = self.bots[bot_id]
        if not bot.ledger:
            return
        for key, pos in list(bot.ledger.positions.items()):
            if pos.is_open:
                side = Side.SELL if pos.qty > 0 else Side.BUY
                await self._execute(bot, key, side, abs(pos.qty), reason, force=True)

    def _save_bot(self, bot: BotRuntime) -> None:
        if bot.ledger:
            bot.config["ledger"] = bot.ledger.to_state()
        self.store.save_bot(bot.id, bot.config)

    def _persist(self) -> None:
        for bot in self.bots.values():
            self._save_bot(bot)
        for aid, rep in self.council.reputation.items():
            self.store.save_reputation(aid, rep.to_dict())
        self.store.set_setting("council_blenders", self.council.blender_state())

    # ------------------------------------------------------------------ kill switch

    async def halt(self, on: bool, flatten: bool = False, reason: str = "Owner") -> None:
        if on:
            self.risk.halted = True
        else:
            self._release_kill_switch()
        if on and flatten:
            for bot in self.bots.values():
                await self.close_positions(bot.id, "Kill switch")
        self.bus.publish("halt", {"on": on, "flatten": flatten, "reason": reason if on else None})

    def _release_kill_switch(self) -> None:
        """Lift the kill switch and start the breaker's count afresh, so the old burst does not trip it again."""
        self.risk.halted = False
        self._orders.clear()
        self._failures.clear()

    def _tail_room(self, bot: BotRuntime, key: str, side: Side, money: float, equity: float) -> float | None:
        """Exposure the tail-loss budget (the daily loss allowance) still allows in `key`."""
        assert bot.ledger is not None
        returns = {k: np.diff(np.log(s.close[-TAIL_BARS:])) for k in bot.keys
                   if (s := self.series.get(k)) is not None and len(s) > 30}
        if key not in returns:
            return None
        values = {k: p.qty * self.prices.get(k, p.avg_price) for k, p in bot.ledger.positions.items() if p.is_open}
        signed = money if side == Side.BUY else -money
        return tail_room(values, returns, key, signed, equity * bot.limits.daily_loss_pct)

    async def _circuit_breaker(self, failed: bool) -> bool:
        """Count orders and failures; trip the kill switch on a burst. True when trading must stop."""
        now = time.monotonic()
        (self._failures if failed else self._orders).append(now)
        while self._orders and now - self._orders[0] > 60:
            self._orders.popleft()
        while self._failures and now - self._failures[0] > 300:
            self._failures.popleft()
        if len(self._orders) > MAX_ORDERS_PER_MINUTE:
            why = f"Circuit breaker: {len(self._orders)} orders in a minute"
        elif len(self._failures) >= MAX_FAILURES:
            why = f"Circuit breaker: {len(self._failures)} failed orders in five minutes"
        else:
            return False
        if not self.risk.halted:
            log.error(why)
            await self.halt(True, reason=why)
        return True

    # ------------------------------------------------------------------ main loop

    async def _run(self) -> None:
        while True:
            started = time.monotonic()
            for acc in list(self.accounts.values()):
                if started - acc.last_poll >= acc.connector.poll_seconds:
                    acc.last_poll = started
                    try:
                        if self.running:
                            await self._tick_account(acc)
                        else:
                            await self._guard_open_positions(acc)
                        acc.error = None if (acc.status and acc.status.ok) else acc.error
                        acc.last_data = time.time()
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        acc.error = f"Market data failed: {exc}"
                        log.warning("Tick failed for %s: %s", acc.id, exc)
                if started - acc.last_stop_check >= STOP_CHECK_S:
                    acc.last_stop_check = started
                    try:
                        await self._check_stops(acc)
                        if started - acc.last_reconcile >= RECONCILE_S:
                            acc.last_reconcile = started
                            await self.reconcile(acc)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        log.warning("Stop check failed for %s: %s", acc.id, exc)
            if time.time() - self._last_equity >= EQUITY_EVERY_S:
                self._last_equity = time.time()
                self._record_equity()
            await asyncio.sleep(0.5)

    async def _guard_open_positions(self, acc: AccountRuntime) -> None:
        """While the council is stopped nothing analyses or opens trades, but stop losses still hold."""
        held = {key.split(":", 1)[1] for b in self.bots.values() if b.ledger and b.config["account_id"] == acc.id
                for key, pos in b.ledger.positions.items() if pos.is_open}
        for symbol in held:
            candles = await acc.connector.candles(symbol, 2)
            if candles:
                key = f"{acc.id}:{symbol}"
                self.prices[key] = candles[-1].close
                await self._guard_stops(key)

    def _watched(self, acc: AccountRuntime) -> set[str]:
        return {s for b in self.bots.values() if b.config["account_id"] == acc.id for s in b.config["symbols"]}

    async def _tick_account(self, acc: AccountRuntime) -> None:
        fresh: dict[str, Series] = {}
        for symbol in self._watched(acc):
            key = f"{acc.id}:{symbol}"
            candles = await acc.connector.candles(symbol, HISTORY_BARS)
            if len(candles) < 3:
                continue
            self.prices[key] = candles[-1].close
            closed = candles[:-1] if acc.connector.partial_last_bar else candles
            self.bar_ms[key] = closed[-1].ts - closed[-2].ts
            if closed[-1].ts == self.last_bar.get(key):
                await self._guard_stops(key)
                continue
            self.last_bar[key] = closed[-1].ts
            extra = await acc.connector.extras(symbol) if self._wants_extras(acc) else {}
            self.series[key] = fresh[key] = Series(*ta.arrays(closed), extra=extra)
            s = fresh[key]
            self.market_state[key] = measure(s.high, s.low, s.close, s.volume)
            self.regime[key] = self.market_state[key].regime if self.market_state[key] else "noise"
            self.bus.publish("bar", {"key": key, "close": closed[-1].close, "ts": closed[-1].ts}, keep=False)
        if not fresh:
            return
        mine = {k: s.close for k, s in self.series.items() if k.startswith(f"{acc.id}:")}
        self.correlation[acc.id] = ta.correlations(mine)

        now = now_ms()
        for aid, hit in self.council.score(self.prices, now):
            self.bus.publish("score", {"analyst": aid, "hit": hit, "weight": self.council.rep(aid).weight},
                             keep=False)

        analysts = [b for b in self.bots.values()
                    if not b.is_trader and b.active and b.config["account_id"] == acc.id]
        for bot in analysts:
            assert isinstance(bot.strategy, Analyst)
            watched = {k: fresh[k].tail(bot.strategy.lookback) for k in bot.keys if k in fresh}
            if not watched:
                continue
            for key, reading in bot.strategy.read_all(watched).items():
                s = fresh[key].tail(WINDOW_BARS)
                atr_frac = float(ta.atr(s.high, s.low, s.close)[-1] / s.price)
                self.council.hear(bot.id, key, reading, s.price, now, self.bar_ms[key], atr_frac, self.regime.get(key))
                sig = Signal(bot.id, key, reading.kind, reading.direction, reading.confidence,
                             reading.note, s.price)
                self.bus.publish("signal", {**sig.to_dict(), "bot_name": bot.config["name"]})

        for key, s in fresh.items():  # what everyone said on this bar, for the blender to learn from
            w = s.tail(WINDOW_BARS)
            atr_frac = float(ta.atr(w.high, w.low, w.close)[-1] / s.price)
            self.council.observe(key, s.price, now, self.bar_ms[key], atr_frac)

        traders = [b for b in self.bots.values() if b.is_trader and b.config["account_id"] == acc.id]
        for bot in traders:
            await self._tick_trader(bot, fresh, now)

    def _wants_extras(self, acc: AccountRuntime) -> bool:
        return any(b.active and not b.is_trader and b.config["account_id"] == acc.id
                   and getattr(b.strategy, "needs_extras", False) for b in self.bots.values())

    def _correlated_exposure(self, bot: BotRuntime, key: str) -> float:
        """Money this trader already has in other markets that move with `key`, weighted by how closely."""
        assert bot.ledger is not None
        corr = self.correlation.get(bot.config["account_id"], {})
        total = 0.0
        for other, pos in bot.ledger.positions.items():
            if other == key or not pos.is_open:
                continue
            rho = corr.get((key, other), 0.0)
            # Both long and clearly moving together: one bet, twice. Loosely related markets are not counted.
            if rho >= CORRELATED and pos.qty > 0:
                total += abs(pos.qty) * self.prices.get(other, pos.avg_price) * rho
        return total

    async def _guard_stops(self, key: str) -> None:
        """Between bars, still enforce stop losses on the live price."""
        for bot in self.bots.values():
            if bot.ledger and key in bot.keys and bot.ledger.position(key).is_open:
                reason = self.risk.stop_triggered(bot.ledger, bot.limits, key, self.prices[key])
                if reason:
                    pos = bot.ledger.position(key)
                    await self._execute(bot, key, Side.SELL if pos.qty > 0 else Side.BUY,
                                        abs(pos.qty), reason, force=True)

    async def _tick_trader(self, bot: BotRuntime, fresh: dict[str, Series], now: int) -> None:
        assert bot.ledger is not None and isinstance(bot.strategy, Trader)
        if not bot.config.get("enabled", True):
            return
        equity = bot.ledger.equity(self.prices)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if bot.day != today:
            bot.day, bot.day_start = today, equity
            if bot.paused_kind == "daily":
                bot.paused_reason = bot.paused_kind = None  # new day, new allowance
        week = datetime.now(timezone.utc).strftime("%G-W%V")
        if bot.week != week:
            bot.week, bot.week_start = week, equity
            if bot.paused_kind == "weekly":
                bot.paused_reason = bot.paused_kind = None
        bot.config["periods"] = {"day": bot.day, "day_start": bot.day_start,
                                 "week": bot.week, "week_start": bot.week_start}
        if bot.paused_reason:
            return
        breach = self.risk.check_bot(bot.ledger, bot.limits, equity, bot.day_start, bot.week_start)
        if breach:
            bot.paused_kind, bot.paused_reason = breach
            await self.close_positions(bot.id, bot.paused_reason)
            self.bus.publish("bot", {"event": "paused", "bot": bot.id, "name": bot.config["name"],
                                     "reason": bot.paused_reason})
            return

        for key in bot.keys:
            s = fresh.get(key)
            if s is None or len(s) < bot.strategy.min_bars:
                continue
            s = s.tail(bot.strategy.lookback)
            pos = bot.ledger.position(key)
            stop = self.risk.stop_triggered(bot.ledger, bot.limits, key, s.price)
            if stop:
                await self._execute(bot, key, Side.SELL if pos.qty > 0 else Side.BUY, abs(pos.qty), stop,
                                    force=True)
                continue
            council = self.council.consensus(key, now, self.bar_ms[key], self.regime.get(key))
            intent = bot.strategy.decide(s, PositionView(pos.qty, pos.avg_price), council)
            if intent is None:
                continue
            if intent.exit:
                if pos.is_open:
                    await self._execute(bot, key, intent.side, abs(pos.qty), intent.reason)
                continue
            state = self.market_state.get(key)
            record = record_scale(bot.ledger.recent, bot.ledger.budget)
            size = min(max(intent.size, 0) * bot.size_mult * conviction(council.direction) * record
                       * vol_scale(state.vol if state else None), 1)
            qty = equity * size / self.prices[key]
            await self._execute(bot, key, intent.side, qty, intent.reason, council=council)

    async def _execute(self, bot: BotRuntime, key: str, side: Side, qty: float, reason: str,
                       *, force: bool = False, council: Any = None) -> None:
        assert bot.ledger is not None
        acc = self.accounts[bot.config["account_id"]]
        price = self.prices.get(key)
        if not price:
            return
        equity = bot.ledger.equity(self.prices)
        symbol = key.split(":", 1)[1]
        if force:
            verdict_qty, note = qty, None
        else:
            limits = replace(bot.limits, min_order_value=self.min_order_value(acc.id, symbol))
            verdict = self.risk.review(bot.ledger, limits, acc.market, key, side, qty, price, equity,
                                       correlated=self._correlated_exposure(bot, key),
                                       regime=self.regime.get(key),
                                       tail_room=self._tail_room(bot, key, side, qty * price, equity))
            if not verdict.approved:
                self.bus.publish("rejected", {"bot": bot.id, "bot_name": bot.config["name"], "key": key,
                                              "side": side.value, "reason": verdict.reason, "intent": reason})
                return
            verdict_qty, note = verdict.qty, verdict.reason

        # Before touching the resting stop: a tripped breaker must not leave the position unprotected.
        if await self._circuit_breaker(failed=False) and not force:
            return
        pos = bot.ledger.position(key)
        reducing = pos.is_open and (pos.qty > 0) == (side == Side.SELL)
        if reducing and pos.stop_id:
            # The resting stop holds the coins on the exchange; take it down before selling them.
            try:
                still_open = await self._release_stop(bot, key)
            except Exception:
                return  # reported by _release_stop; the stop keeps protecting the position
            if not still_open:  # the exchange stop got there first and has been booked
                pos = bot.ledger.position(key)
                if not pos.is_open:
                    return
                verdict_qty = min(verdict_qty, abs(pos.qty))

        client_id = "q" + uuid.uuid4().hex[:20]  # letters and digits only: some exchanges allow nothing else
        try:
            res = await acc.connector.market_order(symbol, side, acc.connector.normalize_qty(symbol, verdict_qty),
                                                   client_id=client_id)
            fill_price, fee = res.price, res.fee
            # A fee taken from the bought coin means we hold less of it than we bought.
            fill_qty = res.qty - res.fee_base if side == Side.BUY else res.qty
        except Exception as exc:
            log.exception("Order failed for bot %s", bot.id)
            self.bus.publish("error", {"bot": bot.id, "bot_name": bot.config["name"], "key": key,
                                       "message": f"Order failed: {exc}"})
            await self._sync_stop(bot, key)  # put the protection back if the exit did not go through
            await self._circuit_breaker(failed=True)
            return

        fill = Fill(new_id("ord"), bot.id, key, side, fill_qty, fill_price, fee, bot.mode,
                    reason + (f" ({note})" if note else ""))
        # What the decision cost in execution: positive when the fill was worse than the price it was made on.
        slippage = (fill_price / price - 1) * (1 if side == Side.BUY else -1) * 10_000
        state = self.market_state.get(key)
        self._book(bot, key, fill, council, extra={"decision_price": price, "slippage_bps": round(slippage, 2),
                                                   "client_id": client_id, "regime": self.regime.get(key),
                                                   "shift": round(state.shift, 3) if state else None})
        await self._sync_stop(bot, key)

    def _book(self, bot: BotRuntime, key: str, fill: Fill, council: Any = None, extra: dict | None = None) -> None:
        assert bot.ledger is not None
        acc = self.accounts[bot.config["account_id"]]
        symbol, side, fill_price = key.split(":", 1)[1], fill.side, fill.price
        fill.pnl = bot.ledger.apply(fill)
        left = bot.ledger.position(key)
        if side == Side.SELL and left.is_open and abs(left.qty) * fill_price < self.min_order_value(acc.id, symbol) / 2:
            # A crumb too small to ever sell (rounding or fees). Stop tracking it so exits don't retry forever.
            log.info("Writing off %s %s dust for bot %s", left.qty, symbol, bot.id)
            bot.ledger.positions.pop(key, None)
        bot.last_action = fill.reason
        payload = fill.to_dict()
        payload["bot_name"] = bot.config["name"]
        payload.update(extra or {})
        if council is not None:
            payload["council"] = {"direction": council.direction, "risk_off": council.risk_off,
                                  "voices": len(council.voices)}
        self.store.add_fill(payload)
        self._save_bot(bot)
        self.bus.publish("fill", payload)

    # ------------------------------------------------------------------ backup stops on the exchange

    def _stop_trigger(self, bot: BotRuntime, qty: float, avg_price: float) -> float:
        pct = bot.limits.stop_loss_pct + STOP_MARGIN
        return avg_price * (1 - pct) if qty > 0 else avg_price * (1 + pct)

    async def _sync_stop(self, bot: BotRuntime, key: str) -> None:
        """Keep exactly one backup stop on the exchange, sized and priced for this trader's position."""
        assert bot.ledger is not None
        acc = self.accounts[bot.config["account_id"]]
        pos = bot.ledger.position(key)
        wanted = (self.exchange_stops and acc.connector.supports_stops and pos.is_open
                  and bot.limits.stop_loss_pct > 0)
        if pos.stop_id:
            trigger = self._stop_trigger(bot, pos.qty, pos.avg_price) if pos.is_open else 0.0
            current = (wanted and abs(pos.stop_qty - abs(pos.qty)) <= abs(pos.qty) * 1e-6
                       and abs(pos.stop_price - trigger) <= trigger * 1e-6)
            if current:
                return
            try:
                if not await self._release_stop(bot, key):
                    return  # it filled while we looked; booked, and the next check covers any remainder
            except Exception:
                return
            pos = bot.ledger.position(key)
        if not wanted or not pos.is_open:
            return
        trigger = self._stop_trigger(bot, pos.qty, pos.avg_price)
        price = self.prices.get(key)
        if price and ((pos.qty > 0 and price <= trigger) or (pos.qty < 0 and price >= trigger)):
            return  # already through the level: the trader's own stop is closing it
        slot = (bot.id, key)
        last = self._stop_errors.get(slot)
        if last and time.time() - last[1] < STOP_RETRY_S:
            return
        symbol = key.split(":", 1)[1]
        try:
            pos.stop_id = await acc.connector.place_stop(symbol, Side.SELL if pos.qty > 0 else Side.BUY,
                                                         abs(pos.qty), trigger)
        except Exception as exc:
            msg = f"Couldn't place a backup stop for {symbol} on the exchange: {exc}"
            if not last or last[0] != msg:  # say it once, not every retry
                self.bus.publish("error", {"bot": bot.id, "bot_name": bot.config["name"], "key": key, "message": msg})
            self._stop_errors[slot] = (msg, time.time())
            return
        pos.stop_price, pos.stop_qty = trigger, abs(pos.qty)
        self._stop_errors.pop(slot, None)
        self._save_bot(bot)
        self.bus.publish("stop", {"event": "placed", "bot": bot.id, "bot_name": bot.config["name"], "key": key,
                                  "price": trigger, "qty": pos.stop_qty})

    async def _release_stop(self, bot: BotRuntime, key: str) -> bool:
        """Cancel the backup stop. False when it had already filled (that fill is booked here)."""
        assert bot.ledger is not None
        pos = bot.ledger.position(key)
        if not pos.stop_id:
            return True
        acc = self.accounts[bot.config["account_id"]]
        try:
            state = await acc.connector.cancel_stop(key.split(":", 1)[1], pos.stop_id)
        except Exception as exc:
            log.warning("Cancelling stop %s failed: %s", pos.stop_id, exc)
            self.bus.publish("error", {"bot": bot.id, "bot_name": bot.config["name"], "key": key,
                                       "message": f"Couldn't cancel the backup stop on the exchange: {exc}"})
            raise
        if state.status == "filled":
            self._book_stop_fill(bot, key, state)
            return False
        pos.stop_id, pos.stop_price, pos.stop_qty = "", 0.0, 0.0
        self._save_bot(bot)
        return True

    def _book_stop_fill(self, bot: BotRuntime, key: str, state: StopState) -> None:
        assert bot.ledger is not None
        pos = bot.ledger.position(key)
        price = state.price or pos.stop_price
        qty = min(state.qty, abs(pos.qty)) if state.qty else abs(pos.qty)
        side = Side.SELL if pos.qty > 0 else Side.BUY
        pos.stop_id, pos.stop_price, pos.stop_qty = "", 0.0, 0.0
        if qty <= 0 or price <= 0:
            return
        fill = Fill(new_id("ord"), bot.id, key, side, qty, price, state.fee, bot.mode,
                    "Backup stop filled on the exchange")
        self._book(bot, key, fill)

    async def reconcile(self, acc: AccountRuntime) -> list[str]:
        """Compare the traders' books with what the exchange really holds; pause traders on any market that is short.

        The exchange holding more is fine (the owner's own coins). Holding less means the books are wrong: a manual
        sale, a missed fill or a bug. Trading on wrong books compounds the error, so those traders stop.
        """
        booked: dict[str, float] = {}
        for bot in self.bots.values():
            if bot.ledger and bot.config["account_id"] == acc.id:
                for key, pos in bot.ledger.positions.items():
                    if pos.qty > 0:
                        booked[key] = booked.get(key, 0.0) + pos.qty
        problems = []
        for key, qty in booked.items():
            held = await acc.connector.holdings(key.split(":", 1)[1])
            if held is None or held >= qty * (1 - RECONCILE_TOLERANCE):
                continue
            why = (f"The exchange holds {held:.8g} {key.split(':', 1)[1]} but the books say {qty:.8g}. "
                   "Trading on that market is paused until you check")
            problems.append(why)
            for bot in self.bots.values():
                if bot.ledger and bot.ledger.position(key).is_open and not bot.paused_reason:
                    bot.paused_kind, bot.paused_reason = "reconcile", why
                    self.bus.publish("bot", {"event": "paused", "bot": bot.id, "name": bot.config["name"],
                                             "reason": why})
        return problems

    async def _check_stops(self, acc: AccountRuntime) -> None:
        """Settle stops that filled (perhaps while Quorum was off) and place any that are missing."""
        for bot in [b for b in self.bots.values() if b.ledger and b.config["account_id"] == acc.id]:
            assert bot.ledger is not None
            for key, pos in list(bot.ledger.positions.items()):
                if not pos.is_open and not pos.stop_id:
                    continue
                if pos.stop_id:
                    try:
                        state = await acc.connector.stop_state(key.split(":", 1)[1], pos.stop_id)
                    except Exception as exc:
                        log.warning("Looking up stop %s failed: %s", pos.stop_id, exc)
                        continue
                    if state.status == "filled":
                        self._book_stop_fill(bot, key, state)
                    elif state.status == "gone":
                        pos.stop_id, pos.stop_price, pos.stop_qty = "", 0.0, 0.0  # cancelled elsewhere: replace it
                        self._save_bot(bot)
                await self._sync_stop(bot, key)

    async def set_exchange_stops(self, on: bool) -> None:
        self.exchange_stops = on
        self.store.set_setting("exchange_stops", on)
        for bot in list(self.bots.values()):
            if bot.ledger:
                for key in list(bot.ledger.positions):
                    await self._sync_stop(bot, key)

    def _record_equity(self) -> None:
        ts = now_ms()
        total = 0.0
        for bot in self.bots.values():
            if bot.ledger:
                eq = bot.ledger.equity(self.prices)
                total += eq
                self.store.add_equity(bot.id, ts, eq)
        self.store.add_equity("__all__", ts, total)
        self._persist()

    # ------------------------------------------------------------------ views

    def bot_view(self, bot: BotRuntime) -> dict:
        view = {
            "id": bot.id, "name": bot.config["name"], "strategy": bot.config["strategy"],
            "title": bot.strategy.title, "role": bot.strategy.role, "summary": bot.strategy.summary,
            "account_id": bot.config["account_id"], "symbols": bot.config["symbols"],
            "enabled": bot.config.get("enabled", True), "paused_reason": bot.paused_reason,
            "params": bot.strategy.p, "last_action": bot.last_action, "plugin": bot.strategy.plugin,
            "last": self.last_said.get(bot.id),
        }
        if bot.ledger:
            snap = bot.ledger.snapshot(self.prices)
            view.update(limits=bot.limits.to_dict(), profile=bot.config.get("profile", "balanced"), **snap,
                        pnl=snap["equity"] - snap["budget"],
                        pnl_pct=(snap["equity"] / snap["budget"] - 1) if snap["budget"] else 0,
                        form=record_scale(bot.ledger.recent, bot.ledger.budget), edge=self._edge(bot))
        else:
            view["reputation"] = self.council.rep(bot.id).to_dict()
            view["trust"] = self.council.profile(bot.id)
        return view

    def overview(self) -> dict:
        bots = [self.bot_view(b) for b in self.bots.values()]
        traders = [b for b in bots if b["role"] == "trader"]
        markets = {}
        now = now_ms()
        for key, price in self.prices.items():
            c = self.council.consensus(key, now, self.bar_ms.get(key, 60_000), self.regime.get(key))
            blender = self.council.blenders.get(key)
            markets[key] = {"price": price, "direction": c.direction, "risk_off": c.risk_off,
                            "voices": len(c.voices), "regime": self.regime.get(key),
                            "learned": c.learned, "learned_share": c.learned_share,
                            "learned_from": blender.seen if blender else 0,
                            "state": state.to_dict() if (state := self.market_state.get(key)) else None}
        return {
            "halted": self.risk.halted,
            "running": self.running,
            "exchange_stops": self.exchange_stops,
            "skipped_bots": self.skipped,
            "accounts": [a.public() for a in self.accounts.values()],
            "bots": bots,
            "markets": markets,
            "totals": {
                "budget": sum(t["budget"] for t in traders),
                "equity": sum(t["equity"] for t in traders),
                "traders": len(traders),
                "running": sum(1 for b in bots if b["enabled"] and not b["paused_reason"]),
            },
        }

    def _edge(self, bot: BotRuntime) -> dict:
        """The trader's edge statistics, recomputed only when it has closed another trade."""
        assert bot.ledger is not None
        key = (bot.id, len(bot.ledger.recent), bot.ledger.trades)
        if key not in self._edge_cache:
            self._edge_cache = {k: v for k, v in self._edge_cache.items() if k[0] != bot.id}
            self._edge_cache[key] = describe(trade_returns(bot.ledger.recent, bot.ledger.budget))
        return self._edge_cache[key]

    def postmortem(self, bot_id: str) -> dict:
        """The cause of the trader's current losing stretch, from its fills and the engine's own health."""
        bot = self.bots[bot_id]
        assert bot.ledger is not None
        since = now_ms() - 86_400_000
        errors = sum(1 for m in self.bus.history if m["topic"] == "error" and m["data"].get("bot") == bot_id
                     and m["ts"] >= since)
        acc = self.accounts.get(bot.config["account_id"])
        return diagnose(self.store.fills(bot_id, 1000), bot.ledger.budget, errors=errors,
                        paused_kind=bot.paused_kind, stale=bool(acc and acc.stale()))

    def describe_positions(self) -> list[str]:
        """One plain sentence per open position: size, entry, result so far and the stop protecting it."""
        lines = []
        for bot in self.bots.values():
            if not bot.ledger:
                continue
            for key, pos in bot.ledger.positions.items():
                if not pos.is_open:
                    continue
                price = self.prices.get(key, pos.avg_price)
                result = (price - pos.avg_price) * pos.qty
                stop = f", exchange stop at {pos.stop_price:.6g}" if pos.stop_id else ", no exchange stop"
                symbol = key.split(":", 1)[1]
                held = f"{pos.qty:.6g} {symbol} bought" if pos.qty > 0 else f"short {-pos.qty:.6g} {symbol} sold"
                lines.append(f"{bot.config['name']}: {held} at {pos.avg_price:.6g}, now {price:.6g} "
                             f"({result:+,.2f}){stop}")
        return lines

    async def terminal(self, key: str, timeframe: str | None = None, bars: int = 300) -> dict[str, Any]:
        """Candles, order book and footprint for one market, straight from the exchange.

        The trade tape behind the footprint is fed only while someone has the terminal open: each call reads the
        trades since the previous one. Tapes left alone for TAPE_IDLE_S are dropped."""
        acc_id, symbol = key.split(":", 1)
        conn = self.accounts[acc_id].connector
        offered = conn.chart_timeframes()
        tf = timeframe if timeframe in offered else conn.timeframe
        candles, book = await asyncio.gather(conn.chart(symbol, tf, bars), self._order_book(conn, symbol))
        now = time.time()
        for k in [k for k, t in self.tapes.items() if now - t.viewed > TAPE_IDLE_S]:
            del self.tapes[k]
        gaps = [b.ts - a.ts for a, b in zip(candles, candles[1:], strict=False) if b.ts > a.ts]
        bar_ms = min(gaps) if gaps else 0
        tape = self.tapes.setdefault(key, Tape())
        tape.viewed = now
        # A new tape reaches a few bars back (a few seconds before a bar opens, so that bar counts as whole) and
        # catches up a few requests at a time; venues that ignore `since` just hand over their latest trades.
        since = tape.since
        if since is None and candles and bar_ms:
            since = candles[-1].ts - BACKFILL_BARS * bar_ms - 5_000
        try:
            for _ in range(CATCH_UP_REQUESTS):
                batch, limit_hit = await conn.trades(symbol, since)
                tape.add(batch, limit_hit)
                if not limit_hit or tape.since == since:
                    break
                since = tape.since
        except Exception as exc:
            log.info("No trades from %s for %s: %s", conn.venue, symbol, exc)
        step = nice_step(candles)
        flow = footprint(tape.trades, bar_ms, step, tape.covered_from, candles[0].ts) if candles else {}
        return {"key": key, "timeframe": tf, "timeframes": offered, "bar_ms": bar_ms, "step": step,
                "candles": [[c.ts, c.open, c.high, c.low, c.close, c.volume] for c in candles],
                "footprint": flow, "tape_from": tape.covered_from, "book": book}

    @staticmethod
    async def _order_book(conn: Connector, symbol: str) -> dict | None:
        try:
            return await conn.order_book(symbol)
        except Exception as exc:
            log.info("No order book from %s for %s: %s", conn.venue, symbol, exc)
            return None

    def candles(self, key: str) -> list[float]:
        s = self.series.get(key)
        return [] if s is None else [float(x) for x in s.close[-160:]]
