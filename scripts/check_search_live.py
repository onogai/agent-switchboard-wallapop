"""Bounded public API acceptance + same-record projection sizes (A7/A8)."""
import json
import logging
import time

from wallapop_mcp import Wallapop
from wallapop_mcp.search import project, projection


def main():
    logging.basicConfig(level=logging.DEBUG)
    client = Wallapop()
    center = dict(latitude=36.7, longitude=-4.4, max_distance_km=200)
    laptops = dict(subcategory_ids=[24116, 10310], order_by="newest", **center)
    cases = [
        ("keyword", dict(keywords="ASUS TUF")),
        ("category-only", dict(category_id=24200)),
        ("combined + radius", laptops),
        ("multiple conditions", dict(**laptops, conditions=["new", "good"])),
        ("shipping", dict(**laptops, ship_only=True)),
        ("today", dict(**laptops, time_filter="today")),
    ]
    baseline = None
    for name, kwargs in cases:
        started = time.monotonic()
        result = client.search(**kwargs, detail_level="full")
        assert result["ok"] and result["count"] == len(result["items"])
        assert result["pages_scanned"] == 1
        if "max_distance_km" in kwargs:
            assert all(row["distance_km"] is not None and row["distance_km"] <= 200 for row in result["items"])
        print(name, "count=", result["count"], "more=", result["has_more"],
              "elapsed=", round(time.monotonic()-started, 2), "diagnostics=", result["diagnostics"])
        if name == "combined + radius":
            baseline = result
    assert baseline and baseline["has_more"], "Need a continuation to verify pagination"
    continued = client.search(**laptops, next_cursor=baseline["next_cursor"], pages=2, fields=["id"])
    assert continued["pages_scanned"] in (1, 2)
    print("continuation", continued["count"], continued["pages_scanned"], continued["has_more"])
    assert baseline["items"], "Need nonempty normalized set for measurements"
    for label, fields in [
        ("minimal", projection("minimal", None)), ("standard", projection("standard", None)),
        ("full", projection("full", None)), ("selection", projection("standard", ["id", "title", "price", "description", "distance_km"])),
        ("ids", projection("standard", ["id"])),
    ]:
        result = dict(baseline, items=[project(row, fields) for row in baseline["items"]])
        print(label, "bytes=", len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))


if __name__ == "__main__":
    main()
