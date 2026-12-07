"""US stocks and ETFs through Alpaca (paper and live accounts)."""
from __future__ import annotations

import asyncio
from datetime import datetime

import httpx

from ..models import Candle, Market, Side
from .base import Connector, ExecResult, KeyCheck, StopState

TF = {"1m": "1Min", "5m": "5Min", "15m": "15Min", "1h": "1Hour", "1d": "1Day"}
FINAL = {"filled", "canceled", "expired", "rejected", "done_for_day"}
FILL_POLL_S = 0.5


class AlpacaConnector(Connector):
    market = Market.STOCKS
    venue = "alpaca"
    supports_stops = True

    def __init__(self, api_key: str, secret: str, sandbox: bool = True, timeframe: str = "5m") -> None:
        self.timeframe = timeframe
        base = "https://paper-api.alpaca.markets" if sandbox else "https://api.alpaca.markets"
        headers = {"APCA-API-KEY-ID": api_key, "APCA-API-SECRET-KEY": secret}
        self.trade = httpx.AsyncClient(base_url=base, headers=headers, timeout=15)
        self.data = httpx.AsyncClient(base_url="https://data.alpaca.markets", headers=headers, timeout=15)

    async def candles(self, symbol: str, limit: int = 200) -> list[Candle]:
        r = await self.data.get(f"/v2/stocks/{symbol}/bars",
                                params={"timeframe": TF.get(self.timeframe, "5Min"), "limit": limit,
                                        "feed": "iex", "sort": "desc"})
        r.raise_for_status()
        bars = list(reversed(r.json().get("bars") or []))
        out = []
        for b in bars:
            ts = int(datetime.fromisoformat(b["t"].replace("Z", "+00:00")).timestamp() * 1000)
            out.append(Candle(ts, b["o"], b["h"], b["l"], b["c"], b["v"]))
        return out

    async def check(self) -> KeyCheck:
        try:
            r = await self.trade.get("/v2/account")
        except Exception as exc:
            return KeyCheck(False, False, None, f"Cannot reach Alpaca: {exc}")
        if r.status_code != 200:
            return KeyCheck(False, False, None, f"Alpaca rejected the key (HTTP {r.status_code}).")
        acc = r.json()
        if acc.get("trading_blocked"):
            return KeyCheck(False, False, False, "Trading is blocked on this account.")
        # Alpaca trading keys cannot move money out of the account.
        return KeyCheck(True, True, False, "Key works. Alpaca trading keys cannot withdraw funds.",
                        float(acc.get("cash") or 0))

    async def market_order(self, symbol: str, side: Side, qty: float, client_id: str | None = None) -> ExecResult:
        qty = round(qty, 6)
        order = {"symbol": symbol, "qty": str(qty), "side": side.value, "type": "market", "time_in_force": "day"}
        if client_id:
            order["client_order_id"] = client_id
        r = await self.trade.post("/v2/orders", json=order)
        r.raise_for_status()
        oid = r.json()["id"]
        for _ in range(10):
            await asyncio.sleep(FILL_POLL_S)
            o = (await self.trade.get(f"/v2/orders/{oid}")).json()
            if o.get("status") in FINAL:
                break
        else:
            # Market closed or no liquidity: the order would fill at some later open, unseen by the books.
            await self.trade.delete(f"/v2/orders/{oid}")
            o = (await self.trade.get(f"/v2/orders/{oid}")).json()
        filled = float(o.get("filled_qty") or 0)
        if filled <= 0 or not o.get("filled_avg_price"):
            raise RuntimeError(f"Alpaca did not fill the order: {o.get('status', 'unknown')}")
        return ExecResult(float(o["filled_avg_price"]), filled, 0.0)

    async def holdings(self, symbol: str) -> float | None:
        r = await self.trade.get(f"/v2/positions/{symbol}")
        if r.status_code == 404:
            return 0.0
        r.raise_for_status()
        return float(r.json().get("qty") or 0)

    async def place_stop(self, symbol: str, side: Side, qty: float, trigger: float) -> str:
        qty = round(qty, 6)
        # Alpaca accepts fractional stops only as day orders; those expire at the close and are placed again.
        whole = float(qty).is_integer()
        r = await self.trade.post("/v2/orders", json={
            "symbol": symbol, "qty": str(qty), "side": side.value, "type": "stop",
            "stop_price": f"{trigger:.2f}", "time_in_force": "gtc" if whole else "day"})
        if r.status_code >= 400:
            raise RuntimeError(f"Alpaca refused the stop: {r.json().get('message', r.status_code)}")
        return r.json()["id"]

    async def stop_state(self, symbol: str, order_id: str) -> StopState:
        r = await self.trade.get(f"/v2/orders/{order_id}")
        if r.status_code == 404:
            return StopState("gone")
        r.raise_for_status()
        o = r.json()
        filled = float(o.get("filled_qty") or 0)
        if o["status"] in ("new", "accepted", "pending_new", "held", "partially_filled", "pending_cancel"):
            return StopState("open")
        if filled > 0:
            return StopState("filled", float(o.get("filled_avg_price") or 0), filled, 0.0)
        return StopState("gone")

    async def cancel_stop(self, symbol: str, order_id: str) -> StopState:
        r = await self.trade.delete(f"/v2/orders/{order_id}")
        if r.status_code not in (200, 204, 404, 422):  # 422: already filled or cancelled
            r.raise_for_status()
        for _ in range(5):
            state = await self.stop_state(symbol, order_id)
            if state.status != "open":
                return state
            await asyncio.sleep(0.4)
        raise RuntimeError("Alpaca has not confirmed the stop was cancelled")

    async def close(self) -> None:
        await self.trade.aclose()
        await self.data.aclose()
