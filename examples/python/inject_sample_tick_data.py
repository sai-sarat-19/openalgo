"""
Insert synthetic ticks into db/ticks.duckdb for local testing / plotting.

Use this when the UI shows no data or you want reproducible charts without live recording.

Run from the inner openalgo package directory (where app.py lives):

    cd openalgo/openalgo
    uv run python examples/python/inject_sample_tick_data.py

Then:

    uv run python examples/python/plot_tick_data.py --symbol RELIANCE --exchange NSE --timeframe 5min
"""

from __future__ import annotations

import argparse
import math
import random
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from database.tick_db import get_connection, init_database, insert_ticks_batch  # noqa: E402


def build_rows(
    symbol: str,
    exchange: str,
    count: int,
    interval_ms: int,
    base_price: float,
    seed: int | None,
) -> list[tuple]:
    if seed is not None:
        random.seed(seed)

    now_ms = int(time.time() * 1000)
    start_ms = now_ms - (count * interval_ms)

    rows: list[tuple] = []
    price = base_price
    prev_close = price

    for i in range(count):
        ts = start_ms + i * interval_ms
        drift = 0.08 * math.sin(i / 50.0)
        noise = random.uniform(-0.35, 0.35)
        price = max(0.01, round(price + drift + noise, 2))
        open_px = prev_close
        high_px = max(open_px, price)
        low_px = min(open_px, price)
        bar_vol = random.randint(50, 800)
        ch = round(price - prev_close, 2)
        pct = round(100.0 * ch / prev_close, 4) if prev_close else 0.0

        rows.append(
            (
                ts,
                symbol.upper(),
                exchange.upper(),
                price,
                open_px,
                high_px,
                low_px,
                price,
                bar_vol,
                ch,
                pct,
                0,
            )
        )
        prev_close = price

    return rows


def main() -> None:
    p = argparse.ArgumentParser(description="Inject sample ticks into DuckDB tick_data.")
    p.add_argument("--symbol", default="RELIANCE", help="Stored symbol")
    p.add_argument("--exchange", default="NSE", help="Exchange code")
    p.add_argument("--count", type=int, default=2500, help="Number of ticks")
    p.add_argument(
        "--interval-ms",
        type=int,
        default=10_000,
        help="Milliseconds between ticks (10000 ≈ 10s → ~7h span for 2500 ticks)",
    )
    p.add_argument("--base-price", type=float, default=2450.0, help="Starting LTP")
    p.add_argument("--seed", type=int, default=42, help="RNG seed (use -1 for non-deterministic)")
    p.add_argument(
        "--clear",
        action="store_true",
        help="Delete existing tick_data rows for this symbol/exchange before insert",
    )
    args = p.parse_args()

    init_database()

    if args.clear:
        sym, ex = args.symbol.upper(), args.exchange.upper()
        with get_connection() as conn:
            conn.execute(
                "DELETE FROM tick_data WHERE symbol = ? AND exchange = ?",
                [sym, ex],
            )
        print(f"Cleared tick_data for {ex}:{sym}")

    seed = None if args.seed < 0 else args.seed
    rows = build_rows(
        args.symbol,
        args.exchange,
        args.count,
        args.interval_ms,
        args.base_price,
        seed,
    )
    n = insert_ticks_batch(rows)
    span_h = (args.count * args.interval_ms) / 3_600_000
    print(
        f"Inserted {n} sample ticks for {args.exchange.upper()}:{args.symbol.upper()} "
        f"(~{span_h:.1f} h span, every {args.interval_ms} ms)."
    )
    print("Plot with:")
    print(
        f"  uv run python examples/python/plot_tick_data.py "
        f"--symbol {args.symbol} --exchange {args.exchange} --limit {args.count} --timeframe 5min"
    )


if __name__ == "__main__":
    main()
