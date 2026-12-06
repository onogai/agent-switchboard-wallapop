# Change Request — Local Tracked Searches & Autonomous Snapshot Scanner

**Repository:** `onogai/agent-switchboard-wallapop`  
**Proposed branch:** `feat/tracked-searches`  
**Revision:** 2  
**Baseline:** `82fa53d088b757668860495171d310dc8cba4a10`  
**Status:** Architecture agreed; revised after design review  
**Stages:** W2 (local definitions), W3 (scanner/snapshots), W4 (webhook subscriptions)

## 1. Objective and scope

Make the Wallapop addon responsible for marketplace monitoring, independently of Tasks, LLMs and active MCP sessions. A tracked search is an addon-owned synthetic search combining one or more independent ordinary search queries. The addon periodically scans their complete result sets, deduplicates the union, stores snapshots and signals relevant changes. Consumers decide what is interesting and what to do about it.

Goals: autonomous operation; no LLM tokens spent on search orchestration, deduplication or unchanged listings; reliable observation despite upstream filtering limitations; one reusable mechanism for any product. The laptop monitor is the first consumer, not a special case. An agent configures the search and evaluates changed candidates, rather than running the same 14 queries on every tick.

Reuse the W1 ordinary Search API and the existing SQLite snapshot/diff/checkpoint design. Prefer straightforward code and data structures; add abstractions only when needed.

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

**Decision:** full scans only, without `time_filter` or early stopping based on age, known IDs or empty/short pages. Upstream ordering is not a reliable change cursor. Six hours is an operator-selected initial interval, adjustable per tracked search; it is not a measured optimal interval. Measure all 14 laptop queries before production migration.

Storage: approximately 3,000 listings per tracked search is a working sizing estimate, not a cap. Existing compact JSON snapshots averaged about 636 bytes/listing in a historical 297-item example, suggesting about 229 MB of item payload for 3,000 listings x 4 scans/day x 30 days (excluding overhead and pinned history). SQLite full JSON observations remain appropriate; no normalized per-item history, compression, delta chain or external database is required.

Rejected alternatives and rationale:

| Alternative | Reason |
|---|---|
| Tasks-driven or native Wallapop saved-search polling | Repeated LLM orchestration; native replay had radius/category limitations |
| Incremental scans using `newest`, `modified` or `today` | Newest misses updates; modified/today do not reliably enumerate recent changes |
| Separate scheduler service or event broker | One sequential worker and SQLite suffice |
| Reliable webhook delivery | A wake-up signal and consumer checkpoint comparison suffice for this use case; missed signals are tolerated |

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

Store queries as a JSON array in the definition. Queries have no independent lifecycle: no separate table, persistent query IDs, scheduling, inheritance or nesting. For snapshot diagnostics use the query's position in the captured definition.

Each query has its own filters and ordinary Search API semantics. The result is their union, deduplicated by marketplace item ID. Example:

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

### R2. Criteria and validation

Reuse W1 criteria and validation for keywords, categories/subcategories, coordinates/radius, price range, conditions and shipping. Support category-only queries. Validate structure locally before storing; category catalogue checks can happen at scan time. Reject invalid or unsupported criteria atomically with actionable errors.

Pagination, `time_filter`, projection and ordering are scanner-owned, not query options. Use `newest` as the fixed order and standard normalized fields (including full descriptions and timestamps); follow cursors to exhaustion. Intervals are positive integers (proposed minimum 60 seconds).

### R3. Management tools

Public names (actual registry names must match documentation):

- `wallapop_tracked_search_list` — list definitions and compact scheduling status.
- `wallapop_tracked_search_get` — get full definition and status by ID.
- `wallapop_tracked_search_create` — create a validated definition.
- `wallapop_tracked_search_update` — patch name/enabled/interval/queries; omitted fields unchanged; queries replacement is atomic.
- `wallapop_tracked_search_delete` — remove the tracked search and its local dependent state.
- `wallapop_tracked_search_scan` (W3) — request an immediate scan through the same scheduler, return whether queued/already running; no long MCP scan and no direct parallel worker.

Use existing MCP authorization conventions and accurate annotations for reads/mutations; expose tracked mutations only in write-enabled mode. Monitoring never performs marketplace writes.

Local tracked searches do not require a Wallapop login. Persist in a distinct addon-local SQLite database under `WALLAPOP_CONFIG_DIR` (/data in the deployed container); do not attach their existence to a remote account ID or session. Existing native monitoring is account-scoped via `monitor-<account_key>.sqlite3`; keep it intact. Reuse snapshot/diff logic where appropriate rather than duplicating business semantics. Existing native tool names and storage must not silently change.

## 4. Autonomous scanner (W3)

