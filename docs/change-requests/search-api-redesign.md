# Change Request: Wallapop Search API Redesign

**Repository:** `onogai/agent-switchboard-wallapop`
**Proposed branch:** `refactor/search-api`
**Revision:** 1
**Scope:** Search subsystem only

## 1. Objective

Redesign the Wallapop search subsystem to provide an efficient, predictable and reusable search client based on the experimentally validated REST API contract.

The implementation must support both interactive MCP usage and future deterministic monitoring workflows, while minimizing HTTP requests and unnecessary LLM context consumption.

Prefer simplification of the existing implementation over additional abstraction layers.

## 2. Scope

### In scope

- REST search client.
- `item_search` MCP contract.
- Search parameters and validation.
- Cursor-based pagination.
- Category resolution and caching.
- Search result normalization and projection.
- Search-related documentation and tests.
- Compatibility of existing internal search consumers, including CLI.

### Out of scope

- Native Wallapop saved searches.
- Local tracked searches.
- Snapshots and checkpoints.
- Polling and scheduling.
- Webhooks and subscriptions.
- Tasks addon.
- Account management, messaging, offers and listing management.
- Changes to the existing authentication mechanism.

Do not introduce a monitoring framework or implement future monitoring functionality as part of this CR.

## 3. Experimentally validated REST behavior

The following findings were obtained through live read-only REST requests from the deployed Wallapop container.

| Feature | Validated behavior |
|---|---|
| Search endpoint | `GET /api/v3/search/section` |
| Bootstrap | Not required in tested search scenarios |
| Search ID | Not required for tested cursor pagination |
| Geography | `distance_in_km` applies server-side radius filtering |
| Multiple subcategories | CSV, e.g. `24116,10310` |
| Multiple conditions | CSV, e.g. `new,good` |
| Empty keywords | Supported |
| Time filter | `time_filter=today` accepted |
| Shipping | `is_shippable=true` filters results; false behaves like omission |
| Pagination | `next_page` cursor |
| Page size | Up to 40 observed items; `page_size` and `limit` did not alter tested results |
| Authentication | Not required for ordinary search |

A combined laptop search using two subcategories, a 200 km radius, `newest` sorting and no time filter returned 3,074 unique listings across 100 pages without duplicate IDs or repeated cursors. More pages remained available.

A time-filtered search returned 99 unique listings across three pages, with matching counts and matching initial IDs per page both with and without bootstrap.

### Known limitations of upstream behavior

- Geographic filtering is not exact. One listing approximately 1,784 km away was returned by a search restricted to 200 km.
- Pages can contain fewer than 40 items or be empty while still providing a continuation cursor.
- `time_filter=today` includes older listings that were recently modified. Its exact time window remains unverified.
- Search results do not consistently expose condition or brand attributes.
- Keyword OR expressions tested using `OR`, `|` and CSV did not work.
- Quoted phrases and negative keywords produced meaningful results, but their complete semantics remain unverified.

Do not document unverified behavior as a guaranteed API contract.

## 4. Functional requirements

### R1. Unified search implementation

Use `/search/section` directly for ordinary searches.

Remove from the ordinary search execution path:

- Mandatory `/search/components` bootstrap.
- Automatic `/general/search` legacy fallback.
- Duplicated ordinary search pagination logic.
- Hidden pagination termination conditions.

Before removing existing internal methods, inspect their consumers. Preserve unrelated native saved-search functionality.

The MCP layer, CLI and future monitoring consumers should be able to reuse the same ordinary search implementation.

Do not introduce new services or external dependencies.

### R2. Search input contract

Redesign `item_search` around the following parameters:

| Parameter | Type | Semantics |
|---|---|---|
| `keywords` | string, optional | Native Wallapop keyword expression |
| `category_id` | integer, optional | Top-level category |
| `subcategory_ids` | integer array, optional | Multiple subcategories |
| `latitude` | number, optional | Search center latitude |
| `longitude` | number, optional | Search center longitude |
| `max_distance_km` | number, optional | Maximum straight-line distance |
| `min_price` | number, optional | Minimum listing price |
| `max_price` | number, optional | Maximum listing price |
| `conditions` | string array, optional | Accepted Wallapop condition values |
| `ship_only` | boolean, default false | Restrict results to listings available for shipping |
| `order_by` | enum, optional | Supported native ordering |
| `time_filter` | enum, optional | Initially supports `today` |
| `pages` | positive integer | Explicit upstream page budget |
| `next_cursor` | string, optional | Continue a previous search |
| `detail_level` | enum | `minimal`, `standard`, `full` |
| `fields` | string array, optional | Explicit result field projection |

