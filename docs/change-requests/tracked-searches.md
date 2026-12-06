# Change Request — Local Tracked Searches & Autonomous Snapshot Scanner

**Repository:** `onogai/agent-switchboard-wallapop`  
**Proposed branch:** `feat/tracked-searches`  
**Revision:** 1  
**Baseline:** `82fa53d088b757668860495171d310dc8cba4a10`  
**Status:** Architecture agreed; implementation details and acceptance criteria for review  
**Stages:** W2 (local definitions), W3 (scanner/snapshots), W4 (webhook subscriptions)

## 1. Objective and scope

Move deterministic marketplace monitoring out of Tasks/LLM workflows into the Wallapop addon. A tracked search is an addon-owned synthetic search consisting of one or more independent ordinary Wallapop search queries. The addon autonomously scans their complete result sets, deduplicates the union, persists immutable observations and signals relevant changes. A downstream consumer decides whether any deal is interesting.

Reuse the ordinary Search API delivered in W1 (`docs/change-requests/search-api-redesign.md`) and the existing SQLite snapshot/diff/checkpoint design. Prefer small explicit data structures and straightforward control flow over frameworks.

In scope:

- Local tracked-search configuration and management through MCP.
- A singleton autonomous scanner, manual scan requests, complete snapshots, comparison, checkpoints, retention and operational status.
- One optional webhook subscription per tracked search, with change-type filtering.
- Documentation, migrations, tests, and live read-only REST acceptance.
- Add the experimentally accepted `modified` order to ordinary Search API/CLI as a small isolated W1 follow-up. It is not a scanner optimization.

Out of scope: native Wallapop saved-search redesign; changing existing native monitoring contracts; Tasks addon implementation/production migration (W5); deleting temporary tasks/state or legacy native monitoring (W6); seller contact, automated purchases, new UI, Core changes, PostgreSQL, separate broker, durable event queue, incremental scanning or adaptive search strategies.

Do not change production tracked/native searches or scheduled tasks as part of implementation or tests.

## 2. Evidence and agreed design decisions

Live read-only REST experiments on 2026-12-06 (Málaga, radius 200 km, price EUR 150–800):

- `order_by=newest` returned 359 unique listings over 20 pages for `portátil gaming`, with 0 adjacent inversions of `created_at` but 151 of `modified_at`.
- `time_filter=today` returned 13 listings for that query; a nearby unfiltered 10-page scan included 24 listings modified that calendar day, 15 of which were absent from the time-filtered response. It is not a dependable changed-since filter.
- `order_by=modified` returned HTTP 200 and a different ordering; invalid and other tested modification-related order names returned HTTP 400. A 20-page scan returned 454 unique listings and 71 adjacent `modified_at` inversions (some of several days).
- A separate complete `modified` scan returned 504 unique listings over 24 pages (no continuation). First 5 pages contained 16/17 of the preceding 6-hour updates; the last 6-hour match was on page 8. The last 12- and 24-hour matches were on page 23, with long intervening gaps. This is a sample, not a guaranteed upstream ordering contract.
- Empty and short pages can have continuation cursors. Geographic filtering requires the existing exact local radius check. The upstream integer-radius fix must remain intact.

**Decision:** full scans only, without `time_filter` and without early stopping based on age, known IDs or empty/short pages. Do not rely on upstream ordering for detecting changes. The measured complete query above is not a measurement of all 14 production laptop queries; measure their total separately before W5.

Storage: approximately 3,000 listings per tracked search is a working sizing estimate, not a cap. Existing compact JSON snapshots averaged about 636 bytes/listing in a historical 297-item example, suggesting about 229 MB of item payload for 3,000 listings x 4 scans/day x 30 days (excluding overhead and pinned history). SQLite full JSON observations remain appropriate. No normalization into per-item historical rows, compression, delta chain or external database is required.

## 3. Configuration model (W2)

### R1. Tracked search

Persist a local entity with:

| Field | Meaning |
|---|---|
| `id` | Stable, generated opaque ID; never reused |
| `name` | Human-readable name |
| `enabled` | Whether autonomous monitoring runs |
| `interval_seconds` | Full-scan interval, default 21600 (6 hours) |
| `queries` | Non-empty JSON array of ordinary search criteria |
| `created_at`, `updated_at` | UTC timestamps |
| `last_scan_at`, `last_success_at`, `next_scan_at`, `last_error` | Persisted scheduling/operational state (W3) |

Use one table for definitions; no separate query table, independent query scheduling, inheritance, nesting or query DSL. Assign stable local query IDs to allow deterministic memberships and snapshot metadata. Query IDs are scoped to a tracked search; generated IDs are fine for newly added queries.

