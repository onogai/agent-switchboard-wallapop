import json
from datetime import datetime, timedelta, timezone

import pytest

from wallapop_mcp import tracked_searches as tracked, tracked_snapshots as snapshots
from wallapop_mcp.client import Wallapop
from wallapop_mcp.http import ApiError, Response


def listing(i, price=100, latitude=36.7, currency="EUR"):
    return {"id": i, "price": {"amount": price, "currency": currency}, "title": i,
            "description": "full description", "created_at": 1760000000000,
            "modified_at": 1760000001000, "location": {"latitude": latitude, "longitude": -4.4}}


def client_pages(monkeypatch, responses):
    client = Wallapop()
    calls = []
    it = iter(responses)
    def request(method, path, params=None):
        calls.append(params)
        items, cursor = next(it)
        return Response(200, {"data": {"items": items}, "meta": {"next_page": cursor}}, True, False)
    monkeypatch.setattr(client, "_request", request)
    return client, calls


def test_full_scan_and_price_conflicts(monkeypatch):
    pages = [([listing("a"), listing("outside", latitude=50)], "p1")]
    pages += [([], f"p{i}") for i in range(2, 102)]
    pages += [([listing("a", 90), listing("b")], None), ([listing("b"), listing("c")], None)]
    client, calls = client_pages(monkeypatch, pages)
    criteria = {"latitude": 36.7, "longitude": -4.4, "max_distance_km": 10.5}
    result = snapshots.collect(client, [dict(criteria, keywords="one"), dict(criteria, keywords="two")])
    assert len(calls) == 103 and result["diagnostics"][0]["pages"] == 102
    assert all(call["order_by"] == "newest" and "time_filter" not in call and call["distance_in_km"] == 11 for call in calls)
    a, b, c = result["items"]
    assert a["id"] == "a" and a["price"] is None and a["price_conflict"]
    assert b["query_positions"] == [0, 1] and c["description"] == "full description"
    assert result["price_conflicts"] == 1


def test_late_cursor_cycle_fails(monkeypatch):
    client, _ = client_pages(monkeypatch, [([], "p1")] + [([], f"p{i}") for i in range(2, 102)] + [([], "p1")])
    with pytest.raises(ApiError, match="repeated"):
        snapshots.collect(client, [{"keywords": "test"}])


def publish(path, search_id, scan_id, items):
    with tracked.database(path) as db, db:
        row = tracked._row(db, search_id)
        db.execute("UPDATE tracked_searches SET active_scan_id=? WHERE id=?", (scan_id, search_id))
    return snapshots.publish(path, search_id, scan_id, json.loads(row["queries"]),
                             {"items": items, "diagnostics": [], "price_conflicts": 0})


def item(i, price, currency="EUR"):
    return {"id": i, "price": price, "currency": currency}


def test_snapshots_diff_pins_and_cascade(tmp_path, monkeypatch):
    path = tmp_path / "tracked.sqlite3"
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(tracked, "utc_now", lambda: now)
    sid = tracked.create_search(path, "A", [{"keywords": "a"}])["id"]
    other = tracked.create_search(path, "B", [{"keywords": "b"}])["id"]
    publish(path, sid, "first", [item("a", 100), item("b", 50), item("x", None)])
    snapshots.set_checkpoint(path, sid, "consumer", "first")
    tracked.update_search(path, sid, queries=[{"keywords": "b"}])
    publish(path, sid, "second", [item("a", 90), item("c", 30), item("x", 10)])
    publish(path, other, "other", [])
    result = snapshots.compare_snapshots(path, sid, "first", "second", kinds=["new", "price_drop"], limit=1)
    assert result["search_scope_changed"] and result["total"] == 2 and result["next_offset"] == 1
    assert result["counts"]["not_observed"] == 1 and result["counts"]["updated"] == 1
    assert snapshots.compare_snapshots(path, sid, None, "second")["counts"]["new"] == 3
    assert snapshots.list_snapshots(path, sid, limit=1)["items"][0]["snapshot_id"] == "second"
    assert snapshots.get_snapshot(path, sid, "second", limit=1)["total"] == 3
    with pytest.raises(ValueError):
        snapshots.set_checkpoint(path, sid, "consumer", "other")
    with pytest.raises(ValueError):
        snapshots.compare_snapshots(path, sid, "other", "second")
    now += timedelta(days=40)
    tracked.update_search(path, sid, enabled=False)
    assert snapshots.prune(path) == 0
    snapshots.set_checkpoint(path, sid, "consumer", "second")
    assert snapshots.prune(path) == 1
    snapshots.delete_checkpoint(path, sid, "consumer")
    tracked.delete_search(path, sid)
    assert snapshots.list_snapshots(path, other)["total"] == 1
    with tracked.database(path) as db:
        assert db.execute("SELECT count(*) FROM snapshots").fetchone()[0] == 1


