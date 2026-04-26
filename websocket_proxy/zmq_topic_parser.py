"""
Pure ZMQ market-data topic parsing for WebSocket proxy ↔ MarketDataService.

Publishers (broker adapters) use: {exchange}_{symbol}_{MODE}
  e.g. NFO_NIFTY24APR2542000CE_QUOTE, NSE_INDEX_NIFTY_50_LTP, CRYPTO_SOL_INR_LTP

MODE is always the last underscore-separated segment (LTP / QUOTE / DEPTH).
NSE_INDEX / BSE_INDEX use two leading segments for the exchange key.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ParsedZmqTopic:
    """Normalized route for market-data topics only (not CACHE_INVALIDATE / private topics)."""

    exchange: str
    symbol: str
    mode_str: str


def normalize_route(exchange: str, symbol: str) -> tuple[str, str]:
    """Single place for exchange/symbol casing (aligns with tick_config / DuckDB conventions)."""
    return (exchange.strip().upper(), symbol.strip().upper())


def normalize_subscription_key(symbol: str, exchange: str, mode: int) -> tuple[str, str, int]:
    """Subscription index key: (symbol, exchange, mode) with normalized casing."""
    ex, sym = normalize_route(exchange, symbol)
    return (sym, ex, int(mode))


def parse_zmq_market_data_topic(topic: str) -> ParsedZmqTopic | None:
    """
    Parse EXCHANGE_SYMBOL…_MODE from a ZMQ topic string.

    Returns None if the structure cannot represent a market-data route.
    Does not validate MODE against a broker map (caller uses MODE_MAP).
    """
    if not topic or not isinstance(topic, str):
        return None

    parts = topic.split("_")
    if len(parts) < 3:
        return None

    mode_str = parts[-1]
    remaining = parts[:-1]

    if len(remaining) >= 2 and remaining[0] in ("NSE", "BSE") and remaining[1] == "INDEX":
        exchange = f"{remaining[0]}_{remaining[1]}"
        symbol = "_".join(remaining[2:])
    else:
        exchange = remaining[0]
        symbol = "_".join(remaining[1:])

    if not symbol:
        return None

    ex, sym = normalize_route(exchange, symbol)
    mode_norm = mode_str.strip().upper()
    if not mode_norm:
        return None

    return ParsedZmqTopic(exchange=ex, symbol=sym, mode_str=mode_norm)
