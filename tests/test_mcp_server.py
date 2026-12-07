"""Tests for the Python MCP server (wallapop_mcp.mcp_server).

No network: these only check tool registration, read/write gating, session
enforcement and argument shaping.
"""
import asyncio

import pytest

import wallapop_mcp.mcp_server as mcp_server
from wallapop_mcp.photo_inputs import OpenAIFile

READ_TOOLS = {
    "account_status", "item_search", "item_get", "seller_get", "category_list",
    "message_list_conversations", "message_get_conversation", "message_unread_count", "account_list_purchases",
    "account_list_sales", "offer_get_constraints", "offer_get_status",
    "seller_list_items", "account_list_favorites", "saved_search_list",
    "saved_search_results",
    "saved_search_check", "saved_search_scan",
    "saved_search_list_snapshots", "saved_search_get_snapshot", "saved_search_compare_snapshots", "saved_search_list_checkpoints", "saved_search_set_checkpoint",
    "tracked_search_list", "tracked_search_get",
    "tracked_search_list_snapshots", "tracked_search_get_snapshot", "tracked_search_compare_snapshots",
    "tracked_search_list_checkpoints", "tracked_search_get_subscription",
}
WRITE_TOOLS = {
    "account_set_favorite", "message_send", "offer_create", "offer_respond",
    "offer_counter", "my_listing_publish", "my_listing_edit", "my_listing_reserve",
    "my_listing_mark_sold", "my_listing_pause", "my_listing_delete", "saved_search_create",
    "saved_search_delete", "tracked_search_create", "tracked_search_update", "tracked_search_delete",
    "tracked_search_set_checkpoint", "tracked_search_delete_checkpoint", "tracked_search_scan",
    "tracked_search_set_subscription", "tracked_search_delete_subscription",
}


def _tool_names(allow_writes):
    srv = mcp_server.build_server(allow_writes)
    return {t.name for t in asyncio.run(srv.list_tools())}


def test_writes_hidden_by_default(tmp_path):
    mcp_server._init(str(tmp_path), allow_writes=False)
    reads = _tool_names(False)
    assert reads == READ_TOOLS
    assert not (reads & WRITE_TOOLS)


def test_allow_writes_exposes_mutations(tmp_path):
    mcp_server._init(str(tmp_path), allow_writes=True)
    both = _tool_names(True)
    assert both == READ_TOOLS | WRITE_TOOLS
    assert both


def test_mcp_annotations_distinguish_reads_marketplace_writes_and_monitor_state():
    tools = {tool.name: tool for tool in asyncio.run(mcp_server.build_server(True).list_tools())}
    assert set(tools) == READ_TOOLS | WRITE_TOOLS
    mutations = WRITE_TOOLS | {"saved_search_scan", "saved_search_set_checkpoint"}
    for name, tool in tools.items():
        hints = tool.annotations.model_dump(by_alias=True)
        assert hints["readOnlyHint"] == (name not in mutations), name
        if name not in mutations:
            assert hints["destructiveHint"] is False, name
    assert tools["saved_search_scan"].annotations.model_dump(by_alias=True)["destructiveHint"] is False
    assert tools["saved_search_set_checkpoint"].annotations.model_dump(by_alias=True)["openWorldHint"] is False
    assert tools["message_send"].annotations.model_dump(by_alias=True)["destructiveHint"] is True


def test_account_tool_requires_a_session(tmp_path, monkeypatch):
    monkeypatch.delenv("WALLAPOP_ACCESS_TOKEN", raising=False)
    mcp_server._init(str(tmp_path), allow_writes=True)  # empty dir -> no token
    with pytest.raises(RuntimeError, match="session"):
        mcp_server.unread_count()


def test_publish_rejects_non_shipping(tmp_path, monkeypatch):
    monkeypatch.setenv("WALLAPOP_ACCESS_TOKEN", "tok")
    mcp_server._init(str(tmp_path), allow_writes=True)
    result = mcp_server.publish_item(
        title="t", description="d", price=10.0, category_leaf_id="10311",
        condition="good", photo_paths=["x.jpg"], shipping_allowed=False,
    )
    assert result["ok"] is False
    assert "shipping" in result["error"]


def test_publish_downloads_chatgpt_files_before_publishing(tmp_path, monkeypatch):
    monkeypatch.setenv("WALLAPOP_ACCESS_TOKEN", "tok")
    mcp_server._init(str(tmp_path), allow_writes=True)
    downloaded = []

    def fake_download(file, destination):
        downloaded.append(file.file_id)
        destination.write_bytes(b"jpeg")

    def fake_publish(**kwargs):
        assert [open(path, "rb").read() for path in kwargs["photo_paths"]] == [b"jpeg", b"jpeg"]
        return mcp_server.Response(200, {"id": "item-1"}, True, False)

    monkeypatch.setattr(mcp_server, "download_photo", fake_download)
    monkeypatch.setattr(mcp_server._c(), "publish", fake_publish)
    files = [OpenAIFile(download_url=f"https://files.oaiusercontent.com/file-{i}", file_id=f"file-{i}") for i in (1, 2)]
    result = mcp_server.publish_item("T", "D", 10.0, "10311", "good", photo_files=files)
    assert result["ok"] is True
    assert downloaded == ["file-1", "file-2"]


