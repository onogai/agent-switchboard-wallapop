# Independent code review — Native HTTP transport (revision 2)

Date: 2026-12-07  
Reviewed implementation: `0a929c55fa3361175dcacc084e7829eb8c49c1f5` (`refactor/native-http`)  
Baseline: `69b9ff54b9f7992c7f6c6d17add3302e5c965362` (merged W2–W4)  
Requirements: [native-http.md](native-http.md), R1–R6 and A1–A5.

**Verdict: changes requested before production; architecture accepted.** One P2 implementation regression, two incomplete automated acceptance items and pending Lima/resource acceptance. No P0/P1 implementation defect identified. This is a source review and inspection of successful CI logs, not an independently executed Docker/Lima run. No production operation or source-code change was made.

## Summary

The chosen architecture is appropriate: one native SDK server, one optional application-owned scanner thread, one shared process-wide REST pacing timeline. Removing Node, Supergateway, subprocess groups and scanner-specific pacing is a genuine simplification. Existing client, MCP tools, scanner loop, SQLite transactions and webhook implementation are reused. Keep this design; no new recovery service, session abstraction, scheduler, queue, priority mechanism or database migration is warranted.

## Confirmed implementation finding

### P2 — Startup credential refresh is now coupled to autonomous monitoring and runs outside the server shutdown lifecycle

References: `wallapop_mcp/http_entrypoint.py:38–51`; `mcp_server.py:70–83`; `session.py:57–65, 81–95`; `tokens.py:refresh_if_expired`; `client.py:refresh_web_session, try_refresh`; `http.py:_send`.

The new entrypoint initializes the foreground account client before constructing/running Uvicorn and before starting the scanner. That is not necessarily a local file read: a browser-cookie-only session can mint a token and an expired or near-expired stored token can trigger a real network refresh. A transport failure can propagate from this path and terminate startup; a slow request can delay startup past the normal shutdown window. The application has not yet entered Uvicorn's signal handling or lifespan, so the 5-second graceful shutdown and scanner join do not cover this path. In the actual image Python is PID 1; during a blocked pre-server network call an ordinary Docker stop can have to resort to SIGKILL.

In the baseline, the gateway could start and its anonymous scanner could operate without any authenticated stdio session being initialized. Consequently a temporary failure of the account refresh endpoint could affect account calls without preventing public tracked-search monitoring. With the new layout the same failure can take down the entire add-on or cause restart churn. This is relevant to unattended operation with a persistent account and routine token expiry, not a hypothetical multi-instance scenario. A normal HTTP authentication rejection is distinct from a transport exception; the latter is the concrete propagation path.

Recommendation: keep startup credential loading, but avoid mandatory remote refresh in the pre-server entrypoint. Reuse existing on-demand refresh where possible, or otherwise handle this initialization in the managed lifecycle with an explicit bounded/failure policy that does not make anonymous monitoring depend on an account refresh. Preserve account credentials, persistence and honest account status (including cookie-only sessions); do not silently discard credentials or invent a second client/session architecture. Add a focused regression test with expired/browser credentials and a failing or blocked refresh, exercising scanner availability and stop behavior. This is a source-confirmed control-flow regression; the exact container exit code has not been reproduced independently.

## Automated acceptance gaps (not confirmed functional defects)

### P2 / A3 — Shared limiter works by inspection, but the specified integration proof is missing

The limiter itself is unchanged: both independent clients call `http_request` / `http_request_raw`, whose `_send` reserves a slot before each attempt, including retry and category requests. The short lock is released before sleep/network. Scanner no longer mutates `RATE_PACE`. HTTP config is 2s and CLI/stdio remain 1s by default. Local tracked DB/webhook operations bypass it. No independent limiter or duplicate HTTP implementation was introduced.

However, `tests/test_http.py:test_concurrent_callers_reserve_one_timeline` invokes only `_pace()` twice. Retry tests are single-caller. The hardened Docker fixture replaces `Wallapop._request` entirely (`tests/fixtures/tracked_http/sitecustomize.py`), so the concurrent smoke test never traverses `_send` or the limiter. It cannot catch accidental scanner pacing bypass or prove that local MCP calls leave the same timeline unchanged.

Add one deterministic test at the actual transport seam (stub urlopen/clock rather than replacing the client request method): foreground and scanner requests, one retry/category request, shared reservations and a local tracked MCP read leaving the limiter unchanged. Reuse existing fixtures and pacing code; do not redesign the limiter or require strict scheduling precision beyond the agreed reservation semantics.

### P2 / A1–A2 — Complete transport contract and blocked-shutdown evidence

Existing HTTP smoke checks authentication, tool names, account status and fresh sessions. Its expected names are generated from the candidate's own registration dictionaries; baseline source comparison confirms the only MCP-server code change is the tracked DB filename constant. The same SDK registration and instructions strongly support compatibility, but no baseline-to-candidate wire comparison of input/output schemas, annotations, instructions and representative errors is recorded. Add a small one-off comparison or acceptance output with identical dependency versions, not a new contract framework.

The scanner Docker fixture blocks for 4s per request, shorter than `SCANNER_JOIN_SECONDS=5`. It verifies interrupted scan recovery, but not the explicitly intended daemon fallback when a request outlives the join. The active claim may also be observed before network I/O actually starts. A single synchronized fixture that blocks past the join and checks bounded stop/no partial publication/recovery would close this gap. Active foreground HTTP shutdown (including writes) is not independently verified; no claim of failure is made for that path. The current successful tests should be retained.

