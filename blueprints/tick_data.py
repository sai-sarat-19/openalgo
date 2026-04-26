# blueprints/tick_data.py
"""
Tick Data Blueprint

API routes for live tick data recording configuration and control.
Note: The /tick-data page is served by react_app.py (React frontend).
"""

import traceback

from flask import Blueprint, jsonify, request

from utils.logging import get_logger
from utils.session import check_session_validity

logger = get_logger(__name__)

tick_data_bp = Blueprint("tick_data_bp", __name__, url_prefix="/tickdata")


# =============================================================================
# Step 21: Instrument Config CRUD
# =============================================================================


@tick_data_bp.route("/api/config", methods=["GET"])
@check_session_validity
def get_configs():
    """List all configured instruments."""
    try:
        from database import tick_db

        enabled_only = request.args.get("enabled_only", "false").lower() == "true"
        configs = tick_db.get_all_configs(enabled_only=enabled_only)
        return jsonify({"status": "success", "data": configs, "count": len(configs)})
    except Exception as e:
        logger.error(f"Error getting tick configs: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


@tick_data_bp.route("/api/config", methods=["POST"])
@check_session_validity
def add_config():
    """
    Add a single instrument to recording config.
    Body: {symbol, exchange, instrument_type?, expiry?, strike?, mode?}
    """
    try:
        from services.tick_data_service import get_tick_data_service

        data = request.get_json()
        if not data or not data.get("symbol") or not data.get("exchange"):
            return jsonify({"status": "error", "message": "symbol and exchange are required"}), 400

        svc = get_tick_data_service()
        config_id = svc.add_instrument(
            symbol=data["symbol"],
            exchange=data["exchange"],
            instrument_type=data.get("instrument_type", "EQ"),
            expiry=data.get("expiry"),
            strike=data.get("strike"),
            mode=data.get("mode", 2),
        )
        return jsonify({"status": "success", "id": config_id})
    except Exception as e:
        logger.error(f"Error adding tick config: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


@tick_data_bp.route("/api/config/<int:config_id>", methods=["PUT"])
@check_session_validity
def update_config(config_id):
    """
    Update an instrument config.
    Body: {mode?, enabled?}
    """
    try:
        from database import tick_db

        data = request.get_json()
        if not data:
            return jsonify({"status": "error", "message": "No data provided"}), 400

        result = tick_db.update_config(config_id, **data)
        if result:
            return jsonify({"status": "success"})
        else:
            return jsonify({"status": "error", "message": "Config not found"}), 404
    except Exception as e:
        logger.error(f"Error updating tick config: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


@tick_data_bp.route("/api/config/<int:config_id>", methods=["DELETE"])
@check_session_validity
def delete_config(config_id):
    """Remove an instrument from recording config."""
    try:
        from services.tick_data_service import get_tick_data_service

        svc = get_tick_data_service()
        result = svc.remove_instrument(config_id)
        if result:
            return jsonify({"status": "success"})
        else:
            return jsonify({"status": "error", "message": "Config not found"}), 404
    except Exception as e:
        logger.error(f"Error deleting tick config: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


# =============================================================================
# Step 22: Quick-add chain endpoint
# =============================================================================


@tick_data_bp.route("/api/config/chain", methods=["POST"])
@check_session_validity
def add_chain():
    """
    Quick-add an entire option or futures chain.
    Body: {underlying, exchange?, expiry?, instrument_type, strike_min?, strike_max?, mode?}

    instrument_type: "FUT", "CE", "PE", or "CEPE" (both)
    """
    try:
        from services.tick_data_service import get_tick_data_service

        data = request.get_json()
        if not data or not data.get("underlying"):
            return jsonify({"status": "error", "message": "underlying is required"}), 400
        if not data.get("instrument_type"):
            return jsonify({"status": "error", "message": "instrument_type is required"}), 400

        svc = get_tick_data_service()
        count = svc.bulk_add_chain(
            underlying=data["underlying"],
            exchange=data.get("exchange", "NFO"),
            expiry=data.get("expiry"),
            instrument_type=data["instrument_type"],
            strike_min=data.get("strike_min"),
            strike_max=data.get("strike_max"),
            atm_range=data.get("atm_range"),
            mode=data.get("mode", 2),
        )
        return jsonify({"status": "success", "added": count})
    except Exception as e:
        logger.error(f"Error adding tick chain: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


# =============================================================================
# Step 23: Settings endpoints
# =============================================================================


@tick_data_bp.route("/api/settings", methods=["GET"])
@check_session_validity
def get_settings():
    """Get tick recording settings."""
    try:
        from database import tick_db

        settings = tick_db.get_settings()
        return jsonify({"status": "success", "data": settings})
    except Exception as e:
        logger.error(f"Error getting tick settings: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


@tick_data_bp.route("/api/settings", methods=["PUT"])
@check_session_validity
def update_settings():
    """
    Update tick recording settings.
    Body: {retention_days?, auto_start?, flush_interval_sec?}
    """
    try:
        from database import tick_db

        data = request.get_json()
        if not data:
            return jsonify({"status": "error", "message": "No data provided"}), 400

        tick_db.update_settings(**data)
        return jsonify({"status": "success"})
    except Exception as e:
        logger.error(f"Error updating tick settings: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


# =============================================================================
# Step 24: Recording control endpoints
# =============================================================================


@tick_data_bp.route("/api/start", methods=["POST"])
@check_session_validity
def start_recording():
    """Manually start tick recording."""
    try:
        from services.tick_data_service import get_tick_data_service

        svc = get_tick_data_service()
        svc.start_recording()
        return jsonify({"status": "success", "message": "Recording started"})
    except Exception as e:
        logger.error(f"Error starting tick recording: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


@tick_data_bp.route("/api/stop", methods=["POST"])
@check_session_validity
def stop_recording():
    """Manually stop tick recording."""
    try:
        from services.tick_data_service import get_tick_data_service

        svc = get_tick_data_service()
        svc.stop_recording()
        return jsonify({"status": "success", "message": "Recording stopped"})
    except Exception as e:
        logger.error(f"Error stopping tick recording: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


@tick_data_bp.route("/api/status", methods=["GET"])
@check_session_validity
def get_status():
    """Get current recording status."""
    try:
        from services.tick_data_service import get_tick_data_service

        svc = get_tick_data_service()
        status = svc.get_status()
        return jsonify({"status": "success", "data": status})
    except Exception as e:
        logger.error(f"Error getting tick status: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


# =============================================================================
# Step 25: Data query, export, and expiry proxy endpoints
# =============================================================================


@tick_data_bp.route("/api/data/instruments", methods=["GET"])
@check_session_validity
def list_tick_data_instruments():
    """Symbols that have stored tick rows (for chart instrument picker)."""
    try:
        from database import tick_db

        rows = tick_db.list_instruments_with_ticks()
        return jsonify({"status": "success", "data": rows})
    except Exception as e:
        logger.error(f"Error listing tick data instruments: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


@tick_data_bp.route("/api/data", methods=["GET"])
@check_session_validity
def query_data():
    """
    Query stored tick data.
    Params: symbol, exchange, from (epoch ms), to (epoch ms), limit, offset
    """
    try:
        from database import tick_db

        symbol = request.args.get("symbol")
        exchange = request.args.get("exchange")
        if not symbol or not exchange:
            return jsonify({"status": "error", "message": "symbol and exchange are required"}), 400

        order = (request.args.get("order") or "asc").strip().lower()
        newest_first = order == "desc"

        ticks = tick_db.query_ticks(
            symbol=symbol,
            exchange=exchange,
            from_ts=request.args.get("from", type=int),
            to_ts=request.args.get("to", type=int),
            limit=request.args.get("limit", 1000, type=int),
            offset=request.args.get("offset", 0, type=int),
            newest_first=newest_first,
        )
        return jsonify({"status": "success", "data": ticks, "count": len(ticks)})
    except Exception as e:
        logger.error(f"Error querying tick data: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


@tick_data_bp.route("/api/data/candles", methods=["GET"])
@check_session_validity
def query_candles():
    """
    Build OHLCV candles from tick data using DuckDB GROUP BY.
    Params: symbol, exchange, interval (minutes: 1,3,5,15,30,60)
    """
    try:
        from database import tick_db

        symbol = request.args.get("symbol")
        exchange = request.args.get("exchange")
        interval = request.args.get("interval", "1")

        if not symbol or not exchange:
            return jsonify({"status": "error", "message": "symbol and exchange are required"}), 400

        try:
            interval_min = int(interval)
        except ValueError:
            return jsonify({"status": "error", "message": "interval must be a number (minutes)"}), 400

        interval_ms = interval_min * 60 * 1000

        # Bucket start (ms) must be identical in SELECT and GROUP BY (DuckDB strictness).
        with tick_db.get_connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    CAST(FLOOR(timestamp::DOUBLE / ?) * ? / 1000.0 AS BIGINT) AS time,
                    arg_min(ltp, timestamp) AS open,
                    MAX(ltp) AS high,
                    MIN(ltp) AS low,
                    arg_max(ltp, timestamp) AS close,
                    COALESCE(SUM(volume), 0) AS volume
                FROM tick_data
                WHERE symbol = ? AND exchange = ?
                GROUP BY 1
                ORDER BY time ASC
                """,
                [interval_ms, interval_ms, symbol.upper(), exchange.upper()],
            ).fetchall()

        candles = [
            {"time": row[0], "open": row[1], "high": row[2],
             "low": row[3], "close": row[4], "volume": row[5]}
            for row in rows
        ]

        return jsonify({"status": "success", "data": candles, "count": len(candles),
                        "interval": f"{interval_min}m"})
    except Exception as e:
        logger.error(f"Error building candles: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


@tick_data_bp.route("/api/data/depth", methods=["GET"])
@check_session_validity
def query_depth_data():
    """
    Query stored depth (order book) data.
    Params: symbol, exchange, from, to, limit, offset
    """
    try:
        from database import tick_db

        symbol = request.args.get("symbol")
        exchange = request.args.get("exchange")
        if not symbol or not exchange:
            return jsonify({"status": "error", "message": "symbol and exchange are required"}), 400

        depth = tick_db.query_depth(
            symbol=symbol,
            exchange=exchange,
            from_ts=request.args.get("from", type=int),
            to_ts=request.args.get("to", type=int),
            limit=request.args.get("limit", 1000, type=int),
            offset=request.args.get("offset", 0, type=int),
        )
        return jsonify({"status": "success", "data": depth, "count": len(depth)})
    except Exception as e:
        logger.error(f"Error querying depth data: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


def _ticks_to_csv_string(ticks: list) -> str | None:
    import csv
    import io

    if not ticks:
        return None
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=list(ticks[0].keys()))
    writer.writeheader()
    writer.writerows(ticks)
    return output.getvalue()


def _ticks_to_csv_response(ticks: list, filename: str):
    from flask import Response

    text = _ticks_to_csv_string(ticks)
    if text is None:
        return None
    return Response(
        text,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _zip_member_csv_name(exchange: str, symbol: str) -> str:
    """Safe archive entry name: EXCHANGE_SYMBOL.csv"""
    ex_s = "".join(c for c in exchange.upper() if c.isalnum() or c in "._-")[:32] or "EX"
    sym_s = "".join(c for c in symbol.upper() if c.isalnum() or c in "._-")[:80] or "SYM"
    return f"{ex_s}_{sym_s}.csv"


def _ticks_multi_to_zip_bytes(
    pairs: list[tuple[str, str]],
    from_ts: int | None,
    to_ts: int | None,
    limit_per_symbol: int = 250_000,
) -> tuple[bytes, int] | None:
    """
    One UTF-8 CSV per (exchange, symbol) inside a ZIP.
    Returns (zip_bytes, files_added) or None if nothing to write.
    """
    import io
    import zipfile

    from database import tick_db

    buf = io.BytesIO()
    files_added = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for ex, sym in pairs:
            rows = tick_db.query_ticks(
                sym,
                ex,
                from_ts=from_ts,
                to_ts=to_ts,
                limit=limit_per_symbol,
            )
            if not rows:
                continue
            csv_text = _ticks_to_csv_string(rows)
            if not csv_text:
                continue
            member = _zip_member_csv_name(ex, sym)
            zf.writestr(member, csv_text.encode("utf-8"))
            files_added += 1

    if files_added == 0:
        return None
    return buf.getvalue(), files_added


@tick_data_bp.route("/api/data/export", methods=["GET", "POST"])
@check_session_validity
def export_data():
    """
    Export tick data as CSV or ZIP of CSVs.

    GET: symbol, exchange, from (epoch ms), to (epoch ms) — single instrument CSV.

    POST JSON:
      instruments: [{"exchange":"NSE","symbol":"X"}, ...]
      from_ms, to_ms: optional epoch ms
      packaging: "combined" (default) — one CSV with all rows;
                 "zip" — one CSV file per symbol inside a .zip archive.
    """
    try:
        from database import tick_db

        if request.method == "POST":
            body = request.get_json(silent=True) or {}
            instruments = body.get("instruments")
            if not instruments or not isinstance(instruments, list):
                return jsonify({"status": "error", "message": "instruments array is required"}), 400

            pairs: list[tuple[str, str]] = []
            for item in instruments:
                if not isinstance(item, dict):
                    continue
                ex = (item.get("exchange") or "").strip()
                sym = (item.get("symbol") or "").strip()
                if ex and sym:
                    pairs.append((ex, sym))

            if not pairs:
                return jsonify({"status": "error", "message": "No valid exchange/symbol pairs"}), 400

            from_ms = body.get("from_ms")
            to_ms = body.get("to_ms")
            from_ms = int(from_ms) if from_ms is not None else None
            to_ms = int(to_ms) if to_ms is not None else None

            packaging = (body.get("packaging") or "combined").strip().lower()
            if packaging == "zip":
                zipped = _ticks_multi_to_zip_bytes(pairs, from_ms, to_ms, limit_per_symbol=250_000)
                if not zipped:
                    return jsonify({"status": "error", "message": "No data found for selection"}), 404
                zip_bytes, _n_files = zipped
                from flask import Response

                return Response(
                    zip_bytes,
                    mimetype="application/zip",
                    headers={
                        "Content-Disposition": 'attachment; filename="ticks_export_per_symbol.zip"'
                    },
                )

            ticks = tick_db.query_ticks_multi(
                pairs,
                from_ts=from_ms,
                to_ts=to_ms,
                limit=500_000,
            )
            if not ticks:
                return jsonify({"status": "error", "message": "No data found for selection"}), 404

            resp = _ticks_to_csv_response(ticks, f"ticks_export_{len(pairs)}symbols.csv")
            return resp

        symbol = request.args.get("symbol")
        exchange = request.args.get("exchange")
        if not symbol or not exchange:
            return jsonify({"status": "error", "message": "symbol and exchange are required"}), 400

        ticks = tick_db.query_ticks(
            symbol=symbol,
            exchange=exchange,
            from_ts=request.args.get("from", type=int),
            to_ts=request.args.get("to", type=int),
            limit=100000,
        )

        if not ticks:
            return jsonify({"status": "error", "message": "No data found"}), 404

        resp = _ticks_to_csv_response(ticks, f"ticks_{symbol}_{exchange}.csv")
        return resp
    except Exception as e:
        logger.error(f"Error exporting tick data: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


@tick_data_bp.route("/api/data/stats", methods=["GET"])
@check_session_validity
def get_storage_stats():
    """Get storage statistics."""
    try:
        from database import tick_db

        stats = tick_db.get_storage_stats()
        return jsonify({"status": "success", "data": stats})
    except Exception as e:
        logger.error(f"Error getting storage stats: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


@tick_data_bp.route("/api/data/latest", methods=["GET"])
@check_session_validity
def get_latest():
    """Get latest N ticks across all instruments."""
    try:
        from database import tick_db

        limit = request.args.get("limit", 50, type=int)
        ticks = tick_db.get_latest_ticks(limit=limit)
        return jsonify({"status": "success", "data": ticks, "count": len(ticks)})
    except Exception as e:
        logger.error(f"Error getting latest ticks: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


@tick_data_bp.route("/api/expiries", methods=["GET"])
@check_session_validity
def get_expiries():
    """
    Proxy to EXISTING search blueprint's expiry endpoint.
    Uses the same get_distinct_expiries() that OptionChain, OITracker etc. use.
    Params: exchange, underlying
    """
    try:
        from database.token_db_enhanced import get_distinct_expiries_cached as get_distinct_expiries

        exchange = request.args.get("exchange", "").strip() or None
        underlying = request.args.get("underlying", "").strip() or None

        if not underlying:
            return jsonify({"status": "error", "message": "underlying is required"}), 400

        expiries = get_distinct_expiries(exchange=exchange, underlying=underlying)
        return jsonify({"status": "success", "expiries": expiries})
    except Exception as e:
        logger.error(f"Error getting expiries: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500