### R4. Lifecycle, singleton and scheduling

One scheduler for the entire deployed addon; at most one tracked scan runs at a time across all searches. It operates independently of MCP requests, remote login and Tasks/Executor. Do not start a scheduler per MCP connection or stdio invocation.

Current HTTP packaging runs Supergateway over stdio MCP. Own the scanner at the addon-container level, not in MCP/CLI entry points. Preserve the authenticated MCP endpoint, deployment hardening and persistent volume. Startup, shutdown and failure must be observable and restartable; leave the simplest process arrangement to the developer. No additional Compose service or native-HTTP migration is required.

Scheduling rules:

- Creating an enabled search makes it due immediately. Enabling a previously disabled search makes it due immediately.
- Successful scan: next due time = completion time + configured interval.
- Failed scan: record a safe error, retain previous successful observation, retry after a fixed 15 minutes. No configurable retry policy/exponential backoff; respect existing upstream HTTP throttling.
- Restart: persist due times and resume. An interrupted scan does not publish; if it was due/in progress, retry a single scan, never replay every missed interval.
- Multiple due searches: oldest due time first, stable ID as tie-breaker; manual requests become due immediately and coalesce with a pending/running scan.
- Manual request on disabled search is rejected; enable first. Disabling cancels pending automatic work; any in-flight result must not publish after disable/delete. Re-enabling permits a fresh complete scan.
- Changing interval recalculates next due time from last completion (or now if none); changing query criteria makes enabled search due immediately. Renaming does not trigger a scan.
- Operational status through MCP plus bounded sanitized logs only. No UI, external failure notifications, Core event integration or alerting subsystem.

Capture criteria at scan start. Before commit, verify that the search still exists, is enabled and the criteria are current; use a short transactional check rather than a separate versioning subsystem. Discard stale work without delaying a newly due scan or overwriting newer configuration/status. Name/interval-only changes need not invalidate results. Do not hold a write transaction across network calls.

### R5. Full scan and merge

Execute all queries sequentially through the shared W1 search logic until the continuation cursor is exhausted, including across the public API's 100-page limit. Empty/short pages do not imply completion. Detect malformed pages, repeated cursors and incomplete scans. Any protective execution limit must fail the scan, not publish partial results.

Apply W1 normalization and exact local geography. Deduplicate IDs across pages and queries; record per-query counts/pages and optionally memberships by query position. Reuse existing price conflict handling: if eligible observations of an ID contain conflicting known price/currency pairs, store an explicitly ambiguous price rather than generate a false change. The public W1 client currently deduplicates before returning results; the scanner must have access to observations before that deduplication, for example via shared internal page iteration. Keep the public search response and behavior unchanged; do not make a second HTTP request for conflicts.

Publish one complete immutable snapshot after every successful scan, including zero listings or no changes. Insert the snapshot and update successful status/next due time atomically. Failed scans leave previous snapshots and checkpoints intact. A snapshot is a completed observation of upstream results during a scan, not an instantaneous transaction on Wallapop.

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

Expose retention and scanner pacing through global addon configuration. The interval belongs to the synthetic search because its queries form one observation; retention is a storage policy and pacing an upstream-load policy. Keep interactive search behavior unchanged; no distributed rate limiter. Log pages, duration, distinct items, conflicts and failures without raw listings or credentials.

### R6. Snapshot and checkpoint semantics

Reuse immutable full-JSON snapshots with tracked search ID, capture time, captured criteria, diagnostics and normalized items. Comparison scope is the stable tracked search ID, not its current query configuration.

Expose tracked-scoped snapshot list/get/compare and checkpoint list/set/delete via MCP. List snapshots newest first; obtain latest from the first metadata result rather than a separate tool. Use existing pagination and deterministic ordering; filter comparison results by kind before pagination to avoid unnecessary LLM input. Document schemas.

Snapshot comparison:
- `new`: ID absent from the chosen baseline and present in target, including an ID that disappeared and returned. It means new relative to the baseline, not newly published. A null/empty baseline returns all target items as new. No lifetime registry of known IDs.
- `price_drop` / `price_increase`: same ID, both prices known and unambiguous in same currency, with the respective numeric change.
- `updated` and `not_observed` may remain available as existing snapshot comparison semantics, but are not webhook event types in this release. Absence means not observed in the complete result set, not proof of marketplace deletion or sale.
- Changing name/interval does not invalidate history. Changing queries preserves baseline and stable tracked ID; additions can produce new observations for old listings. Record configuration scope change in comparison metadata. Do not reset the consumer checkpoint.

Named checkpoints reference snapshots of the same tracked search; consumers explicitly move or delete them, including backwards as in existing semantics. Scanner never advances them. Compare the last processed snapshot with an immutable target and advance only after successful processing. This is net state comparison, not a history of transient changes that revert before processing.