def test_publish_rejects_missing_or_ambiguous_photos(tmp_path, monkeypatch):
    monkeypatch.setenv("WALLAPOP_ACCESS_TOKEN", "tok")
    mcp_server._init(str(tmp_path), allow_writes=True)
    assert "exactly one" in mcp_server.publish_item("T", "D", 10.0, "10311", "good")["error"]
    assert "exactly one" in mcp_server.publish_item(
        "T", "D", 10.0, "10311", "good", photo_paths=["a.jpg"],
        photo_files=[OpenAIFile(download_url="https://files.oaiusercontent.com/1", file_id="1")],
    )["error"]


@pytest.mark.parametrize("file_input", [
    {"download_url": "https://files.oaiusercontent.com/1", "file_id": "file_1"},
    "data:image/jpeg;base64,YQ==",
])
def test_mcp_publish_accepts_object_and_inline_string_file_inputs(tmp_path, monkeypatch, file_input):
    monkeypatch.setenv("WALLAPOP_ACCESS_TOKEN", "tok")
    mcp_server._init(str(tmp_path), allow_writes=True)
    monkeypatch.setattr(mcp_server, "download_photo", lambda _file, destination: destination.write_bytes(b"jpeg"))
    monkeypatch.setattr(mcp_server._c(), "publish", lambda **_kwargs: mcp_server.Response(200, {"id": "item-1"}, True, False))
    result = asyncio.run(mcp_server.build_server(True).call_tool("my_listing_publish", {
        "title": "T", "description": "D", "price": 10.0,
        "category_leaf_id": "10311", "condition": "good", "photo_files": [file_input],
    }))
    assert not result.is_error


def test_publish_returns_download_error_without_creating_listing(tmp_path, monkeypatch):
    monkeypatch.setenv("WALLAPOP_ACCESS_TOKEN", "tok")
    mcp_server._init(str(tmp_path), allow_writes=True)
    monkeypatch.setattr(mcp_server._c(), "publish", lambda **_kwargs: pytest.fail("listing creation attempted"))
    result = mcp_server.publish_item("T", "D", 10.0, "10311", "good", photo_files=[
        OpenAIFile(download_url="https://private.example/file", file_id="file-1")
    ])
    assert result["ok"] is False
    assert result["data"]["error_message"] == "photo 1: photo download URL host is not allowed: private.example"


def test_mcp_publish_reports_upstream_400_without_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("WALLAPOP_ACCESS_TOKEN", "tok")
    mcp_server._init(str(tmp_path), allow_writes=True)
    monkeypatch.setattr(mcp_server._c(), "publish", lambda **_kwargs: mcp_server.Response(
        400, {"error_message": "publish POST failed with HTTP 400", "upstream": {
            "code": "INVALID_ATTRIBUTE", "message": "unsupported color", "field": "color",
            "authorization": "Bearer secret", "redirect": "https://example.test/?sig=secret",
        }}, False, False,
    ))
    response = mcp_server.publish_item("T", "D", 10.0, "10311", "good", photo_paths=["photo.jpg"])
    assert response["status"] == 400
    assert response["data"]["upstream"]["field"] == "color"
    assert "unsupported color" in response["error"]
    assert "secret" not in str(response)


def test_listing_tools_reject_numeric_id_with_actionable_error(tmp_path, monkeypatch):
    monkeypatch.setenv("WALLAPOP_ACCESS_TOKEN", "tok")
    mcp_server._init(str(tmp_path), allow_writes=True)
    monkeypatch.setattr(mcp_server._c(), "item", lambda *_args: pytest.fail("get_item called"))
    monkeypatch.setattr(mcp_server._c(), "delete_item", lambda *_args: pytest.fail("delete_item called"))
    monkeypatch.setattr(mcp_server._c(), "edit_item", lambda *_args, **_kwargs: pytest.fail("edit_item called"))
    for call in (mcp_server.get_item, mcp_server.delete_item, mcp_server.edit_item):
        response = call("1321487684")
        assert response["ok"] is False
        assert "internal item_id" in response["error"]


def test_get_item_upstream_404_is_structured(tmp_path, monkeypatch):
    mcp_server._init(str(tmp_path), allow_writes=False)
    monkeypatch.setattr(mcp_server._c(), "item", lambda _id: (_ for _ in ()).throw(
        mcp_server.ApiError("item 9jdw3gx0ml6k unavailable (404): no error detail supplied")
    ))
    response = mcp_server.get_item("9jdw3gx0ml6k")
    assert response["ok"] is False
    assert response["status"] == 404
    assert "unavailable" in response["error"]