Each query has its own filters. The result is the union (logical OR) of all query result sets, deduplicated by marketplace item ID. Within a query, use the existing ordinary API semantics. Example:

```json
{
  "name": "Gaming laptops",
  "enabled": true,
  "interval_seconds": 21600,
  "queries": [
    {"keywords": "ASUS TUF", "latitude": 36.7213, "longitude": -4.4214,
     "max_distance_km": 200, "min_price": 150, "max_price": 800},
    {"keywords": "RTX 4060 portátil", "latitude": 36.7213, "longitude": -4.4214,
     "max_distance_km": 200, "min_price": 150, "max_price": 550}
  ]
}
```

These are illustrative criteria, not production configuration.

### R2. Criteria and validation

Reuse W1 search validation and REST mapping for keywords, category/subcategories, coordinates/radius, price range, conditions and shipping. Category-only queries are supported. Validate configuration before storing it; reject unsupported keys and invalid values with safe actionable errors. No live scan is required to validate a structurally valid definition. Do not mutate an existing definition when validation fails.

Scanner-owned options are not stored in query definitions: pagination/cursor, `time_filter`, field projection/detail level, and ordering. Use a fixed supported order (`newest` proposed), follow the cursor to exhaustion, and store the standard normalized fields including full description, creation/modification timestamps, price/currency, URL and relevant status. No arbitrary truncation. An interval must be a positive finite integer; propose minimum 60 seconds to prevent tight loops. Scanner still serializes execution regardless of interval.

### R3. Management tools

Public names (actual registry names must match documentation):

- `wallapop_tracked_search_list` — list definitions and compact scheduling status.
- `wallapop_tracked_search_get` — get full definition and status by ID.
- `wallapop_tracked_search_create` — create a validated definition.
- `wallapop_tracked_search_update` — patch name/enabled/interval/queries; omitted fields unchanged; queries replacement is atomic.
- `wallapop_tracked_search_delete` — remove the tracked search and its local dependent state.
- `wallapop_tracked_search_scan` (W3) — request an immediate scan through the same scheduler, return whether queued/already running; no long MCP scan and no direct parallel worker.

Use existing MCP authorization conventions: read-only annotations for reads, mutation annotations for writes; respect the write-enabled server configuration for configuration mutations, checkpoint movement and manual scan. No marketplace write operations are performed by monitoring.

Local tracked searches do not require a Wallapop login. Persist in a distinct addon-local SQLite database under `WALLAPOP_CONFIG_DIR` (/data in the deployed container); do not attach their existence to a remote account ID or session. Existing native monitoring is account-scoped via `monitor-<account_key>.sqlite3`; keep it intact. Reuse snapshot/diff logic where appropriate rather than duplicating business semantics. Existing native tool names and storage must not silently change.

## 4. Autonomous scanner (W3)

### R4. Lifecycle, singleton and scheduling

One scheduler for the entire deployed addon; at most one tracked scan runs at a time across all searches. It operates independently of MCP requests, remote login and Tasks/Executor. Do not start a scheduler per MCP connection or stdio invocation.

**Existing deployment constraint:** `packaging/http/Dockerfile` runs Supergateway over `wallapop-mcp --allow-writes --session /data`; stdio entry points are not a safe place for singleton ownership. Run one scanner under the existing addon container lifecycle (e.g. a supervised worker alongside the gateway), without a new Compose service, broker or task executor. The implementation brief must describe startup, singleton ownership, shutdown, and what happens if either long-running process exits. Preserve the authenticated HTTP MCP endpoint, port, persistent volume and deployment hardening. Do not require a native-HTTP migration to implement this CR. Stdio/CLI discovery and individual MCP sessions must not create additional scanners.

Scheduling rules:

- Creating an enabled search makes it due immediately. Enabling a previously disabled search makes it due immediately.
- Successful scan: next due time = completion time + configured interval.
- Failed scan: record a safe error, retain previous successful observation, retry after a fixed 15 minutes. No configurable retry policy/exponential backoff; respect existing upstream HTTP throttling.
- Restart: persist due times and resume. An interrupted scan does not publish; if it was due/in progress, retry a single scan, never replay every missed interval.
- Multiple due searches: oldest due time first, stable ID as tie-breaker; manual requests become due immediately and coalesce with a pending/running scan.
- Manual request on disabled search is rejected; enable first. Disabling cancels pending automatic work; any in-flight result must not publish after disable/delete. Re-enabling permits a fresh complete scan.
- Changing interval recalculates next due time from last completion (or now if none); changing query criteria makes enabled search due immediately. Renaming does not trigger a scan.
- Operational status through MCP plus bounded sanitized logs only. No UI, external failure notifications, Core event integration or alerting subsystem.

