"""Engine rules around traders: the kill switch, pauses, edits and bookkeeping details."""
import pytest

from quorum.connectors.base import ExecResult
from quorum.engine import ConfigError
from quorum.models import Side


def trader(engine, strategy="trend_rider"):
    return next(b for b in engine.bots.values() if b.config["strategy"] == strategy)


async def hold(engine, acc, symbol="BTC/USDT", money=60.0, strategy="trend_rider"):
    bot, key = trader(engine, strategy), f"{acc.id}:{symbol}"
    await engine._execute(bot, key, Side.BUY, money / engine.prices[key], "test")
    return bot, key


async def test_kill_switch_blocks_new_orders_and_can_flatten(team):
    engine, acc = team
    bot, key = await hold(engine, acc)
    await engine.halt(True)
    await engine._execute(bot, f"{acc.id}:ETH/USDT", Side.BUY, 0.01, "blocked")
    rejected = [m["data"] for m in engine.bus.history if m["topic"] == "rejected"]
    assert rejected and rejected[-1]["reason"] == "Kill switch is on"
    await engine.halt(True, flatten=True)
    assert not bot.ledger.position(key).is_open  # closing is forced through the switch
    await engine.halt(False)
    assert not engine.risk.halted


async def test_a_drawdown_pause_closes_positions_and_waits_for_the_owner(team):
    engine, acc = team
    bot, key = await hold(engine, acc)
    bot.ledger.cash -= bot.ledger.budget * 0.5  # pretend half the budget is gone
    await engine._tick_trader(bot, {}, 0)
    assert bot.paused_kind == "drawdown" and "Drawdown" in bot.paused_reason
    assert not bot.ledger.position(key).is_open
    engine.update_bot(bot.id, {"enabled": True})
    assert bot.paused_reason is None


async def test_a_daily_pause_lifts_on_the_next_day(team):
    engine, acc = team
    bot = trader(engine)
    bot.day, bot.paused_kind, bot.paused_reason = "2000-01-01", "daily", "Daily loss limit hit"
    await engine._tick_trader(bot, {}, 0)
    assert bot.paused_reason is None and bot.day != "2000-01-01"


async def test_a_restart_keeps_where_the_day_and_the_week_started(team):
    engine, acc = team
    bot = trader(engine)
    await engine._tick_trader(bot, {}, 0)
    bot.day_start, bot.week_start = 250.0, 260.0  # equity was higher earlier today and this week
    await engine._tick_trader(bot, {}, 0)
    engine._save_bot(bot)
    saved = next(c for c in engine.store.bots() if c["id"] == bot.id)
    again = engine._mount_bot(saved)
    assert (again.day, again.day_start, again.week_start) == (bot.day, 250.0, 260.0)


async def test_stop_losses_still_work_while_the_council_is_stopped(team):
    engine, acc = team
    bot, key = await hold(engine, acc)
    await engine.stop_council(close_positions=False)
    bot.ledger.position(key).avg_price *= 1.10  # bought 10% higher than the price now: past the 4% stop
    await engine._guard_open_positions(acc)
    assert not bot.ledger.position(key).is_open
    assert engine.store.fills(bot.id)[0]["reason"].startswith("Stop loss")


async def test_changing_the_profile_resets_limits_and_size(team):
    engine, _ = team
    bot = trader(engine)
    engine.update_bot(bot.id, {"profile": "careful"})
    assert bot.limits.stop_loss_pct == 0.03 and bot.size_mult == 0.7
    assert engine.bot_view(bot)["profile"] == "careful"
    with pytest.raises(ConfigError, match="Unknown risk profile"):
        engine.update_bot(bot.id, {"profile": "yolo"})


async def test_budget_changes_move_cash_but_never_below_open_positions(team):
    engine, acc = team
    bot, _ = await hold(engine, acc, money=120)
    cash = bot.ledger.cash
    engine.update_bot(bot.id, {"budget": 250})
    assert bot.ledger.cash == pytest.approx(cash + 50)
    with pytest.raises(ConfigError, match="already in open positions"):
        engine.update_bot(bot.id, {"budget": 100})


async def test_a_trader_holding_positions_cannot_be_deleted(team):
    engine, acc = team
    bot, _ = await hold(engine, acc)
    with pytest.raises(ConfigError, match="still holds positions"):
        engine.delete_bot(bot.id)
    await engine.close_positions(bot.id)
    engine.delete_bot(bot.id)
    assert bot.id not in engine.bots


async def test_a_second_bot_of_the_same_kind_gets_a_numbered_name(team):
    engine, _ = team
    bot = engine.create_bot({"strategy": "momentum", "account_id": next(iter(engine.accounts)),
                             "symbols": ["BTC/USDT"]})
    assert bot.config["name"] == "Tempo 2"


async def test_a_fee_taken_in_the_bought_coin_is_booked_as_less_coin(team, monkeypatch):
    engine, acc = team
    bot, key = trader(engine), f"{acc.id}:BTC/USDT"
    price = engine.prices[key]

    async def binance_style(symbol, side, qty, client_id=None):
        return ExecResult(price, qty, qty * price * 0.001, fee_base=qty * 0.001)
    monkeypatch.setattr(acc.connector, "market_order", binance_style)
    await engine._execute(bot, key, Side.BUY, 60 / price, "test")
    pos = bot.ledger.position(key)
    fill = engine.store.fills(bot.id)[0]
    assert pos.qty == pytest.approx(fill["qty"])
    assert pos.qty == pytest.approx(60 / price * 0.999, rel=1e-3)


async def test_a_crumb_left_after_selling_is_written_off(team, monkeypatch):
    engine, acc = team
    bot, key = await hold(engine, acc)
    held = bot.ledger.position(key).qty
    real = acc.connector.market_order

    async def leaves_dust(symbol, side, qty, client_id=None):
        return await real(symbol, side, qty * 0.999, client_id)  # the exchange sold a hair less than asked
    monkeypatch.setattr(acc.connector, "market_order", leaves_dust)
    await engine._execute(bot, key, Side.SELL, held, "test exit")
    assert bot.ledger.position(key).qty == 0  # no crumb left for exits to retry forever


async def test_a_failed_order_is_reported_and_the_stop_put_back(team, monkeypatch):
    engine, acc = team
    bot, key = await hold(engine, acc)

    async def refuse(symbol, side, qty, client_id=None):
        raise RuntimeError("insufficient balance")
    monkeypatch.setattr(acc.connector, "market_order", refuse)
    await engine._execute(bot, key, Side.SELL, bot.ledger.position(key).qty, "test exit")
    errors = [m["data"]["message"] for m in engine.bus.history if m["topic"] == "error"]
    assert errors[-1] == "Order failed: insufficient balance"
    assert bot.ledger.position(key).is_open and bot.ledger.position(key).stop_id


async def test_open_positions_are_described_long_and_short(team):
    engine, acc = team
    bot, key = await hold(engine, acc)
    other = trader(engine, "breakout")
    other.ledger.position(f"{acc.id}:ETH/USDT").qty = -0.5
    other.ledger.position(f"{acc.id}:ETH/USDT").avg_price = 3000.0
    lines = engine.describe_positions()
    assert any(line.startswith(f"{bot.config['name']}: ") and "BTC/USDT bought at" in line for line in lines)
    assert any("short 0.5 ETH/USDT sold at 3000" in line for line in lines)
