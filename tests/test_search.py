"""Ordinary search contract regression tests; never use the network."""
import json
from itertools import product

import pytest

from wallapop_mcp import Wallapop
from wallapop_mcp.http import ApiError, NotSentError, Response
from wallapop_mcp.search import FULL, MINIMAL, STANDARD, normalize_search_item


def page(items, cursor=None):
    return {"data": {"items": items}, "meta": {"next_page": cursor}}


def client_with_pages(monkeypatch, *payloads):
    client = Wallapop()
    calls = []
    remaining = iter(payloads)
    def request(method, path, params=None, **kwargs):
        calls.append((method, path, params))
        assert method == "GET" and path == "/search/section"
        payload = next(remaining)
        if isinstance(payload, Exception):
            raise payload
        if isinstance(payload, Response):
            return payload
        return Response(200, payload, True, False)
    monkeypatch.setattr(client, "_request", request)
    return client, calls


def listing(id="one", **kwargs):
    return {"id": id, "title": "Laptop", "description": "d" * 800, **kwargs}


def test_geo_server_and_local(monkeypatch):
    raw = [
        listing("near", location={"latitude": 36.8, "longitude": -4.4}),
        listing("far", location={"latitude": 40, "longitude": -4.4}),
        listing("unknown", location={"latitude": 36.7}),
        listing("near", location={"latitude": 36.8, "longitude": -4.4}),
    ]
    client, calls = client_with_pages(monkeypatch, page(raw))
    result = client.search(latitude=36.7, longitude=-4.4, max_distance_km=200)
    assert calls[0][2]["distance_in_km"] == 200
    assert result["count"] == 1
    assert result["items"][0]["id"] == "near"
    assert result["items"][0]["distance_km"] == pytest.approx(11.12, abs=0.01)
    assert result["diagnostics"] == {"duplicates_removed": 1, "outside_radius_removed": 1,
                                      "unknown_location_removed": 1}


def test_budget_empty_short_and_complete(monkeypatch):
    client, calls = client_with_pages(monkeypatch, page([], "a"),
                                       page([listing()], "b"), page([listing("two")]))
    result = client.search(pages=2)
    assert result["pages_scanned"] == 2 and result["count"] == 1
    assert result["has_more"] and result["next_cursor"] == "b"
    continued = client.search(next_cursor="b", fields=["id"])
    assert continued["items"] == [{"id": "two"}]
    assert not continued["has_more"]
    assert [c[2].get("next_page") for c in calls] == [None, "a", "b"]


@pytest.mark.parametrize("payload", [
    {}, {"data": {}}, {"data": {"items": {}}},
    {"data": {"items": [None]}}, {"data": {"items": [{}]}},
    page([], 5), page([], ""), page([], "  "), {"data": {"items": []}, "meta": []},
    {"data": {"items": [], "next_page": "x"}, "meta": {"next_page": "y"}},
    {"data": {"unrelated": {"items": []}}},
])
def test_malformed_page_is_not_success(monkeypatch, payload):
    client, _ = client_with_pages(monkeypatch, payload)
    with pytest.raises(ApiError):
        client.search()


def test_repeated_cursor_and_late_errors_are_not_success(monkeypatch):
    client, _ = client_with_pages(monkeypatch, page([listing()], "same"), page([], "same"))
    with pytest.raises(ApiError, match="repeated"):
        client.search(pages=2)
    client, _ = client_with_pages(monkeypatch, page([], "same"))
    with pytest.raises(ApiError, match="repeated"):
        client.search(next_cursor="same")
    client, _ = client_with_pages(monkeypatch, page([listing()], "a"),
                                  Response(503, {"message": "temporarily unavailable"}, False, False))
    with pytest.raises(ApiError, match="503.*temporarily unavailable"):
        client.search(pages=2)
    client, _ = client_with_pages(monkeypatch, NotSentError("transport unavailable"))
    with pytest.raises(NotSentError):
        client.search()


