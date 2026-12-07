"""Execution safety: no duplicate orders after a dropped connection, books that match the exchange, measured costs."""
import ccxt.async_support as ccxt_async
import pytest

from quorum.connectors.crypto import CryptoConnector
from quorum.models import Side


class FlakyExchange:
    """Accepts the order, then the connection drops before the answer arrives."""
    has = {}
    options = {}

    def __init__(self, remembers: bool):
        self.remembers, self.created = remembers, []
        self.markets = {"BTC/USDT": {"base": "BTC", "quote": "USDT"}}

    def market(self, symbol):
        return self.markets[symbol]

    def amount_to_precision(self, symbol, qty):
        return qty

    def milliseconds(self):
        return 1_000_000

    async def load_markets(self):
        return self.markets

    async def create_order(self, symbol, kind, side, qty, price=None, params=None):
        self.created.append(params.get("clientOrderId"))
        raise ccxt_async.RequestTimeout("timed out")

    async def fetch_closed_orders(self, symbol, since, limit):
        if not self.remembers:
            return []
        cid = self.created[-1]
        return [{"id": "1", "clientOrderId": cid, "filled": 0.01, "average": 50_000, "fees": []}]

    async def fetch_open_orders(self, symbol, since, limit):
        return []

    async def fetch_balance(self):
        return {"free": {"BTC": 1}, "total": {"BTC": 1}}


async def connector(exchange):
    conn = CryptoConnector("binance", "k", "s")
    await conn.ex.close()
    conn.ex, conn._markets_loaded = exchange, True
    return conn


async def test_an_order_that_went_through_before_the_timeout_is_found_not_resent():
    ex = FlakyExchange(remembers=True)
    conn = await connector(ex)
    result = await conn.market_order("BTC/USDT", Side.BUY, 0.01, client_id="qabc123")
    assert ex.created == ["qabc123"]  # one attempt only
    assert (result.qty, result.price) == (0.01, 50_000)


async def test_an_order_that_never_arrived_raises_instead_of_guessing():
    conn = await connector(FlakyExchange(remembers=False))
    with pytest.raises(ccxt_async.RequestTimeout):
        await conn.market_order("BTC/USDT", Side.BUY, 0.01, client_id="qabc124")


class CostSizedExchange(FlakyExchange):
    """Like Gate or Coinbase: a market buy needs a price so ccxt can turn the amount into money to spend."""
    options = {"createMarketBuyOrderRequiresPrice": True}

    def __init__(self):
        super().__init__(remembers=True)
        self.prices = []

    async def fetch_ticker(self, symbol):
        return {"last": 50_000.0}

    async def create_order(self, symbol, kind, side, qty, price=None, params=None):
        self.prices.append(price)
        return {"id": "2", "filled": qty, "average": 50_010.0, "fees": []}


async def test_a_market_buy_on_a_cost_sized_exchange_carries_the_price():
    ex = CostSizedExchange()
    conn = await connector(ex)
    result = await conn.market_order("BTC/USDT", Side.BUY, 0.01)
    await conn.market_order("BTC/USDT", Side.SELL, 0.01)
    assert ex.prices == [50_000.0, None]  # sells are sized in coins and need no price
    assert (result.qty, result.price) == (0.01, 50_010.0)


async def test_every_live_order_carries_a_valid_client_id(team):
    engine, acc = team
    rider = next(b for b in engine.bots.values() if b.config["strategy"] == "trend_rider")
    key = f"{acc.id}:BTC/USDT"
    await engine._execute(rider, key, Side.BUY, 60 / engine.prices[key], "test")
    fill = engine.store.fills(rider.id)[0]
    assert fill["client_id"].isalnum() and len(fill["client_id"]) <= 32
    assert fill["decision_price"] > 0 and "slippage_bps" in fill


async def test_books_claiming_more_than_the_exchange_holds_pause_that_market(team):
    engine, acc = team
    rider = next(b for b in engine.bots.values() if b.config["strategy"] == "trend_rider")
    key = f"{acc.id}:BTC/USDT"
    await engine._execute(rider, key, Side.BUY, 60 / engine.prices[key], "test")
    assert await engine.reconcile(acc) == []
    acc.connector.held["BTC/USDT"] *= 0.5  # someone sold half by hand on the exchange
    problems = await engine.reconcile(acc)
    assert problems and "books say" in problems[0]
    assert rider.paused_kind == "reconcile"


async def test_the_exchange_holding_more_than_the_books_is_fine(team):
    engine, acc = team
    acc.connector.held["ETH/USDT"] = 5.0  # the owner's own coins
    assert await engine.reconcile(acc) == []
