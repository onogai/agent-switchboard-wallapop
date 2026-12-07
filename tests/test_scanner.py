from datetime import datetime, timedelta, timezone
import threading

import pytest

from wallapop_mcp import scanner, tracked_searches as tracked, tracked_snapshots as snapshots
from wallapop_mcp.http import ApiError


@pytest.fixture
def state(tmp_path, monkeypatch):
    now = [datetime(2026, 12, 1, tzinfo=timezone.utc)]
    monkeypatch.setattr(tracked, "utc_now", lambda: now[0])
    path = tmp_path / "tracked.sqlite3"
    return path, now


def make(path, name="A", **kwargs):
    return tracked.create_search(path, name, [{"keywords": name}], **kwargs)["id"]


def empty(client, queries, *, check):
    check()
    return {"items": [], "diagnostics": [], "price_conflicts": 0}


def test_due_order_manual_coalescing_and_interval(state, monkeypatch):
    path, now = state
    first = make(path, interval_seconds=60)
    now[0] += timedelta(seconds=1)
    second = make(path, "B")
    claim = tracked.claim_due(path)
    assert claim["search_id"] == first
    assert tracked.request_scan(path, first)["status"] == "already_running"
    assert tracked.claim_due(path) is None
    assert snapshots.publish(path, first, claim["scan_id"], claim["queries"], empty(None, None, check=lambda: None))
    monkeypatch.setattr(snapshots, "collect", empty)
    assert scanner.run_once(path, None, threading.Event())
    assert snapshots.list_snapshots(path, second)["total"] == 1
    assert not scanner.run_once(path, None, threading.Event())
    now[0] += timedelta(seconds=60)
    assert scanner.run_once(path, None, threading.Event())
    assert snapshots.list_snapshots(path, first)["total"] == 2
    assert tracked.request_scan(path, second)["status"] == "queued"
    due = tracked.get_search(path, second)["next_scan_at"]
    now[0] += timedelta(seconds=1)
    assert tracked.request_scan(path, second)["status"] == "queued"
    assert tracked.get_search(path, second)["next_scan_at"] == due
    tracked.update_search(path, second, enabled=False)
    with pytest.raises(ValueError, match="disabled"):
        tracked.request_scan(path, second)


def test_failed_scan_keeps_snapshot_and_checkpoint(state, monkeypatch):
    path, now = state
    sid = make(path, interval_seconds=60)
    monkeypatch.setattr(snapshots, "collect", empty)
    assert scanner.run_once(path, None, threading.Event())
    baseline = snapshots.list_snapshots(path, sid)["items"][0]["snapshot_id"]
    snapshots.set_checkpoint(path, sid, "consumer", baseline)
    now[0] += timedelta(seconds=60)
    def fail(client, queries, *, check):
        raise ApiError("search failed (429): private payload")
    monkeypatch.setattr(snapshots, "collect", fail)
    assert scanner.run_once(path, None, threading.Event())
    status = tracked.get_search(path, sid)
    assert status["last_error"] == "search HTTP 429"
    assert status["next_scan_at"] == tracked.timestamp(now[0] + timedelta(minutes=15))
    assert snapshots.list_snapshots(path, sid)["total"] == 1
    assert snapshots.list_checkpoints(path, sid)["checkpoints"][0]["snapshot_id"] == baseline
    assert not scanner.run_once(path, None, threading.Event())
    now[0] += timedelta(minutes=15)
    monkeypatch.setattr(snapshots, "collect", empty)
    assert scanner.run_once(path, None, threading.Event())
    assert tracked.get_search(path, sid)["last_error"] is None


@pytest.mark.parametrize("change", ["queries", "disable", "delete", "cycle"])
def test_stale_scan_cannot_overwrite_new_state(state, monkeypatch, change):
    path, now = state
    sid = make(path)
    def edit(client, queries, *, check):
        # A separate connection must be able to write during the REST phase.
        assert tracked.get_search(path, sid)["running"]
        if change == "queries":
            tracked.update_search(path, sid, queries=[{"keywords": "new"}])
        elif change == "disable":
            tracked.update_search(path, sid, enabled=False)
        elif change == "cycle":
            tracked.update_search(path, sid, enabled=False)
            tracked.update_search(path, sid, enabled=True)
        else:
            tracked.delete_search(path, sid)
        return empty(client, queries, check=check)
    monkeypatch.setattr(snapshots, "collect", edit)
    assert scanner.run_once(path, None, threading.Event())
    if change == "delete":
        assert tracked.list_searches(path)["searches"] == []
    else:
        assert snapshots.list_snapshots(path, sid)["total"] == 0
        assert not tracked.get_search(path, sid)["running"]
        if change in {"queries", "cycle"}:
            monkeypatch.setattr(snapshots, "collect", empty)
            assert scanner.run_once(path, None, threading.Event())
            assert snapshots.list_snapshots(path, sid)["total"] == 1


def test_interrupted_restart_coalesces_missed_intervals(state, monkeypatch):
    path, now = state
    sid = make(path, interval_seconds=60)
    stop = threading.Event()
    def interrupt(client, queries, *, check):
        stop.set()
        check()
    monkeypatch.setattr(snapshots, "collect", interrupt)
    assert scanner.run_once(path, None, stop)
    assert snapshots.list_snapshots(path, sid)["total"] == 0
    assert tracked.get_search(path, sid)["running"]
    now[0] += timedelta(days=2)
    assert tracked.recover_interrupted(path) == 1
    assert tracked.recover_interrupted(path) == 0
    monkeypatch.setattr(snapshots, "collect", empty)
    assert scanner.run_once(path, None, threading.Event())
    assert not scanner.run_once(path, None, threading.Event())
    assert snapshots.list_snapshots(path, sid)["total"] == 1


def test_rename_and_interval_change_during_scan(state, monkeypatch):
    path, now = state
    sid = make(path, interval_seconds=60)
    def edit(client, queries, *, check):
        tracked.update_search(path, sid, name="Renamed", interval_seconds=120)
        return empty(client, queries, check=check)
    monkeypatch.setattr(snapshots, "collect", edit)
    assert scanner.run_once(path, None, threading.Event())
    status = tracked.get_search(path, sid)
    assert status["name"] == "Renamed"
    assert status["next_scan_at"] == tracked.timestamp(now[0] + timedelta(seconds=120))


def test_scanner_config(monkeypatch):
    monkeypatch.delenv("WALLAPOP_TRACKED_SCAN_PACE", raising=False)
    monkeypatch.delenv("WALLAPOP_TRACKED_RETENTION_DAYS", raising=False)
    assert scanner.settings() == (2.0, 30)
    monkeypatch.setenv("WALLAPOP_TRACKED_SCAN_PACE", "nan")
    with pytest.raises(ValueError):
        scanner.settings()