### R7. Lifecycle and retention

Disabled search preserves definitions, snapshots and checkpoints. Deleting a tracked search atomically removes its local definition, snapshots, checkpoints, scheduling state and subscription; does not delete remote saved searches/listings or other tracked searches. Clearly document that deletion destroys local history.

Automatically delete tracked snapshots older than configured retention (30 days default), except latest successful snapshot per tracked search and any referenced by checkpoints. Retention runs periodically even when a tracked search is disabled; use a short transaction with foreign keys/consistent references. A stale checkpoint intentionally pins a snapshot beyond the retention period until advanced or deleted. No implicit checkpoint expiry or forced VACUUM is necessary. Retention affects the new tracked database only.

## 5. Webhooks (W4)

### R8. Subscription configuration and event semantics

One optional subscription per tracked search: webhook URL and a non-empty event filter array containing any subset of `new`, `price_drop`, `price_increase`. Shopping uses `["new","price_drop"]`. Description, status and disappearance are not event types in v1. Expose trusted MCP upsert/delete and subscription status; no public registration endpoint or generic filter DSL.

Compare each successful snapshot with its immediately preceding successful snapshot (empty baseline for the first). After commit, send one **empty POST** to the configured URL if any change matches the filter, not one request per item. No match or unsuccessful scan means no request. The webhook is only a wake-up signal; the consumer already knows its tracked search and retrieves the latest snapshot/diff through MCP. No replay on subscription creation.

### R9. Delivery and safety

Best-effort signal, not reliable event delivery. No retries, ACKs, outbox, broker, delivery guarantee or durable queue; a failed POST does not roll back snapshot or prevent future scans. Log safe status/error only; never log webhook URL/token or response body. Use a bounded timeout (proposed 10 s), HTTP(S), no redirects/environment proxies, no inherited Wallapop credentials/cookies, and no response-body processing. Private service URLs allowed for internal integration; document trusted configuration/SSRF implications. Treat URLs as sensitive; do not expose secrets in list/status responses; registration tools and any full URL access must be restricted to trusted callers. Respect removal/disable before delivery; an already in-flight request may finish.

Reuse the Telegram inbox webhook pattern (empty POST), not its repeating-signal protocol. Attempt delivery at most once per committed snapshot. No shared webhook framework.

### R10. Consumer integration contract (W5 follow-up)

Tasks consumes the webhook as a wake-up signal, reads the latest complete snapshot, compares against its checkpoint and advances only after successful downstream processing. A periodic control launch can recover missed signals as a net diff. Consumer policy (LLM selection, price thresholds, Telegram, feedback) and serialized/coalesced executions remain outside the addon.

W4 tests the outbound HTTP contract against a test receiver. A dedicated Tasks webhook trigger has not been confirmed in current Tasks code; exact endpoint, authentication and production orchestration are W5 work. Do not modify Tasks or make W4 conditional on its readiness.

## 6. Implementation stages

| Stage | Deliverable | Gate |
|---|---|---|
| W2 | Local DB/definitions CRUD, validation, schema/docs, isolated `modified` search support | Unit/MCP contract tests; existing native tests pass |
| W3 | Singleton scanner lifecycle, scheduling, complete snapshots, diff, checkpoint, retention | Deterministic unit tests and actual deployed-container acceptance |
| W4 | Filtered webhook subscription and delivery | Test HTTP receiver; independent of Tasks |
| W5 (later) | Validate Tasks trigger and migrate monitors after sizing/acceptance | Separate operator approval |
| W6 (later) | Remove temporary task/state and deprecated monitoring only when proven redundant | Separate approval |

W2–W4 may be separate PRs/stacked changes. Do not ship an enabled scanner that fails silently, spins or starts per session. Do not remove the native monitoring code or modify production task definitions in these stages.

## 7. Acceptance criteria

**A1 — Definitions and compatibility.** Create/read/update/disable/re-enable/delete multiple searches; validate each query using W1 semantics; rejected changes are atomic; configuration survives restart; native saved search and monitoring behavior, DB and contracts are unchanged. Public search works without login. Verify tool schemas, annotations, authorization and safe error messages.

**A2 — Full scans.** Fixtures exercise multiple independent filters, cross-query/page duplicates (including conflicting prices hidden by public deduplication), sparse/empty intermediate pages, continuation beyond the public 100-page limit, repeated/malformed cursors and exact local radius including fractional values. Confirm only one complete union is published; scanner never sends time_filter or stops at known IDs. Full description/timestamps retained; no redundant item-detail HTTP requests.

