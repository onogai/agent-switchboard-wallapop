"""Migration fixtures frozen from W2 and W3.1 commits, not current DDL."""
import json
import sqlite3

import pytest

from wallapop_mcp import tracked_searches as tracked, tracked_snapshots as snapshots, webhooks

# Schema from a462295 (v1), and d2b5751 (v2).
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

STAMP = "2026-12-01T00:00:00.000000+00:00"
DUE = "2026-12-01T06:00:00.000000+00:00"
QUERIES = '[{"keywords":"old","ship_only":false}]'


@pytest.mark.parametrize("version", [1, 2])
def test_upgrade_historical_database_preserves_state(tmp_path, version):
    path = tmp_path / "tracked-searches.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute(_SCHEMA)
        db.execute(
            "INSERT INTO tracked_searches VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("old-id", "Old search", 1, 21600, QUERIES, STAMP, STAMP,
             STAMP, STAMP if version == 2 else None, DUE, None, None),
        )
        if version == 2:
            for stmt in _SNAPSHOT_SCHEMA:
                db.execute(stmt)
            db.execute(
                "INSERT INTO snapshots(id,tracked_search_id,captured_at,queries,diagnostics,items,item_count,price_conflicts) "
                "VALUES (?,?,?,?,?,?,?,?)",
                ("old-snapshot", "old-id", STAMP, QUERIES, "[]",
                 '[{"id":"a","price":100,"currency":"EUR"}]', 1, 0),
            )
            db.execute("INSERT INTO checkpoints VALUES (?,?,?)", ("old-id", "consumer", "old-snapshot"))
        db.execute(f"PRAGMA user_version={version}")

    result = tracked.get_search(path, "old-id")
    assert result["name"] == "Old search" and result["enabled"]
    assert result["queries"] == json.loads(QUERIES)
    assert result["created_at"] == result["updated_at"] == result["last_scan_at"] == STAMP
    assert result["next_scan_at"] == DUE
    assert result["last_success_at"] == (STAMP if version == 2 else None)
    if version == 2:
        assert snapshots.get_snapshot(path, "old-id", "old-snapshot")["items"] == [
            {"id": "a", "price": 100, "currency": "EUR"}]
        assert snapshots.list_checkpoints(path, "old-id")["checkpoints"] == [
            {"name": "consumer", "snapshot_id": "old-snapshot"}]
    else:
        assert snapshots.list_snapshots(path, "old-id")["total"] == 0
    assert not webhooks.get_subscription(path, "old-id")["configured"]
    webhooks.set_subscription(path, "old-id", "http://localhost/wake", ["new"])
    with tracked.database(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert tracked.get_search(path, "old-id") == result
    tracked.delete_search(path, "old-id")
    with tracked.database(path) as db:
        for table in ("tracked_searches", "snapshots", "checkpoints", "subscriptions"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
