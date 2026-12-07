"""Complete tracked observations; network collection and database commits are separate."""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Literal

from . import tracked_searches as tracked
from .monitor import _canonical, _identifier, _window, collect_observation, diff_items, merge_observations
from .search import STANDARD, normalize_search_item, project

ChangeKind = Literal["new", "price_drop", "price_increase", "updated", "not_observed"]
KINDS = ("new", "price_drop", "price_increase", "updated", "not_observed")
_METADATA = "id, tracked_search_id, captured_at, queries, diagnostics, item_count, price_conflicts"


def collect(client, queries: list[dict], *, check=lambda: None) -> dict:
    """Scan every cursor; no database access or public-search deduplication."""
    observations, memberships, prices = {}, {}, {}
    diagnostics = []
    for position, criteria in enumerate(queries):
        check()
        params, center = client._prepare_search(**criteria, order_by="newest")
        radius = criteria.get("max_distance_km")
        pages = eligible = duplicates = outside = unknown = 0
        seen = set()
        check()
        for raw_items, _ in client._search_pages(params):
            check()
            pages += 1
            for raw in raw_items:
                record = normalize_search_item(raw, center)
                distance = record["distance_km"]
                if radius is not None and distance is None:
                    unknown += 1
                    continue
                if radius is not None and distance > radius:
                    outside += 1
                    continue
                if distance is not None:
                    record["distance_km"] = round(distance, 2)
                eligible += 1
                if record["id"] in seen:
                    duplicates += 1
                seen.add(record["id"])
                collect_observation(observations, memberships, prices, project(record, STANDARD), position)
            check()
        diagnostics.append({"query_position": position, "pages": pages, "unique_items": len(seen),
                            "eligible_observations": eligible, "duplicates": duplicates,
                            "outside_radius": outside, "unknown_location": unknown})
    items, conflicts = merge_observations(observations, memberships, prices, "query_positions")
    return {"items": items, "diagnostics": diagnostics, "price_conflicts": conflicts}


def _metadata(row) -> dict:
    return {"snapshot_id": row["id"], "tracked_search_id": row["tracked_search_id"],
            "captured_at": row["captured_at"], "queries": json.loads(row["queries"]),
            "diagnostics": json.loads(row["diagnostics"]), "unique_items": row["item_count"],
            "price_conflicts": row["price_conflicts"]}


def _snapshot(db, search_id, snapshot_id, *, columns="*"):
    row = db.execute(f"SELECT {columns} FROM snapshots WHERE tracked_search_id=? AND id=?",
                     (search_id, snapshot_id)).fetchone()
    if row is None:
        raise ValueError("unknown snapshot ID for tracked search")
    return row


def publish(path: Path, search_id: str, scan_id: str, queries: list[dict], observation: dict,
            *, capture_notification: bool = False) -> dict | None:
    """Atomically publish only a still-authorized scan. Return None for stale work."""
    criteria = _canonical(queries)
    items = _canonical(observation["items"])
    diagnostics = _canonical(observation["diagnostics"])
    with tracked.database(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM tracked_searches WHERE id=?", (search_id,)).fetchone()
        if row is None or not row["enabled"] or row["active_scan_id"] != scan_id or row["queries"] != criteria:
            return None
        notification = None
        if capture_notification:
            subscription = db.execute("SELECT revision FROM subscriptions WHERE tracked_search_id=?",
                                      (search_id,)).fetchone()
            if subscription is not None:
                previous = db.execute("SELECT id FROM snapshots WHERE tracked_search_id=? "
                                      "ORDER BY sequence DESC LIMIT 1", (search_id,)).fetchone()
                notification = {"revision": subscription["revision"],
                                "previous_id": previous["id"] if previous else None}
        now = tracked.utc_now()
        captured = tracked.timestamp(now)
        due = tracked.timestamp(now + timedelta(seconds=row["interval_seconds"]))
        db.execute(
            "INSERT INTO snapshots(id,tracked_search_id,captured_at,queries,diagnostics,items,item_count,price_conflicts)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (scan_id, search_id, captured, criteria, diagnostics, items, len(observation["items"]),
             observation["price_conflicts"]),
        )
        db.execute("UPDATE tracked_searches SET last_scan_at=?, last_success_at=?, next_scan_at=?, "
                   "last_error=NULL, active_scan_id=NULL WHERE id=?", (captured, captured, due, search_id))
        result = {"ok": True, **_metadata(_snapshot(db, search_id, scan_id, columns=_METADATA))}
        if capture_notification:
            result["_notification"] = notification
        return result


