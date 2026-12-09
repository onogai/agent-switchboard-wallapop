"""Offline REST fixture, mounted ONLY by the Docker integration test."""
import time
from pathlib import Path
from wallapop_mcp import client as client_mod
from wallapop_mcp.http import ApiError
from wallapop_mcp.client import Wallapop
from wallapop_mcp.http import Response


def request(self, method, path, params=None, **kwargs):
    assert method == "GET" and path == "/search/section"
    assert "time_filter" not in params
    if params["keywords"] != "foreground":
        assert params["order_by"] == "newest"
    if params["keywords"] == "fatal":
        raise RuntimeError("injected scanner failure")
    # Deliberately slow first page to exercise shutdown during network work.
    if params["keywords"] in {"slow", "foreground"}:
        time.sleep(4)
    if params["keywords"] == "blocked":
        marker = Path("/data/blocked-request")
        if not marker.exists():
            marker.touch()
            time.sleep(30)
    if params.get("next_page") is None:
        return Response(200, {"data": {"items": []}, "meta": {"next_page": "p2"}}, True, False)
    assert params["next_page"] == "p2"
    return Response(200, {"data": {"items": [
        {"id": "changed-item" if params["keywords"] == "changed" else "test-item", "title": "Fixture", "price": {"amount": 100, "currency": "EUR"}}
    ]}, "meta": {"next_page": None}}, True, False)


Wallapop._request = request


# Any bootstrap refresh would fail before the server starts. An account tool
# may attempt it later; it must not affect the anonymous scanner.
def fail_refresh(*args, **kwargs):
    Path("/data/refresh-attempted").touch()
    raise ApiError("injected account refresh failure")


client_mod.http_request = fail_refresh
