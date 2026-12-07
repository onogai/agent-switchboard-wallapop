# Independent code review — tracked searches (W2–W4)

Date: 2026-12-07  
Reviewed implementation: `a771c0c2aa5d701bff8e50b40c2c5baca57bfefe`  
Baseline: `82fa53d088b757668860495171d310dc8cba4a10`  
Branch: `feat/tracked-searches` (14 commits ahead of main at review)  
Requirements: [CR revision 2 and section 10 clarifications](tracked-searches.md), [implementation and acceptance evidence](tracked-searches-acceptance.md).

**Verdict: APPROVED for W2–W4 merge. No confirmed actionable defects.** W5 consumer integration/production migration and W6 cleanup are excluded. This is not authorization to migrate production tasks.

## Review method and limits

Read the CR, acceptance report, implementation modules, shared search and native-monitor patches, MCP registration, deployment configuration, relevant tests and live benchmark script. Independently checked Actions runs on the reviewed HEAD and original live benchmark logs. Reviewed current code against the agreed design, not an idealized critical delivery system. Did not rerun tests or live REST locally, deploy on Lima/ARM64, inspect production state, or modify implementation. The actual container acceptance is a CI Docker run with an offline REST fixture, not a Core-managed production deployment. Live measurements are from the earlier W3.3 commit; final HEAD has the full regression and HTTP lifecycle checks.

## 1. Confirmed defects

None identified (P0/P1/P2: 0). No merge-blocking findings.

## 2. Requirements and acceptance

| Requirement | Assessment |
|---|---|
| R1–R3 / A1 | Pass. Separate account-independent SQLite database, JSON criteria array, UUID identity, local W1 validation, deferred category catalogue validation, atomic patches and cascade deletion. 15 tracked registry tools (7 read, 8 write), correct prefix convention, write gating and local account independence. Global flag hides all tools and leaves tracked state untouched. |
| R4 / A3 | Pass. Container-owned sequential worker, OS lock, persisted due time, one active scan identifier, immediate creation/enable/manual scheduling, completion-relative interval, fixed failure delay, restart coalescing. Query edit/disable invalidates publication; no early cancellation required. Actual hardened-image CI covers two MCP sessions, no-session operation, interruption/restart, worker failure and disabled mode. |
| R5 / A2, A4 | Pass. Shared raw-page iterator exhausts continuations beyond 100 pages. Sparse pages continue; parser/repeated cursor validation shared with W1. Scanner applies exact radius before rounding and dedup, REST receives ceil(radius). All eligible observations participate in price-conflict merge. No per-item detail fetch, no time filter, fixed newest order. Network collection outside DB write transaction; publication and success state commit together. Failed scans preserve earlier snapshots/checkpoints. |
| R6 / A5 | Pass. Immutable complete JSON snapshots, same stable tracked ID, explicit empty baseline, deterministic diff, kind filter before pagination, scope-change metadata, backward checkpoint movement, cross-search rejection. Native same-unknown-currency semantics preserved per clarification. Conflicting prices cannot produce a price event. |
| R7 / A6 | Pass. Latest and checkpoint snapshots pinned, hourly/startup pruning including disabled definitions, transactional cascade and separate native DB. Schema v1/v2 upgrades tested. No forced VACUUM or extra history model needed. |
| R8–R9 / A7 | Pass. One optional filtered subscription, revision captured at commit, compare against previous successful snapshot, one empty POST after commit only on matching changes. No retries, redirects, proxy, Wallapop credentials or body reads. Safe status/error handling, private URL trust boundary documented, disable/removal/replacement invalidation. Socket timeout rather than strict end-to-end DNS deadline is documented and acceptable. Consumer checkpoint catch-up tested. |
| R10 | Consumer contract documented; Tasks integration explicitly deferred. |
| A8 | Pass on recorded read-only live benchmark. Independently verified all 14 queries exhausted, all 238 attempts HTTP 200, public modified MCP/CLI checks successful. Not a guarantee of upstream completeness beyond cursor exhaustion or future workload. |
| A9 | Pass on reviewed HEAD: CI 9/9 and HTTP add-on 1/1. Documentation covers defaults, lifecycle, local storage, migration, deletion/pins, security and manual testing. No production changes observed in reviewed diff; production state was not independently inspected. |

## 3. Regression and code quality

