"""
Plot stored tick data from DuckDB using Plotly (no web UI / no HTML templates).

Reads the same db/ticks.duckdb file the Tick Data recorder uses (see TICK_DATABASE_PATH).

Run from the inner openalgo package directory (where app.py lives):

    cd openalgo/openalgo   # adjust if your tree differs
    uv run python examples/python/plot_tick_data.py

Pick symbol + timeframe from what is stored (interactive menus):

    uv run python examples/python/plot_tick_data.py -i

Or with venv:

    .venv/bin/python examples/python/plot_tick_data.py
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

# Package root: .../openalgo/openalgo (parent of examples/)
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from database.tick_db import get_connection  # noqa: E402

TIMEFRAME_CHOICES: tuple[tuple[str, str], ...] = (
    ("tick", "Raw ticks (line chart)"),
    ("1min", "1 minute candles"),
    ("3min", "3 minute candles"),
    ("5min", "5 minute candles"),
    ("15min", "15 minute candles"),
    ("30min", "30 minute candles"),
    ("1h", "1 hour candles"),
)


def list_instruments_with_ticks() -> list[tuple[str, str, int]]:
    """Return [(exchange, symbol, tick_count), ...] sorted for display."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT exchange, symbol, COUNT(*) AS n "
            "FROM tick_data GROUP BY exchange, symbol "
            "ORDER BY exchange, symbol"
        ).fetchall()
    return [(str(r[0]), str(r[1]), int(r[2])) for r in rows]


def interactive_select() -> tuple[str, str, str, int]:
    """
    Prompt for instrument (from DB) and timeframe. Returns
    (exchange, symbol, timeframe_key, limit).
    """
    instruments = list_instruments_with_ticks()
    if not instruments:
        raise SystemExit(
            "No rows in tick_data. Record ticks or run inject_sample_tick_data.py first."
        )

    print("\nInstruments with stored ticks:\n")
    for i, (ex, sym, n) in enumerate(instruments, start=1):
        print(f"  {i:3}. {ex}:{sym}  ({n} ticks)")
    print()

    while True:
        raw = input(f"Select number [1–{len(instruments)}]: ").strip()
        if not raw.isdigit():
            print("Enter a number from the list.")
            continue
        idx = int(raw)
        if 1 <= idx <= len(instruments):
            ex, sym, n = instruments[idx - 1]
            break
        print("Out of range.")

    print("\nTimeframe:\n")
    for i, (key, label) in enumerate(TIMEFRAME_CHOICES, start=1):
        print(f"  {i}. {label} ({key})")
    print()

    while True:
        raw = input(f"Select timeframe [1–{len(TIMEFRAME_CHOICES)}]: ").strip()
        if not raw.isdigit():
            print("Enter a number from the list.")
            continue
        tidx = int(raw)
        if 1 <= tidx <= len(TIMEFRAME_CHOICES):
            timeframe = TIMEFRAME_CHOICES[tidx - 1][0]
            break
        print("Out of range.")

    default_limit = min(50_000, max(5_000, n))
    lim_raw = input(f"Max ticks to load [{default_limit}]: ").strip()
    limit = int(lim_raw) if lim_raw.isdigit() else default_limit

    return ex, sym, timeframe, limit


def load_ticks(symbol: str, exchange: str, limit: int) -> pd.DataFrame:
    """Load the latest `limit` ticks for the instrument (chronological for plotting)."""
    sym, ex = symbol.upper().strip(), exchange.upper().strip()
    cols = (
        "timestamp, symbol, exchange, ltp, open, high, low, close, "
        "volume, change, change_percent, oi"
    )
    with get_connection() as conn:
        rows = conn.execute(
            f"SELECT {cols} FROM tick_data WHERE symbol = ? AND exchange = ? "
            "ORDER BY timestamp DESC LIMIT ?",
            [sym, ex, limit],
        ).fetchall()
    if not rows:
        raise SystemExit(f"No ticks for {ex}:{sym}. Record first or raise --limit.")
    columns = [
        "timestamp", "symbol", "exchange", "ltp", "open", "high", "low",
        "close", "volume", "change", "change_percent", "oi",
    ]
    df = pd.DataFrame([dict(zip(columns, r)) for r in rows])
    df["dt"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    return df.sort_values("dt")


def plot_ticks_line(df: pd.DataFrame, title: str) -> go.Figure:
    price = df["ltp"].where(df["ltp"].notna(), df["close"])
    fig = go.Figure(
        go.Scatter(x=df["dt"], y=price, mode="lines", name="LTP", line=dict(width=1))
    )
    fig.update_layout(
        title=title,
        template="plotly_dark",
        xaxis_title="Time (UTC)",
        yaxis_title="Price",
        height=600,
    )
    return fig


def ticks_to_ohlcv(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    """Build OHLCV bars from tick rows (uses ltp, falls back to close)."""
    work = df.set_index("dt").copy()
    px = work["ltp"].where(work["ltp"].notna(), work["close"])
    ohlc = px.resample(rule).ohlc()
    vol = work["volume"].resample(rule).sum() if "volume" in work.columns else None
    if vol is not None:
        ohlc["volume"] = vol
    ohlc = ohlc.dropna(how="all")
    return ohlc.dropna(subset=["open"], how="all")


def plot_candles(ohlc: pd.DataFrame, title: str) -> go.Figure:
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.72, 0.28], vertical_spacing=0.03)
    fig.add_trace(
        go.Candlestick(
            x=ohlc.index,
            open=ohlc["open"],
            high=ohlc["high"],
            low=ohlc["low"],
            close=ohlc["close"],
            name="OHLC",
        ),
        row=1,
        col=1,
    )
    if "volume" in ohlc.columns:
        fig.add_trace(
            go.Bar(x=ohlc.index, y=ohlc["volume"], name="Volume", marker_color="rgba(100,149,237,0.5)"),
            row=2,
            col=1,
        )
    fig.update_layout(
        title=title,
        template="plotly_dark",
        height=700,
        xaxis_rangeslider_visible=False,
    )
    fig.update_yaxes(title_text="Price", row=1, col=1)
    fig.update_yaxes(title_text="Vol", row=2, col=1)
    return fig


def main() -> None:
    p = argparse.ArgumentParser(description="Plot tick data from DuckDB with Plotly.")
    p.add_argument(
        "-i",
        "--interactive",
        action="store_true",
        help="Choose symbol (from stored data) and timeframe via prompts",
    )
    p.add_argument("--symbol", default="RELIANCE", help="Symbol as stored (e.g. RELIANCE)")
    p.add_argument("--exchange", default="NSE", help="Exchange code")
    p.add_argument("--limit", type=int, default=5000, help="Max ticks to load (newest slice by API order)")
    p.add_argument(
        "--timeframe",
        default="tick",
        choices=tuple(k for k, _ in TIMEFRAME_CHOICES),
        help="tick = line on raw ticks; else resample to OHLCV",
    )
    args = p.parse_args()

    if args.interactive:
        args.exchange, args.symbol, args.timeframe, args.limit = interactive_select()

    df = load_ticks(args.symbol, args.exchange, args.limit)
    title = f"{args.exchange}:{args.symbol} ({len(df)} ticks)"

    if args.timeframe == "tick":
        fig = plot_ticks_line(df, title)
    else:
        rule = args.timeframe if args.timeframe != "1h" else "1h"
        ohlc = ticks_to_ohlcv(df, rule)
        if ohlc.empty:
            raise SystemExit("Not enough ticks to form candles for this timeframe.")
        fig = plot_candles(ohlc, f"{title} — {args.timeframe}")

    fig.show()


if __name__ == "__main__":
    main()
