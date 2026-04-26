import asyncio
import atexit
import os
import platform
import signal
import sys
import threading

from utils.logging import get_logger, highlight_url

from .server import main as websocket_main

# Import the original threading module to run the asyncio event loop in a real
# OS thread, bypassing eventlet's monkey-patching which turns threading.Thread
# into green threads where asyncio.new_event_loop() cannot work.
if "eventlet" in sys.modules:
    import eventlet

    _original_threading = eventlet.patcher.original("threading")
else:
    _original_threading = threading

# Set the correct event loop policy for Windows to avoid ZeroMQ warnings
if platform.system() == "Windows":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

# Global flag to track if the WebSocket server has been started
# Used to prevent multiple instances in Flask debug mode
_websocket_server_started = False
_websocket_proxy_instance = None
_websocket_thread = None

logger = get_logger(__name__)


# Check if we're in the Flask child process that should start the WebSocket server
def should_start_websocket():
    """
    Determine if the current process should start the WebSocket server

    In Flask debug mode with reloader enabled, we only want to start the
    WebSocket server in the child process, not the parent process that
    monitors for file changes.

    Returns:
        bool: True if we should start the WebSocket server, False otherwise
    """
    # In debug mode, only start in the Flask child process
    if os.environ.get("FLASK_DEBUG", "").lower() in ("1", "true"):
        # WERKZEUG_RUN_MAIN is set to 'true' by Flask in the child process
        # that actually runs the application
        return os.environ.get("WERKZEUG_RUN_MAIN") == "true"

    # In non-debug mode, always start
    return True


def cleanup_websocket_server():
    """Clean up WebSocket server resources - cross-platform compatible"""
    global _websocket_proxy_instance, _websocket_thread

    try:
        logger.info("Cleaning up WebSocket server...")

        if _websocket_proxy_instance:
            # For Windows compatibility, set a shutdown flag instead of trying to
            # manipulate the event loop from a different thread
            _websocket_proxy_instance.running = False

            # Try to close the server gracefully
            try:
                if (
                    hasattr(_websocket_proxy_instance, "server")
                    and _websocket_proxy_instance.server
                ):
                    try:
                        _websocket_proxy_instance.server.close()
                    except Exception as e:
                        logger.warning(f"Error closing server handle: {e}")

                # Close ZMQ resources immediately
                if (
                    hasattr(_websocket_proxy_instance, "socket")
                    and _websocket_proxy_instance.socket
                ):
                    try:
                        import zmq

                        _websocket_proxy_instance.socket.setsockopt(zmq.LINGER, 0)
                        _websocket_proxy_instance.socket.close()
                    except Exception as e:
                        logger.warning(f"Error closing ZMQ socket: {e}")

                if (
                    hasattr(_websocket_proxy_instance, "context")
                    and _websocket_proxy_instance.context
                ):
                    try:
                        _websocket_proxy_instance.context.term()
                    except Exception as e:
                        logger.warning(f"Error terminating ZMQ context: {e}")

            except Exception as e:
                logger.exception(f"Error during WebSocket cleanup: {e}")
            finally:
                _websocket_proxy_instance = None

        if _websocket_thread and _websocket_thread.is_alive():
            logger.info("Waiting for WebSocket thread to finish...")
            _websocket_thread.join(timeout=5.0)  # Increased timeout for slow broker disconnects
            if _websocket_thread.is_alive():
                logger.warning("WebSocket thread did not finish gracefully")
            _websocket_thread = None

        # Clean up shared ZMQ context (handles app restart without process exit)
        try:
            from .base_adapter import BaseBrokerWebSocketAdapter
            BaseBrokerWebSocketAdapter.cleanup_shared_context()
            logger.info("Shared ZMQ context cleaned up")
        except Exception as e:
            logger.warning(f"Error cleaning up shared ZMQ context: {e}")

        logger.info("WebSocket server cleanup completed")

    except Exception as e:
        logger.exception(f"Error during WebSocket cleanup: {e}")
        # Last resort: force cleanup
        _websocket_proxy_instance = None
        _websocket_thread = None


def signal_handler(signum, frame):
    """Handle SIGINT (Ctrl+C) and SIGTERM signals"""
    logger.info(f"Received signal {signum}, initiating graceful shutdown...")
    cleanup_websocket_server()
    # Use os._exit() for immediate termination across all platforms
    os._exit(0)