- `client.py:355–484`, `search.py:257–289`: extracted validation and raw page traversal preserve W1 public page cap, response shape, cursor checks, dedup order, projection, integer REST radius and exact local filtering. The public `modified` order is the intended isolated extension. Scanner's different dedup ordering is necessary to consider all eligible observations, not a regression.
- `monitor.py:105–209`: extracted observation merge and diff reproduce the previous native implementation, including price comparison, sorting and native membership field. Native DB/schema and tool contracts are unchanged.
- `tracked_searches.py:103–128,216–323` and `tracked_snapshots.py:71–180`: short SQLite transactions, explicit FK enforcement, atomic snapshot/status, no transaction across HTTP; SQL metadata pagination and item_count avoid unnecessary payload reads. Active scan identifier and revision are small, purpose-specific state, not a general recovery subsystem.
- `scanner.py:51–131`, `http_entrypoint.py:31–105`, Docker/Compose: two processes plus minimal supervisor only when enabled; no extra service, no worker per session. Existing Docker restart and bounded shutdown are appropriate. No need for scheduler framework, distributed locks, durable attempts or additional health machinery.
- `webhooks.py:94–154`: small direct HTTP implementation appropriate for wake-up semantics. No shared webhook abstraction, outbox, broker or delivery guarantee.

No meaningful redundant REST calls or unnecessary major abstraction found.

## 4. Resource efficiency (verified original Actions logs)

Live workflow [47721203337](https://github.com/onogai/agent-switchboard-wallapop/actions/runs/47721203337), commit `73ef30fb81726500e160020712afb921ba747224`, 2026-12-07 UTC:

| Metric | Value |
|---|---:|
| Queries / pages / HTTP attempts | 14 / 238 / 238 |
| HTTP errors / 429 | 0 / 0 |
| Eligible observations / distinct union | 1,367 / 977 |
| Cross-query duplicates | 390 |
| Total scan time / pacing | 474.18 s / 2 s |
| Snapshot JSON / measured DB file | 862,274 / 905,216 bytes |
| 30 days at four snapshots/day, item payload only | 103,472,880 bytes |
| Benchmark process peak RSS | 58,584 KiB |
| LLM calls during scanning | 0 |

At a six-hour completion-relative interval this is approximately 2.1% scan duty cycle for one tracked search. The runtime is dominated by deliberate pacing. Storage estimate excludes overhead/pins and assumes constant payload; measured RSS is not idle or target container RSS. No evidence for changing full-scan strategy, adding parallelism, compressing or normalizing history, or replacing SQLite.

## 5. Optional improvements / follow-up (not defects)

- Small local duplication: enable-flag parsing exists in both `http_entrypoint.py:17–21` and `tracked_searches.py:21–25`; condition values are repeated in typed schemas. Keep as is unless changing these contracts; no new abstraction justified for a few lines.
- The scanner and public search both apply geographic filtering/projection, with deliberately different dedup ordering. Do not combine the entire result processing loops just to remove a few lines. The shared validation and iterator already prevent the expensive or meaningful duplication.
- Webhook matching currently uses the existing full diff, and snapshot paging loads full JSON for a selected snapshot. At measured scale the simple implementation is appropriate. Revisit only if profiling real workload shows a bottleneck.
- During W5, measure idle and peak container RSS on target ARM64 and check actual Core install/configuration and consumer trigger. No production migration is implied by this review. A combined scanner test injecting a malformed late page could strengthen A2/A4 evidence (parser, repeated cursor, failure and atomic publication are already individually covered); not a gate.

Explicitly **not recommended**: early stopping by modified/newest/time filter; reliable delivery, replay or retry; stronger handling of hypothetical disable-during-scan or network-failure races; distributed scheduling; schema redesign. These add complexity without a demonstrated benefit for this monitoring use case.

## 6. CI verification on reviewed HEAD

- [CI 47724513901](https://github.com/onogai/agent-switchboard-wallapop/actions/runs/47724513901): success, 9/9 jobs (Python 3.10–3.14, package, Windows/Linux/macOS binaries).
- [HTTP add-on 47724513915](https://github.com/onogai/agent-switchboard-wallapop/actions/runs/47724513915): success, actual Docker image, bearer authentication and autonomous scanner integration. Original job log confirms singleton, two MCP sessions, autonomous completion, shutdown/restart, worker failure, disabled mode, post-commit webhook and missed-signal diff.
- [Live 47721203337](https://github.com/onogai/agent-switchboard-wallapop/actions/runs/47721203337): success; independently read log with query-level measurements, union and both modified checks.

**Recommendation:** merge W2–W4 as reviewed. Proceed to W5 separately. No additional code changes requested.