**A3 — Scheduling and lifecycle.** Fake-clock tests for immediate first run, interval, 15-minute failure retry, restart with overdue jobs, coalescing manual requests, two due searches serialized, disable/delete or criteria change during scan, immediate rescan after criteria changes, zero-result success, and no partial publish after simulated interruption. Integration test through actual addon deployment with two independent MCP sessions and no MCP session: exactly one scanner, persisted state, clean shutdown/restart, no new Compose service, authenticated MCP access remains functional.

**A4 — Atomicity and status.** Failed query leaves previous latest snapshot/checkpoints intact. No database write lock held during simulated slow REST request; reads/edits remain usable. Success and new snapshot pointer commit together; error logs/status safe; scanner does not advance checkpoint. Crash/failure tests demonstrate no partial observation.

**A5 — Snapshot comparison.** Compare first observation to empty baseline; unchanged and reappearing IDs; price drop/increase, missing/ambiguous price, currency change, newly added query and not-observed item. Validate same tracked ID across scope changes and reject comparisons across searches. Verify paging, kind filters and checkpoint movement/delete, including backward and cross-search validation.

**A6 — Retention.** Controlled-time tests for 30-day cleanup, latest and checkpoint exceptions, disabled searches, removal of released pins, isolated deletion/cascade and native DB preservation.

**A7 — Webhooks.** Test each supported event and combined filters, no changes/no match/no request, initial scan, exactly one empty POST after successful commit, no external notification on failed scan, timeout/non-2xx/redirect handling, no retry/rollback, remove/disable behavior, and no leaking URL/token in logs. Verify checkpoint comparison across missed signals with a test consumer; document net-diff limitation.

**A8 — Live REST and efficiency.** In read-only test environment run representative complete searches, including all 14 existing laptop query criteria using current filters (Málaga 200 km, EUR 150–800). Report per-query pages, unique/duplicate count, elapsed time, HTTP errors/429, total union items, snapshot byte size, peak storage estimate and pacing. Confirm `modified` accepted through public MCP and CLI with docs warning it is not strict modified_at order. Do not use a fixed sample count as acceptance threshold. No LLM required for scan. If workload is excessive, report evidence before proposing a different strategy; do not silently implement partial scan.

**A9 — Regression and documentation.** Full repository CI/test suite passes. Document new tool contracts, scheduler/worker lifecycle, config defaults, state files, migration, deletion/pinning, failure semantics, webhook security/compatibility, and a manual test procedure. Existing production tasks remain unchanged. Report exact commit, test commands, outcomes, and any unverified acceptance.

## 8. Pre-coding design response requested

Before W2/W3/W4 implementation, provide a short response confirming:

1. Proposed modules, DB migration and public MCP contracts; which existing search/snapshot/diff code is reused.
2. Singleton ownership in the current Supergateway deployment, process lifecycle, scan/update/delete races, transaction boundaries.
3. How full pagination and global scanner pacing work across query/batch boundaries; what fails closed rather than publishing partial data.
4. Definition of comparison scope, first-scan baseline, conflict behavior and retention/checkpoint pins.
5. Minimal webhook contract, safe URL handling and stage-specific tests.
6. Any proposed departure from this CR or additional complexity with justification.

Implementation defaults, DB isolation, manual-scan semantics and exact tool names remain subject to design review. Do not redesign unrelated components.

## 9. Related sources

- [W1 Search API redesign](search-api-redesign.md)
- [Existing native monitor implementation](../../wallapop_mcp/monitor.py)
- [Current MCP registration and account-scoped monitoring](../../wallapop_mcp/mcp_server.py)
- [Deployed HTTP packaging](../../packaging/http/Dockerfile)
- [Addon Compose deployment](../../compose.addon.yaml)
- [Telegram inbox webhook reference](https://github.com/onogai/agent-switchboard-telegram/blob/main/docs/inbox-webhooks.md)


## 10. Agreed implementation clarifications (2026-12-06)

- Create defaults to enabled=true. Global WALLAPOP_TRACKED_MONITOR_ENABLED
  defaults to true for now; false hides tracked tools and launches neither
  scanner nor supervisor (W3). Preserve state; restart applies configuration.
  Generic headless installer parameterization and changing the default later
  are separate Core work.
- W3 uses a single active_scan_id field for running state, coalescing and
  invalidation (including disable/re-enable); no attempt history or leases.
- Reuse process-local HTTP pacing, 2 s for scanner; idle poll 5 s.
- Store item_count in snapshot metadata and paginate metadata in SQL.
- Retain native price comparison semantics (including two unknown currencies);
  ambiguous prices do not generate price changes.
- Registry names omit wallapop_ prefix, consistent with existing MCP registry;
  Switchboard applies the source prefix. W2/W3/W4 remain separate gates.
