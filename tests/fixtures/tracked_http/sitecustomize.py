"""Offline REST fixture, mounted ONLY by the Docker integration test."""
import time
from wallapop_mcp.client import Wallapop
from wallapop_mcp.http import Response


def request(self, method, path, params=None, **kwargs):
    assert method == "GET" and path == "/search/section"
    assert params["order_by"] == "newest" and "time_filter" not in params
    # Deliberately slow first page to exercise shutdown during network work.
    if params["keywords"] == "slow":
        time.sleep(4)
    if params.get("next_page") is None:
        return Response(200, {"data": {"items": []}, "meta": {"next_page": "p2"}}, True, False)
    assert params["next_page"] == "p2"
    return Response(200, {"data": {"items": [
        {"id": "changed-item" if params["keywords"] == "changed" else "test-item", "title": "Fixture", "price": {"amount": 100, "currency": "EUR"}}
    ]}, "meta": {"next_page": None}}, True, False)


Wallapop._request = request
