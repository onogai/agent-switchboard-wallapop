# Independent code review — Search API redesign (PR #5)

**Date:** 2026-12-05  
**Reviewed HEAD:** `c388cbc1af4725838247dcc5efbe1d9d09c02d95`  
**Branch:** `refactor/search-api`  
**CR:** [search-api-redesign.md](https://github.com/onogai/agent-switchboard-wallapop/blob/c388cbc1af4725838247dcc5efbe1d9d09c02d95/docs/change-requests/search-api-redesign.md), revision 1  
**Verdict:** CHANGES REQUIRED — narrow follow-up; no confirmed P0/P1 defects.

## Scope and method

Independent static review of PR #5 against R1–R14 and A1–A9, including client, normalization, MCP, CLI, transport changes, tests and documentation. Reviewed existing GitHub Actions results and live REST logs for the reviewed HEAD. No independent rerun of tests, authenticated saved searches or effective LLM context measurement. Reproduction scenarios below are derived from code, not independently executed. No runtime code, production or PR merge changes.

## Confirmed findings

### P2 — Category lookup error handling (R13)

Code: [client.py:483–529](https://github.com/onogai/agent-switchboard-wallapop/blob/c388cbc1af4725838247dcc5efbe1d9d09c02d95/wallapop_mcp/client.py#L483-L529).

Reproduce with a category-filtered ordinary search on a cold cache and a mocked `GET /categories` response:
- HTTP 503 with a sensitive value in the error body, e.g. a synthetic credential under an unknown key. The existing method interpolates raw response data or error_reason into ApiError.
- HTTP 200 with `{"categories":[null]}`: clean() attempts node.get() and raises AttributeError rather than a controlled API error.

Impact: unsafe diagnostic text is possible; malformed category responses produce unexpected exceptions. No actual credential leak was observed. Part of this code predates the PR, but it participates in the redesigned search path.

Recommended fix: reuse safe_error_payload/diagnostic_message and minimally validate the catalogue structure. Preserve native saved-search behavior; no new abstractions.

### P2 — CLI result filtering differs by output format (Compatibility/migration, A9)

Code: [cli/commands.py:101–122](https://github.com/onogai/agent-switchboard-wallapop/blob/c388cbc1af4725838247dcc5efbe1d9d09c02d95/wallapop_mcp/cli/commands.py#L101-L122), [481–495](https://github.com/onogai/agent-switchboard-wallapop/blob/c388cbc1af4725838247dcc5efbe1d9d09c02d95/wallapop_mcp/cli/commands.py#L481-L495).

Reproduce with a mocked search returning one active listing and one with reserved=true:
- `wallapop search laptop`: one listing.
- `wallapop search laptop --json`: two listings.
- `wallapop search laptop --csv`: two listings.

Before this PR, the CLI filtered reserved/sold listings in all formats. Impact: existing CLI consumers may unexpectedly process unavailable listings. Including reserved/sold listings in the new public Search API is not itself a defect. The issue is the undocumented CLI behavior change. Decide and document consistent intended CLI semantics; preserve deal/watch filtering and response count consistency. If the differing presentation semantics are intentional, explicitly document them rather than forcing a particular design.

### P3 — Stale CLI category documentation (R6, Compatibility/migration)

Code: [docs/USAGE.md:169–171](https://github.com/onogai/agent-switchboard-wallapop/blob/c388cbc1af4725838247dcc5efbe1d9d09c02d95/docs/USAGE.md#L169-L171).

Reproduce: `wallapop search laptop --category 24203` (nested category). Documentation promises promotion to its root, whereas the new implementation correctly rejects nested category_id. Impact: documented command fails. Fix documentation, not the new validation.

## Requirements assessment

| Requirement | Status | Evidence / qualification |
|---|---|---|
| R1 | PASS | Direct section endpoint; one ordinary search and pagination path. |
| R2 | PASS* | Inputs, page bounds and client validation; MCP signature/schema reviewed. Actual SDK argument coercion not independently tested. |
| R3 | PASS | Mapping, CSV values, geographic defaults and context parameters. |
| R4 | PASS | Server radius plus great-circle verification; missing/outside locations excluded and counted. |
| R5 | PASS | Explicit page budget; empty/short pages continue; cursor validation, deduplication and failure semantics. |
| R6 | PASS | Per-client TTL 3600s; common root resolution and incompatible/nested category rejection. |
| R7 | PASS | today passed through; both timestamps preserved. No local 24-hour assumption. |
| R8 | PASS | Search-specific normalized records, complete descriptions, nullable unknowns, no detail requests. |
| R9 | PASS | Both flags true => true; either false => false; otherwise unknown. |
| R10 | PASS | Three documented presets, same normalized representation. |
| R11 | PASS | Allowlisted explicit fields replace preset. |
| R12 | PARTIAL | Compact JSON size measurements and projections; effective MCP/LLM duplication verification outstanding. |
| R13 | PARTIAL | Ordinary result validation sound; category error handling finding above. |
| R14 | PASS | Logical pages and actual HTTP attempts distinguished in logging. |

## CI and acceptance

All five workflows for the reviewed HEAD succeeded:
- [CI — PR](https://github.com/onogai/agent-switchboard-wallapop/actions/runs/47562913688)
- [CI — push](https://github.com/onogai/agent-switchboard-wallapop/actions/runs/47562909170)
- [HTTP add-on — PR](https://github.com/onogai/agent-switchboard-wallapop/actions/runs/47562913656)
- [HTTP add-on — push](https://github.com/onogai/agent-switchboard-wallapop/actions/runs/47562909128)
- [Live public search acceptance](https://github.com/onogai/agent-switchboard-wallapop/actions/runs/47562909296)

CI covers Python 3.10–3.14, Linux/macOS/Windows executables, package build and HTTP/MCP smoke. Live log shows eight section HTTP requests and one category request; all succeeded on first attempt. No bootstrap, legacy fallback or per-listing requests.

| Live case | Returned |
|---|---:|
| ASUS TUF keyword | 39 |
| Category-only | 38 |
| Combined subcategories + 200 km | 40 |
| Multiple conditions | 29 |
| Shipping only | 40 |
| today | 40 |
| Continuation (two pages) | 80 |

| A criterion | Status | Evidence / limitation |
|---|---|---|
| A1 | PASS | Warm category cache: one logical HTTP search per page. |
| A2 | PASS | Live radius assertions; fixtures cover outside/unknown locations. |
| A3 | PASS* | Live nonempty results and tested CSV mapping/root resolution. Returned category membership not individually asserted. |
| A4 | PASS | Fixtures cover budget, empty/short pages, completion, repeated cursors, duplicates, malformed and late failures. Live continuation succeeded. |
| A5 | PASS | Presets and explicit fields tested on same normalized data, long description and no additional requests. |
| A6 | PASS | Unknowns, timestamps, shipping combinations and 800-character descriptions tested. |
| A7 | PASS* | All representative live requests completed; actual category/condition/shipping semantics not exhaustively asserted where metadata is absent. |
| A8 | PASS | Same 40 real listings measured as compact JSON; tokenizer optional. |
| A9 | PARTIAL | Existing suite green; CLI regression/migration gap noted. |

### A8 measurements

| Projection | UTF-8 bytes | Reduction vs full |
|---|---:|---:|
| full | 75,571 | — |
| standard | 32,599 | 56.9% |
| minimal | 20,923 | 72.3% |
| explicit selection | 18,283 | 75.8% |
| IDs only | 1,999 | 97.4% |

These are compact serialized response bytes, not actual LLM tokens or effective MCP context. Minimal retains full descriptions. No tokenizer dependency needed.

## Native saved searches and existing functionality

No regression identified in reviewed saved-search paths. Native saved searches retain separate bootstrap filters and legacy Item representation; existing monitor functionality is not redesigned. HTTP smoke verifies saved_search_list, saved_search_results and saved_search_scan remain registered. Existing tests pass; no authenticated live retest performed.

## Design discussions (not confirmed defects)

- **CLI default radius center:** using DEFAULT_GEO (Spain) without explicit location is compatible with the preserved CLI geographic default and R3. MCP requires explicit coordinates for radius. Do not classify this as P1 or require rejection of CLI default; clarify documentation if desired.
- **R12 verification:** CR explicitly asks to verify effective LLM context duplication. Existing script measures independently compact-serialized JSON and does not establish whether effective context duplicates text and structured representations. Actual duplication has not been demonstrated. Treat as open verification, not proven implementation defect. Verify/document within existing conventions; no unrelated Core or SDK changes and no invented token-count acceptance criterion.
- **100-page limit:** explicit, validated, documented; acceptable per CR.

## Optional improvements (non-blocking)

Avoid constructing legacy Item objects for CLI JSON/CSV, test TTL expiry, strengthen live membership assertions where upstream metadata allows, measure actual estimated tokens if appropriate. None is independently a merge blocker.

## Architecture and verdict

The redesign is proportionate: one REST path, pagination mechanism, normalized representation and projector; simple in-memory caching; no extra dependencies, infrastructure or per-item requests. No reason for a broader redesign.

**CHANGES REQUIRED** for narrow follow-up:
1. Correct category lookup errors.
2. Resolve/document intended CLI reserved/sold behavior.
3. Correct stale CLI documentation.
4. Close or explicitly resolve outstanding R12 verification without scope expansion.

No confirmed P0/P1 defects. The primary MCP search workflow appears production-ready with low observed risk; if the owner explicitly accepts the local issues and verification limitation, there is no evidence that the main production workflow would fail. Formal approval is withheld pending the above. No changes to application code or production are authorized by this report.