def test_publish_tool_schema_explains_files_and_optional_attributes():
    tools = {tool.name: tool for tool in asyncio.run(mcp_server.build_server(True).list_tools())}
    publish = tools["my_listing_publish"]
    props = publish.input_schema["properties"]
    assert "download_url" in props["photo_files"]["description"]
    assert "category" in props["brand"]["description"]
    assert "numeric ID" in tools["my_listing_delete"].input_schema["properties"]["item_id"]["description"]


def test_save_search_sends_the_web_filter_shape(tmp_path, monkeypatch):
    monkeypatch.setenv("WALLAPOP_ACCESS_TOKEN", "tok")
    mcp_server._init(str(tmp_path), allow_writes=True)
    seen = {}
    monkeypatch.setattr(mcp_server._c(), "top_level_category", lambda cid: 24200)
    monkeypatch.setattr(mcp_server._c(), "save_search", lambda params: seen.update(params) or "uuid-1")
    out = mcp_server.save_search(
        "switch 2", category_id=24203, max_price=300, shippable=True,
        latitude=40.4, longitude=-3.7,
    )
    assert out == {"ok": True, "id": "uuid-1"}
    assert seen == {
        "keywords": "switch 2", "source": "search_box", "filters_source": "search_box",
        "order_by": "most_relevance", "category_id": 24200, "max_sale_price": 300,
        "is_shippable": "true", "latitude": 40.4, "longitude": -3.7,
    }


def test_saved_search_rejects_half_a_coordinate(tmp_path, monkeypatch):
    monkeypatch.setenv("WALLAPOP_ACCESS_TOKEN", "tok")
    mcp_server._init(str(tmp_path), allow_writes=True)
    with pytest.raises(ValueError, match="latitude"):
        mcp_server.check_saved_search("switch", latitude=40.4)


def test_check_saved_search_reports_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("WALLAPOP_ACCESS_TOKEN", "tok")
    mcp_server._init(str(tmp_path), allow_writes=False)
    monkeypatch.setattr(mcp_server._c(), "saved_search_exists", lambda params: None)
    assert mcp_server.check_saved_search("switch") == {"saved": False, "id": None}


def test_saved_search_read_tools_delegate(tmp_path, monkeypatch):
    monkeypatch.setenv("WALLAPOP_ACCESS_TOKEN", "tok")
    mcp_server._init(str(tmp_path), allow_writes=False)
    searches = [{"id": "s1", "name": "bike", "filters": {"keywords": "bike"}}]
    monkeypatch.setattr(mcp_server._c(), "list_saved_searches", lambda: searches)
    assert mcp_server.list_saved_searches() == searches
    seen = []
    monkeypatch.setattr(mcp_server._c(), "saved_search_results",
                        lambda *args: seen.append(args) or {"items": [], "has_more": False})
    assert mcp_server.saved_search_results("s1", "cursor", "result")["has_more"] is False
    assert seen == [("s1", "cursor", "result")]


def test_search_delegates_new_contract(tmp_path, monkeypatch):
    mcp_server._init(str(tmp_path), allow_writes=False)
    expected = {"ok": True, "items": [{"id": "near"}], "count": 1,
                "pages_scanned": 1, "has_more": True, "next_cursor": "opaque",
                "diagnostics": {"duplicates_removed": 0, "outside_radius_removed": 0,
                                "unknown_location_removed": 0}}
    def fake(*args, **kwargs):
        assert args == ("test",)
        assert kwargs["max_distance_km"] == 200
        assert kwargs["subcategory_ids"] == [24116, 10310]
        assert kwargs["conditions"] == ["good"]
        assert kwargs["fields"] == ["id"]
        assert kwargs["next_cursor"] == "start"
        return expected
    monkeypatch.setattr(mcp_server._c(), "search", fake)
    assert mcp_server.search("test", latitude=36.7, longitude=-4.4,
                             max_distance_km=200, subcategory_ids=[24116, 10310],
                             conditions=["good"], next_cursor="start",
                             fields=["id"]) == expected


def test_search_mcp_schema():
    tool = next(t for t in asyncio.run(mcp_server.build_server(False).list_tools())
                if t.name == "item_search")
    schema = tool.input_schema
    assert not {"detail", "condition", "shippable", "limit"} & set(schema["properties"])
    assert {"detail_level", "conditions", "ship_only", "next_cursor", "fields",
            "pages", "time_filter", "subcategory_ids"} <= set(schema["properties"])
    assert "keywords" not in schema.get("required", [])