def test_stale_scan_cannot_publish(tmp_path):
    path = tmp_path / "tracked.sqlite3"
    definition = tracked.create_search(path, "A", [{"keywords": "a"}])
    sid = definition["id"]
    with tracked.database(path) as db, db:
        db.execute("UPDATE tracked_searches SET active_scan_id='old' WHERE id=?", (sid,))
    tracked.update_search(path, sid, enabled=False)
    tracked.update_search(path, sid, enabled=True)
    assert snapshots.publish(path, sid, "old", definition["queries"],
                             {"items": [], "diagnostics": [], "price_conflicts": 0}) is None
    assert snapshots.list_snapshots(path, sid)["total"] == 0
    assert publish(path, sid, "fresh", [])["unique_items"] == 0
    assert tracked.get_search(path, sid)["last_success_at"]


def test_exact_fractional_radius_before_rounding_and_dedup(monkeypatch):
    import math
    radius = 10.501
    def at_distance(i, km, price=100):
        return {"id": i, "price": {"amount": price, "currency": "EUR"},
                "location": {"latitude": math.degrees(km / 6371.0088), "longitude": 0.0}}
    client, calls = client_pages(monkeypatch, [
        ([at_distance("a", radius + .001, 999), at_distance("outside", radius + .001),
          {"id": "unknown"}], "p2"),
        ([at_distance("a", radius - .001), at_distance("inside", radius - .002)], None),
    ])
    result = snapshots.collect(client, [{"latitude": 0.0, "longitude": 0.0, "max_distance_km": radius}])
    assert len(calls) == 2
    assert all(type(p["distance_in_km"]) is int and p["distance_in_km"] == 11 for p in calls)
    assert [(i["id"], i["price"]) for i in result["items"]] == [("a", 100), ("inside", 100)]
    assert result["price_conflicts"] == 0
    assert result["diagnostics"][0]["outside_radius"] == 2
    assert result["diagnostics"][0]["unknown_location"] == 1


def test_reappearance_currency_conflict_and_backward_checkpoint(tmp_path):
    path = tmp_path / "tracked.sqlite3"
    sid = tracked.create_search(path, "A", [{"keywords": "a"}])["id"]
    def ambiguous(i):
        return dict(item(i, None), price_conflict=True)
    before = [item("return", 100), item("currency", 100), item("ambiguous", 100),
              ambiguous("resolved"), item("up", 100), item("same", 100)]
    middle = [item("currency", 90, "USD"), ambiguous("ambiguous"),
              item("resolved", 80), item("up", 120), item("same", 100)]
    publish(path, sid, "first", before)
    publish(path, sid, "second", middle)
    diff = snapshots.compare_snapshots(path, sid, "first", "second")
    assert {i["id"]: i["kind"] for i in diff["items"]} == {
        "return": "not_observed", "currency": "updated", "ambiguous": "updated",
        "resolved": "updated", "up": "price_increase",
    }
    publish(path, sid, "third", middle + [item("return", 100)])
    assert [(i["id"], i["kind"]) for i in snapshots.compare_snapshots(
        path, sid, "second", "third")["items"]] == [("return", "new")]
    assert snapshots.compare_snapshots(path, sid, "first", "third")["counts"]["new"] == 0
    snapshots.set_checkpoint(path, sid, "consumer", "third")
    snapshots.set_checkpoint(path, sid, "consumer", "first")
    assert snapshots.list_checkpoints(path, sid)["checkpoints"] == [
        {"name": "consumer", "snapshot_id": "first"}]
