"""Connector logic that can be checked without a network: the fake exchange, ccxt parsing and faked broker APIs."""
import ccxt.async_support as ccxt
import httpx
import pytest
from fake_exchange import FakeExchange

from quorum.connectors import build
from quorum.connectors.crypto import CryptoConnector, _fees, _reason
from quorum.connectors.stocks import AlpacaConnector
from quorum.models import Side


async def test_sim_stop_rests_until_price_crosses_it():
    fake = FakeExchange()
    price = (await fake.candles("BTC/USDT", 1))[-1].close
    oid = await fake.place_stop("BTC/USDT", Side.SELL, 0.01, price * 0.5)
    assert (await fake.stop_state("BTC/USDT", oid)).status == "open"
    fake.stops[oid].update(trigger=price * 10, since=0)  # pretend price fell through it
    state = await fake.stop_state("BTC/USDT", oid)
    assert state.status == "filled" and state.qty == 0.01 and state.fee > 0


async def test_sim_cancel_reports_a_fill_that_came_first():
    fake = FakeExchange()
    oid = await fake.place_stop("ETH/USDT", Side.SELL, 1, 1.0)
    assert (await fake.cancel_stop("ETH/USDT", oid)).status == "gone"
    oid = await fake.place_stop("ETH/USDT", Side.SELL, 1, 1e9)
    fake.stops[oid]["since"] = 0
    assert (await fake.cancel_stop("ETH/USDT", oid)).status == "filled"
    assert (await fake.stop_state("ETH/USDT", "nope")).status == "gone"


async def test_sim_extras_look_like_exchange_data():
    extra = await FakeExchange().extras("SOL/USDT")
    assert set(extra) == {"funding_rate", "oi_change", "oi_minutes", "book_imbalance"}
    assert -1 <= extra["book_imbalance"] <= 1


async def test_sim_history_is_repeatable():
    a = await FakeExchange().history("BTC/USDT", 300)
    b = await FakeExchange().history("BTC/USDT", 300)
    assert [c.close for c in a] == [c.close for c in b]


def test_build_refuses_a_venue_that_is_not_a_real_exchange():
    with pytest.raises(ValueError, match="not an exchange"):
        build({"venue": "sim", "market": "crypto"}, {})


def test_reason_keeps_the_human_part_of_an_exchange_error():
    assert _reason(Exception('binance {"code":-2008,"msg":"Invalid Api-Key ID."}')) == "Invalid Api-Key ID."
    assert _reason(Exception("kraken EAPI:Invalid nonce")) == "EAPI:Invalid nonce"


def test_fees_split_between_quote_and_the_bought_coin():
    order = {"fees": [{"cost": 0.0001, "currency": "BTC"}, {"cost": 0.5, "currency": "USDT"}]}
    quote, base = _fees(order, "BTC", "USDT", price=50_000, filled=0.01)
    assert base == pytest.approx(0.0001)
    assert quote == pytest.approx(0.0001 * 50_000 + 0.5)


def test_fees_in_a_third_token_or_missing_use_the_taker_rate():
    bnb = {"fee": {"cost": 0.002, "currency": "BNB"}}
    assert _fees(bnb, "BTC", "USDT", 50_000, 0.01) == pytest.approx((0.5, 0.0))
    assert _fees({}, "BTC", "USDT", 50_000, 0.01) == pytest.approx((0.5, 0.0))


def test_testnet_and_practice_accounts_are_refused():
    from quorum.connectors.crypto import CryptoConnector

    for venue, market in (("binance", "crypto"), ("alpaca", "stocks"), ("oanda", "forex")):
        with pytest.raises(ValueError, match="no longer supported"):
            build({"venue": venue, "market": market, "sandbox": True}, {"api_key": "k", "secret": "s"})
    with pytest.raises(ValueError, match="Unknown exchange"):
        CryptoConnector("my-bank")


async def test_keys_decide_whether_exchange_stops_are_possible():
    from quorum.connectors.crypto import CryptoConnector

    public = CryptoConnector("binance")
    keyed = CryptoConnector("binance", "key", "secret")
    try:
        assert not public.supports_stops and keyed.supports_stops
    finally:
        await public.close()
        await keyed.close()


async def test_brokers_build_without_touching_the_network():
    alpaca = build({"venue": "alpaca", "market": "stocks"}, {"api_key": "k", "secret": "s"})
    oanda = build({"venue": "oanda", "market": "forex"}, {"api_key": "t", "account_id": "1"})
    try:
        assert str(alpaca.trade.base_url).startswith("https://api.alpaca") and "fxtrade" in str(oanda.http.base_url)
        assert alpaca.supports_stops and oanda.supports_stops
        assert oanda.normalize_qty("EUR_USD", 1234.9) == 1234
    finally:
        await alpaca.close()
        await oanda.close()


