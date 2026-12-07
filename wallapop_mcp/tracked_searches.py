"""Account-independent tracked-search definitions and local scheduling state."""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .search import validate_search_criteria

DB_FILENAME = "tracked-searches.sqlite3"
DEFAULT_INTERVAL = 21600
MIN_INTERVAL = 60


def monitor_enabled() -> bool:
    value = os.environ.get("WALLAPOP_TRACKED_MONITOR_ENABLED", "true").strip().lower()
    if value not in ("true", "false"):
        raise ValueError("WALLAPOP_TRACKED_MONITOR_ENABLED must be true or false")
    return value == "true"


class TrackedQuery(BaseModel):
    """Ordinary search filters only; scanner owns ordering and pagination."""
    model_config = ConfigDict(extra="forbid", strict=True)
    keywords: str | None = None
    category_id: int | None = None
    subcategory_ids: list[int] | None = None
    conditions: list[Literal["un_opened", "in_box", "new", "as_good_as_new", "good", "fair", "has_given_it_all"]] | None = None
    min_price: float | None = None
    max_price: float | None = None
    ship_only: bool = False
    latitude: float | None = None
    longitude: float | None = None
    max_distance_km: float | None = None


_SCHEMA = """
CREATE TABLE tracked_searches (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
    interval_seconds INTEGER NOT NULL CHECK(interval_seconds >= 60),
    queries TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_scan_at TEXT,
    last_success_at TEXT,
    next_scan_at TEXT,
    last_error TEXT,
    active_scan_id TEXT
)
"""


_SNAPSHOT_SCHEMA = (
    """CREATE TABLE snapshots (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        id TEXT NOT NULL UNIQUE,
        tracked_search_id TEXT NOT NULL REFERENCES tracked_searches(id) ON DELETE CASCADE,
        captured_at TEXT NOT NULL,
        queries TEXT NOT NULL,
        diagnostics TEXT NOT NULL,
        items TEXT NOT NULL,
        item_count INTEGER NOT NULL,
        price_conflicts INTEGER NOT NULL,
        UNIQUE(tracked_search_id, id)
    )""",
    "CREATE INDEX snapshots_search_sequence ON snapshots(tracked_search_id, sequence DESC)",
    """CREATE TABLE checkpoints (
        tracked_search_id TEXT NOT NULL REFERENCES tracked_searches(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        snapshot_id TEXT NOT NULL,
        PRIMARY KEY(tracked_search_id, name),
        FOREIGN KEY(tracked_search_id, snapshot_id) REFERENCES snapshots(tracked_search_id, id) ON DELETE CASCADE
    )""",
)


_SUBSCRIPTION_SCHEMA = """
CREATE TABLE subscriptions (
    tracked_search_id TEXT PRIMARY KEY REFERENCES tracked_searches(id) ON DELETE CASCADE,
    url TEXT NOT NULL,
    event_types TEXT NOT NULL,
    revision TEXT NOT NULL
)
"""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def timestamp(value: datetime) -> str:
    return value.isoformat(timespec="microseconds")