Persist due times and errors; avoid holding DB write transactions across network calls. Capture the configuration used at scan start; use a simple config version or equivalent transactional check to prevent a stale scan from publishing after query changes, disable or deletion. A name/interval-only change need not discard valid results. Ensure no partial snapshot or misleading success status after process interruption.

### R5. Full scan and merge

Execute all queries sequentially with the ordinary W1 search client. Continue cursor pagination in bounded API batches (W1 currently accepts up to 100 pages per call); continue beyond the per-call limit if there is another cursor. Detect malformed pages, repeated cursors, and incomplete runs. Do not silently publish a page-capped result. Empty/short pages never imply completion. If a protective execution/page budget is introduced, exceeding it fails the whole scan rather than publishing a partial observation.

Apply validated upstream filters and exact local geography. Deduplicate IDs across pages, batches and queries. Record query memberships and per-query counts/pages in metadata. Reuse existing price conflict handling: inconsistent observations of the same ID/currency/price within a scan must not produce an artificial price change; mark ambiguous price explicitly (null + price_conflict or equivalent). Use Decimal/currency-safe comparisons; no conversion or rounding that changes amount.

Publish one complete immutable snapshot after every successful scan, including zero listings or no changes. Insert snapshot, update latest pointer/status and clear prior error atomically. Any failed query, invalid page or stale configuration invalidates the run; retain the previous complete snapshot and record the failure. No transaction across HTTP calls.

Global policies:

| Parameter | Scope | Initial value |
|---|---|---|
| Scan interval | Per tracked search | 21600 s |
| Snapshot retention | Global tracked-monitor config | 30 days |
| Delay between scanner REST search calls | Global tracked-monitor config | 2 s proposed, including query/batch boundaries |
| Concurrent tracked scans | Fixed | 1 |
| Failure delay | Fixed | 15 min |
| Scan mode | Fixed | Complete, no time filter |
| Criteria | Per query | Independently configured |

Expose retention and pacing through documented addon configuration, not each query. The pacing rule covers all tracked scans; preserve existing ordinary interactive client behavior. Do not introduce a distributed cross-process rate limiter without a demonstrated requirement; honor existing upstream throttling/retry handling and avoid burst behavior. Provide clear diagnostics (pages, duration, distinct items, conflicts, failures) without raw listing payloads or credentials.

### R6. Snapshot and checkpoint semantics

Reuse the existing full-JSON immutable snapshot approach, with tracked search ID, capture time, definition/configuration metadata, per-query diagnostics and full normalized items. Compare only snapshots belonging to the same tracked search. Do not use the literal list of query IDs as comparison identity: configuration changes must be comparable.

Expose tracked-scoped snapshot list/latest, get, compare and checkpoint list/get/set/delete via MCP; names may follow existing `saved_search_*` patterns under `tracked_search_*`. Document exact public schemas, pagination, defaults and stable ordering. Reads of metadata/changes do not return all stored listing payloads by default. Allow filtering compare results by `kind` (at minimum new, price_drop, price_increase) to avoid transferring irrelevant records.

Snapshot comparison:
- `new`: ID absent from the chosen baseline and present in target. This means newly observed in the search, not necessarily newly published. First snapshot compared with an empty baseline returns all current items as new.
- `price_drop` / `price_increase`: same ID, both prices known and unambiguous in same currency, with the respective numeric change.
- `updated` and `not_observed` may remain available as existing snapshot comparison semantics, but are not webhook event types in this release. Absence means not observed in the complete result set, not proof of marketplace deletion or sale.
- Changing name/interval does not invalidate history. Changing queries preserves baseline and stable tracked ID; additions can produce new observations for old listings. Record configuration scope change in comparison metadata. Do not reset the consumer checkpoint.

Checkpoints are explicitly controlled by consumers and reference a snapshot of the same tracked search. Scanner never moves a consumer checkpoint. Support named pointers and explicit moves, including backwards, as in existing semantics. Prevent cross-search references. Expose a way to delete a checkpoint to release a retention pin. A consumer compares its last processed snapshot with a selected immutable target and advances only after successful processing. This is net state comparison, not a lossless history of every transient intermediate change; items that appear and vanish between observations, or price changes that revert before processing, may not be seen by the consumer.

### R7. Lifecycle and retention