def test_saved_search_radius_is_forwarded(tmp_path, monkeypatch):
    monkeypatch.setenv("WALLAPOP_ACCESS_TOKEN", "tok")
    mcp_server._init(str(tmp_path), allow_writes=True)
    seen = []
    monkeypatch.setattr(mcp_server._c(), "save_search",
                        lambda params: seen.append(params) or "s1")
    monkeypatch.setattr(mcp_server._c(), "saved_search_exists",
                        lambda params: seen.append(params) or "s1")
    kwargs = dict(latitude=36.7, longitude=-4.4, max_distance_km=100)
    assert mcp_server.save_search("test", **kwargs)["id"] == "s1"
    assert mcp_server.check_saved_search("test", **kwargs)["id"] == "s1"
    assert seen[0] == seen[1]
    assert seen[0]["max_radius_kms"] == 100


@pytest.mark.parametrize("radius, upstream", [(200, "200"), (200.0, "200"), (200.1, "201"), (0.2, "1")])
def test_mcp_search_radius_serializes_integer_and_filters_exactly(tmp_path, monkeypatch, radius, upstream):
    import json
    import math
    from urllib.parse import parse_qs, urlsplit
    import wallapop_mcp.http as http_mod

    mcp_server._init(str(tmp_path), allow_writes=False)
    urls = []

    def at_distance(id, km):
        return {"id": id, "location": {"latitude": math.degrees(km / 6371.0088),
                                       "longitude": 0.0}}

    payload = {"data": {"items": [at_distance("inside", radius - 0.05),
                                   at_distance("outside", radius + 0.05)]},
               "meta": {"next_page": None}}

    def send(method, url, *args, **kwargs):
        urls.append(url)
        assert method == "GET"
        parsed = urlsplit(url)
        assert parsed.path.endswith("/search/section")
        # Model the upstream rejection of non-integer radius query parameters.
        if parse_qs(parsed.query).get("distance_in_km") != [upstream]:
            return 400, b'{"message":"invalid distance_in_km"}', "application/json", {}
        return 200, json.dumps(payload).encode("utf-8"), "application/json", {}

    monkeypatch.setattr(http_mod, "_send", send)
    result = asyncio.run(mcp_server.build_server(False).call_tool("item_search", {
        "keywords": "laptop", "latitude": 0.0, "longitude": 0.0,
        "max_distance_km": radius, "fields": ["id"],
    }))
    assert not result.is_error
    data = json.loads(result.content[0].text)
    assert data["items"] == [{"id": "inside"}]
    assert data["diagnostics"]["outside_radius_removed"] == 1
    assert len(urls) == 1


@pytest.mark.parametrize("cookie_only", [True, False])
def test_http_deferred_auth_is_local_until_account_call(tmp_path, monkeypatch, cookie_only):
    import base64
    import json
    from wallapop_mcp import client as client_mod, session as session_mod
    from wallapop_mcp.http import ApiError

    for name in ("WALLAPOP_ACCESS_TOKEN", "WALLAPOP_REFRESH_TOKEN", "WALLAPOP_BROWSER_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    # A real expired JWT claim; never a usable secret.
    expired = "eyJ9." + base64.urlsafe_b64encode(json.dumps({"exp": 1}).encode()).decode().rstrip("=") + ".x"
    if cookie_only:
        (tmp_path / "session.json").write_text(json.dumps({"__Secure-next-auth.session-token": "fixture"}))
    else:
        (tmp_path / "credentials.json").write_text(json.dumps({"access_token": expired, "refresh_token": "fixture"}))
    attempts = []
    def fail(*args, **kwargs):
        attempts.append(1)
        raise ApiError("fixture refresh unavailable")
    monkeypatch.setattr(client_mod, "http_request", fail)
    monkeypatch.setattr(session_mod, "refresh_web_session", fail)
    mcp_server._init(str(tmp_path), True, defer_refresh=True)
    assert attempts == []
    assert mcp_server.session_status()["logged_in"] is (not cookie_only)
    assert mcp_server.tracked_search_list()["ok"]
    assert attempts == []
    with pytest.raises(ApiError, match="fixture refresh unavailable"):
        mcp_server.unread_count()
    assert len(attempts) == 1
    assert mcp_server.tracked_search_list()["ok"]
    # Recover on the next authorized operation and persist the minted/refreshed token.
    def recover(method, url, **kwargs):
        if url.endswith("/api/auth/session"):
            return 200, {"token": "new-token"}, "application/json"
        if url.endswith("/access/refresh"):
            return 200, {"data": {"access_token": "new-token"}}, "application/json"
        assert url.endswith("/instant-messaging/messages/unread")
        return 200, {"count": 0}, "application/json"
    monkeypatch.setattr(client_mod, "http_request", recover)
    assert mcp_server.unread_count()["ok"]
    assert mcp_server.session_status()["logged_in"]
    assert json.loads((tmp_path / "credentials.json").read_text())["access_token"] == "new-token"