@contextmanager
def database(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version != 3:
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    db.execute(_SCHEMA)
                    version = 1
                if version == 1:
                    for statement in _SNAPSHOT_SCHEMA:
                        db.execute(statement)
                    version = 2
                if version == 2:
                    db.execute(_SUBSCRIPTION_SCHEMA)
                    db.execute("PRAGMA user_version=3")
                elif version != 3:
                    raise ValueError("unsupported tracked monitoring schema version")
        yield db


def _queries_json(queries: list[TrackedQuery] | list[dict]) -> str:
    if not isinstance(queries, list) or not queries:
        raise ValueError("queries must be a non-empty array")
    result = []
    for index, query in enumerate(queries):
        try:
            model = TrackedQuery.model_validate(query)
            criteria = model.model_dump(exclude_none=True)
            validate_search_criteria(**criteria)
        except ValueError as exc:
            # Do not echo arbitrary untrusted values from a validation error.
            if hasattr(exc, "errors"):
                fields = [".".join(map(str, e["loc"])) for e in exc.errors(include_input=False)]
                raise ValueError(f"invalid query {index + 1}: check fields {', '.join(fields)}") from None
            raise ValueError(f"invalid query {index + 1}: {exc}") from None
        result.append(criteria)
    return json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _name(name: str) -> str:
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise ValueError("name must be non-empty and at most 200 characters")
    return name.strip()


def _interval(value: int) -> int:
    if type(value) is not int or value < MIN_INTERVAL:
        raise ValueError("interval_seconds must be an integer >= 60")
    # Reject values that cannot be represented in persisted UTC due times.
    try:
        utc_now() + timedelta(seconds=value)
    except OverflowError:
        raise ValueError("interval_seconds is too large") from None
    return value


def _enabled(value: bool) -> bool:
    if type(value) is not bool:
        raise ValueError("enabled must be a boolean")
    return value


def _row(db, search_id: str):
    row = db.execute("SELECT * FROM tracked_searches WHERE id=?", (search_id,)).fetchone()
    if row is None:
        raise ValueError("unknown tracked search ID")
    return row


def _definition(row, full=True) -> dict:
    data = dict(row)
    data["enabled"] = bool(data["enabled"])
    data["running"] = data.pop("active_scan_id") is not None
    queries = json.loads(data.pop("queries"))
    data["query_count"] = len(queries)
    if full:
        data["queries"] = queries
    return data


def list_searches(path: Path) -> dict:
    with database(path) as db:
        rows = db.execute("SELECT * FROM tracked_searches ORDER BY created_at, id")
        return {"ok": True, "searches": [_definition(row, full=False) for row in rows]}


def get_search(path: Path, search_id: str) -> dict:
    with database(path) as db:
        return {"ok": True, **_definition(_row(db, search_id))}


def create_search(path: Path, name: str, queries: list[TrackedQuery] | list[dict],
                  enabled: bool = True, interval_seconds: int = DEFAULT_INTERVAL) -> dict:
    name, criteria = _name(name), _queries_json(queries)
    enabled, interval_seconds = _enabled(enabled), _interval(interval_seconds)
    now = timestamp(utc_now())
    search_id = str(uuid.uuid4())
    with database(path) as db, db:
        db.execute(
            "INSERT INTO tracked_searches (id,name,enabled,interval_seconds,queries,created_at,updated_at,next_scan_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (search_id, name, enabled, interval_seconds, criteria, now, now, now if enabled else None),
        )
        return {"ok": True, **_definition(_row(db, search_id))}


def update_search(path: Path, search_id: str, *, name: str | None = None,
                  enabled: bool | None = None, interval_seconds: int | None = None,
                  queries: list[TrackedQuery] | list[dict] | None = None) -> dict:
    patch = {}
    if name is not None:
        patch["name"] = _name(name)
    if enabled is not None:
        patch["enabled"] = int(_enabled(enabled))
    if interval_seconds is not None:
        patch["interval_seconds"] = _interval(interval_seconds)
    if queries is not None:
        patch["queries"] = _queries_json(queries)
    with database(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = _row(db, search_id)
        changes = {key: value for key, value in patch.items() if row[key] != value}
        if not changes:
            return {"ok": True, **_definition(row)}
        now = timestamp(utc_now())
        is_enabled = bool(changes.get("enabled", row["enabled"]))
        criteria_changed = "queries" in changes
        if not is_enabled:
            changes.update(next_scan_at=None, active_scan_id=None)
        elif not row["enabled"] or criteria_changed:
            changes.update(next_scan_at=now, active_scan_id=None, last_error=None)
        elif "interval_seconds" in changes and row["active_scan_id"] is None:
            completion = row["last_scan_at"]
            changes["next_scan_at"] = (
                timestamp(datetime.fromisoformat(completion) + timedelta(seconds=changes["interval_seconds"]))
                if completion else now
            )
        if row["enabled"] and not is_enabled:
            # Invalidate any not-yet-dispatched signal even across disable/re-enable.
            db.execute("UPDATE subscriptions SET revision=? WHERE tracked_search_id=?",
                       (str(uuid.uuid4()), search_id))
        changes["updated_at"] = now
        assignments = ", ".join(f"{key}=?" for key in changes)
        db.execute(f"UPDATE tracked_searches SET {assignments} WHERE id=?", (*changes.values(), search_id))
        return {"ok": True, **_definition(_row(db, search_id))}


def delete_search(path: Path, search_id: str) -> dict:
    with database(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _row(db, search_id)
        db.execute("DELETE FROM tracked_searches WHERE id=?", (search_id,))
        return {"ok": True, "id": search_id}


def request_scan(path: Path, search_id: str) -> dict:
    """Make a search due now without enqueuing duplicate work."""
    with database(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = _row(db, search_id)
        if not row["enabled"]:
            raise ValueError("tracked search is disabled; enable it first")
        if row["active_scan_id"] is not None:
            return {"ok": True, "search_id": search_id, "status": "already_running"}
        now = timestamp(utc_now())
        if row["next_scan_at"] is None or row["next_scan_at"] > now:
            db.execute("UPDATE tracked_searches SET next_scan_at=? WHERE id=?", (now, search_id))
        return {"ok": True, "search_id": search_id, "status": "queued"}


def recover_interrupted(path: Path) -> int:
    """Called once at singleton worker startup; never publish partial work."""
    with database(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        now = timestamp(utc_now())
        return db.execute(
            "UPDATE tracked_searches SET active_scan_id=NULL, "
            "next_scan_at=CASE WHEN enabled=0 THEN NULL "
            "WHEN next_scan_at IS NULL OR next_scan_at>? THEN ? ELSE next_scan_at END "
            "WHERE active_scan_id IS NOT NULL", (now, now)
        ).rowcount


def claim_due(path: Path) -> dict | None:
    """Claim the oldest due search; no network calls inside this transaction."""
    with database(path) as db:
        now = timestamp(utc_now())
        # Read-only fast path keeps idle polls from taking a write lock.
        sql = ("SELECT * FROM tracked_searches WHERE enabled=1 AND next_scan_at<=? "
               "AND active_scan_id IS NULL ORDER BY next_scan_at,id LIMIT 1")
        if db.execute(sql, (now,)).fetchone() is None:
            return None
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM tracked_searches WHERE active_scan_id IS NOT NULL LIMIT 1").fetchone():
                return None
            row = db.execute(sql, (now,)).fetchone()
            if row is None:
                return None
            scan_id = str(uuid.uuid4())
            db.execute("UPDATE tracked_searches SET active_scan_id=? WHERE id=?", (scan_id, row["id"]))
            return {"search_id": row["id"], "scan_id": scan_id, "queries": json.loads(row["queries"])}


def record_failure(path: Path, search_id: str, scan_id: str, error: str) -> bool:
    """Record an unsuccessful completion only if the claim is still current."""
    with database(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        now = utc_now()
        return bool(db.execute(
            "UPDATE tracked_searches SET active_scan_id=NULL,last_scan_at=?,last_error=?,next_scan_at=? "
            "WHERE id=? AND enabled=1 AND active_scan_id=?",
            (timestamp(now), error, timestamp(now + timedelta(minutes=15)), search_id, scan_id)
        ).rowcount)
