"""Best-effort empty POST wake-ups for committed tracked snapshots.

URLs are trusted operator configuration. Private destinations are intentional.
No URL, response body, exception text or credential is returned or logged.
"""
from __future__ import annotations

import http.client
import json
import logging
import sqlite3
import uuid
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from . import tracked_searches as tracked, tracked_snapshots as snapshots

LOG = logging.getLogger(__name__)
TIMEOUT_SECONDS = 10
EventType = Literal["new", "price_drop", "price_increase"]
EVENT_TYPES = ("new", "price_drop", "price_increase")


def _url(value: str):
    try:
        if (not isinstance(value, str) or not value or len(value) > 4096
                or any(not 33 <= ord(c) <= 126 for c in value) or "\\" in value
                or "#" in value):
            raise ValueError
        parts = urlsplit(value)
        if (parts.scheme not in {"http", "https"} or not parts.hostname
                or parts.username is not None or parts.password is not None
                or parts.fragment or parts.port == 0):
            raise ValueError
        return parts
    except (ValueError, UnicodeError):
        raise ValueError("webhook URL must be a valid HTTP(S) URL without userinfo or fragment") from None


def _events(event_types):
    if (not isinstance(event_types, list) or not event_types
            or any(event not in EVENT_TYPES for event in event_types)):
        raise ValueError("event_types must be a non-empty array of new, price_drop, price_increase")
    return [event for event in EVENT_TYPES if event in event_types]


def _status(row):
    return {"configured": row is not None,
            "event_types": json.loads(row["event_types"]) if row else []}


def get_subscription(path: Path, search_id: str) -> dict:
    with tracked.database(path) as db, db:
        db.execute("BEGIN")
        tracked._row(db, search_id)
        row = db.execute("SELECT event_types FROM subscriptions WHERE tracked_search_id=?", (search_id,)).fetchone()
        return {"ok": True, "search_id": search_id, **_status(row)}


def set_subscription(path: Path, search_id: str, url: str, event_types: list[EventType]) -> dict:
    _url(url)
    events = _events(event_types)
    encoded = json.dumps(events, separators=(",", ":"))
    with tracked.database(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        tracked._row(db, search_id)
        db.execute(
            "INSERT INTO subscriptions(tracked_search_id,url,event_types,revision) VALUES (?,?,?,?) "
            "ON CONFLICT(tracked_search_id) DO UPDATE SET url=excluded.url,event_types=excluded.event_types,"
            "revision=excluded.revision WHERE subscriptions.url<>excluded.url "
            "OR subscriptions.event_types<>excluded.event_types",
            (search_id, url, encoded, str(uuid.uuid4())),
        )
        return {"ok": True, "search_id": search_id, "configured": True, "event_types": events}


def delete_subscription(path: Path, search_id: str) -> dict:
    with tracked.database(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        tracked._row(db, search_id)
        deleted = db.execute("DELETE FROM subscriptions WHERE tracked_search_id=?", (search_id,)).rowcount
        return {"ok": True, "search_id": search_id, "deleted": bool(deleted)}


def _current(db, search_id, revision):
    return db.execute(
        "SELECT s.url,s.event_types FROM subscriptions s JOIN tracked_searches t "
        "ON t.id=s.tracked_search_id WHERE t.id=? AND t.enabled=1 AND s.revision=?",
        (search_id, revision),
    ).fetchone()


def _post(url: str) -> int:
    # http.client has no environment proxy, redirect, cookie or auth handling.
    # No automatic retries. Close immediately after response headers.
    parts = _url(url)
    cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    connection = cls(parts.hostname, port=parts.port, timeout=TIMEOUT_SECONDS)
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    try:
        connection.request("POST", target, body=b"", headers={"Content-Length": "0"})
        response = connection.getresponse()
        try:
            return response.status
        finally:
            response.close()
    finally:
        connection.close()


def notify(path: Path, search_id: str, snapshot_id: str, notification: dict, *, stop=None) -> None:
    """One call by the singleton worker, after successful commit; no replay.

    Capture the subscription revision at commit. A newly registered/replaced
    subscription cannot receive an older signal. Recheck the revision and
    enabled state immediately before entering the network phase, without
    holding a DB lock during that phase. In-flight delivery may finish.
    """
    try:
        if stop is not None and stop.is_set():
            return
        revision = notification["revision"]
        previous_id = notification["previous_id"]
        with tracked.database(path) as db, db:
            db.execute("BEGIN")
            row = _current(db, search_id, revision)
            if row is None:
                return
            events = set(json.loads(row["event_types"]))
            before = snapshots._snapshot(db, search_id, previous_id) if previous_id else None
            after = snapshots._snapshot(db, search_id, snapshot_id)
            before_items = json.loads(before["items"]) if before else []
            after_items = json.loads(after["items"])
        if not any(change["kind"] in events for change in snapshots.diff_items(before_items, after_items)):
            return
        # The final read is the delivery authorization boundary. No database
        # transaction spans HTTP, and a request already authorized may finish.
        with tracked.database(path) as db:
            row = _current(db, search_id, revision)
            if row is None:
                return
            url = row["url"]
        if stop is not None and stop.is_set():
            return
        status = _post(url)
        if 200 <= status < 300:
            LOG.info("tracked webhook delivered search=%s status=%d", search_id, status)
        else:
            LOG.warning("tracked webhook unsuccessful search=%s status=%d", search_id, status)
    except (OSError, http.client.HTTPException, ValueError, sqlite3.Error):
        LOG.warning("tracked webhook failed search=%s", search_id)
