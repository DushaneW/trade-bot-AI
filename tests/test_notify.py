"""Telegram and Discord: what gets said, and who may give commands."""
import httpx
import pytest

from quorum.notify import Notifier


class FakeHTTP:
    def __init__(self):
        self.sent = []

    async def post(self, url, json):
        self.sent.append((url, json))

        class R:
            status_code = 200

            @staticmethod
            def json():
                return {"ok": True}
        return R()


@pytest.fixture
async def notifier(team):
    engine, _ = team
    from quorum.lead import Lead

    lead = Lead(engine, engine.store, engine.vault, engine.bus)
    await lead.start()
    n = Notifier(engine, lead, engine.store, engine.vault, engine.bus)
    n.http = FakeHTTP()
    yield n
    await lead.stop()


def test_fill_message_reads_like_a_sentence(notifier):
    text = notifier._describe("fill", {"bot_name": "Rider", "instrument_key": "a:ETH/USDT", "side": "buy",
                                       "qty": 0.02, "price": 2500, "pnl": 0, "reason": "Trend up"})
    assert text == "Rider bought 0.02 ETH/USDT at 2500 (50.00).\nTrend up"


def test_switched_off_events_stay_quiet(notifier):
    notifier.store.set_setting("notify_events", {"fills": False})
    fill = {"bot_name": "R", "instrument_key": "a:X", "side": "buy", "qty": 1, "price": 1, "reason": "x"}
    assert notifier._describe("fill", fill) is None
    stop = {**fill, "side": "sell", "reason": "Backup stop filled on the exchange"}
    assert notifier._describe("fill", stop) is not None  # stops are their own switch


def test_same_error_is_not_repeated(notifier):
    err = {"bot_name": "R", "message": "Order failed"}
    assert notifier._describe("error", err)
    assert notifier._describe("error", err) is None


def test_summary_mentions_the_team_and_holdings(notifier):
    text = notifier.summary()
    assert text.startswith("Team worth") and "Best trader" in text


TOKEN = "123456789:" + "A" * 35


async def test_pairing_needs_the_code_and_then_ignores_strangers(notifier):
    notifier.store.set_setting("telegram_token", notifier.vault.seal({"token": TOKEN}))
    notifier.pair_code = "424242"
    await notifier._command(111, "/pair 000000")
    assert notifier.telegram_chat is None
    await notifier._command(111, "/pair 424242")
    assert notifier.telegram_chat == 111
    notifier.http.sent.clear()
    await notifier._command(999, "/stop close")
    assert notifier.http.sent == [] and notifier.engine.running


async def test_commands_from_the_paired_chat_work(notifier):
    notifier.store.set_setting("telegram_token", notifier.vault.seal({"token": TOKEN}))
    notifier.store.set_setting("telegram_chat", 111)
    await notifier._command(111, "/stop")
    assert not notifier.engine.running
    await notifier._command(111, "/status")
    assert notifier.http.sent[-1][1]["text"].startswith("Stopped.")


def test_tokens_and_webhooks_are_validated(notifier):
    from quorum.engine import ConfigError

    with pytest.raises(ConfigError):
        notifier.update({"telegram_token": "not a token"})
    with pytest.raises(ConfigError):
        notifier.update({"discord_webhook": "https://example.com/hook"})
    assert notifier.update({"summary_hour": 99})["summary_hour"] == 23


async def test_positions_lists_holdings_with_their_stops(notifier, team):
    from quorum.models import Side

    engine, acc = team
    assert notifier.positions() == "No open positions."
    rider = next(b for b in engine.bots.values() if b.config["strategy"] == "trend_rider")
    key = f"{acc.id}:ETH/USDT"
    await engine._execute(rider, key, Side.BUY, 60 / engine.prices[key], "test")
    text = notifier.positions()
    assert text.startswith("Rider: ") and "ETH/USDT" in text and "exchange stop at" in text


async def test_summary_counts_the_last_24_hours(notifier, team):
    from quorum.models import Side

    engine, acc = team
    assert "No orders in the last 24 hours." in notifier.summary()
    rider = next(b for b in engine.bots.values() if b.config["strategy"] == "trend_rider")
    key = f"{acc.id}:BTC/USDT"
    await engine._execute(rider, key, Side.BUY, 60 / engine.prices[key], "in")
    await engine._execute(rider, key, Side.SELL, rider.ledger.position(key).qty, "out")
    line = next(x for x in notifier.summary().split("\n") if x.startswith("Last 24 hours"))
    assert "2 orders, 1 closed for" in line and "fees" in line


HOOK = "https://discord.com/api/webhooks/1/abc"


@pytest.fixture
def both_channels(notifier):
    notifier.store.set_setting("telegram_token", notifier.vault.seal({"token": TOKEN}))
    notifier.store.set_setting("telegram_chat", 111)
    notifier.store.set_setting("discord_webhook", notifier.vault.seal({"url": HOOK}))
    return notifier


@pytest.mark.parametrize("outage", [httpx.ConnectError("down"), httpx.Response(502, text="<html>Bad gateway")])
async def test_discord_still_hears_when_telegram_is_down(both_channels, outage):
    heard = []

    def answer(request):
        if request.url.host == "discord.com":
            heard.append(request)
            return httpx.Response(204)
        if isinstance(outage, Exception):
            raise outage
        return outage

    both_channels.http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    with pytest.raises(RuntimeError, match="Telegram") as failed:
        await both_channels.send_now("Stop loss hit")
    assert len(heard) == 1 and TOKEN not in str(failed.value)
    await both_channels.http.aclose()


async def test_long_messages_are_cut_to_what_each_channel_takes(both_channels):
    await both_channels.send_now("x" * 5000)
    telegram, discord = (body for _, body in both_channels.http.sent)
    assert len(telegram["text"]) == 4096 and len(discord["content"]) == 2000
    assert telegram["text"].endswith("…")
    await both_channels._reply(111, "x" * 5000)
    assert len(both_channels.http.sent[-1][1]["text"]) == 4096


@pytest.mark.parametrize("typo", [{"discord_webhook": "https://example.com/hook"}, {"summary_hour": "evening"}])
def test_a_typo_in_one_field_saves_none_of_them(both_channels, typo):
    from quorum.engine import ConfigError

    with pytest.raises(ConfigError):
        both_channels.update({"telegram_token": "987654321:" + "B" * 35, **typo})
    assert both_channels.telegram_token == TOKEN and both_channels.telegram_chat == 111
