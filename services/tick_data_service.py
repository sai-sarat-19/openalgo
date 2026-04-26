# services/tick_data_service.py
"""
Tick Data Recording Service

Singleton background service that:
- Auto starts/stops recording with market hours (using EXISTING is_market_open)
- Subscribes to MarketDataService for live ticks (EXISTING)
- Buffers ticks and batch-writes to DuckDB every 1 second
- Supports live reconfiguration (add/remove instruments mid-session)
- Runs daily retention + expiry cleanup via APScheduler
"""

import collections
import threading
import time

import pytz

from utils.logging import get_logger

logger = get_logger(__name__)

IST = pytz.timezone("Asia/Kolkata")

# Mode constants matching websocket_proxy conventions
MODE_LTP = 1
MODE_QUOTE = 2
MODE_DEPTH = 3
MODE_NAMES = {MODE_LTP: "LTP", MODE_QUOTE: "Quote", MODE_DEPTH: "Depth"}


class TickDataService:
    """
    Singleton service for recording live tick data to DuckDB.

    Lifecycle:
        svc = get_tick_data_service()
        svc.initialize()          # called once at app startup
        svc.start_recording()     # manual or auto via market-hours check
        svc.stop_recording()      # manual or auto
    """

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return

        self._initialized = True

        # ── Recording state ──
        self._recording = False
        self._market_was_open = False

        # MDS subscriber id (for unsubscribe later)
        self._subscriber_id: int | None = None

        # Tracks which symbols are subscribed:  {"NFO:NIFTY": 2, "NSE:RELIANCE": 1}
        self._subscribed_symbols: dict[str, int] = {}

        # ── Buffers (thread-safe deques) ──
        self._tick_buffer: collections.deque = collections.deque()
        self._depth_buffer: collections.deque = collections.deque()

        # ── Writer thread ──
        self._writer_thread: threading.Thread | None = None
        self._writer_running = False

        # ── Scheduler ──
        self._scheduler = None

        # Flask app reference (set during initialize())
        self._flask_app = None

        logger.debug("TickDataService instance created")

    # ──────────────────────────────────────────────────────────────────────
    # Step 10: initialize() — APScheduler setup
    # ──────────────────────────────────────────────────────────────────────

    def initialize(self):
        """
        Called once after DB init completes (from app.py).
        Sets up APScheduler with three recurring jobs.
        """
        if self._scheduler is not None:
            logger.debug("TickDataService already initialized, skipping")
            return

        # Capture the Flask app so background threads can push an app context
        try:
            from flask import current_app
            self._flask_app = current_app._get_current_object()
        except RuntimeError:
            pass

        from apscheduler.schedulers.background import BackgroundScheduler

        self._scheduler = BackgroundScheduler(
            timezone=IST,
            job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 120},
        )

        # Job 1 — market hours check (every 1 minute)
        self._scheduler.add_job(
            self._market_hours_check,
            "interval",
            minutes=1,
            id="tick_market_check",
            replace_existing=True,
        )

        # Job 2 — retention cleanup (daily at 00:30 IST)
        self._scheduler.add_job(
            self._retention_cleanup,
            "cron",
            hour=0,
            minute=30,
            id="tick_retention_cleanup",
            replace_existing=True,
        )

        # Job 3 — expired instrument cleanup (daily at 06:00 IST, before market open)
        self._scheduler.add_job(
            self._expiry_cleanup,
            "cron",
            hour=6,
            minute=0,
            id="tick_expiry_cleanup",
            replace_existing=True,
        )

        self._scheduler.start()
        logger.info("TickDataService initialized with 3 scheduler jobs")

    # ──────────────────────────────────────────────────────────────────────
    # Step 11: _market_hours_check() — auto start / stop
    # ──────────────────────────────────────────────────────────────────────

    def _market_hours_check(self):
        """
        Called every minute by APScheduler.
        Uses EXISTING is_market_open() from market_calendar_db.
        """
        try:
            from database.market_calendar_db import is_market_open
            from database.tick_db import get_settings

            settings = get_settings()
            market_open = is_market_open()

            if market_open and not self._recording and settings["auto_start"]:
                logger.info("Market opened — auto-starting tick recording")
                self.start_recording()
            elif not market_open and self._recording and settings["auto_start"]:
                logger.info("Market closed — auto-stopping tick recording")
                self.stop_recording()

            self._market_was_open = market_open

        except Exception as e:
            logger.exception(f"Error in tick market hours check: {e}")

    # ──────────────────────────────────────────────────────────────────────
    # Step 12: start_recording() — subscribe and begin capture
    # ──────────────────────────────────────────────────────────────────────

    def start_recording(self):
        """
        Read enabled configs, subscribe via MarketDataService (EXISTING),
        trigger broker-level subscriptions so data actually flows,
        and start the writer thread.
        """
        if self._recording:
            logger.debug("Tick recording already active")
            return

        from database import tick_db
        from services.market_data_service import SubscriberPriority, get_market_data_service

        configs = tick_db.get_all_configs(enabled_only=True)
        if not configs:
            logger.warning("No enabled tick configs — nothing to record")
            return

        # Build symbol filter set and track per-symbol modes
        symbol_filter: set[str] = set()
        self._subscribed_symbols.clear()

        symbols_for_broker: list[dict] = []
        for cfg in configs:
            key = f"{cfg['exchange']}:{cfg['symbol']}"
            symbol_filter.add(key)
            self._subscribed_symbols[key] = cfg["mode"]
            symbols_for_broker.append({
                "symbol": cfg["symbol"],
                "exchange": cfg["exchange"],
                "mode": cfg["mode"],
            })

        # Subscribe to MarketDataService (EXISTING) to receive tick callbacks
        mds = get_market_data_service()
        self._subscriber_id = mds.subscribe_with_priority(
            priority=SubscriberPriority.LOW,
            event_type="all",
            callback=self._on_tick,
            filter_symbols=symbol_filter,
            name="tick_data_recorder",
        )

        # Trigger broker-level subscriptions so data flows through ZMQ → MDS
        self._ensure_broker_subscriptions(symbols_for_broker)

        # Start the buffer writer thread
        self._start_writer_thread()

        # Mark as recording
        self._recording = True
        tick_db.update_settings(recording_active=True)

        logger.info(
            f"Tick recording started — {len(configs)} instruments, "
            f"subscriber_id={self._subscriber_id}"
        )

    def _ensure_broker_subscriptions(self, symbols: list[dict]):
        """
        Ask the WebSocket proxy to subscribe these symbols through the
        broker adapter so that data actually flows via ZMQ → MDS.
        Runs in a background thread to avoid blocking (the proxy uses asyncio).
        """
        flask_app = self._flask_app

        def _do_subscribe():
            try:
                if flask_app is None:
                    logger.warning("No Flask app reference — cannot trigger broker subscriptions")
                    return

                with flask_app.app_context():
                    from websocket_proxy.app_integration import request_broker_subscribe
                    result = request_broker_subscribe(symbols)

                if result.get("status") == "success":
                    logger.info(f"Broker subscriptions active: {result.get('message')}")
                else:
                    logger.warning(f"Broker subscription issue: {result.get('message')}")
            except Exception as e:
                logger.warning(f"Could not trigger broker subscriptions: {e}")

        t = threading.Thread(target=_do_subscribe, daemon=True, name="tick-broker-sub")
        t.start()

    # ──────────────────────────────────────────────────────────────────────
    # Step 13: _on_tick() — MDS callback
    # ──────────────────────────────────────────────────────────────────────

    def _on_tick(self, data: dict):
        """
        Called by MarketDataService for every matching tick.

        The `data` dict has the shape:
            {"symbol": "NIFTY", "exchange": "NFO", "mode": 1|2|3,
             "data": {ltp, open, high, low, close, volume, change, ...}}
        """
        try:
            symbol = data.get("symbol")
            exchange = data.get("exchange")
            mode = data.get("mode")
            market_data = data.get("data", {})

            if not symbol or not exchange:
                return

            symbol_key = f"{exchange}:{symbol}"
            if symbol_key not in self._subscribed_symbols:
                return

            timestamp_ms = int(time.time() * 1000)

            # Build tick row tuple matching tick_data columns
            tick_row = (
                timestamp_ms,
                symbol,
                exchange,
                market_data.get("ltp", 0),
                market_data.get("open"),
                market_data.get("high"),
                market_data.get("low"),
                market_data.get("close"),
                market_data.get("volume"),
                market_data.get("change"),
                market_data.get("change_percent"),
                market_data.get("oi"),
            )
            self._tick_buffer.append(tick_row)

            # For depth mode, also capture order book levels
            if mode == MODE_DEPTH:
                self._capture_depth(timestamp_ms, symbol, exchange, market_data)

        except Exception as e:
            logger.debug(f"Error in tick callback: {e}")

    def _capture_depth(self, timestamp_ms: int, symbol: str, exchange: str, market_data: dict):
        """Extract up to 5 bid/ask levels from depth data and queue them."""
        depth_obj = market_data.get("depth") or {}
        buy_levels = depth_obj.get("buy", []) if isinstance(depth_obj, dict) else []
        sell_levels = depth_obj.get("sell", []) if isinstance(depth_obj, dict) else []

        # Fallback for brokers using bids/asks instead of depth.buy/depth.sell
        if not buy_levels:
            buy_levels = market_data.get("bids", [])
        if not sell_levels:
            sell_levels = market_data.get("asks", [])

        max_levels = max(len(buy_levels), len(sell_levels))
        for i in range(min(max_levels, 5)):
            bid = buy_levels[i] if i < len(buy_levels) else {}
            ask = sell_levels[i] if i < len(sell_levels) else {}

            depth_row = (
                timestamp_ms,
                symbol,
                exchange,
                i + 1,  # level 1-5
                bid.get("price"),
                bid.get("quantity"),
                bid.get("orders"),
                ask.get("price"),
                ask.get("quantity"),
                ask.get("orders"),
            )
            self._depth_buffer.append(depth_row)

    # ──────────────────────────────────────────────────────────────────────
    # Step 14: Writer thread — 1-second flush cycle
    # ──────────────────────────────────────────────────────────────────────

    def _start_writer_thread(self):
        """Start the background thread that flushes buffers to DuckDB."""
        if self._writer_running:
            return
        self._writer_running = True
        self._writer_thread = threading.Thread(
            target=self._writer_loop, daemon=True, name="tick-writer"
        )
        self._writer_thread.start()
        logger.debug("Tick writer thread started")

    def _writer_loop(self):
        """Runs in a daemon thread — flushes buffers every 1 second."""
        while self._writer_running:
            time.sleep(1.0)
            try:
                self._flush_buffers()
            except Exception as e:
                logger.exception(f"Error in tick writer flush: {e}")

    # ──────────────────────────────────────────────────────────────────────
    # Step 15: _flush_buffers() — drain deques → DuckDB batch insert
    # ──────────────────────────────────────────────────────────────────────

    def _flush_buffers(self):
        """Drain the in-memory deques and batch-insert into DuckDB."""
        from database import tick_db

        # Drain tick buffer (lock-free: deque.popleft is thread-safe in CPython)
        ticks: list[tuple] = []
        while self._tick_buffer:
            try:
                ticks.append(self._tick_buffer.popleft())
            except IndexError:
                break

        if ticks:
            try:
                tick_db.insert_ticks_batch(ticks)
            except Exception as e:
                logger.error(f"Failed to write {len(ticks)} ticks: {e}")

        # Drain depth buffer
        depths: list[tuple] = []
        while self._depth_buffer:
            try:
                depths.append(self._depth_buffer.popleft())
            except IndexError:
                break

        if depths:
            try:
                tick_db.insert_depth_batch(depths)
            except Exception as e:
                logger.error(f"Failed to write {len(depths)} depth rows: {e}")

    # ──────────────────────────────────────────────────────────────────────
    # Step 16: stop_recording() — full implementation
    # ──────────────────────────────────────────────────────────────────────

    def stop_recording(self):
        """
        Unsubscribe from MarketDataService, stop the writer thread,
        do a final buffer flush, and update DB state.
        """
        if not self._recording:
            return

        from database import tick_db
        from services.market_data_service import get_market_data_service

        # 1. Unsubscribe from MDS so no more ticks arrive
        if self._subscriber_id is not None:
            try:
                mds = get_market_data_service()
                mds.unsubscribe_priority(self._subscriber_id)
            except Exception as e:
                logger.warning(f"Error unsubscribing from MDS: {e}")
            self._subscriber_id = None

        # 2. Stop writer thread (it will finish its current sleep cycle)
        self._writer_running = False
        if self._writer_thread and self._writer_thread.is_alive():
            self._writer_thread.join(timeout=5)
        self._writer_thread = None

        # 3. Final flush — write any remaining buffered ticks
        try:
            self._flush_buffers()
        except Exception as e:
            logger.warning(f"Error in final tick flush: {e}")

        # 4. Clear state
        self._subscribed_symbols.clear()
        self._recording = False
        tick_db.update_settings(recording_active=False)

        logger.info("Tick recording stopped")

    # ──────────────────────────────────────────────────────────────────────
    # Step 17: Live reconfiguration — add / remove single instrument
    # ──────────────────────────────────────────────────────────────────────

    def add_instrument(
        self,
        symbol: str,
        exchange: str,
        instrument_type: str = "EQ",
        expiry: str | None = None,
        strike: float | None = None,
        mode: int = MODE_QUOTE,
    ) -> int:
        """
        Add an instrument to config. If recording is active, subscribe immediately.
        Returns the config id.
        """
        from database import tick_db

        config_id = tick_db.add_config(symbol, exchange, instrument_type, expiry, strike, mode)

        if self._recording:
            key = f"{exchange.upper()}:{symbol.upper()}"
            if key not in self._subscribed_symbols:
                self._subscribed_symbols[key] = mode
                self._update_mds_filter()
                self._ensure_broker_subscriptions([
                    {"symbol": symbol.upper(), "exchange": exchange.upper(), "mode": mode}
                ])
                logger.info(f"Live-added {key} mode={MODE_NAMES.get(mode, mode)} to recording")

        return config_id

    def remove_instrument(self, config_id: int) -> bool:
        """
        Remove an instrument from config. If recording is active, unsubscribe immediately.
        Returns True if config existed and was removed.
        """
        from database import tick_db

        config = tick_db.get_config_by_id(config_id)
        if not config:
            return False

        if self._recording:
            key = f"{config['exchange']}:{config['symbol']}"
            if key in self._subscribed_symbols:
                del self._subscribed_symbols[key]
                self._update_mds_filter()
                logger.info(f"Live-removed {key} from recording")

        return tick_db.remove_config(config_id)

    def _update_mds_filter(self):
        """
        Re-subscribe to MDS with updated symbol filter set.
        Called after live add/remove of instruments.
        """
        from services.market_data_service import SubscriberPriority, get_market_data_service

        mds = get_market_data_service()

        # Unsubscribe old
        if self._subscriber_id is not None:
            mds.unsubscribe_priority(self._subscriber_id)

        if not self._subscribed_symbols:
            self._subscriber_id = None
            return

        # Re-subscribe with new filter
        symbol_filter = set(self._subscribed_symbols.keys())
        self._subscriber_id = mds.subscribe_with_priority(
            priority=SubscriberPriority.LOW,
            event_type="all",
            callback=self._on_tick,
            filter_symbols=symbol_filter,
            name="tick_data_recorder",
        )

    # ──────────────────────────────────────────────────────────────────────
    # Step 18: bulk_add_chain() — option / futures chain
    # ──────────────────────────────────────────────────────────────────────

    def bulk_add_chain(
        self,
        underlying: str,
        exchange: str = "NFO",
        expiry: str | None = None,
        instrument_type: str = "CE",
        strike_min: float | None = None,
        strike_max: float | None = None,
        atm_range: int | None = None,
        mode: int = MODE_QUOTE,
    ) -> int:
        """
        Quick-add an entire option or futures chain using EXISTING historify helpers.

        Args:
            underlying: e.g. "NIFTY", "BANKNIFTY"
            exchange: e.g. "NFO", "BFO", "MCX"
            expiry: required for options, optional for futures (adds all expiries)
            instrument_type: "FUT", "CE", "PE", or "CEPE" (both CE+PE)
            strike_min: filter options to strikes >= this
            strike_max: filter options to strikes <= this
            atm_range: if set, pick only N strikes above and below the middle strike
            mode: 1=LTP, 2=Quote, 3=Depth

        Returns:
            Number of instruments added (duplicates skipped).
        """
        from database import tick_db
        from services.historify_service import get_futures_chain, get_option_chain_symbols

        configs_to_add: list[dict] = []

        if instrument_type == "FUT":
            success, result, _ = get_futures_chain(underlying, exchange)
            if success and result.get("data"):
                for sym in result["data"]:
                    configs_to_add.append({
                        "symbol": sym["symbol"],
                        "exchange": sym["exchange"],
                        "instrument_type": "FUT",
                        "expiry": sym.get("expiry"),
                        "strike": None,
                        "mode": mode,
                    })

        elif instrument_type in ("CE", "PE", "CEPE"):
            # First get ALL symbols for the expiry
            success, result, _ = get_option_chain_symbols(
                underlying, exchange, expiry, strike_min, strike_max
            )
            if success and result.get("data"):
                all_syms = result["data"]

                # If atm_range is set, filter to ATM +/- N strikes
                if atm_range is not None and atm_range > 0:
                    all_syms = self._filter_atm_range(all_syms, atm_range)

                for sym in all_syms:
                    sym_type = sym.get("instrumenttype", "")
                    if sym_type not in ("CE", "PE"):
                        sym_type = "CE" if sym["symbol"].endswith("CE") else "PE"

                    # Filter by requested type
                    if instrument_type == "CE" and sym_type != "CE":
                        continue
                    if instrument_type == "PE" and sym_type != "PE":
                        continue

                    configs_to_add.append({
                        "symbol": sym["symbol"],
                        "exchange": sym["exchange"],
                        "instrument_type": sym_type,
                        "expiry": sym.get("expiry"),
                        "strike": sym.get("strike"),
                        "mode": mode,
                    })

        if not configs_to_add:
            logger.warning(f"No symbols found for {underlying} {instrument_type} chain on {exchange}")
            return 0

        count = tick_db.bulk_add_configs(configs_to_add)

        # If recording, refresh subscriptions to pick up new symbols
        if self._recording and count > 0:
            self._resubscribe_all()

        return count

    def _resubscribe_all(self):
        """Reload all enabled configs and refresh MDS + broker subscriptions."""
        from database import tick_db

        configs = tick_db.get_all_configs(enabled_only=True)
        self._subscribed_symbols.clear()

        symbols_for_broker: list[dict] = []
        for cfg in configs:
            key = f"{cfg['exchange']}:{cfg['symbol']}"
            self._subscribed_symbols[key] = cfg["mode"]
            symbols_for_broker.append({
                "symbol": cfg["symbol"],
                "exchange": cfg["exchange"],
                "mode": cfg["mode"],
            })

        self._update_mds_filter()
        if symbols_for_broker:
            self._ensure_broker_subscriptions(symbols_for_broker)
        logger.info(f"Resubscribed to {len(self._subscribed_symbols)} instruments")

    @staticmethod
    def _filter_atm_range(symbols: list[dict], atm_range: int) -> list[dict]:
        """
        Filter option symbols to only include ATM +/- N strikes.
        Uses the middle of available strikes as ATM proxy (works even when market is closed).
        """
        all_strikes = sorted({s["strike"] for s in symbols if s.get("strike") is not None})
        if not all_strikes:
            return symbols

        # Use middle strike as ATM proxy
        mid_idx = len(all_strikes) // 2
        atm_strike = all_strikes[mid_idx]

        # Find ATM index and pick N above + N below
        low_idx = max(0, mid_idx - atm_range)
        high_idx = min(len(all_strikes) - 1, mid_idx + atm_range)
        selected_strikes = set(all_strikes[low_idx:high_idx + 1])

        filtered = [s for s in symbols if s.get("strike") in selected_strikes]
        logger.info(
            f"ATM range filter: {len(all_strikes)} strikes → {len(selected_strikes)} "
            f"(ATM~{atm_strike}, ±{atm_range}), {len(filtered)} symbols"
        )
        return filtered

    # ──────────────────────────────────────────────────────────────────────
    # Step 19: Cleanup jobs + full get_status()
    # ──────────────────────────────────────────────────────────────────────

    def _retention_cleanup(self):
        """APScheduler: daily at 00:30 IST — delete old tick data."""
        try:
            from database import tick_db

            settings = tick_db.get_settings()
            deleted = tick_db.cleanup_old_ticks(settings["retention_days"])
            if deleted > 0:
                logger.info(
                    f"Tick retention cleanup: removed {deleted} rows "
                    f"older than {settings['retention_days']} days"
                )
        except Exception as e:
            logger.exception(f"Error in tick retention cleanup: {e}")

    def _expiry_cleanup(self):
        """APScheduler: daily at 06:00 IST — remove expired instrument configs."""
        try:
            from database import tick_db

            removed = tick_db.remove_expired_configs()
            if removed > 0:
                logger.info(f"Removed {removed} expired tick configs")
                if self._recording:
                    self._resubscribe_all()
        except Exception as e:
            logger.exception(f"Error in tick expiry cleanup: {e}")

    def get_status(self) -> dict:
        """Full status dict for the /status API endpoint."""
        try:
            from database import tick_db
            from database.market_calendar_db import is_market_open

            settings = tick_db.get_settings()
            return {
                "recording": self._recording,
                "auto_start": settings["auto_start"],
                "market_open": is_market_open(),
                "subscribed_count": len(self._subscribed_symbols),
                "subscribed_symbols": list(self._subscribed_symbols.keys()),
                "tick_count": tick_db.get_tick_count(),
                "retention_days": settings["retention_days"],
                "tick_buffer_size": len(self._tick_buffer),
                "depth_buffer_size": len(self._depth_buffer),
            }
        except Exception as e:
            logger.exception(f"Error getting tick data status: {e}")
            return {
                "recording": self._recording,
                "subscribed_count": len(self._subscribed_symbols),
                "error": str(e),
            }


# ──────────────────────────────────────────────────────────────────────────
# Step 20: Module-level singleton + convenience function
# ──────────────────────────────────────────────────────────────────────────

_tick_data_service = TickDataService()


def get_tick_data_service() -> TickDataService:
    """Get the global TickDataService singleton."""
    return _tick_data_service