# ccxt has no stop orders for these, so their positions rely on the trader's own stop (README says so).
NO_EXCHANGE_STOPS = {"bitstamp", "cryptocom", "gemini", "bingx", "poloniex", "xt", "upbit", "btcturk", "bitso", "cex",
                     "digifinex", "luno"}


async def test_every_crypto_venue_builds_and_reports_stop_support():
    from quorum.connectors import VENUES
    from quorum.connectors.crypto import CryptoConnector

    for venue in VENUES["crypto"]:
        conn = CryptoConnector(venue, "key", "secret", password="pass")
        try:
            assert conn.supports_stops == (venue not in NO_EXCHANGE_STOPS), venue
        finally:
            await conn.close()


def fake_alpaca(status_after_cancel, filled="0"):
    """An Alpaca whose market order sits in the book until it is cancelled."""
    calls = []

    def handle(request):
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(200, json={"id": "o1", "status": "new"})
        if request.method == "DELETE":
            return httpx.Response(204)
        cancelled = any(m == "DELETE" for m, _ in calls)
        return httpx.Response(200, json={"id": "o1", "status": status_after_cancel if cancelled else "new",
                                         "filled_qty": filled if cancelled else "0",
                                         "filled_avg_price": "101.0" if cancelled and filled != "0" else None})
    conn = AlpacaConnector("k", "s")
    conn.trade = httpx.AsyncClient(base_url="https://api.alpaca.markets", transport=httpx.MockTransport(handle))
    return conn, calls


async def test_an_alpaca_order_left_unfilled_is_cancelled_not_booked(monkeypatch):
    monkeypatch.setattr("quorum.connectors.stocks.FILL_POLL_S", 0)
    conn, calls = fake_alpaca("canceled")
    with pytest.raises(RuntimeError, match="did not fill"):
        await conn.market_order("AAPL", Side.BUY, 3)
    assert ("DELETE", "/v2/orders/o1") in calls
    await conn.close()


async def test_an_alpaca_order_partly_filled_books_only_what_filled(monkeypatch):
    monkeypatch.setattr("quorum.connectors.stocks.FILL_POLL_S", 0)
    conn, _ = fake_alpaca("canceled", filled="1.5")
    result = await conn.market_order("AAPL", Side.BUY, 3)
    assert (result.price, result.qty) == (101.0, 1.5)
    await conn.close()


async def test_oanda_books_the_commission_as_the_fee_not_the_financing():
    def handle(request):
        return httpx.Response(201, json={"orderFillTransaction": {
            "price": "1.08500", "units": "-1000", "commission": "-0.25", "financing": "-3.10",
            "guaranteedExecutionFee": "0"}})
    conn = build({"venue": "oanda", "market": "forex"}, {"api_key": "t", "account_id": "1"})
    await conn.http.aclose()
    conn.http = httpx.AsyncClient(base_url="https://api-fxtrade.oanda.com", transport=httpx.MockTransport(handle))
    result = await conn.market_order("EUR_USD", Side.SELL, 1000)
    assert (result.price, result.qty, result.fee) == (1.085, 1000.0, 0.25)
    await conn.close()


def test_setup_asks_for_a_passphrase_exactly_where_the_exchange_needs_one():
    import ccxt

    from quorum.connectors import NEEDS_PASSPHRASE, VENUES

    for venue in VENUES["crypto"]:
        needed = getattr(ccxt, venue)().requiredCredentials
        assert bool(needed.get("password")) == (venue in NEEDS_PASSPHRASE), venue
        assert not any(needed.get(k) for k in ("uid", "login", "privateKey", "walletAddress")), venue


async def test_order_book_falls_back_to_a_depth_the_venue_accepts(monkeypatch):
    """KuCoin takes only 20 or 100 levels and answers anything else with a plain ExchangeError."""
    conn = CryptoConnector("kucoin")

    async def fetch(symbol, limit=None):
        if limit not in (20, 100):
            raise ccxt.ExchangeError("limit argument must be 20 or 100")
        return {"bids": [[99.9, 3]], "asks": [[100.1, 1]]}

    monkeypatch.setattr(conn.ex, "fetch_order_book", fetch)
    monkeypatch.setattr(conn, "_markets_loaded", True)
    assert await conn.order_book("BTC/USDT") == {"bids": [[99.9, 3.0]], "asks": [[100.1, 1.0]]}
    assert (await conn.extras("BTC/USDT"))["book_imbalance"] == 0.5
    await conn.close()
