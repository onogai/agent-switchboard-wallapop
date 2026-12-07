import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from wallapop_mcp import mcp_server, scanner, tracked_searches as tracked, tracked_snapshots as snapshots, webhooks
from wallapop_mcp.http import ApiError


@pytest.fixture
def receiver():
    received = []
    config = {"status": 204, "delay": 0, "check": lambda: None}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            received.append((self.path, body, dict(self.headers)))
            config["check"]()
            if config["delay"]:
                time.sleep(config["delay"])
            self.send_response(config["status"])
            self.send_header("Location", "/must-not-follow")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/wake?token=private-test-secret", received, config
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


@pytest.fixture
def search(tmp_path):
    path = tmp_path / "tracked.sqlite3"
    sid = tracked.create_search(path, "A", [{"keywords": "a"}])["id"]
    return path, sid


def item(i, price, **extra):
    return dict(id=i, price=price, currency="EUR", **extra)


def run(search, monkeypatch, items):
    path, sid = search
    tracked.request_scan(path, sid)
    def collect(client, queries, *, check):
        check()
        return {"items": items, "diagnostics": [], "price_conflicts": 0}
    monkeypatch.setattr(snapshots, "collect", collect)
    assert scanner.run_once(path, None, threading.Event())
    return snapshots.list_snapshots(path, sid)["items"][0]["snapshot_id"]


def test_registration_scope_no_replay_and_secret_status(search, receiver, monkeypatch):
    path, sid = search
    url, received, _ = receiver
    run(search, monkeypatch, [item("a", 100)])
    assert webhooks.get_subscription(path, sid)["configured"] is False
    result = webhooks.set_subscription(path, sid, url, ["price_drop", "new", "new"])
    assert result["event_types"] == ["new", "price_drop"]
    assert webhooks.get_subscription(path, sid) == result
    assert "private-test-secret" not in json.dumps(result)
    assert "private-test-secret" not in json.dumps(tracked.list_searches(path))
    assert not received
    other = tracked.create_search(path, "B", [{"keywords": "b"}], enabled=False)["id"]
    assert not webhooks.get_subscription(path, other)["configured"]
    assert webhooks.delete_subscription(path, sid)["deleted"]
    assert not webhooks.delete_subscription(path, sid)["deleted"]
    webhooks.set_subscription(path, sid, url, ["new"])
    tracked.delete_search(path, sid)
    with tracked.database(path) as db:
        assert db.execute("SELECT count(*) FROM subscriptions").fetchone()[0] == 0


@pytest.mark.parametrize("url", [
    "file:///tmp/test", "ftp://example.com", "http://", "http://a:0", "http://a:99999",
    "http://user:secret@example.com", "https://example.com/#fragment", "http://a/\nsecret",
    "http://a/secret token", "http://a\\b", "http://[bad", "",
])
def test_url_validation_no_secret_in_error(search, url):
    path, sid = search
    with pytest.raises(ValueError) as error:
        webhooks.set_subscription(path, sid, url, ["new"])
    assert "secret" not in str(error.value)
    assert not webhooks.get_subscription(path, sid)["configured"]


@pytest.mark.parametrize("events", [[], ["updated"], ["not_observed"], ["new", "invalid"]])
def test_invalid_filters(search, events):
    path, sid = search
    with pytest.raises(ValueError):
        webhooks.set_subscription(path, sid, "http://localhost/wake", events)


def test_empty_post_after_commit_filters_and_missed_checkpoint(search, receiver, monkeypatch, caplog):
    path, sid = search
    url, received, config = receiver
    webhooks.set_subscription(path, sid, url, ["new", "price_drop"])
    def committed():
        assert snapshots.list_snapshots(path, sid)["total"] >= 1
        assert tracked.get_search(path, sid)["running"] is False
    config["check"] = committed
    # Deliberately hostile environment proxies must not be used.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    first = run(search, monkeypatch, [item("a", 100), item("b", 50)])
    assert len(received) == 1
    request_path, body, headers = received[0]
    assert request_path == "/wake?token=private-test-secret" and body == b""
    assert headers["Content-Length"] == "0"
    assert "Authorization" not in headers and "Cookie" not in headers
    snapshots.set_checkpoint(path, sid, "consumer", first)
    run(search, monkeypatch, [item("a", 100), item("b", 50)])
    run(search, monkeypatch, [item("a", 110), item("b", 50, title="changed")])
    assert len(received) == 1
    latest = run(search, monkeypatch, [item("a", 90), item("c", 30)])
    assert len(received) == 2  # two matching items, only one POST
    diff = snapshots.compare_snapshots(path, sid, first, latest, kinds=["new", "price_drop"])
    assert diff["total"] == 2 and diff["counts"]["not_observed"] == 1
    assert snapshots.list_checkpoints(path, sid)["checkpoints"][0]["snapshot_id"] == first
    snapshots.set_checkpoint(path, sid, "consumer", latest)
    assert "private-test-secret" not in caplog.text


