"""Single sequential autonomous tracked-search worker (container-owned)."""
from __future__ import annotations

import logging
import math
import os
import re
import signal
import threading
import time
from pathlib import Path

from . import config, http, tracked_searches as tracked, tracked_snapshots as snapshots, webhooks
from .client import Wallapop
from .http import ApiError

LOG = logging.getLogger(__name__)
IDLE_SECONDS = 5
CLEANUP_SECONDS = 3600


class Interrupted(Exception):
    """Stop without publishing a partial observation."""


def settings() -> tuple[float, int]:
    try:
        pace = float(os.environ.get("WALLAPOP_TRACKED_SCAN_PACE", "2"))
        retention = int(os.environ.get("WALLAPOP_TRACKED_RETENTION_DAYS", "30"))
        if not math.isfinite(pace) or pace <= 0 or not 1 <= retention <= 36500:
            raise ValueError
    except ValueError:
        raise ValueError("invalid tracked scanner pacing or retention configuration") from None
    return pace, retention


def _safe_failure(exc: Exception) -> str:
    # Never log upstream bodies, raw criteria, URLs, credentials or arbitrary exception text.
    if isinstance(exc, ApiError):
        message = str(exc)
        match = re.match(r"(search|categories) failed \(([0-9]{3})\)", message)
        if match:
            return f"{match.group(1)} HTTP {match.group(2)}"
        if message.startswith("search response "):
            # These messages are fixed by local parser/iterator code.
            return "invalid search response or continuation"
        return "Wallapop request failed"
    return "invalid search criteria or response"


def run_once(path: Path, client, stop: threading.Event) -> bool:
    """Run at most one due search, synchronously. Return whether work was claimed."""
    if stop.is_set():
        return False
    claim = tracked.claim_due(path)
    if claim is None:
        return False
    sid, scan_id, queries = claim["search_id"], claim["scan_id"], claim["queries"]
    started = time.monotonic()
    LOG.info("tracked scan start search=%s queries=%d", sid, len(queries))

    def check():
        if stop.is_set():
            raise Interrupted

    try:
        check()
        observation = snapshots.collect(client, queries, check=check)
        check()
    except Interrupted:
        LOG.info("tracked scan interrupted search=%s", sid)
        return True
    except (ApiError, ValueError) as exc:
        if not stop.is_set():
            error = _safe_failure(exc)
            recorded = tracked.record_failure(path, sid, scan_id, error)
            LOG.warning("tracked scan failed search=%s current=%s error=%s", sid, recorded, error)
        return True
    result = snapshots.publish(path, sid, scan_id, queries, observation, capture_notification=True)
    if result is None:
        LOG.info("tracked scan discarded stale result search=%s", sid)
    else:
        LOG.info("tracked scan complete search=%s pages=%d items=%d conflicts=%d elapsed=%.2fs",
                 sid, sum(d["pages"] for d in result["diagnostics"]), result["unique_items"],
                 result["price_conflicts"], time.monotonic() - started)
        if not stop.is_set() and result["_notification"] is not None:
            webhooks.notify(path, sid, scan_id, result["_notification"], stop=stop)
    return True


def run(path: Path, client, stop: threading.Event, retention_days: int) -> None:
    interrupted = tracked.recover_interrupted(path)
    LOG.info("tracked scanner started interrupted=%d", interrupted)
    cleanup_at = 0.0
    while not stop.is_set():
        now = time.monotonic()
        if now >= cleanup_at:
            removed = snapshots.prune(path, retention_days)
            if removed:
                LOG.info("tracked retention removed=%d", removed)
            cleanup_at = now + CLEANUP_SECONDS
        if not run_once(path, client, stop):
            stop.wait(IDLE_SECONDS)
    LOG.info("tracked scanner stopped")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if not tracked.monitor_enabled():
        return 0
    pace, retention = settings()
    # Existing process-local limiter covers all search pages, category requests
    # and retry attempts. The independent MCP processes retain their own pace.
    http.RATE_PACE = pace
    stop = threading.Event()
    def shutdown(signum, frame):
        stop.set()
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    path = Path(config.CONFIG_DIR) / "tracked-searches.sqlite3"
    # This entry point is owned by the HTTP container supervisor only.
    # An OS-held advisory lock prevents accidental duplicate worker invocations.
    import fcntl
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".scanner.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            LOG.error("tracked scanner already running")
            return 1
        run(path, Wallapop(), stop, retention)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
