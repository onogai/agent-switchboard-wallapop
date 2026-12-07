# Ordinary search API

The ordinary search order `modified` is accepted upstream (MCP and CLI `--order modified`), but is not a strict modified_at order or a reliable incremental change cursor.

Applies to Python `Wallapop.search` and MCP `item_search` only. Native saved searches, monitoring and account operations are unchanged.

## Input and pagination

All arguments are optional. Defaults: keywords empty, order_by most_relevance, pages 1, ship_only false, detail_level standard. Pages must be integer 1–100. The client also accepts a nonnegative delay between pages.

- keywords: native expression (no custom parsing or OR).
- category_id: known root ID; subcategory_ids: nonempty array of nested IDs under one root. The root is inferred if omitted. Nested category_id is rejected. Category catalogue is cached per client for 3600 seconds.
- latitude, longitude: finite pair in geographic ranges; default upstream center Spain (40, -3.5). max_distance_km: finite positive, requires explicit coordinates, sent upstream and verified locally using great-circle distance. Unknown/outside locations are excluded. Distance is null without an explicit center.
- min_price, max_price: finite nonnegative numbers, min <= max.
- conditions: nonempty array of un_opened, in_box, new, as_good_as_new, good, fair, has_given_it_all.
- ship_only: boolean; false omits the upstream filter.
- order_by: most_relevance, newest, price_low_to_high, price_high_to_low, closest.
- time_filter: today only; includes older modified listings, exact time window unverified.
- next_cursor: opaque nonempty string, copied from the preceding response. Reuse identical search filters; projection may change.

Example MCP input:

```json
{"subcategory_ids":[24116,10310],"latitude":36.7,"longitude":-4.4,"max_distance_km":200,"conditions":["new","good"],"pages":2,"detail_level":"minimal"}
```

Response: `{"ok":true,"items":[],"count":0,"pages_scanned":1,"has_more":true,"next_cursor":"opaque","diagnostics":{"duplicates_removed":0,"outside_radius_removed":0,"unknown_location_removed":0}}`.

Every page including empty pages consumes budget. Stop only when cursor is absent or budget is exhausted. No item-count cap. Deduplication is per invocation. Errors (HTTP, transport, malformed items, invalid/repeated cursors) fail the call, including after successful pages; no partial success is returned. The client does not store cursor sessions. Categories cost one request on cache miss; each logical search page costs one request without bootstrap/legacy fallback. HTTP retries may cause extra attempts.

## Projection allowlist

- minimal: id, title, description, price, currency, distance_km, category_id, reserved, sold.
- standard: minimal plus url, city, category_name, created_at, modified_at, shippable, condition, brand, is_refurbished, has_warranty.
- full: standard plus latitude, longitude, images, user_id, user_name, is_top_profile, taxonomy, shipping, bump, discount, favorited, is_favoriteable.

`fields` replaces the preset; provide a nonempty array of distinct allowlisted names. Unknown fields fail before network requests. Pagination metadata is unchanged. All presets retain complete descriptions, use numeric price and timestamps in Unix milliseconds, null for unknowns, and require no detail HTTP requests. Category ID refers to the upstream category_id (taxonomy leaf if absent). URLs are included only when a public numeric-suffix listing slug or valid share URL exists. Shipping availability is true only when both upstream flags are true, false when either is false, otherwise null.

## Migration

| Old | New |
|---|---|
| Bare listing array | result.items and pagination metadata |
| detail=true/false | detail_level=full/minimal or standard (default) |
| Scalar subcategory_ids | subcategory_ids array |
| condition | conditions array |
| shippable | ship_only |
| limit | Explicit pages, no item limit |

Python library search now returns a SearchResult mapping, not list[Item].
CLI search --json returns the structured response; --subcat supports CSV, --condition CSV remains supported. --next-cursor, --time-filter today and --max-distance-km are available on ordinary CLI search. Category-only CLI search is supported. All ordinary CLI output formats include reserved and sold listings, matching MCP; deals/watch still exclude them and adapt normalized rows to existing Item helpers. Without an explicit CLI location, the existing Spain center applies, including for radius searches. MCP and direct Python radius searches require coordinates. No new monitoring functionality.

## Verification

Run the offline suite with `python -m pytest -q`. Run the optional bounded, read-only public API acceptance and byte measurements using `python scripts/check_search_live.py`. No account credentials are needed. Do not treat offline fixtures as proof of live API behavior. The measured compact JSON sizes satisfy A8. The MCP SDK may emit both text and structured representations; effective LLM context duplication has not been measured. Following owner review of PR #5, this remaining R12 verification is accepted as non-blocking and deferred to the Switchboard integration layer; no duplication has been demonstrated and no Core change is included. No tokenizer runtime dependency is introduced. Upstream geographic and today behavior is documented in the change request.