@pytest.mark.parametrize("kwargs", [
    {"pages": 0}, {"pages": 101}, {"pages": True}, {"pages": 1.5},
    {"latitude": 36.7}, {"latitude": 91, "longitude": 0},
    {"longitude": 181, "latitude": 0}, {"latitude": True, "longitude": 0},
    {"max_distance_km": 10}, {"latitude": 0, "longitude": 0, "max_distance_km": -1},
    {"latitude": 0, "longitude": 0, "max_distance_km": float("inf")},
    {"min_price": -1}, {"max_price": float("nan")}, {"min_price": 5, "max_price": 4},
    {"conditions": ["imaginary"]}, {"conditions": "good"}, {"subcategory_ids": 24116},
    {"category_id": True}, {"order_by": "imaginary"}, {"time_filter": "week"},
    {"next_cursor": ""}, {"detail_level": "unknown"}, {"fields": ["invented"]},
    {"fields": []}, {"fields": ["id", "id"]}, {"ship_only": 1},
])
def test_bad_arguments_fail_before_network(monkeypatch, kwargs):
    client, calls = client_with_pages(monkeypatch)
    with pytest.raises(ValueError):
        client.search(**kwargs)
    assert not calls


def test_projection_and_data_correctness(monkeypatch):
    raw = listing(price={"amount": 12.5, "currency": "EUR"}, category_id=24200,
                  created_at=1700000000000, modified_at=1700000010,
                  is_refurbished=False, has_warranty=True, discount={"amount": 2},
                  bump={"type": "x"}, taxonomy=[{"id": 24200, "name": "Electronics"}],
                  shipping={"item_is_shippable": True, "user_allows_shipping": False},
                  location={"latitude": 0, "longitude": 0},
                  web_slug="laptop-123456789", user_id="seller")
    client, calls = client_with_pages(monkeypatch, *[page([raw])] * 4)
    results = [client.search(detail_level=level) for level in ("minimal", "standard", "full")]
    results.append(client.search(fields=["id", "description", "price"]))
    minimal, standard, full, explicit = [r["items"][0] for r in results]
    assert set(minimal) == set(MINIMAL) and set(standard) == set(STANDARD) and set(full) == set(FULL)
    assert minimal == {k: full[k] for k in MINIMAL}
    assert standard == {k: full[k] for k in STANDARD}
    assert explicit == {k: full[k] for k in ("id", "description", "price")}
    assert all(r["items"][0]["description"] == "d" * 800 for r in results)
    assert all(r["count"] == 1 and r["pages_scanned"] == 1 for r in results)
    assert len(calls) == 4
    assert full["created_at"] == 1700000000000
    assert full["modified_at"] == 1700000010000
    assert full["price"] == 12.5 and full["currency"] == "EUR"
    assert full["shippable"] is False and full["shipping"] == raw["shipping"]
    assert full["category_id"] == 24200 and full["category_name"] == "Electronics"
    assert full["latitude"] == 0 and full["longitude"] == 0
    assert full["is_refurbished"] is False and full["has_warranty"] is True
    assert full["url"].endswith("/item/laptop-123456789")
    sizes = [len(json.dumps(r, separators=(",", ":"), ensure_ascii=False).encode()) for r in results]
    assert sizes[3] < sizes[0] < sizes[1] < sizes[2]


def test_unknown_values_are_null():
    row = normalize_search_item(listing(), (0, 0))
    for key in ("price", "currency", "latitude", "longitude", "reserved", "sold", "shippable",
                "distance_km", "condition", "brand", "created_at", "modified_at", "url"):
        assert row[key] is None
    assert normalize_search_item(listing(price={"amount": 0}), None)["price"] == 0


@pytest.mark.parametrize("item,user", list(product([True, False, None], repeat=2)))
def test_shipping_truth_table(item, user):
    raw = listing(shipping={"item_is_shippable": item, "user_allows_shipping": user})
    expected = False if item is False or user is False else True if item is user is True else None
    assert normalize_search_item(raw, None)["shippable"] is expected