Default `detail_level`: `standard`.

Default page budget: one page.

The implementation may impose an explicit, documented maximum page budget. Do not silently clamp invalid values.

Support category-only searches without keywords.

Validate:

- Coordinate pairs and geographic ranges.
- Positive, finite radius.
- Non-negative, finite prices.
- Minimum price not exceeding maximum price.
- Category and subcategory compatibility.
- Condition values.
- Pagination arguments.
- Projection fields.

Do not implement custom keyword parsing, synthetic OR expressions or client-side keyword search.

### R3. REST parameter mapping

Map MCP parameters to the verified upstream contract.

| MCP parameter | REST parameter |
|---|---|
| `max_distance_km` | `distance_in_km` |
| `subcategory_ids` | `subcategory_ids`, CSV |
| `conditions` | `condition`, CSV |
| `min_price` | `min_sale_price` |
| `max_price` | `max_sale_price` |
| `ship_only=true` | `is_shippable=true` |
| `ship_only=false` | Omit shipping filter |
| `next_cursor` | `next_page` |
| `time_filter` | `time_filter` |

Use the validated search context parameters:

- `source=deep_link`
- `filters_source=search_box`
- `section_type=organic_search_results`

Preserve existing documented geographic defaults when no explicit coordinates are provided.

Do not forward speculative or unsupported parameters.

### R4. Geographic correctness

Apply both:

1. Upstream radius filtering through `distance_in_km`.
2. Local great-circle distance verification against the explicit search center.

When a radius is specified:

- Exclude listings outside the requested radius.
- Exclude listings whose location cannot be verified.
- Report exclusion counts in search diagnostics.

Return `distance_km` whenever it can be calculated reliably.

Do not silently substitute missing coordinates with `(0, 0)` in the search result.

### R5. Explicit cursor-based pagination

Replace the existing bare array response with a structured search result.

Example response shape:

```json
{
  "ok": true,
  "items": [],
  "count": 0,
  "pages_scanned": 1,
  "has_more": true,
  "next_cursor": "opaque-upstream-cursor",
  "diagnostics": {
    "duplicates_removed": 0,
    "outside_radius_removed": 0,
    "unknown_location_removed": 0
  }
}
```

Requirements:

- `count` equals the number of returned items.
- `pages_scanned` counts upstream result pages, including empty pages.
- Preserve the upstream continuation cursor.
- An empty or short page does not imply completion.
- Continue until the requested page budget is exhausted or the upstream cursor is absent.
- Detect repeated and invalid cursors.
- Deduplicate listings by their stable internal ID within each invocation.
- Do not silently truncate results by item count.
- A search failure must not be represented as a successful empty result.
- Do not silently present partial results as a complete search.

Document that continuation requests must reuse the same search filters. Projection settings may change without changing search semantics.

Do not implement server-side search sessions or persistent cursor storage.

### R6. Category resolution and caching

Cache the upstream category tree locally within the search client or process.

Avoid fetching the full category tree for every search.

When only subcategories are provided, resolve their common top-level category automatically.

Validate that all requested subcategories belong to the selected root category.

Do not silently broaden a search when a nested category ID is supplied as a top-level category.

Keep cache refresh and invalidation simple. An in-memory cache with a documented TTL is sufficient.

Category fetching must not be required for every continuation page.

### R7. Time filtering

Expose the verified `time_filter=today` parameter.

Preserve both `created_at` and `modified_at` in normalized search records.

Do not interpret `today` locally as an exact 24-hour filter.

Do not introduce unsupported time-filter values or implement incremental polling in this CR.

### R8. Search response normalization

Introduce a consistent search-result representation.

Use:

- Stable, descriptive `snake_case` attribute names.
- Separate category identifiers and category names.
- Consistent types across all detail levels.
- Numeric prices, with `null` for unknown prices.
- `null` for unknown currency, coordinates and other unavailable values.
- Consistent timestamp representation, preferably Unix milliseconds.
- Full descriptions without artificial truncation.
- Stable internal item IDs.
- Valid public listing URLs when available.