def start_websocket_server():
    """
    Start the WebSocket proxy server in a separate thread.
    This function should be called when the Flask app starts.
    """
    global _websocket_proxy_instance, _websocket_thread

    logger.debug("Starting WebSocket proxy server in a separate thread")

    def run_websocket_server():
        """Run the WebSocket server in an event loop"""
        global _websocket_proxy_instance, _proxy_event_loop
        loop = None
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            _proxy_event_loop = loop

            # Import here to avoid circular imports
            import os

            from dotenv import load_dotenv

            from .server import WebSocketProxy

            load_dotenv()
            ws_host = os.getenv("WEBSOCKET_HOST", "127.0.0.1")
            ws_port = int(os.getenv("WEBSOCKET_PORT", "8765"))

            # Create and store the proxy instance
            _websocket_proxy_instance = WebSocketProxy(host=ws_host, port=ws_port)

            # Start the proxy
            loop.run_until_complete(_websocket_proxy_instance.start())

        except Exception as e:
            logger.exception(f"Error in WebSocket server thread: {e}")
            _websocket_proxy_instance = None
        finally:
            # Always close the event loop to prevent FD leak
            if loop is not None:
                try:
                    # Cancel all pending tasks
                    pending = asyncio.all_tasks(loop)
                    for task in pending:
                        task.cancel()
                    # Run until all tasks are cancelled
                    if pending:
                        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                    loop.close()
                    logger.debug("Event loop closed successfully")
                except Exception as loop_err:
                    logger.warning(f"Error closing event loop: {loop_err}")

    # Start the WebSocket server in a daemon thread
    _websocket_thread = _original_threading.Thread(
        target=run_websocket_server,
        daemon=False,  # Changed to False so we can properly clean up
    )
    _websocket_thread.start()

    # Register cleanup handlers
    atexit.register(cleanup_websocket_server)

    # Register signal handlers for graceful shutdown
    try:
        # SIGINT (Ctrl+C) - Available on all platforms
        signal.signal(signal.SIGINT, signal_handler)
        signals_registered = ["SIGINT"]

        # SIGTERM - Available on Unix-like systems (Mac, Linux)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, signal_handler)
            signals_registered.append("SIGTERM")

        logger.debug(f"Signal handlers registered: {', '.join(signals_registered)}")
    except Exception as e:
        logger.warning(f"Could not register signal handlers: {e}")

    logger.debug("WebSocket proxy server thread started")
    return _websocket_thread


def get_websocket_proxy():
    """Return the running WebSocketProxy instance (or None)."""
    return _websocket_proxy_instance


def request_broker_subscribe(symbols: list[dict]) -> dict:
    """
    Ask the WebSocket proxy to subscribe symbols through the broker adapter.
    Safe to call from any thread (Flask, APScheduler, etc.).

    Resolves the user/broker in the calling thread (Flask app context) and
    dispatches the actual adapter work to the proxy's asyncio loop.

    Args:
        symbols: [{"symbol": "RELIANCE", "exchange": "NSE", "mode": 2}, ...]

    Returns:
        {"status": "success"|"error", ...}
    """
    import asyncio

    proxy = _websocket_proxy_instance
    if proxy is None:
        return {"status": "error", "message": "WebSocket proxy not running"}

    loop = _find_proxy_loop()
    if loop is None or loop.is_closed():
        return {"status": "error", "message": "Cannot find proxy event loop"}

    # Resolve user/broker in this thread (has Flask app context for DB access)
    try:
        from database.auth_db import get_first_available_api_key, get_broker_name, verify_api_key

        api_key = get_first_available_api_key()
        if not api_key:
            return {"status": "error", "message": "No active API key found — is a broker logged in?"}

        user_id = verify_api_key(api_key)
        if not user_id:
            return {"status": "error", "message": "API key verification failed"}

        broker_name = get_broker_name(api_key)
        if not broker_name:
            return {"status": "error", "message": "No broker found for API key"}
    except Exception as e:
        logger.exception(f"Error resolving broker credentials: {e}")
        return {"status": "error", "message": str(e)}

    future = asyncio.run_coroutine_threadsafe(
        proxy.internal_subscribe(symbols, user_id=user_id, broker_name=broker_name, api_key=api_key),
        loop,
    )
    try:
        return future.result(timeout=30)
    except Exception as e:
        logger.exception(f"Error requesting broker subscribe: {e}")
        return {"status": "error", "message": str(e)}


def request_broker_unsubscribe(symbols: list[dict]) -> dict:
    """Ask the WebSocket proxy to unsubscribe symbols."""
    proxy = _websocket_proxy_instance
    if proxy is None:
        return {"status": "error", "message": "WebSocket proxy not running"}

    loop = _find_proxy_loop()
    if loop is None or loop.is_closed():
        return {"status": "error", "message": "Cannot find proxy event loop"}

    import asyncio
    future = asyncio.run_coroutine_threadsafe(proxy.internal_unsubscribe(symbols), loop)
    try:
        return future.result(timeout=10)
    except Exception as e:
        logger.exception(f"Error requesting broker unsubscribe: {e}")
        return {"status": "error", "message": str(e)}


_proxy_event_loop = None


def _find_proxy_loop():
    """Find the asyncio event loop that the WebSocket proxy is running on."""
    global _proxy_event_loop
    if _proxy_event_loop is not None and not _proxy_event_loop.is_closed():
        return _proxy_event_loop
    return None


def start_websocket_proxy(app):
    """
    Integrate the WebSocket proxy server with a Flask application.
    This should be called during app initialization.

    Args:
        app: Flask application instance
    """
    global _websocket_server_started

    # Check if this process should start the WebSocket server
    if should_start_websocket():
        # Our flag will prevent multiple starts if called multiple times
        if not _websocket_server_started:
            _websocket_server_started = True
            logger.debug("Starting WebSocket server in Flask application process")
            start_websocket_server()
            logger.debug("WebSocket server integration with Flask complete")
        else:
            logger.debug("WebSocket server already running, skipping initialization")
    else:
        logger.debug("Skipping WebSocket server in parent/monitor process")
