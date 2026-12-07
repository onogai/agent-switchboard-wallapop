# AGENTS.md — driving wallapop-mcp from an AI agent

MCP server + CLI + Python library for Wallapop, **one codebase**
(`pip install wallapop-mcp`): the MCP server and the CLI both call the
`wallapop_mcp` package, so a fix lands once. Two jobs:

- **[Flow A — buy & negotiate](#flow-a--buy--negotiate)**: search, make offers, haggle a price down.
- **[Flow B — sell](#flow-b--sell)**: publish, edit, reply to buyers, accept/decline offers.

Read **[Login](#login--session)** first, then the flow you need, then the
**[tool reference](#mcp-tool-reference)**.

## Interfaces

| | MCP server | CLI | Library |
|---|---|---|---|
| Entry | `wallapop-mcp` / `python -m wallapop_mcp.mcp_server` | `wallapop` | `import wallapop_mcp` |
| Transport | stdio MCP (tools) | shell commands | Python calls |
| Writes | need `--allow-writes` | always available | always available |

All three share `wallapop_mcp`. Public reads (search, item, seller, categories)
need **no account**; inbox, offers, purchases/sales and every write need a
**session**. Ad-hoc API call:
`client, _ = wallapop_mcp.build_client(); client._authed("GET"|"PUT"|…, path, body=?, extra_headers=?)`.

## Login / session

The tools never log in; you give them an existing session (stored outside the
repo in `~/.config/wallapop-mcp/`). Create one with the CLI:

| Method | Command | Use when |
|---|---|---|
| Email + password | `wallapop login you@mail.com` (prompts) | normal account |
| Browser wizard | `wallapop login --wizard` (needs `pip install 'wallapop-mcp[browser]' && playwright install chromium`) | Google login / browser-only session |
| Import Firefox | `wallapop login --browser firefox` | already logged in to wallapop.com in Firefox |
| Paste cookies | `wallapop login --cookies-file cookies.txt` | any browser (copy the `Cookie:` header from DevTools) |

**Headless agents:** `login you@mail.com` and `--wizard` need a TTY/GUI. Use
**`--cookies-file`** or set **`WALLAPOP_ACCESS_TOKEN`** (+ optional
`WALLAPOP_REFRESH_TOKEN`). The MCP server takes `--session <dir|file>` (default
`~/.config/wallapop-mcp`, or `WALLAPOP_CONFIG_DIR`) or the same env var; writes need `--allow-writes`.
Check state with no network: `wallapop session` / the `account_status` tool. For the HTTP add-on, stop it before external login/logout or session-file replacement and start it again afterward; new MCP sessions do not reload credentials. See [HTTP deployment](SWITCHBOARD.md).

## Flow A — buy & negotiate

1. **Search** — `wallapop search "nintendo switch" --city galicia --max-price 200 --order price_low_to_high`
   (MCP: `item_search`; anchor precisely with `latitude`+`longitude`). `wallapop deals "<kw>"` ranks bargains vs the median.
2. **Inspect** — `wallapop show <item-id|url|slug>` (`item_get`) and `wallapop show <seller-id>` (`seller_get`) before committing.
3. **Offer** — `wallapop offer <item> --price 30` (MCP `offer_create`; `offer_create` does not buy or pay).
4. **Negotiate** — watch with `wallapop replies --conversation <id>` (`message_get_conversation`) and `wallapop offer status [<conv>]` (`offer_get_status`); respond with `wallapop offer accept|decline|counter <offer_id> [--price 34]` (`offer_respond` / `offer_counter`).
5. **Close** — accept at the agreed price; Wallapop then drives checkout/shipping (no payment step here).

Anchor your first offer below target and move up in small steps; `offer_get_status` shows the current amount in play.

## Flow B — sell

1. **Publish** — `wallapop publish <photos_dir> --summary "<title ≤50>" --price 42 --condition as_good_as_new [--brand Nulea --model M512]`.
   Library/MCP let you set the category: `client.publish(photo_paths=[…], title=…, price=42, category_leaf_id="10311", condition="as_good_as_new", description=…)` / `my_listing_publish`. **Use the right `category_leaf_id`** (mice `10311`, keyboards `10312`; find it from a comparable item's `taxonomy[-1].id`). `color` is optional — only pass it where the category has a color attribute.
   In ChatGPT, pass attached images to `my_listing_publish.photo_files`. ChatGPT's file parameter handling supplies an OpenAI file object with `download_url` and `file_id`; a bare `file_...` ID sent directly to this server has no download URL. Clients that expose file inputs as strings may pass a `data:image/jpeg;base64,...` (also PNG/WebP) value. `photo_paths` is for paths on the MCP server only. Do not use both. The server accepts at most 10 JPEG, PNG, or WebP photos (15 MB each), converts them to JPEG, and removes temporary files after the call. On success `item_id` is the internal identifier for edit/delete; `public_id` and `url` are available when the create response includes the public slug. Otherwise call `item_get(item_id)` to get the URL. On a partial result inspect the already-created listing before any retry.
2. **Edit** — `wallapop edit <item> --price 169 --title "…"` (`my_listing_edit`). Lowering the price notifies users who favourited the item. Success is silent.
3. **Reply to a buyer** (seller side) — reply **by conversation id**; messaging by `item_id` 403s on your own item: `wallapop message --conversation <id> --text "…"` (MCP `message_send` with `conversation_id`).
4. **Handle offers** — `wallapop offer status`, then `wallapop offer accept <offer_id>` / `decline` / `counter --price 34`. Accept commits the sale (buyer then pays).
5. **Lifecycle** — `wallapop reserve|sold|delete <item>` (`my_listing_reserve` / `my_listing_mark_sold` / `my_listing_delete`). Use the 12-character internal `item_id` from my_listing_publish/item_search/item_get, or the complete public URL. The trailing numeric ID alone cannot be resolved reliably. A public listing URL is the slug (`.../item/<slug>-<numericid>`), not the bare internal id (which 404s in a browser).

## MCP tool reference

51 tools with tracked monitoring enabled (36 otherwise). The 21 writes (13 otherwise) appear only with `--allow-writes`.

**Reads:** `account_status`, `item_search`, `item_get`, `seller_get`, `category_list`, `message_list_conversations`, `message_get_conversation`, `message_unread_count`, `account_list_purchases`, `account_list_sales`, `offer_get_constraints`, `offer_get_status`, `seller_list_items`, `account_list_favorites`, `saved_search_list`, `saved_search_results`, `saved_search_check`, `saved_search_scan`, `saved_search_list_snapshots`, `saved_search_get_snapshot`, `saved_search_compare_snapshots`, `saved_search_list_checkpoints`, `saved_search_set_checkpoint`.

**Writes:** `account_set_favorite`, `message_send`, `offer_create`, `offer_respond`, `offer_counter`, `my_listing_publish`, `my_listing_edit`, `my_listing_reserve`, `my_listing_mark_sold`, `my_listing_pause`, `my_listing_delete`, `saved_search_create`, `saved_search_delete`.

**Sniping / alerts:** `saved_search_create` stores a search (its existing saved-search filters (not the redesigned ordinary search contract))
so Wallapop notifies new matches; `saved_search_check` finds the id of an existing one and
`saved_search_delete` deletes it. CLI: `wallapop alert save|check|hits|remove`.

For recurring monitoring call `saved_search_scan(run_id, search_ids?, max_pages_per_search=20)` to capture a complete immutable snapshot. Reuse run_id for retries. Scanning never advances checkpoints. Use `saved_search_list_checkpoints` to resolve your named pointer; if missing, read the whole snapshot with `saved_search_get_snapshot` or explicitly establish an initial checkpoint according to your policy. Otherwise compare the pointer to the new snapshot using `saved_search_compare_snapshots`. Consume all pages before calling `saved_search_set_checkpoint(name, snapshot_id)` after successful processing and delivery. Serialize runs sharing one checkpoint; separate consumers use separate names. Rewind explicitly or compare any historical pair with the same selection. A changed set of saved searches or filters is flagged; not_observed does not mean sold. Conflicting or unknown prices are not evidence of price drops. Account-scoped SQLite history is retained without automatic pruning. Old baseline tables are untouched but cannot reconstruct complete snapshots; the first new capture starts snapshot history. This changes the monitoring response contract; migrate consumers before deployment.

`item_search` returns an object containing `items`, count, pages_scanned, has_more, next_cursor and diagnostics. Use `detail_level` (minimal/standard/full) or `fields`. Continue with identical filters and the returned cursor. No implicit enrichment or item limit. See [Search contract](docs/SEARCH.md). Native saved_search_results retains its existing contract.

Results are JSON. Writes may be partial or unknown — inspect the returned state
before retrying; there is no checkout or payment.

## API quirks (handled by the library — good to know)

- **`publish` + optional attributes.** Some categories reject unsupported
  `brand`, `model`, or `color` with `400 INVALID_ATTRIBUTE`. The client omits
  these when unspecified; pass a value only when the selected leaf category
  supports it. A failed publish now returns HTTP status and allowlisted
  validation details from Wallapop when available.
- **`edit` state read.** The versioned edit GET (`Accept:
  application/vnd.upload-v2+json`) now returns `406`; `edit_item` reads a plain
  `GET /items/<id>` and maps the live shape (attributes under `type_attributes`,
  category under `taxonomy[-1].id`, price under `price.cash.amount`,
  `description` as `{"original": …}` — re-sent as a plain string).
- **Seller replies.** `message_send`/`ensure_conversation` POST a buyer→seller
  conversation and 403 on your own item; `reply_to_conversation` (used by
  `message_send` + `conversation_id`) publishes straight to the existing channel.
- **No "offer to favouriters".** Only buyer→seller offers exist; the API exposes
  the favourite count, never who favourited. Lowering the price is the nudge.

## File map

- `wallapop_mcp/client.py` — API client (`search`, `item`, `publish`, `edit_item`, `send_offer`, `reply_to_conversation`, …).
- `wallapop_mcp/mcp_server.py` — the MCP server (all tools delegate here).
- `wallapop_mcp/cli/` — the `wallapop` CLI. `wallapop_mcp/{config,http,models,ids,session}.py` — supporting modules.
- `tests/` — pytest suite (library, CLI, MCP). `docs/ENDPOINTS.md` — raw endpoint research.