## Requirement assessment

| Requirement | Assessment |
|---|---|
| R1 Native HTTP | Meets by inspection and Docker CI. Native MCP SDK 2.3.0, stateless JSON responses, same endpoint and manifest, mandatory file-backed bearer middleware using constant-time token comparison, no added public port. Existing hardening and mounts unchanged. Core-specific live validation pending A4. |
| R2 One process | Meets. One Uvicorn worker; optional scanner starts in lifespan, not a session. No Node/Supergateway in HTTP image. Global disabled flag hides tracked tools, skips worker/state; CLI/stdio unchanged. Legacy homelab packaging intentionally retained. |
| R3 Client/concurrency | Design meets; A3 test gap above. Foreground client serialized by existing lock; scanner uses its own anonymous Wallapop instance without access token, cookie or persistence callback. Existing REST helper shared. No lock added across scanner network I/O; foreground serialization is explicitly required. CI demonstrates local tracked status responsive during simultaneous slow scanner and foreground calls. |
| R4 Lifecycle | Runtime design meets normal tested paths: singleton flock, unexpected scanner exit requests server shutdown/nonzero exit, bounded join and recovery on next startup, existing restart policy. P2 startup regression and long-block test gap above. |
| R5 Compatibility | Tool functions, registrations, annotations, instructions, storage schema, checkpoint and webhook implementation unchanged by source diff. 51/36 tool counts confirmed in CI. Long-lived credential behavior and offline external CLI login/logout documented. Startup refresh finding and wire-comparison/live acceptance pending. |
| R6 Scope | Meets. No new business REST endpoints, task receiver, event bus, schema migration or change to search semantics. |

Concurrency notes: tracked SQLite operations open their own connections and reuse existing WAL/transaction fencing and recovery; no SQLite connection is passed between threads. The scanner releases its claim transaction before collecting remote pages and publication still uses the baseline fencing rules. No new duplicate-state or cross-account write path identified. Existing native saved-search operations serialize on the foreground client lock (including local native history); tracked local operations do not. This is an accepted consequence of keeping foreground client serialization, not a defect in the autonomous scanner. Do not introduce a reader/writer lock or queue without measured need.

Authentication notes: all HTTP requests are checked before entering the SDK, missing/wrong/duplicate authorization headers are rejected and token comparison is constant-time. Lifespan messages are passed through. The bearer is separate from Wallapop credentials. No apparent auth bypass or change to write gates. Existing trusted webhook URL semantics intentionally remain unchanged. No token values inspected or disclosed.

## CI and acceptance evidence

Both push workflows completed successfully for the exact reviewed SHA:

- [CI run 47733360333](https://github.com/onogai/agent-switchboard-wallapop/actions/runs/47733360333): Python 3.10–3.14 tests, package/sdist/wheel and binary builds on Ubuntu/macOS/Windows all successful. Python 3.12 job logs show MCP 2.3.0 and successful pytest completion.
- [HTTP add-on run 47733360302](https://github.com/onogai/agent-switchboard-wallapop/actions/runs/47733360302): hardened image build, bearer and 51-tool discovery, repeated local status, two fresh sessions, concurrent foreground/local calls, autonomous scans without clients, manual scan, checkpoint/diff, restart and interruption, fatal scanner exit code 1, disabled mode (including fresh state), no Node/Supergateway and post-commit webhook all passed. Inspected job 146347614844 logs, not merely the workflow badge.

| Acceptance | Status |
|---|---|
| A1 | CI passed; baseline wire catalog/result/error comparison incomplete. |
| A2 | Most offline behavior passed; genuinely long-blocked shutdown and credential startup failure not covered. Actual Core deployment not established. |
| A3 | Existing pacing and retry tests passed; end-to-end shared reservation and local no-slot assertion missing. |
| A4 | Pending: no recorded Lima ARM64 installation through Core, small live Málaga/10.5 km/EUR 150–800 tracked search, repeat/diff/checkpoint and restart persistence on the reviewed branch. |
| A5 | Pending: no comparable before/after idle/scanning RAM, CPU or image size report found in the reviewed tree/CI. Do not assert an actual resource saving from the architectural change alone. |

A4/A5 are acceptance activities, not implementation defects. Run only the agreed small live search; the 14-query benchmark is unnecessary in the absence of a search regression. Record the workload/session count and units for comparable resource measurements; the CR baseline is illustrative, not a performance threshold.

## Optional improvements (not blockers)

- The daemon worker logs a generic fatal message without exception class; a safe class name could aid diagnosis if production logs prove insufficient. Do not log upstream bodies, criteria or credentials.
- No need to introduce an additional dependency declaration solely to mirror currently installed SDK transitives in this scoped image if the pinned SDK guarantees them; revisit only if packaging changes.
- Avoid optimizing foreground lock contention, SQLite setup or category caches without actual measurements.

## Recommendation

Keep the native HTTP architecture and the existing shared limiter. Fix the single startup lifecycle issue with a small change, close the explicit A1–A3 evidence gaps using existing tests/fixtures, then complete A4/A5 on Lima and proceed to production only after the recorded acceptance. No unrelated refactoring recommended.

Review limitations: static examination of the changed files and relevant unchanged call paths, baseline source comparison and GitHub CI evidence; no local container or real Wallapop execution, no direct runtime inspection of the SDK internals, no independent resource measurement. Report-only commit requested by the user.
