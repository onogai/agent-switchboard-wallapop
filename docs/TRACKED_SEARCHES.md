# Local tracked searches

Tracked definitions are independent of Wallapop accounts. State is in
`tracked-searches.sqlite3` under `WALLAPOP_CONFIG_DIR` (/data in Docker).
The first worker/CRUD call initializes the current schema (v3 after W4). Native saved searches and
account-scoped monitor files are unchanged.

Enabled definitions are marked due now; the HTTP container owns the scanner.
An optional filtered webhook signals consumers after a successful commit.

| MCP registry name | Arguments |
|---|---|
| tracked_search_list | none |
| tracked_search_get | search_id |
| tracked_search_create | name, queries, enabled=true, interval_seconds=21600 |
| tracked_search_update | search_id, optional name/enabled/interval_seconds/queries |
| tracked_search_delete | search_id |

Switchboard may prepend the source prefix. List omits query bodies; get and
mutations return the definition/status. Queries are nonempty arrays of ordinary
filters (keywords, category_id, subcategory_ids, conditions, min_price,
max_price, ship_only, latitude, longitude, max_distance_km). Category-only
queries work; catalogue validation is deferred to scanning. Scanner-owned
pagination, projection, time filter and order are rejected. The minimum
interval is 60 seconds. Omitted or null patch arguments are unchanged;
queries replaces the entire array atomically. No login is required; mutations
require --allow-writes. Deletion destroys local state, not marketplace data.

Global `WALLAPOP_TRACKED_MONITOR_ENABLED` defaults to true for this release;
false hides all tracked tools and leaves the database untouched. Restart to
apply changes. The native HTTP server owns one scanner thread; when false
it starts no scanner. No Core changes are required.

Manual W2 test: start an isolated HTTP add-on with an empty /data and a test
MCP token, create a definition, read/list it, disable/re-enable, restart and
verify persistence; delete it. Repeat with the flag false and verify no
tracked tools. Do not modify production definitions or native saved searches.

## W3.1 snapshot engine

Schema v2 adds snapshots and checkpoints to the tracked database. W1 public
pagination remains bounded at 100 pages per call; the internal tracked scanner
traverses all cursors and merges eligible observations before deduplication.
Query positions are zero-based. Conflicting known price/currency pairs result
in null price and price_conflict=true. Metadata list does not load listing JSON.

New MCP tools (all take search_id): list_snapshots (offset, limit), get_snapshot
(snapshot_id, offset, limit), compare_snapshots (to_snapshot_id, optional
from_snapshot_id, kinds, offset, limit), list_checkpoints, set_checkpoint
(name, snapshot_id), delete_checkpoint (name), each prefixed tracked_search_.
Comparison counts cover all kinds; filtering occurs before item pagination.
Absent baseline means all target listings are new. Criteria changes do not
reset history; search_scope_changed flags differing captured query arrays.
Checkpoint mutations require write access. Retention pins latest and named
checkpoint snapshots. The periodic worker and automatic cleanup start in W3.2.


## W3.2 scheduling

The worker is a single sequential background thread; MCP never runs a scan directly.
`tracked_search_scan(search_id)` requires write access and returns
status queued or already_running. Disabled definitions reject manual scans.
Successful and failed completion times are recorded as last_scan_at;
last_success_at changes only on success. Failure retries in 15 minutes.
A claim interrupted by shutdown is recovered on next startup; missed
intervals are coalesced. Name/interval edits preserve active claims;
criteria changes and disable invalidate them. Idle poll: 5 seconds.
Retention runs at startup and hourly, including for disabled definitions.
All Wallapop REST request attempts, including foreground MCP and scanner
retries, share the existing process-wide limiter configured by WALLAPOP_RATE_PACE
(default 2 seconds in the HTTP image; CLI/stdio retain 1 second). This replaces
WALLAPOP_TRACKED_SCAN_PACE. Local DB operations and outgoing webhooks are not
paced by this limiter.
WALLAPOP_TRACKED_RETENTION_DAYS defaults to 30. Both are global settings.
The container integration is described below.


