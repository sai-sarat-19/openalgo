# database/tick_db.py
"""
Tick Data DuckDB Database Module

High-performance columnar storage for live tick data recording.
Stores LTP, Quote, and Depth ticks captured from the WebSocket feed
during market hours, with configurable instrument selection and retention.
"""

import os
import time
from contextlib import contextmanager
from datetime import date, datetime

from dotenv import load_dotenv

from utils.logging import get_logger

logger = get_logger(__name__)

load_dotenv()

TICK_DB_PATH = os.getenv("TICK_DATABASE_PATH", "db/ticks.duckdb")


def get_db_path() -> str:
    """Get absolute path to the tick DuckDB database file."""
    if os.path.isabs(TICK_DB_PATH):
        return TICK_DB_PATH
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_dir, TICK_DB_PATH)


def ensure_db_directory():
    """Ensure the database directory exists."""
    db_path = get_db_path()
    db_dir = os.path.dirname(db_path)
    if db_dir and not os.path.exists(db_dir):
        os.makedirs(db_dir, exist_ok=True)
        logger.info(f"Created database directory: {db_dir}")


@contextmanager
def get_connection(max_retries: int = 3, retry_delay: float = 0.5):
    """
    Get a DuckDB connection with retry logic for concurrent access.

    Usage:
        with get_connection() as conn:
            result = conn.execute("SELECT * FROM tick_data").fetchall()
    """
    ensure_db_directory()
    db_path = get_db_path()
    conn = None
    last_error = None

    for attempt in range(max_retries):
        try:
            import duckdb

            conn = duckdb.connect(db_path)
            break
        except Exception as e:
            last_error = e
            if attempt < max_retries - 1:
                logger.debug(f"Tick DuckDB connection attempt {attempt + 1} failed, retrying: {e}")
                time.sleep(retry_delay * (attempt + 1))
            else:
                logger.exception(
                    f"Failed to connect to tick DuckDB after {max_retries} attempts: {e}"
                )

    if conn is None:
        raise last_error or Exception("Failed to connect to tick DuckDB")

    try:
        yield conn
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Schema initialisation
# ---------------------------------------------------------------------------

