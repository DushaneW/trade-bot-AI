"""The Interactive Brokers connector against a fake IB that behaves like ib_async's."""
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from quorum.connectors import build
from quorum.connectors.ibkr import IBKRConnector
from quorum.models import Side


class FakeIB:
    def __init__(self, fill_price=101.5, fills=True, account="U1234567"):
        self.connected, self.orders, self.fill_price, self.fills = False, [], fill_price, fills
        self.account = account
        self.next_id = 100
        self.cancelled = []

    def isConnected(self):  # noqa: N802 - ib_async's name
        return self.connected

    async def connectAsync(self, host, port, clientId, timeout):  # noqa: N802
        if port == 1:
            raise ConnectionRefusedError("refused")
        self.connected = True

    async def qualifyContractsAsync(self, *contracts):  # noqa: N802
        return list(contracts)

    async def reqHistoricalDataAsync(self, contract, end, duration, bar, what, rth, formatDate):  # noqa: N802
        start = datetime(2026, 12, 1, 14, 30, tzinfo=timezone.utc)
        return [NS(date=start.replace(minute=30 + i), open=100 + i, high=101 + i, low=99 + i, close=100.5 + i,
                   volume=1000 + i) for i in range(5)]

    async def accountSummaryAsync(self):  # noqa: N802
        return [NS(tag="AvailableFunds", currency="USD", value="2500.50"), NS(tag="NetLiquidation", currency="USD",
                                                                              value="9000")]

    def placeOrder(self, contract, order):  # noqa: N802
        self.next_id += 1
        order.orderId = self.next_id
        resting = order.orderType == "STP"
        status = NS(status="Submitted" if resting or not self.fills else "Filled",
                    filled=0 if resting or not self.fills else order.totalQuantity, avgFillPrice=self.fill_price)
        trade = NS(order=order, contract=contract, orderStatus=status,
                   fills=[NS(commissionReport=NS(commission=1.0))] if not resting else [])
        if not self.fills and not resting:
            status.status = "Cancelled"
        self.orders.append(trade)
        return trade

    def cancelOrder(self, order):  # noqa: N802
        self.cancelled.append(order.orderId)
        for t in self.orders:
            if t.order.orderId == order.orderId:
                t.orderStatus.status = "Cancelled"

    def trades(self):
        return self.orders

    def managedAccounts(self):  # noqa: N802
        return [self.account]

    def positions(self):
        return [NS(contract=NS(symbol="AAPL"), position=12.0), NS(contract=NS(symbol="MSFT"), position=3.0)]

    def disconnect(self):
        self.connected = False


def conn(**kw):
    return IBKRConnector(ib=FakeIB(**kw))


async def test_check_reports_available_cash_and_no_withdrawals():
    status = await conn().check()
    assert status.ok and status.can_trade and status.can_withdraw is False and status.balance_quote == 2500.5


async def test_a_paper_account_is_refused():
    status = await conn(account="DU1234567").check()
    assert not status.ok and "paper account" in status.message


async def test_check_explains_a_missing_gateway():
    status = await IBKRConnector(port=1, ib=FakeIB()).check()
    assert not status.ok and "IB Gateway" in status.message


async def test_candles_come_back_oldest_first_in_milliseconds():
    candles = await conn().candles("AAPL", 3)
    assert len(candles) == 3 and candles[0].ts < candles[-1].ts
    assert candles[-1].close == 104.5 and candles[0].ts % 60_000 == 0


async def test_market_orders_use_whole_shares_and_carry_the_client_id():
    c = conn()
    result = await c.market_order("AAPL", Side.BUY, 3.7, client_id="qabc")
    order = c.ib.orders[-1].order
    assert (order.action, order.totalQuantity, order.orderRef) == ("BUY", 3.0, "qabc")
    assert (result.price, result.qty, result.fee) == (101.5, 3.0, 1.0)


async def test_less_than_a_share_is_refused_before_reaching_the_broker():
    c = conn()
    with pytest.raises(RuntimeError, match="Less than one share"):
        await c.market_order("AAPL", Side.BUY, 0.6)
    assert c.ib.orders == []


async def test_an_unfilled_order_raises():
    with pytest.raises(RuntimeError, match="did not fill"):
        await conn(fills=False).market_order("AAPL", Side.SELL, 2)


async def test_an_order_still_working_after_the_wait_is_cancelled(monkeypatch):
    monkeypatch.setattr("quorum.connectors.ibkr.ORDER_TIMEOUT_S", 0)
    c = conn()
    place = c.ib.placeOrder

    def stuck(contract, order):
        trade = place(contract, order)
        trade.orderStatus.status, trade.orderStatus.filled = "Submitted", 2.0  # two of five filled, then nothing
        return trade
    c.ib.placeOrder = stuck
    result = await c.market_order("AAPL", Side.BUY, 5)
    assert c.ib.cancelled == [c.ib.orders[-1].order.orderId]
    assert result.qty == 2.0


async def test_a_stop_for_less_than_a_share_is_refused():
    c = conn()
    with pytest.raises(RuntimeError, match="too small"):
        await c.place_stop("AAPL", Side.SELL, 0.4, 95)
    assert c.ib.orders == []


async def test_stops_rest_fill_and_cancel():
    c = conn()
    oid = await c.place_stop("AAPL", Side.SELL, 5, 95.123)
    order = c.ib.orders[-1].order
    assert (order.orderType, float(order.auxPrice), order.tif) == ("STP", 95.12, "GTC")
    assert (await c.stop_state("AAPL", oid)).status == "open"
    c.ib.orders[-1].orderStatus.status, c.ib.orders[-1].orderStatus.filled = "Filled", 5
    assert (await c.stop_state("AAPL", oid)).status == "filled"
    other = await c.place_stop("AAPL", Side.SELL, 5, 90)
    assert (await c.cancel_stop("AAPL", other)).status == "gone"
    assert (await c.stop_state("AAPL", "999")).status == "gone"


async def test_holdings_come_from_ib_positions():
    assert await conn().holdings("AAPL") == 12.0


def test_build_reads_gateway_settings_from_the_account():
    c = build({"venue": "ibkr", "market": "stocks"}, {"host": "10.0.0.5", "port": "4001", "client_id": "9"})
    assert isinstance(c, IBKRConnector) and (c.host, c.port, c.client_id) == ("10.0.0.5", 4001, 9)
