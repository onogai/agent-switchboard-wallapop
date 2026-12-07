"""Native Streamable HTTP container entrypoint; CLI/stdio remain independent."""
from __future__ import annotations

from contextlib import asynccontextmanager
import hmac
import logging
import math
from pathlib import Path
import threading

import uvicorn
from starlette.responses import JSONResponse

from . import config, http, mcp_server, scanner, tracked_searches

LOG = logging.getLogger(__name__)
TOKEN_FILE = Path("/run/secrets/mcptoken")
SCANNER_JOIN_SECONDS = 5


def bearer_app(app, token: bytes):
    """Authenticate HTTP requests before the SDK sees them; leave lifespan intact."""
    if not token:
        raise ValueError("empty MCP bearer token")

    async def authenticated(scope, receive, send):
        if scope["type"] == "http":
            values = [value for name, value in scope["headers"] if name == b"authorization"]
            scheme, _, supplied = values[0].partition(b" ") if len(values) == 1 else (b"", b"", b"")
            if scheme.lower() != b"bearer" or not hmac.compare_digest(supplied, token):
                response = JSONResponse({"error": "Unauthorized"}, status_code=401,
                                        headers={"WWW-Authenticate": "Bearer"})
                await response(scope, receive, send)
                return
        await app(scope, receive, send)

    return authenticated


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    token = TOKEN_FILE.read_bytes().strip()
    if not token:
        raise ValueError("empty MCP bearer token")
    if not math.isfinite(http.RATE_PACE) or http.RATE_PACE < 0:
        raise ValueError("invalid Wallapop request pacing")
    enabled = tracked_searches.monitor_enabled()
    retention = scanner.retention_days() if enabled else None
    mcp_server._init(config.CONFIG_DIR, True)
    mcp = mcp_server.build_server(True)
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp", stateless_http=True, json_response=True, host="0.0.0.0",
    )
    stop = threading.Event()
    failed = threading.Event()
    server = uvicorn.Server(uvicorn.Config(
        bearer_app(app, token), host="0.0.0.0", port=8768, workers=1,
        access_log=False, lifespan="on", timeout_graceful_shutdown=5,
    ))

    if enabled:
        sdk_lifespan = app.router.lifespan_context

        def worker():
            try:
                scanner.run_locked(Path(config.CONFIG_DIR) / "tracked-searches.sqlite3",
                                   stop, retention)
            except BaseException:
                # Avoid logging exception bodies from upstream or user data.
                LOG.error("tracked scanner exited unexpectedly")
                failed.set()
                server.should_exit = True
            else:
                if not stop.is_set():
                    LOG.error("tracked scanner returned unexpectedly")
                    failed.set()
                    server.should_exit = True

        @asynccontextmanager
        async def lifespan(app):
            async with sdk_lifespan(app) as state:
                # A blocked upstream socket must not hold the container open
                # indefinitely during shutdown. The existing durable claim is
                # recovered at next startup if the daemon thread cannot finish.
                thread = threading.Thread(target=worker, name="tracked-scanner", daemon=True)
                thread.start()
                try:
                    yield state
                finally:
                    stop.set()
                    thread.join(timeout=SCANNER_JOIN_SECONDS)
                    if thread.is_alive():
                        LOG.warning("tracked scanner still stopping at shutdown")

        app.router.lifespan_context = lifespan

    server.run()
    return 1 if failed.is_set() or not server.started else 0


if __name__ == "__main__":
    raise SystemExit(main())
