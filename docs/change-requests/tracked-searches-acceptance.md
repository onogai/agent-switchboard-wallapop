# Tracked searches — implementation and acceptance evidence

Implementation branch: feat/tracked-searches. CR revision 2 plus agreed clarifications.
No production tracked/native definitions, tasks, Core or Tasks addon changed.
W5 integration and W6 cleanup are excluded.

## Stage evidence

| Stage | Commit / evidence |
|---|---|
| W2 | a462295, test fixes through d2b5751 |
| W3.1 | 1cf2bf0, green CI d2b5751 |
| W3.2 | 0833cf4, CI 47720024094 and HTTP 47720024095 passed |
| W3.3 | fd3d842, CI 47721251091 and HTTP 47721251276 passed |
| Live A8 | 73ef30f, tracked-live workflow 47721203337 passed |
| W4 | f3f1072, CI 47722696667 (9/9) / HTTP 47722696590 passed |
| Completeness review | afb2c0a, CI 47723746622 (9/9) / HTTP 47723746594 passed |

The HTTP integration uses the actual hardened Docker image and independent
MCP sessions with a test-only offline REST fixture. It validates singleton,
autonomous publication, interrupted restart, worker exit, disabled mode,
persistent state, and authenticated MCP. It is not a production deployment.

Commands: python -m pytest -q; docker build -f packaging/http/Dockerfile
-t wallapop-http:test .; python scripts/smoke_http.py (URL, key, catalog);
python scripts/smoke_tracked_http.py; python scripts/check_tracked_live.py.
The latter two require fastmcp==4.1.4. The live test uses anonymous public
REST and disposable state, not the existing task or production DB.

## A8: complete live scan, 7 December 2026 UTC

Run: https://github.com/onogai/agent-switchboard-wallapop/actions/runs/47721203337
Commit: 73ef30fb81726500e160020712afb921ba747224.
Criteria copied read-only from wallapop-gaming-laptops-direct:
Málaga 36.7213/-4.4214, radius 200 km, EUR 150–800, newest, no time filter,
standard fields. All cursors exhausted. Scanner pacing 2 s between starts.

| Query | Pages | Unique within query | Seconds |
|---|---:|---:|---:|
| portátil gaming | 25 | 504 | 48.18 |
| ASUS TUF | 16 | 131 | 32.00 |
| ASUS ROG | 19 | 293 | 38.06 |
| Lenovo Legion | 16 | 62 | 31.94 |
| Lenovo LOQ | 16 | 11 | 32.05 |
| HP Omen | 16 | 53 | 32.00 |
| HP Victus | 16 | 41 | 31.97 |
| Acer Nitro | 16 | 43 | 32.01 |
| MSI portátil | 18 | 178 | 35.94 |
| RTX 4060 portátil | 16 | 16 | 32.00 |
| RTX 4070 portátil | 16 | 1 | 31.99 |
| RTX 5050 portátil | 16 | 0 | 32.14 |
| RTX 5060 portátil | 16 | 0 | 31.87 |
| RTX 3060 portátil | 16 | 34 | 32.01 |
| Total / union | 238 | 977 | 474.18 |

1,367 eligible observations, 390 cross-query duplicates; no within-query
duplicates, price conflicts, outside-radius/unknown-location removals,
HTTP errors or 429s. All 238 HTTP attempts returned 200. One successful
complete snapshot, including full descriptions where available.
Payload 862,274 bytes; DB file 905,216 bytes at measurement.
At four scans per day, 30 days: 103,472,880 bytes item payload assuming
constant size (excludes SQLite overhead, checkpoint pins, WAL/free pages).
Benchmark process peak RSS 58,584 KiB (~57.2 MiB); this is not idle
scanner or container RAM. Idle/peak on target ARM64 host not measured.
Public MCP and CLI modified checks each returned 40 results, passed.
No LLM orchestration required. No evidence requiring incremental scans.

## W4 verification scope

Local actual HTTP receiver tests cover all three supported event types,
combined filters, first snapshot, no match/unchanged, post-commit visibility,
one empty POST, no account headers/proxies, failure/timeout/redirect,
subscription removal/replacement/disable including disable-reenable,
checkpoint recovery and safe output. Socket timeout is 10 seconds;
DNS resolution is OS-managed, not a strict end-to-end deadline.
No durable outbox, replay, retry or external notification on failed scans.

The recorded live workload is pinned to W3.3; W4 changes only post-commit
notification, not query collection. Final W4 regression passed at f3f1072.
The completeness-review commit afb2c0a also passed full CI, including
historical schema migrations, fractional radius boundary tests, additional
diff/checkpoint cases and the container-to-HTTP-receiver webhook test.

## Final self-review

Keep the existing scan invalidation at publication and the existing network
failure handling. Earlier scan cancellation and additional network failure
hardening were explicitly deemed unnecessary for this monitoring workload.
The final cleanup only avoids reading snapshot item JSON when returning
publication metadata or validating a checkpoint target, and removes an
unused import. No contract, schema, scheduling or delivery changes.
No production migration or Tasks trigger integration is implied.
