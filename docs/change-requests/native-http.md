# Change Request — Native HTTP transport

Status: proposed, revision 1.  
Baseline: W2–W4 merged at `69b9ff54b9f7992c7f6c6d17add3302e5c965362` (PR #7).  
Scope: transport and process lifecycle only; before production migration and W5 Tasks integration.

## 1. Goal

Wallapop is now an autonomous service, not just a stdio adapter. Replace the Node.js/Supergateway bridge and custom process supervisor with the existing Python MCP SDK's native Streamable HTTP transport. Run one Python server process with one optional background scanner. Reduce deployment complexity, image size and per-session process overhead. Keep the public tool and storage contracts unchanged.

The current Dockerfile installs Node.js solely for Supergateway. Each stateful MCP session starts a separate Python process, while the tracked scanner runs in another supervised process. The existing `build_server()` already separates tool registration from stdio transport. Reuse it rather than rewriting the MCP service.

## 2. Requirements

- **R1 — Native HTTP:** use the existing Python MCP SDK's supported native HTTP/ASGI interface, with the smallest necessary server/auth integration. Preserve `0.0.0.0:8768/mcp`, Streamable HTTP compatibility with Core, the existing mandatory bearer token file and rejection of missing/wrong credentials. Keep installer manifest, private network, UID/GID, mounts, security settings and state layout compatible. No new public port, service or framework unless demonstrably necessary.
- **R2 — One process:** remove Supergateway, Node.js and the custom HTTP supervisor from the runtime image. Use one server worker with one application-owned optional scanner thread, independent of MCP sessions. Start/stop it with server lifecycle, not individual requests. Keep the existing default-enabled global flag; when false, expose no tracked tools and start no scanner or tracked DB. Preserve standalone CLI and stdio behavior (neither starts a scanner).
- **R3 — Client and concurrency:** reuse existing tool registration and client serialization. The scanner owns its own anonymous Wallapop client; it must not share authenticated client state or hold the foreground client lock during scans. Ensure blocking HTTP/SQLite/pacing work does not block the HTTP event loop. Preserve independent foreground and scanner pacing (currently process-local 1s and scanner 2s defaults); remove the scanner's mutation of the global pacing setting in the shared process. Prefer the smallest explicit separation of rate-limit state, not a new scheduling abstraction. Keep local status, snapshots and configuration responsive during a scan.
- **R4 — Lifecycle:** reuse the existing scanner loop, scheduling, recovery and singleton protection. Preserve current stop/interruption/publication semantics. An unexpected scanner exit must not leave a silently healthy service with autonomous monitoring dead; use the server lifecycle and existing Docker restart policy rather than new recovery infrastructure. Handle ordinary SIGTERM within the existing bounded container shutdown policy, including a blocked network request. No new early cancellation, retries, or delivery guarantees.
- **R5 — Compatibility:** preserve all 51 tool names, schemas, annotations, write gates, result/error shapes and tool instructions; 36 tools with monitoring disabled. Keep all existing SQLite data, native saved searches, checkpoints, webhook behavior and account/session persistence. Do not copy token state or reinitialize history on upgrade. Native CLI/stdio packaging remains supported. Stateless HTTP is preferred if the existing SDK and Core support it without contract regression; otherwise use native session management. No new application-level session abstraction.
- **R6 — Scope boundary:** no Tasks webhook receiver, new REST business endpoints, database migrations, generic event bus, changes to search behavior or consolidation with other add-ons. Keep future HTTP endpoints possible, but implement only what is needed now.

## 3. Acceptance

- **A1:** existing Python test matrix/package/binary CI passes. Compare MCP catalog and representative result/error shapes against merged baseline. Verify authenticated and rejected HTTP requests, repeated independent Core-compatible MCP sessions, concurrent calls, and disabled-mode catalog. Preserve existing HTTP smoke and offline Docker lifecycle/webhook acceptance; replace assertions tied to obsolete subprocess topology with behavioral assertions.
- **A2:** in the actual hardened image, verify one server process and at most one scanner, autonomous scans with no connected MCP client, responsive local MCP calls during scans, manual scan, post-commit webhook, unchanged checkpoints, restart/interruption and scanner failure behavior, disabled mode without tracked state creation. Confirm no Node.js/Supergateway in final image.
- **A3:** verify foreground vs scanner pacing independently with deterministic tests; one must not change the other's configured interval. Preserve existing REST requests/pagination and exact radius behavior.
- **A4:** install from the feature branch on Lima ARM64 using Core, then verify 51-tool discovery and one small real tracked search (e.g. the previous ASUS TUF query: Málaga, 10.5 km, EUR 150–800). Verify snapshot, repeat scan/diff/checkpoint and persistence across restart. Do not rerun the 14-query benchmark unless a search regression is suspected. No production changes.
- **A5:** record comparable container RAM/CPU (idle and while scanning, with comparable session activity) and image size before/after. Baseline Lima sample: tracked-search container 141.7–151.2 MiB RAM, 554 MB image, 0.11% CPU at one idle sample. These are illustrative snapshots, not hard thresholds. Report actual gain and any tradeoffs; no speculative optimization or target imposed before measurement.

## 4. Implementation guidance

First inspect the pinned/selected SDK's actual transport, authentication, synchronous tool dispatch and lifespan interfaces. Reuse patterns from existing Python add-ons where applicable, but do not migrate SDK or redesign the tool layer merely to copy them. Keep the change reviewable: native HTTP entrypoint and lifecycle, pacing isolation, Docker/CI/docs. Remove obsolete supervisor-only code/tests once equivalent behavior is covered.

Before coding, state the selected SDK interface, how blocking tools and scanner execute, how independent pacing is preserved, and how shutdown/worker failure are handled. Flag any incompatibility rather than silently changing the contract. Independent review and Lima acceptance precede production deployment.
