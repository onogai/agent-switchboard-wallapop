import asyncio
import json
from pathlib import Path

import pytest

from wallapop_mcp import tracked_searches as tracked
from wallapop_mcp import mcp_server
from wallapop_mcp.client import Wallapop
from wallapop_mcp.config import ORDER_ALIASES
from wallapop_mcp.http import Response


def test_crud_persistence_and_isolation(tmp_path):
    path = tmp_path / "tracked-searches.sqlite3"
    native = tmp_path / "monitor-account.sqlite3"
    native.write_bytes(b"untouched")
    one = tracked.create_search(path, "Gaming", [{"keywords": "TUF", "latitude": 36.7,
                                                  "longitude": -4.4, "max_distance_km": 200.5}])
    two = tracked.create_search(path, "Category", [{"category_id": 24200}], enabled=False)
    assert one["enabled"] and one["interval_seconds"] == 21600 and one["next_scan_at"]
    assert not two["enabled"] and two["next_scan_at"] is None
    assert tracked.get_search(path, one["id"]) == one
    assert len(tracked.list_searches(path)["searches"]) == 2
    assert "queries" not in tracked.list_searches(path)["searches"][0]
    renamed = tracked.update_search(path, one["id"], name="Renamed")
    assert renamed["next_scan_at"] == one["next_scan_at"]
    disabled = tracked.update_search(path, one["id"], enabled=False)
    assert disabled["next_scan_at"] is None
    enabled = tracked.update_search(path, one["id"], enabled=True)
    assert enabled["next_scan_at"]
    updated = tracked.update_search(path, one["id"], queries=[{"keywords": "RTX"}], interval_seconds=60)
    assert updated["queries"][0]["keywords"] == "RTX" and updated["interval_seconds"] == 60
    assert tracked.delete_search(path, one["id"])["ok"]
    with pytest.raises(ValueError, match="unknown"):
        tracked.get_search(path, one["id"])
    assert tracked.get_search(path, two["id"]) == two
    assert native.read_bytes() == b"untouched"


@pytest.mark.parametrize("queries", [
    [], [{"pages": 1}], [{"order_by": "modified"}], [{"time_filter": "today"}],
    [{"latitude": 1}], [{"max_distance_km": 2}], [{"min_price": 5, "max_price": 4}],
    [{"category_id": True}], [{"category_id": "24200"}], [{"ship_only": 1}],
    [{"conditions": ["invalid"]}], [{"latitude": 0, "longitude": 0, "max_distance_km": float("inf")}],
])
def test_invalid_queries_are_atomic(tmp_path, queries):
    path = tmp_path / "tracked.sqlite3"
    original = tracked.create_search(path, "Valid", [{"keywords": "a"}])
    with pytest.raises(ValueError):
        tracked.update_search(path, original["id"], name="invalid update", queries=queries)
    assert tracked.get_search(path, original["id"]) == original
    with pytest.raises(ValueError):
        tracked.create_search(path, "Invalid", queries)
    assert len(tracked.list_searches(path)["searches"]) == 1


def test_global_toggle_and_mcp_contract(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_server._cfg, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("WALLAPOP_TRACKED_MONITOR_ENABLED", "false")
    tools = asyncio.run(mcp_server.build_server(True).list_tools())
    assert not any(t.name.startswith("tracked_search_") for t in tools)
    assert not mcp_server.tracked_search_list()["ok"]
    assert not (tmp_path / "tracked-searches.sqlite3").exists()
    monkeypatch.setenv("WALLAPOP_TRACKED_MONITOR_ENABLED", "true")
    tools = {t.name: t for t in asyncio.run(mcp_server.build_server(True).list_tools())}
    assert tools["tracked_search_create"].annotations.model_dump(by_alias=True)["openWorldHint"] is False
    schema = tools["tracked_search_create"].input_schema
    assert "queries" in schema["required"]
    created = mcp_server.tracked_search_create("Local", [tracked.TrackedQuery(keywords="laptop")])
    assert created["ok"]
    assert mcp_server.tracked_search_get(created["id"])["ok"]
    assert not mcp_server.tracked_search_update(created["id"], queries=[])["ok"]
    assert mcp_server.tracked_search_delete(created["id"])["ok"]


def test_modified_order(monkeypatch):
    calls = []
    client = Wallapop()
    def request(method, path, params=None):
        calls.append(params)
        return Response(200, {"data": {"items": []}}, True, False)
    monkeypatch.setattr(client, "_request", request)
    assert client.search(order_by="modified")["ok"]
    assert calls[0]["order_by"] == "modified"
    assert ORDER_ALIASES["modified"] == "modified"
    tools = {t.name: t for t in asyncio.run(mcp_server.build_server(False).list_tools())}
    assert "modified" in json.dumps(tools["item_search"].inputSchema)
