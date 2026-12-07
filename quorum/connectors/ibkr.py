"""US stocks and ETFs through Interactive Brokers.

IBKR has no web API for keys: Quorum talks to IB Gateway or Trader Workstation running on the same machine
(or one it can reach), which holds the login. Live accounts listen on port 4001 (Gateway) or 7496 (TWS).
Paper accounts are refused. The API cannot move money out of the account.
"""
from __future__ import annotations

import asyncio
import math
from datetime import timezone

from ib_async import IB, MarketOrder, Stock, StopOrder

from ..models import Candle, Market, Side
from .base import Connector, ExecResult, KeyCheck, StopState

ORDER_TIMEOUT_S = 20
DONE = {"Filled", "Cancelled", "ApiCancelled", "Inactive"}


class IBKRConnector(Connector):
    market = Market.STOCKS
    venue = "ibkr"
    timeframe = "1m"
    poll_seconds = 15.0
    supports_stops = True

    def __init__(self, host: str = "127.0.0.1", port: int = 4001, client_id: int = 7, ib: IB | None = None) -> None:
        self.host, self.port, self.client_id = host, port, client_id
        self.ib = ib or IB()
        self._contracts: dict[str, Stock] = {}
        self._stops: dict[str, object] = {}

    async def _ensure(self) -> None:
        if not self.ib.isConnected():
            await self.ib.connectAsync(self.host, self.port, clientId=self.client_id, timeout=10)

    async def _contract(self, symbol: str) -> Stock:
        if symbol not in self._contracts:
            await self._ensure()
            stock = Stock(symbol, "SMART", "USD")
            await self.ib.qualifyContractsAsync(stock)
            self._contracts[symbol] = stock
        return self._contracts[symbol]

    async def candles(self, symbol: str, limit: int = 200) -> list[Candle]:
        contract = await self._contract(symbol)
        days = max(1, math.ceil(limit / 960))  # about 16 hours of one-minute bars per day outside regular hours
        bars = await self.ib.reqHistoricalDataAsync(contract, "", f"{days} D", "1 min", "TRADES", False, formatDate=2)
        out = [Candle(int(b.date.replace(tzinfo=b.date.tzinfo or timezone.utc).timestamp() * 1000),
                      float(b.open), float(b.high), float(b.low), float(b.close), float(b.volume)) for b in bars]
        return out[-limit:]

    async def check(self) -> KeyCheck:
        try:
            await self._ensure()
            summary = await self.ib.accountSummaryAsync()
        except (ConnectionError, OSError, asyncio.TimeoutError) as exc:
            return KeyCheck(False, False, None, f"Cannot reach IB Gateway or TWS at {self.host}:{self.port}: {exc}. "
                                                "Start it, log in and enable the API in its settings.")
        if any(a.startswith("D") for a in self.ib.managedAccounts()):  # IBKR paper account ids start with D
            return KeyCheck(False, False, False, "This gateway is logged in to an IBKR paper account. Quorum trades "
                                                 "live accounts only: log in with your live account.")
        cash = next((float(v.value) for v in summary if v.tag == "AvailableFunds" and v.currency == "USD"), None)
        return KeyCheck(True, True, False, "Connected to IBKR. The API cannot withdraw funds.", cash)

    def normalize_qty(self, symbol: str, qty: float) -> float:
        return float(math.floor(qty))  # whole shares: IBKR's API does not take fractions for most accounts

    async def _wait(self, trade) -> None:
        for _ in range(ORDER_TIMEOUT_S * 4):
            if trade.orderStatus.status in DONE:
                return
            await asyncio.sleep(0.25)

    async def market_order(self, symbol: str, side: Side, qty: float, client_id: str | None = None) -> ExecResult:
        qty = self.normalize_qty(symbol, qty)
        if qty < 1:
            raise RuntimeError(f"Less than one share of {symbol}: raise the trader's budget")
        order = MarketOrder("BUY" if side == Side.BUY else "SELL", qty)
        if client_id:
            order.orderRef = client_id
        trade = self.ib.placeOrder(await self._contract(symbol), order)
        await self._wait(trade)
        if trade.orderStatus.status not in DONE:
            # Still working (outside market hours, say). Left alone it could fill later, behind the books' back.
            self.ib.cancelOrder(trade.order)
            await self._wait(trade)
        status = trade.orderStatus
        if status.status != "Filled" and not status.filled:
            raise RuntimeError(f"IBKR did not fill the order: {status.status}")
        fee = sum(abs(f.commissionReport.commission or 0) for f in trade.fills if f.commissionReport)
        return ExecResult(float(status.avgFillPrice), float(status.filled), fee)

    async def place_stop(self, symbol: str, side: Side, qty: float, trigger: float) -> str:
        qty = self.normalize_qty(symbol, qty)
        if qty < 1:
            raise RuntimeError("Position is too small for a stop order")
        order = StopOrder("SELL" if side == Side.SELL else "BUY", qty, round(trigger, 2), tif="GTC")
        trade = self.ib.placeOrder(await self._contract(symbol), order)
        oid = str(trade.order.orderId)
        self._stops[oid] = trade
        return oid

    def _find(self, order_id: str):
        return self._stops.get(order_id) or next(
            (t for t in self.ib.trades() if str(t.order.orderId) == order_id), None)

    async def stop_state(self, symbol: str, order_id: str) -> StopState:
        await self._ensure()
        trade = self._find(order_id)
        if trade is None:
            return StopState("gone")  # not in this session's orders; reconciliation catches a fill we missed
        status = trade.orderStatus
        if status.status == "Filled" or (status.status in DONE and status.filled):
            fee = sum(abs(f.commissionReport.commission or 0) for f in trade.fills if f.commissionReport)
            return StopState("filled", float(status.avgFillPrice), float(status.filled), fee)
        if status.status in DONE:
            return StopState("gone")
        return StopState("open")

    async def cancel_stop(self, symbol: str, order_id: str) -> StopState:
        trade = self._find(order_id)
        if trade is None:
            return StopState("gone")
        self.ib.cancelOrder(trade.order)
        await self._wait(trade)
        return await self.stop_state(symbol, order_id)

    async def holdings(self, symbol: str) -> float | None:
        await self._ensure()
        return float(sum(p.position for p in self.ib.positions() if p.contract.symbol == symbol))

    async def close(self) -> None:
        if self.ib.isConnected():
            self.ib.disconnect()
