"""Unit tests for websocket_proxy.zmq_topic_parser (no network, no ZMQ)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from websocket_proxy.zmq_topic_parser import (  # noqa: E402
    normalize_route,
    normalize_subscription_key,
    parse_zmq_market_data_topic,
)


def _assert(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def run_tests() -> None:
    # Standard equity
    p = parse_zmq_market_data_topic("NSE_RELIANCE_LTP")
    _assert(p is not None, "NSE RELIANCE")
    _assert(p.exchange == "NSE" and p.symbol == "RELIANCE" and p.mode_str == "LTP", str(p))

    # Case normalization (feed quirks)
    p = parse_zmq_market_data_topic("nfo_nifty24apr2542000ce_quote")
    _assert(p is not None, "lower case topic")
    _assert(p.exchange == "NFO", "ex")
    _assert(p.symbol == "NIFTY24APR2542000CE", "sym")
    _assert(p.mode_str == "QUOTE", "mode")

    # Index
    p = parse_zmq_market_data_topic("NSE_INDEX_NIFTY_50_LTP")
    _assert(p is not None, "index")
    _assert(p.exchange == "NSE_INDEX", "idx ex")
    _assert(p.symbol == "NIFTY_50", "idx sym")

    # Crypto-style symbol with underscores
    p = parse_zmq_market_data_topic("CRYPTO_SOL_INR_LTP")
    _assert(p is not None, "crypto")
    _assert(p.exchange == "CRYPTO" and p.symbol == "SOL_INR", str(p))

    # Invalid
    _assert(parse_zmq_market_data_topic("") is None, "empty")
    _assert(parse_zmq_market_data_topic("NSE_ONLY") is None, "too short")
    _assert(parse_zmq_market_data_topic("NSE__LTP") is None, "empty symbol")  # symbol empty

    # Subscription key stable
    k1 = normalize_subscription_key("reliance", "nse", 2)
    k2 = normalize_subscription_key("RELIANCE", "NSE", 2)
    _assert(k1 == k2, f"keys differ: {k1} vs {k2}")

    ex, sym = normalize_route("  nfo  ", "  Nifty24  ")
    _assert(ex == "NFO" and sym == "NIFTY24", "strip")

    print("test_zmq_topic_parser: all OK")


if __name__ == "__main__":
    run_tests()
