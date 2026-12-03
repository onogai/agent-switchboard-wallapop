import pytest

from wallapop_mcp.http import ApiError
from wallapop_mcp.monitor import (
    scan_saved_searches, list_snapshots, get_snapshot, compare_snapshots,
    list_checkpoints, set_checkpoint,
)


def item(iid, price):
    return {"id": iid, "price": price, "currency": "EUR", "title": iid}


class Client:
    def __init__(self):
        self.results = {"a": [item("old", 100)], "b": [item("old", 100)]}
        self.fail = None
        self.truncated = None
        self.calls = 0

    def list_saved_searches(self):
        self.calls += 1
        return [{"id": sid, "name": sid, "filters": {"keywords": sid}} for sid in self.results]

    def _saved_search_pages(self, saved, *, pages):
        sid = saved["id"]
        if self.fail == sid:
            raise ApiError("network error")
        return {"items": self.results[sid], "has_more": self.truncated == sid, "pages_scanned": 1}


def test_independent_checkpoints_and_replay(tmp_path):
    path = tmp_path / "monitor.db"
    c = Client()
    first = scan_saved_searches(c, path, "first")
    assert get_snapshot(path, "first")["items"][0]["search_ids"] == ["a", "b"]
    set_checkpoint(path, "daily", "first")
    set_checkpoint(path, "weekly", "first")
    c.results = {"a": [item("old", 80), item("new", 50)], "b": [item("new", 50)]}
    second = scan_saved_searches(c, path, "second")
    result = compare_snapshots(path, "first", "second")
    assert result["counts"]["new"] == result["counts"]["price_drop"] == 1
    assert {x["id"]: x for x in result["items"]}["old"]["previous"]["price"] == 100
    assert scan_saved_searches(c, path, "second") == second
    assert c.calls == 2
    set_checkpoint(path, "daily", "second")
    assert list_checkpoints(path)["checkpoints"] == [
        {"name": "daily", "snapshot_id": "second"},
        {"name": "weekly", "snapshot_id": "first"},
    ]
    assert compare_snapshots(path, "first", "second") == result
    assert scan_saved_searches(c, path, "first") == first
    assert get_snapshot(path, "first")["items"][0]["price"] == 100
    assert [s["snapshot_id"] for s in list_snapshots(path)["items"]] == ["second", "first"]
    set_checkpoint(path, "daily", "first")
    assert list_checkpoints(path)["checkpoints"][0]["snapshot_id"] == "first"


def test_failure_and_truncation_rollback(tmp_path):
    path = tmp_path / "monitor.db"
    c = Client()
    scan_saved_searches(c, path, "first")
    set_checkpoint(path, "reader", "first")
    c.results["a"] = [item("old", 90), item("new", 10)]
    c.results["b"] = [item("old", 90)]
    c.fail = "b"
    with pytest.raises(ApiError):
        scan_saved_searches(c, path, "retry")
    c.fail = None
    c.truncated = "b"
    with pytest.raises(ApiError, match="page limit"):
        scan_saved_searches(c, path, "retry")
    assert list_snapshots(path)["total"] == 1
    c.truncated = None
    scan_saved_searches(c, path, "retry")
    result = compare_snapshots(path, "first", "retry")
    assert result["counts"]["new"] == result["counts"]["price_drop"] == 1
    assert list_checkpoints(path)["checkpoints"][0]["snapshot_id"] == "first"


def test_scope_and_unknown_price(tmp_path):
    path = tmp_path / "monitor.db"
    c = Client()
    scan_saved_searches(c, path, "first")
    c.results = {"a": [item("old", None)], "c": [item("new", 10)]}
    scan_saved_searches(c, path, "second")
    result = compare_snapshots(path, "first", "second")
    assert result["search_scope_changed"]
    assert result["counts"]["price_drop"] == 0
    assert result["counts"]["new"] == 1
    assert get_snapshot(path, "second", limit=1)["next_offset"] == 1
    assert get_snapshot(path, "second", offset=1, limit=1)["next_offset"] is None


def test_replay_rejects_changed_selection(tmp_path):
    c = Client()
    path = tmp_path / "monitor.db"
    scan_saved_searches(c, path, "same", search_ids=["a"])
    with pytest.raises(ValueError, match="different search selection"):
        scan_saved_searches(c, path, "same", search_ids=["b"])
    scan_saved_searches(c, path, "other", search_ids=["b"])
    with pytest.raises(ValueError, match="different search selections"):
        compare_snapshots(path, "same", "other")
    with pytest.raises(ValueError, match="unknown snapshot"):
        set_checkpoint(path, "reader", "missing")
    assert list_checkpoints(path)["checkpoints"] == []


@pytest.mark.parametrize("prices", [(80, 100), (100, 80)])
def test_conflicting_prices_remain_explicit(tmp_path, prices):
    c = Client()
    path = tmp_path / "monitor.db"
    scan_saved_searches(c, path, "first")
    c.results = {"a": [item("old", prices[0])], "b": [item("old", prices[1])]}
    result = scan_saved_searches(c, path, "conflict")
    assert result["price_conflicts"] == 1
    assert get_snapshot(path, "conflict")["items"][0]["price"] is None
    assert compare_snapshots(path, "first", "conflict")["counts"]["price_drop"] == 0
    c.results = {"a": [item("old", 80)], "b": [item("old", 80)]}
    scan_saved_searches(c, path, "confirmed")
    assert compare_snapshots(path, "first", "confirmed")["counts"]["price_drop"] == 1


def test_legacy_baseline_is_not_used(tmp_path):
    import sqlite3
    path = tmp_path / "monitor.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE seen_items (id TEXT PRIMARY KEY, price TEXT)")
        db.execute("INSERT INTO seen_items VALUES ('old', '100')")
    c = Client()
    assert list_snapshots(path)["total"] == 0
    scan_saved_searches(c, path, "first")
    assert get_snapshot(path, "first")["items"][0]["id"] == "old"
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT price FROM seen_items").fetchone()[0] == "100"
