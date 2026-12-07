"""Build a connector from a stored account record."""
from __future__ import annotations

from ..models import Market
from .base import Connector, ExecResult, KeyCheck, StopState

__all__ = ["Connector", "ExecResult", "KeyCheck", "StopState", "build", "VENUES"]

VENUES = {
    "crypto": ["binance", "bybit", "okx", "kraken", "coinbase", "kucoin", "bitget", "gate", "mexc",
               "binanceus", "bitvavo", "bitfinex", "cryptocom", "htx", "gemini", "phemex", "bingx", "bitstamp"],
    "stocks": ["alpaca", "ibkr"],
    "forex": ["oanda"],
}

VENUE_NAMES = {
    "binance": "Binance", "bybit": "Bybit", "okx": "OKX", "kraken": "Kraken", "coinbase": "Coinbase",
    "kucoin": "KuCoin", "bitget": "Bitget", "gate": "Gate.io", "mexc": "MEXC", "binanceus": "Binance US",
    "bitvavo": "Bitvavo", "bitfinex": "Bitfinex", "cryptocom": "Crypto.com", "htx": "HTX", "gemini": "Gemini",
    "phemex": "Phemex", "bingx": "BingX", "bitstamp": "Bitstamp", "alpaca": "Alpaca", "ibkr": "Interactive Brokers",
    "oanda": "OANDA",
}

# Exchanges that need a passphrase alongside key and secret.
NEEDS_PASSPHRASE = {"okx", "kucoin", "bitget"}

SUGGESTED_MARKETS = {
    "crypto": ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT", "DOGE/USDT", "ADA/USDT", "AVAX/USDT",
               "LINK/USDT"],
    "stocks": ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "AMZN", "TSLA", "META"],
    "forex": ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CHF", "EUR_GBP"],
}


def build(account: dict, secrets: dict) -> Connector:
    venue = account["venue"]
    market = Market(account["market"])
    tf = account.get("timeframe", "5m")
    if venue not in VENUES[market.value]:
        raise ValueError(f"{venue} is not an exchange Quorum trades on")
    if account.get("sandbox"):
        raise ValueError("Testnet and practice accounts are no longer supported; connect a live account")
    if market == Market.CRYPTO:
        from .crypto import CryptoConnector
        return CryptoConnector(venue, secrets.get("api_key", ""), secrets.get("secret", ""),
                               secrets.get("password", ""), account.get("timeframe", "1m"))
    if venue == "ibkr":
        from .ibkr import IBKRConnector
        return IBKRConnector(secrets.get("host") or "127.0.0.1", int(secrets.get("port") or 4001),
                             int(secrets.get("client_id") or 7))
    if market == Market.STOCKS:
        from .stocks import AlpacaConnector
        return AlpacaConnector(secrets.get("api_key", ""), secrets.get("secret", ""), tf)
    if market == Market.FOREX:
        from .forex import OandaConnector
        return OandaConnector(secrets.get("api_key", ""), secrets.get("account_id", ""), tf)
    raise ValueError(f"Unsupported market: {market}")