Disabled search preserves definitions, snapshots and checkpoints. Deleting a tracked search atomically removes its local definition, snapshots, checkpoints, scheduling state and subscription; does not delete remote saved searches/listings or other tracked searches. Clearly document that deletion destroys local history.

Automatically delete tracked snapshots older than configured retention (30 days default), except latest successful snapshot per tracked search and any referenced by checkpoints. Retention runs periodically even when a tracked search is disabled; use a short transaction with foreign keys/consistent references. A stale checkpoint intentionally pins a snapshot beyond the retention period until advanced or deleted. No implicit checkpoint expiry or forced VACUUM is necessary. Retention affects the new tracked database only.

## 5. Webhooks (W4)

### R8. Subscription configuration and event semantics

One optional subscription per tracked search. Persist configuration and explicit non-empty event filter array containing any subset of:

- `new`
- `price_drop`
- `price_increase`

No description, status or disappearance webhook events in v1. Keep schema extensible by adding event types later, not a generic expression language. Expose trusted MCP management (get/list, upsert, delete); validate URL and filter; replacing a subscription is explicit. No arbitrary public registration endpoint.

Scanner compares each newly committed snapshot with its immediately preceding successful snapshot (or empty baseline on first scan). If the subscription's event types intersect the non-zero counts, send a single POST for that snapshot, not one HTTP request per item. Send after commit; include only matching event types/counts, with no listing descriptions, seller data, credentials or other private content. For example:

```json
{
  "event": "tracked_search.changed",
  "tracked_search_id": "ts-123",
  "snapshot_id": "snap-456",
  "changes": {"new": 5, "price_drop": 2}
}
```

A shopping subscription uses `["new","price_drop"]`. Price increases are supported but need not trigger shopping Tasks. No matching changes = no request. No webhook for an unsuccessful/incomplete scan. If subscription is created after a prior baseline, there is no replay; consumer may perform an initial checkpoint comparison independently.

### R9. Delivery and safety

Best-effort signal, not reliable event delivery. No retries, ACKs, outbox, broker, delivery guarantee or durable queue; a failed POST does not roll back snapshot or prevent future scans. Log safe status/error only; never log webhook URL/token or response body. Use a bounded timeout (proposed 10 s), HTTP(S), no redirects/environment proxies, no inherited Wallapop credentials/cookies, and no response-body processing. Private service URLs allowed for internal integration; document trusted configuration/SSRF implications. Treat URLs as sensitive; do not expose secrets in list/status responses; registration tools and any full URL access must be restricted to trusted callers. Respect removal/disable before delivery; an already in-flight request may finish.

Reference the existing Telegram addon pattern (`docs/inbox-webhooks.md`), not its repeating signal protocol: this CR deliberately sends at most one best-effort attempt per committed snapshot. Do not create a shared webhook framework.

### R10. Consumer integration contract (W5 follow-up)

Tasks consumes webhook as a wake-up signal, reads the latest complete snapshot or specified immutable target, compares against its own last processed checkpoint, and advances that checkpoint only after downstream processing succeeds. Daily/periodic control launch can recover missed webhook signals. The exact Tasks trigger endpoint, authentication and payload handling must be validated in W4 against the deployed Tasks contract; if it only supports an empty POST, preserve the semantic signal and obtain snapshot ID via MCP rather than changing Tasks under this CR. Do not claim end-to-end integration before this acceptance.

Consumer policy (LLM selection, price thresholds, Telegram, feedback) remains outside addon. Serialize/coalesce downstream executions for a search or otherwise avoid moving checkpoint backwards unintentionally; production orchestration belongs in W5. No direct LLM invocation by scanner.

## 6. Implementation stages

| Stage | Deliverable | Gate |
|---|---|---|
| W2 | Local DB/definitions CRUD, validation, schema/docs, isolated `modified` search support | Unit/MCP contract tests; existing native tests pass |
| W3 | Singleton scanner lifecycle, scheduling, complete snapshots, diff, checkpoint, retention | Deterministic unit tests and actual deployed-container acceptance |
| W4 | Filtered webhook subscription and delivery | Mock receiver + supported Tasks trigger contract smoke test; no production task changes |
| W5 (later) | Migrate laptop and other monitors after sizing/acceptance | Separate operator approval |
| W6 (later) | Remove temporary task/state and deprecated monitoring only when proven redundant | Separate approval |

W2–W4 may be separate PRs/stacked changes. Do not ship an enabled scanner that fails silently, spins or starts per session. Do not remove the native monitoring code or modify production task definitions in these stages.

## 7. Acceptance criteria

