"""Read-only W3 workload acceptance using the 14 current laptop query criteria.

Runs a complete union in a disposable local database; no task, account or
marketplace mutations. Prints aggregate measurements only.
"""
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
import resource
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from unittest.mock import patch

from wallapop_mcp import http, tracked_searches as tracked, tracked_snapshots as snapshots
from wallapop_mcp.client import Wallapop
from wallapop_mcp.monitor import _canonical

KEYWORDS = (
    "portátil gaming", "ASUS TUF", "ASUS ROG", "Lenovo Legion", "Lenovo LOQ",
    "HP Omen", "HP Victus", "Acer Nitro", "MSI portátil", "RTX 4060 portátil",
    "RTX 4070 portátil", "RTX 5050 portátil", "RTX 5060 portátil", "RTX 3060 portátil",
)
QUERIES = [
    dict(keywords=keyword, latitude=36.7213, longitude=-4.4214,
         min_price=150, max_price=800, max_distance_km=200)
    for keyword in KEYWORDS
]


def emit(**row):
    print(json.dumps(row, ensure_ascii=False, sort_keys=True), flush=True)


class MeasuredClient(Wallapop):
    def __init__(self, counters):
        super().__init__()
        self.counters = counters
        self.measurements = []

    def _search_pages(self, params, **kwargs):
        start = time.monotonic()
        before = self.counters.copy()
        pages = raw = 0
        complete = False
        try:
            for items, cursor in super()._search_pages(params, **kwargs):
                pages += 1
                raw += len(items)
                yield items, cursor
                if cursor is None:
                    complete = True
        finally:
            row = dict(query_position=len(self.measurements), keyword=params["keywords"],
                       pages=pages, raw_observations=raw, complete=complete,
                       seconds=round(time.monotonic() - start, 2),
                       http_attempts=dict(self.counters - before))
            self.measurements.append(row)
            emit(phase="query_transport", **row)


async def modified_mcp(state):
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport
    transport = StdioTransport(command="wallapop-mcp", args=["--session", str(state)])
    async with Client(transport) as client:
        result = await client.call_tool("item_search", {"keywords": "ASUS TUF", "order_by": "modified",
                                                       "pages": 1, "fields": ["id"]})
        assert not result.is_error
        data = result.structured_content or json.loads(result.content[0].text)
        assert data["ok"] and data["pages_scanned"] == 1
        emit(phase="modified_mcp", count=data["count"], ok=True)


def modified_cli():
    process = subprocess.run(["wallapop", "search", "ASUS TUF", "--order", "modified",
                              "--pages", "1", "--json"], capture_output=True, text=True, timeout=100)
    if process.returncode:
        raise RuntimeError("modified CLI search failed")
    data = json.loads(process.stdout)
    assert data["ok"] and data["pages_scanned"] == 1
    emit(phase="modified_cli", count=data["count"], ok=True)


def main():
    http.RATE_PACE = 2.0
    counters = Counter()
    original = urllib.request.urlopen

    def measured(*args, **kwargs):
        try:
            response = original(*args, **kwargs)
        except urllib.error.HTTPError as error:
            counters[str(error.code)] += 1
            raise
        except OSError:
            counters["transport_error"] += 1
            raise
        counters[str(response.getcode())] += 1
        return response

    with tempfile.TemporaryDirectory() as root:
        path = Path(root) / "tracked-searches.sqlite3"
        definition = tracked.create_search(path, "Laptop acceptance", QUERIES)
        claim = tracked.claim_due(path)
        assert claim["search_id"] == definition["id"]
        started = time.monotonic()
        client = MeasuredClient(counters)
        try:
            with patch.object(urllib.request, "urlopen", measured):
                observation = snapshots.collect(client, claim["queries"])
        except (http.ApiError, ValueError):
            emit(phase="failed", http_attempts=dict(counters), complete=False)
            raise SystemExit("complete live scan failed; no snapshot published") from None
        result = snapshots.publish(path, claim["search_id"], claim["scan_id"], claim["queries"], observation)
        assert result and len(result["diagnostics"]) == 14
        for query in result["diagnostics"]:
            emit(phase="query_result", **query)
        size = len(_canonical(observation["items"]).encode("utf-8"))
        total_unique_per_query = sum(q["unique_items"] for q in result["diagnostics"])
        emit(phase="union", queries=14, unique_items=result["unique_items"],
             cross_query_duplicates=total_unique_per_query-result["unique_items"],
             within_query_duplicates=sum(q["duplicates"] for q in result["diagnostics"]),
             pages=sum(q["pages"] for q in result["diagnostics"]),
             price_conflicts=result["price_conflicts"], seconds=round(time.monotonic()-started, 2),
             http_attempts=dict(counters), pace_seconds=http.RATE_PACE,
             snapshot_payload_bytes=size, database_bytes=path.stat().st_size,
             payload_30d_4_per_day_bytes=size*120,
             peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        # Keep the independent public MCP and CLI checks anonymous.
        asyncio.run(modified_mcp(Path(root)))
        modified_cli()


if __name__ == "__main__":
    main()