def init_database():
    """Create all tick data tables and indexes if they don't exist."""
    ensure_db_directory()

    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tick_config (
                id              INTEGER PRIMARY KEY,
                symbol          VARCHAR NOT NULL,
                exchange        VARCHAR NOT NULL,
                instrument_type VARCHAR NOT NULL DEFAULT 'EQ',
                expiry          VARCHAR,
                strike          DOUBLE,
                mode            INTEGER NOT NULL DEFAULT 2,
                enabled         BOOLEAN NOT NULL DEFAULT TRUE,
                added_at        TIMESTAMP DEFAULT current_timestamp,
                UNIQUE (symbol, exchange, expiry, strike)
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS tick_settings (
                id                  INTEGER PRIMARY KEY DEFAULT 1,
                retention_days      INTEGER NOT NULL DEFAULT 15,
                auto_start          BOOLEAN NOT NULL DEFAULT TRUE,
                recording_active    BOOLEAN NOT NULL DEFAULT FALSE,
                flush_interval_sec  DOUBLE NOT NULL DEFAULT 1.0,
                updated_at          TIMESTAMP DEFAULT current_timestamp
            )
        """)
        conn.execute(
            "INSERT INTO tick_settings (id) SELECT 1 "
            "WHERE NOT EXISTS (SELECT 1 FROM tick_settings WHERE id = 1)"
        )

        conn.execute("""
            CREATE TABLE IF NOT EXISTS tick_data (
                timestamp       BIGINT NOT NULL,
                symbol          VARCHAR NOT NULL,
                exchange        VARCHAR NOT NULL,
                ltp             DOUBLE NOT NULL,
                open            DOUBLE,
                high            DOUBLE,
                low             DOUBLE,
                close           DOUBLE,
                volume          BIGINT,
                change          DOUBLE,
                change_percent  DOUBLE,
                oi              BIGINT
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_tick_data_sym_ts
                ON tick_data (symbol, exchange, timestamp)
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS depth_data (
                timestamp       BIGINT NOT NULL,
                symbol          VARCHAR NOT NULL,
                exchange        VARCHAR NOT NULL,
                level           INTEGER NOT NULL,
                bid_price       DOUBLE,
                bid_qty         BIGINT,
                bid_orders      INTEGER,
                ask_price       DOUBLE,
                ask_qty         BIGINT,
                ask_orders      INTEGER
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_depth_data_sym_ts
                ON depth_data (symbol, exchange, timestamp)
        """)

    logger.info("Tick database initialized")


# ---------------------------------------------------------------------------
# tick_config — CRUD
# ---------------------------------------------------------------------------

def _next_config_id(conn) -> int:
    """Get next available id for tick_config (manual auto-increment)."""
    result = conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM tick_config").fetchone()
    return result[0]


def add_config(
    symbol: str,
    exchange: str,
    instrument_type: str = "EQ",
    expiry: str | None = None,
    strike: float | None = None,
    mode: int = 2,
) -> int:
    """
    Add a single instrument to the recording config.
    Returns the new config id.  Skips if duplicate (symbol+exchange+expiry+strike).
    """
    symbol = symbol.upper().strip()
    exchange = exchange.upper().strip()

    with get_connection() as conn:
        existing = conn.execute(
            "SELECT id FROM tick_config "
            "WHERE symbol = ? AND exchange = ? "
            "AND COALESCE(expiry, '') = COALESCE(?, '') "
            "AND COALESCE(strike, 0) = COALESCE(?, 0)",
            [symbol, exchange, expiry, strike],
        ).fetchone()

        if existing:
            logger.debug(f"Tick config already exists for {exchange}:{symbol}, id={existing[0]}")
            return existing[0]

        new_id = _next_config_id(conn)
        conn.execute(
            "INSERT INTO tick_config (id, symbol, exchange, instrument_type, "
            "expiry, strike, mode, enabled) VALUES (?, ?, ?, ?, ?, ?, ?, TRUE)",
            [new_id, symbol, exchange, instrument_type, expiry, strike, mode],
        )
        logger.info(f"Added tick config id={new_id}: {exchange}:{symbol} mode={mode}")
        return new_id


def get_all_configs(enabled_only: bool = False) -> list[dict]:
    """Return all tick_config rows as list of dicts. Auto-creates tables if missing."""
    try:
        with get_connection() as conn:
            where = "WHERE enabled = TRUE" if enabled_only else ""
            rows = conn.execute(
                f"SELECT id, symbol, exchange, instrument_type, expiry, strike, "
                f"mode, enabled, added_at FROM tick_config {where} ORDER BY id"
            ).fetchall()
    except Exception:
        init_database()
        return []

    columns = [
        "id", "symbol", "exchange", "instrument_type",
        "expiry", "strike", "mode", "enabled", "added_at",
    ]
    return [dict(zip(columns, row)) for row in rows]


def get_config_by_id(config_id: int) -> dict | None:
    """Return a single tick_config row by id, or None."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id, symbol, exchange, instrument_type, expiry, strike, "
            "mode, enabled, added_at FROM tick_config WHERE id = ?",
            [config_id],
        ).fetchone()

    if not row:
        return None

    columns = [
        "id", "symbol", "exchange", "instrument_type",
        "expiry", "strike", "mode", "enabled", "added_at",
    ]
    return dict(zip(columns, row))


def update_config(config_id: int, **fields) -> bool:
    """
    Update one or more fields on a tick_config row.
    Accepted fields: mode, enabled, instrument_type, expiry, strike.
    Returns True if the row was found and updated.
    """
    allowed = {"mode", "enabled", "instrument_type", "expiry", "strike"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return False

    set_clause = ", ".join(f"{k} = ?" for k in updates)
    values = list(updates.values()) + [config_id]

    with get_connection() as conn:
        result = conn.execute(
            f"UPDATE tick_config SET {set_clause} WHERE id = ?", values
        )
        changed = result.fetchone() is None  # DuckDB UPDATE doesn't return rowcount easily
        # Verify the row exists
        exists = conn.execute(
            "SELECT 1 FROM tick_config WHERE id = ?", [config_id]
        ).fetchone()

    return exists is not None


def remove_config(config_id: int) -> bool:
    """Delete a tick_config row by id. Returns True if it existed."""
    with get_connection() as conn:
        existed = conn.execute(
            "SELECT 1 FROM tick_config WHERE id = ?", [config_id]
        ).fetchone()
        if existed:
            conn.execute("DELETE FROM tick_config WHERE id = ?", [config_id])
            logger.info(f"Removed tick config id={config_id}")
        return existed is not None


# ---------------------------------------------------------------------------
# tick_config — bulk operations
# ---------------------------------------------------------------------------

def bulk_add_configs(configs: list[dict]) -> int:
    """
    Batch-insert multiple instrument configs.
    Each dict must have: symbol, exchange, instrument_type, mode.
    Optional: expiry, strike.
    Skips duplicates.  Returns number of rows actually inserted.
    """
    if not configs:
        return 0

    added = 0
    with get_connection() as conn:
        for cfg in configs:
            symbol = cfg["symbol"].upper().strip()
            exchange = cfg["exchange"].upper().strip()
            expiry = cfg.get("expiry")
            strike = cfg.get("strike")

            existing = conn.execute(
                "SELECT 1 FROM tick_config "
                "WHERE symbol = ? AND exchange = ? "
                "AND COALESCE(expiry, '') = COALESCE(?, '') "
                "AND COALESCE(strike, 0) = COALESCE(?, 0)",
                [symbol, exchange, expiry, strike],
            ).fetchone()

            if existing:
                continue

            new_id = _next_config_id(conn)
            conn.execute(
                "INSERT INTO tick_config (id, symbol, exchange, instrument_type, "
                "expiry, strike, mode, enabled) VALUES (?, ?, ?, ?, ?, ?, ?, TRUE)",
                [
                    new_id,
                    symbol,
                    exchange,
                    cfg.get("instrument_type", "EQ"),
                    expiry,
                    strike,
                    cfg.get("mode", 2),
                ],
            )
            added += 1

    if added:
        logger.info(f"Bulk-added {added} tick configs (skipped {len(configs) - added} duplicates)")
    return added


def remove_expired_configs() -> int:
    """
    Delete tick_config rows whose expiry date is in the past.
    Returns number of rows removed.
    """
    today_str = date.today().isoformat()

    with get_connection() as conn:
        count_row = conn.execute(
            "SELECT COUNT(*) FROM tick_config "
            "WHERE expiry IS NOT NULL AND expiry < ?",
            [today_str],
        ).fetchone()
        count = count_row[0] if count_row else 0

        if count > 0:
            conn.execute(
                "DELETE FROM tick_config WHERE expiry IS NOT NULL AND expiry < ?",
                [today_str],
            )
            logger.info(f"Removed {count} expired tick configs (before {today_str})")

    return count


# ---------------------------------------------------------------------------
# tick_settings — read / update
# ---------------------------------------------------------------------------

def get_settings() -> dict:
    """Return the single settings row as a dict. Auto-creates tables if missing."""
    defaults = {
        "retention_days": 15,
        "auto_start": True,
        "recording_active": False,
        "flush_interval_sec": 1.0,
    }
    try:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT id, retention_days, auto_start, recording_active, "
                "flush_interval_sec, updated_at FROM tick_settings WHERE id = 1"
            ).fetchone()
    except Exception:
        init_database()
        return defaults

    if not row:
        return defaults

    return {
        "retention_days": row[1],
        "auto_start": row[2],
        "recording_active": row[3],
        "flush_interval_sec": row[4],
        "updated_at": row[5],
    }


def update_settings(**fields) -> bool:
    """
    Update one or more settings fields.
    Accepted: retention_days, auto_start, recording_active, flush_interval_sec.
    """
    allowed = {"retention_days", "auto_start", "recording_active", "flush_interval_sec"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return False

    updates["updated_at"] = datetime.now().isoformat()
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    values = list(updates.values())

    with get_connection() as conn:
        conn.execute(f"UPDATE tick_settings SET {set_clause} WHERE id = 1", values)

    return True


# ---------------------------------------------------------------------------
# tick_data — batch writes
# ---------------------------------------------------------------------------

def insert_ticks_batch(rows: list[tuple]) -> int:
    """
    Batch-insert tick rows into tick_data.
    Each tuple: (timestamp, symbol, exchange, ltp, open, high, low, close,
                  volume, change, change_percent, oi)
    Returns number of rows inserted.
    """
    if not rows:
        return 0

    with get_connection() as conn:
        conn.executemany(
            "INSERT INTO tick_data (timestamp, symbol, exchange, ltp, open, high, "
            "low, close, volume, change, change_percent, oi) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )

    return len(rows)


def insert_depth_batch(rows: list[tuple]) -> int:
    """
    Batch-insert depth rows into depth_data.
    Each tuple: (timestamp, symbol, exchange, level,
                  bid_price, bid_qty, bid_orders,
                  ask_price, ask_qty, ask_orders)
    Returns number of rows inserted.
    """
    if not rows:
        return 0

    with get_connection() as conn:
        conn.executemany(
            "INSERT INTO depth_data (timestamp, symbol, exchange, level, "
            "bid_price, bid_qty, bid_orders, ask_price, ask_qty, ask_orders) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )

    return len(rows)


# ---------------------------------------------------------------------------
# tick_data — reads
# ---------------------------------------------------------------------------

def query_ticks(
    symbol: str,
    exchange: str,
    from_ts: int | None = None,
    to_ts: int | None = None,
    limit: int = 1000,
    offset: int = 0,
    newest_first: bool = False,
) -> list[dict]:
    """
    Query tick_data for a specific instrument with optional time range.
    Returns list of dicts in chronological order (oldest → newest).

    When newest_first=True, the newest `limit` rows are fetched (then reversed)
    so callers like charts get a recent window, not the oldest slice.
    """
    conditions = ["symbol = ?", "exchange = ?"]
    params: list = [symbol.upper(), exchange.upper()]

    if from_ts is not None:
        conditions.append("timestamp >= ?")
        params.append(from_ts)
    if to_ts is not None:
        conditions.append("timestamp <= ?")
        params.append(to_ts)

    where = " AND ".join(conditions)
    order_sql = "DESC" if newest_first else "ASC"
    params.extend([limit, offset])

    with get_connection() as conn:
        rows = conn.execute(
            f"SELECT timestamp, symbol, exchange, ltp, open, high, low, close, "
            f"volume, change, change_percent, oi "
            f"FROM tick_data WHERE {where} "
            f"ORDER BY timestamp {order_sql} LIMIT ? OFFSET ?",
            params,
        ).fetchall()

    if newest_first:
        rows = list(reversed(rows))

    columns = [
        "timestamp", "symbol", "exchange", "ltp", "open", "high", "low",
        "close", "volume", "change", "change_percent", "oi",
    ]
    return [dict(zip(columns, row)) for row in rows]


def query_ticks_multi(
    pairs: list[tuple[str, str]],
    from_ts: int | None = None,
    to_ts: int | None = None,
    limit: int = 500_000,
) -> list[dict]:
    """
    Query tick_data for many (exchange, symbol) pairs, optional time range.
    Rows are ordered exchange, symbol, timestamp ascending (CSV-friendly).
    """
    if not pairs:
        return []

    seen: set[tuple[str, str]] = set()
    norm: list[tuple[str, str]] = []
    for ex, sym in pairs:
        k = (ex.upper().strip(), sym.upper().strip())
        if k in seen:
            continue
        seen.add(k)
        norm.append(k)

    cap = min(max(1, limit), 1_000_000)
    values_clause = ", ".join(["(?, ?)"] * len(norm))
    flat: list = []
    for ex, sym in norm:
        flat.extend([ex, sym])

    where_clauses: list[str] = []
    params: list = list(flat)
    if from_ts is not None:
        where_clauses.append("t.timestamp >= ?")
        params.append(from_ts)
    if to_ts is not None:
        where_clauses.append("t.timestamp <= ?")
        params.append(to_ts)
    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    params.append(cap)

    sql = (
        "SELECT t.timestamp, t.symbol, t.exchange, t.ltp, t.open, t.high, t.low, t.close, "
        "t.volume, t.change, t.change_percent, t.oi "
        "FROM tick_data t "
        f"INNER JOIN (VALUES {values_clause}) AS p(exchange, symbol) "
        "ON t.exchange = p.exchange AND t.symbol = p.symbol "
        f"{where_sql} "
        "ORDER BY t.exchange, t.symbol, t.timestamp ASC "
        "LIMIT ?"
    )

    with get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()

    columns = [
        "timestamp", "symbol", "exchange", "ltp", "open", "high", "low",
        "close", "volume", "change", "change_percent", "oi",
    ]
    return [dict(zip(columns, row)) for row in rows]


def query_depth(
    symbol: str,
    exchange: str,
    from_ts: int | None = None,
    to_ts: int | None = None,
    limit: int = 1000,
    offset: int = 0,
) -> list[dict]:
    """Query depth_data for a specific instrument with optional time range."""
    conditions = ["symbol = ?", "exchange = ?"]
    params: list = [symbol.upper(), exchange.upper()]

    if from_ts is not None:
        conditions.append("timestamp >= ?")
        params.append(from_ts)
    if to_ts is not None:
        conditions.append("timestamp <= ?")
        params.append(to_ts)

    where = " AND ".join(conditions)
    params.extend([limit, offset])

    with get_connection() as conn:
        rows = conn.execute(
            f"SELECT timestamp, symbol, exchange, level, "
            f"bid_price, bid_qty, bid_orders, ask_price, ask_qty, ask_orders "
            f"FROM depth_data WHERE {where} "
            f"ORDER BY timestamp ASC, level ASC LIMIT ? OFFSET ?",
            params,
        ).fetchall()

    columns = [
        "timestamp", "symbol", "exchange", "level",
        "bid_price", "bid_qty", "bid_orders",
        "ask_price", "ask_qty", "ask_orders",
    ]
    return [dict(zip(columns, row)) for row in rows]


def get_latest_ticks(limit: int = 50) -> list[dict]:
    """Return the most recent N ticks across all instruments."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT timestamp, symbol, exchange, ltp, open, high, low, close, "
            "volume, change, change_percent, oi "
            "FROM tick_data ORDER BY timestamp DESC LIMIT ?",
            [limit],
        ).fetchall()

    columns = [
        "timestamp", "symbol", "exchange", "ltp", "open", "high", "low",
        "close", "volume", "change", "change_percent", "oi",
    ]
    return [dict(zip(columns, row)) for row in rows]


# ---------------------------------------------------------------------------
# tick_data — utilities
# ---------------------------------------------------------------------------

def get_tick_count(symbol: str | None = None, exchange: str | None = None) -> int:
    """Count tick_data rows, optionally filtered by symbol/exchange."""
    try:
        conditions = []
        params = []

        if symbol:
            conditions.append("symbol = ?")
            params.append(symbol.upper())
        if exchange:
            conditions.append("exchange = ?")
            params.append(exchange.upper())

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        with get_connection() as conn:
            row = conn.execute(f"SELECT COUNT(*) FROM tick_data {where}", params).fetchone()

        return row[0] if row else 0
    except Exception:
        return 0


def list_instruments_with_ticks() -> list[dict]:
    """
    Instruments that have at least one row in tick_data.
    Each dict: exchange, symbol, tick_count (int).
    """
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT exchange, symbol, COUNT(*) AS n "
            "FROM tick_data GROUP BY exchange, symbol "
            "ORDER BY exchange, symbol"
        ).fetchall()
    return [
        {"exchange": str(r[0]), "symbol": str(r[1]), "tick_count": int(r[2])}
        for r in rows
    ]


def get_distinct_dates() -> list[str]:
    """Return distinct dates (YYYY-MM-DD) present in tick_data, newest first."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT DISTINCT CAST(epoch_ms(timestamp) AS DATE) AS dt "
            "FROM tick_data ORDER BY dt DESC"
        ).fetchall()

    return [str(row[0]) for row in rows]


def get_storage_stats() -> dict:
    """Return storage statistics for the tick database."""
    with get_connection() as conn:
        tick_count = conn.execute("SELECT COUNT(*) FROM tick_data").fetchone()[0]
        depth_count = conn.execute("SELECT COUNT(*) FROM depth_data").fetchone()[0]

        oldest = conn.execute("SELECT MIN(timestamp) FROM tick_data").fetchone()[0]
        newest = conn.execute("SELECT MAX(timestamp) FROM tick_data").fetchone()[0]

    db_path = get_db_path()
    size_bytes = os.path.getsize(db_path) if os.path.exists(db_path) else 0

    return {
        "tick_count": tick_count,
        "depth_count": depth_count,
        "oldest_timestamp": oldest,
        "newest_timestamp": newest,
        "db_size_mb": round(size_bytes / (1024 * 1024), 2),
    }


def cleanup_old_ticks(retention_days: int) -> int:
    """
    Delete tick_data and depth_data rows older than retention_days.
    Returns total rows deleted across both tables.
    """
    cutoff_ms = int((time.time() - retention_days * 86400) * 1000)
    total_deleted = 0

    with get_connection() as conn:
        tick_count = conn.execute(
            "SELECT COUNT(*) FROM tick_data WHERE timestamp < ?", [cutoff_ms]
        ).fetchone()[0]
        if tick_count > 0:
            conn.execute("DELETE FROM tick_data WHERE timestamp < ?", [cutoff_ms])
            total_deleted += tick_count

        depth_count = conn.execute(
            "SELECT COUNT(*) FROM depth_data WHERE timestamp < ?", [cutoff_ms]
        ).fetchone()[0]
        if depth_count > 0:
            conn.execute("DELETE FROM depth_data WHERE timestamp < ?", [cutoff_ms])
            total_deleted += depth_count

    if total_deleted > 0:
        logger.info(
            f"Tick retention cleanup: removed {tick_count} ticks + "
            f"{depth_count} depth rows older than {retention_days} days"
        )

    return total_deleted
