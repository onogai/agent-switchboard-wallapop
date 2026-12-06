"""Immutable saved-search observations and independent consumer checkpoints."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

from .http import ApiError

# Legacy baseline tables are deliberately left intact. They cannot reconstruct
# complete historical scans and are never consulted by the snapshot API.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    selection TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    searches TEXT NOT NULL,
    items TEXT NOT NULL,
    price_conflicts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS checkpoints (
    name TEXT PRIMARY KEY,
    snapshot_id TEXT NOT NULL REFERENCES snapshots(id)
);
"""


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _identifier(value: str, field: str) -> None:
    if not value.strip() or len(value) > 200:
        raise ValueError(f"{field} must be non-empty and at most 200 characters")


@contextmanager
def _database(path: Path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(_SCHEMA)
        with db:
            yield db


def _metadata(row) -> dict:
    return {
        "snapshot_id": row["id"], "captured_at": row["captured_at"],
        "search_ids": json.loads(row["selection"]), "searches": json.loads(row["searches"]),
        "unique_items": len(json.loads(row["items"])), "price_conflicts": row["price_conflicts"],
    }


def _snapshot(db, snapshot_id: str):
    row = db.execute("SELECT * FROM snapshots WHERE id=?", (snapshot_id,)).fetchone()
    if row is None:
        raise ValueError("unknown snapshot ID")
    return row


def _window(items, offset: int, limit: int):
    if offset < 0 or not 1 <= limit <= 1000:
        raise ValueError("offset must be non-negative; limit must be between 1 and 1000")
    return {"items": items[offset:offset + limit], "total": len(items),
            "next_offset": offset + limit if offset + limit < len(items) else None}


def scan_saved_searches(client, path: Path, run_id: str, *,
                        search_ids: Optional[list[str]] = None,
                        max_pages_per_search: int = 20) -> dict:
    """Capture a complete immutable snapshot; never read or move a checkpoint."""
    _identifier(run_id, "run_id")
    if not 1 <= max_pages_per_search <= 100:
        raise ValueError("max_pages_per_search must be between 1 and 100")
    if search_ids is not None and not search_ids:
        raise ValueError("search_ids must be omitted or a non-empty list")
    selection = _canonical(None if search_ids is None else sorted(set(search_ids)))
    with _database(path) as db:
        db.execute("BEGIN IMMEDIATE")
        cached = db.execute("SELECT * FROM snapshots WHERE id=?", (run_id,)).fetchone()
        if cached is not None:
            if cached["selection"] != selection:
                raise ValueError("run_id already used with a different search selection")
            return {"ok": True, **_metadata(cached)}

        saved = client.list_saved_searches()
        if search_ids is not None:
            missing = set(search_ids) - {s["id"] for s in saved}
            if missing:
                raise ValueError("unknown saved search ID(s): " + ", ".join(sorted(missing)))
            saved = [s for s in saved if s["id"] in search_ids]

        scans, observations, memberships, prices = [], {}, {}, {}
        for search in sorted(saved, key=lambda s: s["id"]):
            sid = search["id"]
            page = client._saved_search_pages(search, pages=max_pages_per_search)
            if page["has_more"]:
                raise ApiError(f"saved search {sid} exceeded page limit; retry with a higher max_pages_per_search")
            for listing in page["items"]:
                collect_observation(observations, memberships, prices, listing, sid)
            scans.append({"id": sid, "name": search["name"], "filters": search["filters"],
                          "pages": page["pages_scanned"], "items": len(page["items"])})

        items, conflicts = merge_observations(observations, memberships, prices, "search_ids")

        db.execute("INSERT INTO snapshots (id, selection, captured_at, searches, items, price_conflicts)"
                   " VALUES (?, ?, ?, ?, ?, ?)",
                   (run_id, selection, datetime.now(timezone.utc).isoformat(),
                    _canonical(scans), _canonical(items), conflicts))
        return {"ok": True, **_metadata(_snapshot(db, run_id))}


def list_snapshots(path: Path, offset: int = 0, limit: int = 50) -> dict:
    with _database(path) as db:
        rows = db.execute("SELECT * FROM snapshots ORDER BY sequence DESC").fetchall()
        return {"ok": True, **_window([_metadata(r) for r in rows], offset, limit)}


def get_snapshot(path: Path, snapshot_id: str, offset: int = 0, limit: int = 200) -> dict:
    with _database(path) as db:
        row = _snapshot(db, snapshot_id)
        return {"ok": True, **_metadata(row), **_window(json.loads(row["items"]), offset, limit)}


def compare_snapshots(path: Path, from_snapshot_id: str, to_snapshot_id: str,
                      offset: int = 0, limit: int = 200) -> dict:
    """Compare two explicit observations, not the global last-seen price."""
    with _database(path) as db:
        before = _snapshot(db, from_snapshot_id)
        after = _snapshot(db, to_snapshot_id)
        if before["selection"] != after["selection"]:
            raise ValueError("snapshots have different search selections")
        changes = diff_items(json.loads(before["items"]), json.loads(after["items"]))
        old_scope = {s["id"]: s["filters"] for s in json.loads(before["searches"])}
        new_scope = {s["id"]: s["filters"] for s in json.loads(after["searches"])}
        return {"ok": True, "from_snapshot_id": from_snapshot_id, "to_snapshot_id": to_snapshot_id,
                "search_scope_changed": old_scope != new_scope,
                "counts": {kind: sum(c["kind"] == kind for c in changes)
                           for kind in ("new", "not_observed", "updated", "price_drop", "price_increase")},
                **_window(changes, offset, limit)}


def list_checkpoints(path: Path) -> dict:
    with _database(path) as db:
        return {"ok": True, "checkpoints": [dict(row) for row in
                db.execute("SELECT name, snapshot_id FROM checkpoints ORDER BY name")]}


def set_checkpoint(path: Path, name: str, snapshot_id: str) -> dict:
    """Explicitly create or move a named pointer, including backwards."""
    _identifier(name, "checkpoint name")
    with _database(path) as db:
        db.execute("BEGIN IMMEDIATE")
        _snapshot(db, snapshot_id)
        db.execute("INSERT INTO checkpoints VALUES (?, ?) ON CONFLICT(name)"
                   " DO UPDATE SET snapshot_id=excluded.snapshot_id", (name, snapshot_id))
        return {"ok": True, "name": name, "snapshot_id": snapshot_id}


def diff_items(before_items, after_items):
    """Shared deterministic net comparison of two complete observations."""
    old = {item["id"]: item for item in before_items}
    new = {item["id"]: item for item in after_items}
    changes = []
    for iid in sorted(old.keys() | new.keys()):
        previous, current = old.get(iid), new.get(iid)
        if previous is None:
            changes.append({"kind": "new", **current})
        elif current is None:
            changes.append({"kind": "not_observed", **previous})
        elif previous != current:
            kind = "updated"
            if (previous["price"] is not None and current["price"] is not None
                    and previous["currency"] == current["currency"]):
                p, c = Decimal(str(previous["price"])), Decimal(str(current["price"]))
                if c < p:
                    kind = "price_drop"
                elif c > p:
                    kind = "price_increase"
            changes.append({**current, "kind": kind, "previous": previous})
    return changes


def collect_observation(observations, memberships, prices, listing, membership):
    iid = listing["id"]
    memberships.setdefault(iid, set()).add(membership)
    if listing["price"] is not None:
        prices.setdefault(iid, set()).add((Decimal(str(listing["price"])), listing["currency"]))
    current = observations.get(iid)
    if current is None or (current["price"] is None and listing["price"] is not None):
        observations[iid] = listing


def merge_observations(observations, memberships, prices, membership_key):
    items, conflicts = [], 0
    for iid, listing in sorted(observations.items()):
        if len(prices.get(iid, ())) > 1:
            conflicts += 1
            listing = dict(listing, price=None, price_conflict=True)
        items.append(dict(listing, **{membership_key: sorted(memberships[iid])}))
    return items, conflicts