Preserve the following upstream fields where available:

- `created_at`
- `modified_at`
- `is_refurbished`
- `has_warranty`
- `discount`
- `bump`
- `taxonomy`
- `shipping`

Do not infer unavailable condition, brand, sold status or other metadata.

Search result normalization must not require additional per-item HTTP requests.

The implementation may use a search-specific normalized representation to avoid breaking unrelated consumers of the existing `Item` model.

### R9. Shipping normalization

Correct the existing shipping normalization.

The following combination must not be reported as available shipping:

```json
{
  "item_is_shippable": true,
  "user_allows_shipping": false
}
```

Derive shipping availability from both flags:

- Both true: available.
- Either explicitly false: unavailable.
- Insufficient information: unknown.

Preserve the original shipping metadata in the full projection.

Do not confuse delivery availability with the seller's general shipping preferences.

### R10. Result detail levels

Replace the existing boolean `detail` parameter with three explicit projection presets.

All presets operate on the same normalized result representation. They must not cause additional HTTP requests.

| Field | minimal | standard | full |
|---|---|---|---|
| `id` | Yes | Yes | Yes |
| `title` | Yes | Yes | Yes |
| `description` | Yes | Yes | Yes |
| `price` | Yes | Yes | Yes |
| `currency` | Yes | Yes | Yes |
| `distance_km` | Yes | Yes | Yes |
| `category_id` | Yes | Yes | Yes |
| `reserved` | Yes | Yes | Yes |
| `sold` | Yes | Yes | Yes |
| `url` | No | Yes | Yes |
| `city` | No | Yes | Yes |
| `category_name` | No | Yes | Yes |
| `created_at` | No | Yes | Yes |
| `modified_at` | No | Yes | Yes |
| `shippable` | No | Yes | Yes |
| `condition` | No | Yes | Yes |
| `brand` | No | Yes | Yes |
| `is_refurbished` | No | Yes | Yes |
| `has_warranty` | No | Yes | Yes |
| Coordinates | No | No | Yes |
| Images | No | No | Yes |
| Available seller metadata | No | No | Yes |
| Full taxonomy | No | No | Yes |
| Original shipping metadata | No | No | Yes |
| Bump/discount metadata | No | No | Yes |

`minimal` must contain sufficient information for meaningful LLM candidate selection.

`standard` must contain sufficient information for ordinary user-facing search recommendations.

`full` must expose the supported normalized search metadata available from the search response, without fetching individual listing details.

The description must remain complete in all three presets.

### R11. Explicit field projection

Support an optional `fields` parameter.

Example:

```json
{
  "keywords": "ASUS TUF",
  "fields": [
    "id",
    "title",
    "price",
    "description",
    "distance_km"
  ]
}
```

When specified, `fields` replaces the selected detail-level projection.

Requirements:

- Use a documented allowlist of normalized field names.
- Reject unknown field names.
- Return only requested listing fields.
- Keep response-level pagination metadata unchanged.
- Allow deterministic consumers to request only IDs, prices or timestamps.
- Use one shared projection implementation for presets and explicit fields.

Do not implement an arbitrary nested query language, aliases or custom expressions.

### R12. LLM context efficiency

Optimize the amount of data delivered to the model without sacrificing meaningful listing information.

- Do not abbreviate attribute names.
- Do not truncate listing descriptions.
- Serialize JSON compactly.
- Avoid redundant metadata.
- Avoid empty placeholder strings and misleading default values.
- Do not introduce column-oriented or positional record formats.
- Verify that search results are not duplicated in the effective LLM context through simultaneous textual and structured MCP representations.

Use the existing MCP framework and Switchboard conventions. Any unavoidable protocol-level duplication must be documented rather than addressed through unrelated Core changes.

### R13. Response validation and error handling

Inspect and validate the actual REST response structure.

Do not rely exclusively on recursive extraction of the first matching `items` array.

Distinguish:

- A valid empty page.
- A missing or malformed items array.
- An invalid listing record.
- An invalid or repeated cursor.
- An upstream HTTP error.
- A transport failure.

Preserve actionable upstream error information without exposing credentials.

Continue using the existing HTTP transport, request pacing and retry behavior.

Do not increase request concurrency as part of this CR.

### R14. Diagnostics