## HTTP deployment and acceptance (W3.3)

The native authenticated HTTP server uses the Python MCP SDK and owns a single
scanner thread. Neither CLI nor native stdio MCP starts a worker. The worker
uses an OS-held lock in /data; an unexpected worker exit requests server
shutdown and a nonzero process exit so the existing Docker restart policy
applies. SIGTERM stops accepting requests and signals the scanner on application
shutdown; a bounded join permits exit even if an upstream call is still blocked.
An interrupted scan is retried after restart. With the global flag false there
is no scanner and the tracked state is not opened.
Compose exposes the three settings documented above; changing them requires
container recreation/restart with the new environment.

Offline deployment acceptance: build the real image as wallapop-http:test
and run scripts/smoke_tracked_http.py with Docker and fastmcp installed.
This uses a temporary state directory and test-only mounted REST fixture,
not real Wallapop data. It checks concurrent MCP sessions, successful
autonomous scans without sessions, restart, worker failure and disabled mode, plus an actual post-commit HTTP
webhook registered via MCP, no signal for unchanged/removed subscriptions,
and a consumer checkpoint diff across missed signals.

Live workload sizing is separate; run only with a disposable state directory
and read-only public REST. No production tracked definitions or tasks change.

Live sizing: `python scripts/check_tracked_live.py` (requires the package and
fastmcp). The 14 query criteria are copied from the current direct laptop task,
excluding its scanner-owned time filter, projection and page limit. This
read-only benchmark uses a disposable database, measures every query and HTTP
attempt, and separately checks the public modified order through MCP and CLI.
The tracked-live workflow is manual except when its benchmark files change on
the implementation branch. No production task is executed or edited.


## W4: webhook subscriptions

Each search has zero or one subscription. MCP registry tools (with the
usual Switchboard source prefix externally):

| Tool | Arguments | Result |
|---|---|---|
| tracked_search_get_subscription | search_id | configured, event_types |
| tracked_search_set_subscription | search_id, url, event_types | configured, event_types |
| tracked_search_delete_subscription | search_id | deleted |

Set replaces the existing URL/filter, requiring a nonempty array drawn from
new, price_drop, price_increase. Duplicate types are canonicalized. No URL
is echoed in responses (including status) and no endpoint validation request
or replay is performed. Set/delete require --allow-writes. Grant set only to
trusted administrators: arbitrary HTTP(S) private/internal destinations are
intentionally allowed (SSRF trust boundary). URLs can carry secret path or
query tokens; they must not contain userinfo, fragments, whitespace or raw
non-ASCII characters. Keep the data directory and MCP transport/request logs
private; the URL is persisted in SQLite, not encrypted. Never put secrets in
tool descriptions or consumer output. No Wallapop credentials are attached.

The worker compares the just-committed snapshot against the immediately
preceding successful one (empty baseline for the first). One empty POST if
any selected type matches. No redirect, retry, proxy, response-body processing
or outbox. HTTP socket timeout 10 seconds (DNS resolution is OS-managed).
Non-2xx or transport failure only logs safe status; scan and snapshot remain
successful. The subscription revision is captured at commit, and enabled
state/revision are rechecked before network I/O; remove, replace or disable
cancels a not-yet-authorized delivery. In-flight requests can finish.
Consumer reads the newest snapshot, compares to its checkpoint, and advances
only after successful processing. Periodic recovery can catch missed wakeups,
but net comparison cannot reconstruct transient changes that reverted.
Deleting the tracked search cascades to its subscription. Migration v2 to v3
adds only the subscriptions table; native monitoring remains untouched.

Manual acceptance: in an isolated HTTP add-on, register a local test receiver
and new/price_drop filters, create or enable a search, verify one empty POST
after a successful matching snapshot; inspect latest snapshot/checkpoint via
MCP. Remove the subscription and request another scan; no delivery. See
tests/test_webhooks.py for deterministic local HTTP receiver coverage.