@pytest.mark.parametrize("event,matching,nonmatching", [
    ("new", [item("a", 100), item("b", 50)], [item("a", 80)]),
    ("price_drop", [item("a", 80)], [item("a", 110)]),
    ("price_increase", [item("a", 120)], [item("a", 80)]),
])
def test_individual_filters(search, receiver, monkeypatch, event, matching, nonmatching):
    path, sid = search
    url, received, _ = receiver
    run(search, monkeypatch, [item("a", 100)])
    webhooks.set_subscription(path, sid, url, [event])
    run(search, monkeypatch, matching)
    assert len(received) == 1
    run(search, monkeypatch, nonmatching)
    # A missing item is not an event, but price movements are relative to the preceding scan.
    assert len(received) == 1


@pytest.mark.parametrize("status", [302, 401, 503])
def test_http_failure_no_retry_rollback_or_redirect(search, receiver, monkeypatch, caplog, status):
    path, sid = search
    url, received, config = receiver
    config["status"] = status
    webhooks.set_subscription(path, sid, url, ["new"])
    run(search, monkeypatch, [item("a", 100)])
    assert len(received) == 1
    assert snapshots.list_snapshots(path, sid)["total"] == 1
    assert tracked.get_search(path, sid)["last_error"] is None
    assert "private-test-secret" not in caplog.text
    config["status"] = 204
    run(search, monkeypatch, [item("b", 100)])
    assert len(received) == 2


def test_timeout_and_failed_scan_no_signal(search, receiver, monkeypatch, caplog):
    path, sid = search
    url, received, config = receiver
    config["delay"] = .2
    monkeypatch.setattr(webhooks, "TIMEOUT_SECONDS", .05)
    webhooks.set_subscription(path, sid, url, ["new"])
    run(search, monkeypatch, [item("a", 100)])
    assert len(received) == 1
    assert tracked.get_search(path, sid)["last_error"] is None
    def failure(client, queries, *, check):
        raise ApiError("search failed (503)")
    monkeypatch.setattr(snapshots, "collect", failure)
    tracked.request_scan(path, sid)
    assert scanner.run_once(path, None, threading.Event())
    assert len(received) == 1
    assert snapshots.list_snapshots(path, sid)["total"] == 1
    assert "private-test-secret" not in caplog.text


@pytest.mark.parametrize("mutation", ["remove", "disable", "cycle", "replace", "delete"])
def test_removed_or_disabled_before_delivery(search, receiver, monkeypatch, mutation):
    path, sid = search
    url, received, _ = receiver
    webhooks.set_subscription(path, sid, url, ["new"])
    original = webhooks.notify
    def changed(*args, **kwargs):
        if mutation == "remove":
            webhooks.delete_subscription(path, sid)
        elif mutation in ("disable", "cycle"):
            tracked.update_search(path, sid, enabled=False)
            if mutation == "cycle":
                tracked.update_search(path, sid, enabled=True)
        elif mutation == "replace":
            webhooks.set_subscription(path, sid, url + "changed", ["new"])
        else:
            tracked.delete_search(path, sid)
        return original(*args, **kwargs)
    monkeypatch.setattr(webhooks, "notify", changed)
    if mutation == "delete":
        with pytest.raises(ValueError, match="unknown"):
            run(search, monkeypatch, [item("a", 100)])
    else:
        run(search, monkeypatch, [item("a", 100)])
    assert not received


def test_subscription_mcp_write_gating(search, receiver, monkeypatch):
    path, sid = search
    # Registry contracts are independent of session/account login.
    monkeypatch.setenv("WALLAPOP_TRACKED_MONITOR_ENABLED", "true")
    reads = {t.name for t in asyncio.run(mcp_server.build_server(False).list_tools())}
    writes = {t.name for t in asyncio.run(mcp_server.build_server(True).list_tools())}
    assert "tracked_search_get_subscription" in reads
    assert "tracked_search_set_subscription" not in reads
    assert "tracked_search_delete_subscription" not in reads
    assert {"tracked_search_set_subscription", "tracked_search_delete_subscription"} <= writes