Expose lightweight search diagnostics, including:

- Pages scanned.
- Unique listings returned.
- Duplicate listings removed.
- Listings excluded by local geographic validation.
- Listings excluded due to unknown location.

Record HTTP request counts and elapsed time through existing logging or activity mechanisms where practical.

Diagnostics must distinguish actual HTTP requests from logical search pages when retries occur.

Do not attach raw upstream payloads to normal MCP responses.

## 5. Compatibility and migration

This CR intentionally changes the public `item_search` contract.

Review and update:

- Existing internal search callers.
- CLI search and deal-related consumers.
- Search-related tests and fixtures.
- MCP tool documentation.
- README examples.
- Public search contracts and type definitions.

Avoid maintaining two permanent public search contracts solely for backward compatibility.

Document the migration from:

- Bare array responses to structured responses.
- `detail` to `detail_level`.
- Scalar subcategory to subcategory array.
- `condition` to `conditions`.
- `shippable` to `ship_only`.

Do not migrate existing production Tasks or modify native saved searches.

The implementation must not introduce unintended behavioral changes outside the search subsystem.

## 6. Acceptance criteria

### A1. REST efficiency

A normal first-page search with a warm category cache requires one logical search HTTP request.

Each continuation page requires one logical search HTTP request.

No bootstrap or legacy fallback requests are performed.

### A2. Geographic correctness

A search restricted to 200 km returns no listings beyond the locally verified radius.

Missing coordinates are handled explicitly.

### A3. Category-only and combined searches

A search without keywords succeeds.

Multiple subcategories are correctly serialized as CSV and return results from the intended categories.

### A4. Pagination

Verify:

- Multi-page continuation.
- Empty pages with valid continuation cursors.
- Short pages with continuation cursors.
- Explicit page-budget exhaustion.
- Natural pagination completion.
- Repeated cursor detection.
- Duplicate item handling.
- Malformed upstream responses.

No hidden pagination or item-count truncation remains.

### A5. Projection

Using the same normalized input:

- All three presets return the documented fields.
- Field values and types remain consistent across presets.
- All presets retain complete descriptions.
- Explicit `fields` returns precisely the selected listing fields.
- Unknown fields are rejected.
- Projection does not perform additional network requests.

### A6. Data correctness

Verify unknown price, currency, coordinates and status values.

Verify both creation and modification timestamps.

Verify shipping flag combinations, including unavailable and unknown shipping.

Descriptions exceeding 500 characters remain intact.

### A7. Live integration tests

Perform representative read-only tests against the live Wallapop API:

1. Keyword-based search.
2. Category-only search.
3. Combined laptop subcategories `24116,10310`.
4. Server-side and local 200 km radius filtering.
5. Multiple condition filters.
6. `ship_only=true`.
7. `time_filter=today`.
8. Multi-page continuation without bootstrap.
9. Comparison of all three detail levels and explicit field projection.

Use bounded page budgets and existing request pacing.

Do not require production credentials for public search tests.

### A8. Context efficiency measurement

For an identical set of normalized listings, measure:

- Serialized response size for `minimal`.
- Serialized response size for `standard`.
- Serialized response size for `full`.
- Serialized response size for representative explicit field projections.

Use the same listing set for all measurements.

Where an appropriate tokenizer is available, also report estimated token counts and identify the tokenizer used.

Do not introduce a runtime tokenizer dependency.

### A9. Regression coverage

Existing unrelated functionality must remain operational.

Run the repository's existing test suite and add focused search regression tests.

Report any intentional compatibility breaks and any acceptance criteria that could not be verified.

## 7. Implementation principles

- One ordinary search implementation.
- One pagination implementation for ordinary search.
- One normalized search-result representation.
- One projection mechanism.
- Explicit limits instead of hidden limits.
- Native REST filtering wherever verified.
- Local verification where upstream behavior is unreliable.
- No speculative features.
- No new infrastructure.
- No monitoring functionality in this CR.

## 8. Expected delivery

Provide a reviewable implementation branch with:

- Search client redesign.
- Updated MCP contract.
- Automated tests.
- Updated documentation.
- Compatibility and migration notes.
- Live integration test results.
- HTTP request efficiency measurements.
- Result projection size measurements.
- Summary of remaining upstream uncertainties.

Do not deploy to production before independent review and acceptance.