def list_snapshots(path: Path, search_id: str, offset: int = 0, limit: int = 50) -> dict:
    _window([], offset, limit)
    with tracked.database(path) as db, db:
        db.execute("BEGIN")
        tracked._row(db, search_id)
        total = db.execute("SELECT count(*) FROM snapshots WHERE tracked_search_id=?", (search_id,)).fetchone()[0]
        rows = db.execute(f"SELECT {_METADATA} FROM snapshots WHERE tracked_search_id=? "
                          "ORDER BY sequence DESC LIMIT ? OFFSET ?", (search_id, limit, offset))
        return {"ok": True, "items": [_metadata(row) for row in rows], "total": total,
                "next_offset": offset + limit if offset + limit < total else None}


def get_snapshot(path: Path, search_id: str, snapshot_id: str, offset: int = 0, limit: int = 200) -> dict:
    with tracked.database(path) as db:
        row = _snapshot(db, search_id, snapshot_id)
        return {"ok": True, **_metadata(row), **_window(json.loads(row["items"]), offset, limit)}


def compare_snapshots(path: Path, search_id: str, from_snapshot_id: str | None, to_snapshot_id: str,
                      offset: int = 0, limit: int = 200, kinds: list[ChangeKind] | None = None) -> dict:
    if kinds is not None and (not kinds or any(kind not in KINDS for kind in kinds)):
        raise ValueError("kinds must be a non-empty array of supported change kinds")
    with tracked.database(path) as db, db:
        db.execute("BEGIN")
        before = _snapshot(db, search_id, from_snapshot_id) if from_snapshot_id is not None else None
        after = _snapshot(db, search_id, to_snapshot_id)
    changes = diff_items(json.loads(before["items"]) if before is not None else [], json.loads(after["items"]))
    counts = {kind: sum(change["kind"] == kind for change in changes) for kind in KINDS}
    if kinds is not None:
        changes = [change for change in changes if change["kind"] in kinds]
    return {"ok": True, "from_snapshot_id": from_snapshot_id, "to_snapshot_id": to_snapshot_id,
            "search_scope_changed": before is not None and before["queries"] != after["queries"],
            "counts": counts, **_window(changes, offset, limit)}


def list_checkpoints(path: Path, search_id: str) -> dict:
    with tracked.database(path) as db, db:
        db.execute("BEGIN")
        tracked._row(db, search_id)
        rows = db.execute("SELECT name,snapshot_id FROM checkpoints WHERE tracked_search_id=? ORDER BY name",
                          (search_id,))
        return {"ok": True, "checkpoints": [dict(row) for row in rows]}


def set_checkpoint(path: Path, search_id: str, name: str, snapshot_id: str) -> dict:
    _identifier(name, "checkpoint name")
    with tracked.database(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _snapshot(db, search_id, snapshot_id, columns="id")
        db.execute("INSERT INTO checkpoints VALUES (?,?,?) ON CONFLICT(tracked_search_id,name)"
                   " DO UPDATE SET snapshot_id=excluded.snapshot_id", (search_id, name, snapshot_id))
        return {"ok": True, "name": name, "snapshot_id": snapshot_id}


def delete_checkpoint(path: Path, search_id: str, name: str) -> dict:
    _identifier(name, "checkpoint name")
    with tracked.database(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        tracked._row(db, search_id)
        deleted = db.execute("DELETE FROM checkpoints WHERE tracked_search_id=? AND name=?",
                             (search_id, name)).rowcount
        return {"ok": True, "deleted": bool(deleted)}


def prune(path: Path, retention_days: int = 30) -> int:
    cutoff = tracked.timestamp(tracked.utc_now() - timedelta(days=retention_days))
    with tracked.database(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        return db.execute(
            "DELETE FROM snapshots WHERE captured_at < ? AND sequence NOT IN "
            "(SELECT max(sequence) FROM snapshots GROUP BY tracked_search_id) "
            "AND id NOT IN (SELECT snapshot_id FROM checkpoints)", (cutoff,)
        ).rowcount