**A1 — Definitions and compatibility.** Create/read/update/disable/re-enable/delete multiple searches; validate each query using W1 semantics; rejected changes are atomic; configuration survives restart; native saved search and monitoring behavior, DB and contracts are unchanged. Public search works without login. Verify tool schemas, annotations, authorization and safe error messages.

**A2 — Full scans.** Fixtures exercise multiple independent filters, cross-query/page/batch duplicates, sparse/empty intermediate pages, continuation beyond 100 pages across batches, repeated/malformed cursors, exact local radius including fractional values and price conflicts. Confirm only one complete union is published; scanner never sends time_filter or stops at known IDs. Full description/timestamps retained; no redundant item-detail HTTP requests.

**A3 — Scheduling and lifecycle.** Fake-clock tests for immediate first run, interval, 15-minute failure retry, restart with overdue jobs, coalescing manual requests, two due searches serialized, disable/delete during scan, stale query update, zero-result success, and no partial publish after simulated interruption. Integration test through actual addon deployment with two independent MCP sessions and no MCP session: exactly one scanner, persisted state, clean shutdown/restart, no new Compose service, authenticated MCP access remains functional.

**A4 — Atomicity and status.** Failed query leaves previous latest snapshot/checkpoints intact. No database write lock held during simulated slow REST request; reads/edits remain usable. Success and new snapshot pointer commit together; error logs/status safe; scanner does not advance checkpoint. Crash/failure tests demonstrate no partial observation.

**A5 — Snapshot comparison.** Compare first observation to empty baseline; repeated unchanged IDs/prices; price drop/increase, missing/ambiguous price, currency change, newly added query and not-observed item. Validate same tracked ID across scope changes and reject comparisons across searches. Verify paging, kind filters and checkpoint movement/delete, including backward and cross-search validation.

**A6 — Retention.** Controlled-time tests for 30-day cleanup, latest and checkpoint exceptions, disabled searches, removal of released pins, isolated deletion/cascade and native DB preservation.

**A7 — Webhooks.** Test each supported event and combined filters, no changes/no match/no request, initial scan, exactly one POST after successful commit, payload counts, no external notification on failed scan, timeout/non-2xx/redirect handling, no retry/rollback, remove/disable behavior, and no leaking URL/token in logs. Verify downstream comparison from checkpoint spanning missed notifications; document net-diff limitation.

**A8 — Live REST and efficiency.** In read-only test environment run representative complete searches, including all 14 existing laptop query criteria using current filters (Málaga 200 km, EUR 150–800). Report per-query pages, unique/duplicate count, elapsed time, HTTP errors/429, total union items, snapshot byte size, peak storage estimate and pacing. Confirm `modified` accepted through public MCP and CLI with docs warning it is not strict modified_at order. Do not use a fixed sample count as acceptance threshold. No LLM required for scan. If workload is excessive, report evidence before proposing a different strategy; do not silently implement partial scan.

**A9 — Regression and documentation.** Full repository CI/test suite passes. Document new tool contracts, scheduler/worker lifecycle, config defaults, state files, migration, deletion/pinning, failure semantics, webhook security/compatibility, and a manual test procedure. Existing production tasks remain unchanged. Report exact commit, test commands, outcomes, and any unverified acceptance.

## 8. Pre-coding design response requested

Before W2/W3/W4 implementation, provide a short response confirming:

1. Proposed modules, DB migration and public MCP contracts; which existing search/snapshot/diff code is reused.
2. Singleton ownership in the current Supergateway deployment, process lifecycle, scan/update/delete races, transaction boundaries.
3. How full pagination and global scanner pacing work across query/batch boundaries; what fails closed rather than publishing partial data.
4. Definition of comparison scope, first-scan baseline, conflict behavior and retention/checkpoint pins.
5. Webhook contract compatibility with Tasks, safe URL handling and stage-specific tests.
6. Any proposed departure from this CR or additional complexity with justification.

The design choices not explicitly discussed with the operator (implementation defaults, DB isolation, manual-scan semantics, supervisor approach, precise tool names and trigger compatibility) are proposed here for implementation review, not permission to redesign unrelated components.

## 9. Related sources

- [W1 Search API redesign](search-api-redesign.md)
- [Existing native monitor implementation](../../wallapop_mcp/monitor.py)
- [Current MCP registration and account-scoped monitoring](../../wallapop_mcp/mcp_server.py)
- [Deployed HTTP packaging](../../packaging/http/Dockerfile)
- [Addon Compose deployment](../../compose.addon.yaml)
- [Telegram inbox webhook reference](https://github.com/onogai/agent-switchboard-telegram/blob/main/docs/inbox-webhooks.md)