@pytest.mark.parametrize("body", [
    {}, {"categories": None}, {"categories": {}}, {"categories": [None]},
    {"categories": [{"id": True}]}, {"categories": [{"id": 24200, "subcategories": {}}]},
    {"categories": [{"id": 24200, "subcategories": [None]}]},
])
def test_malformed_category_catalogue_is_controlled(monkeypatch, body):
    client = Wallapop()
    calls = []
    def request(method, path, **kwargs):
        calls.append(path)
        assert path == "/categories"
        return Response(200, body, True, False)
    monkeypatch.setattr(client, "_request", request)
    with pytest.raises(ApiError, match="categories response"):
        client.search(category_id=24200)
    assert calls == ["/categories"]
    assert client._search_category_cache is None


def test_category_http_error_does_not_expose_raw_payload(monkeypatch):
    client = Wallapop()
    def request(method, path, **kwargs):
        assert path == "/categories"
        return Response(503, {"message": "temporarily unavailable",
                              "credential": "synthetic-secret-should-not-leak"}, False, False)
    monkeypatch.setattr(client, "_request", request)
    with pytest.raises(ApiError, match="503.*temporarily unavailable") as exc:
        client.search(category_id=24200)
    assert "synthetic-secret" not in str(exc.value)
    assert client._search_category_cache is None
    monkeypatch.setattr(client, "_request", lambda *a, **k: Response(
        503, {"credential": "synthetic-secret-should-not-leak"}, False, False))
    with pytest.raises(ApiError, match=r"^categories failed \(503\)$"):
        client.search(category_id=24200)


@pytest.mark.parametrize("format_flag", [None, "--json", "--csv"])
def test_cli_search_keeps_reserved_and_sold_in_all_formats(monkeypatch, capsys, format_flag):
    import csv
    import io
    from wallapop_mcp.cli import commands
    from wallapop_mcp.cli.main import main

    records = [
        listing("active", flags={"reserved": False, "sold": False}),
        listing("reserved", flags={"reserved": True, "sold": False}),
        listing("sold", flags={"reserved": False, "sold": True}),
    ]
    client, calls = client_with_pages(monkeypatch, page(records))
    monkeypatch.setattr(commands, "Wallapop", lambda: client)
    assert main(["search", "laptop"] + ([format_flag] if format_flag else [])) == 0
    out = capsys.readouterr().out
    if format_flag == "--json":
        result = json.loads(out)
        assert result["count"] == 3
        assert [row["id"] for row in result["items"]] == ["active", "reserved", "sold"]
    elif format_flag == "--csv":
        assert [row["id"] for row in csv.DictReader(io.StringIO(out))] == ["active", "reserved", "sold"]
    else:
        assert "3 listings" in out
        assert all(id in out for id in ("active", "reserved", "sold"))
    assert len(calls) == 1


def test_cli_deal_consumers_still_exclude_reserved_and_sold(monkeypatch):
    from wallapop_mcp.cli.commands import fetch_items
    from wallapop_mcp.cli.main import build_parser

    client, _ = client_with_pages(monkeypatch, page([
        listing("active", flags={"reserved": False, "sold": False}),
        listing("reserved", flags={"reserved": True}),
        listing("sold", flags={"sold": True}),
    ]))
    args = build_parser().parse_args(["deals", "laptop"])
    assert [item.id for item in fetch_items(client, args, "laptop")] == ["active"]


@pytest.mark.parametrize("radius, upstream", [(200, 200), (200.0, 200), (200.1, 201), (0.2, 1)])
def test_radius_integer_upstream_exact_local(monkeypatch, radius, upstream):
    import math

    def at_distance(id, km):
        return listing(id, location={"latitude": math.degrees(km / 6371.0088),
                                     "longitude": 0.0})

    client, calls = client_with_pages(monkeypatch, page([
        at_distance("inside", radius - 0.05),
        at_distance("outside", radius + 0.05),
    ], "next"), page([]))
    result = client.search(latitude=0.0, longitude=0.0, max_distance_km=radius, pages=2)
    assert len(calls) == 2
    for _, _, params in calls:
        assert type(params["distance_in_km"]) is int
        assert params["distance_in_km"] == upstream
    assert [row["id"] for row in result["items"]] == ["inside"]
    assert result["diagnostics"]["outside_radius_removed"] == 1
