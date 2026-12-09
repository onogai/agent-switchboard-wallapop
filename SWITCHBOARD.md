# HTTP and Switchboard deployment

The Python package, CLI and native stdio MCP remain independent. The HTTP image uses
the Python MCP SDK's native stateless Streamable HTTP and a mandatory key file.
One server process serves all MCP clients and owns the optional scanner thread.

## Install

Switchboard (from its checkout):

```sh
./switchboard addon install https://github.com/onogai/agent-switchboard-wallapop.git
```

Standalone (non-root Docker operator):

```sh
git clone --recurse-submodules https://github.com/onogai/agent-switchboard-wallapop.git
cd agent-switchboard-wallapop
./install_standalone.sh
```

After updating the checkout, run `git submodule update --init --recursive`.
Both entry points use the same deployment code. The package owns its state
directory and bearer token; Switchboard registers the source. Integrated
deployment publishes no host port. Standalone exposes only
`http://127.0.0.1:8768/mcp` and defaults to
`$HOME/.local/share/switchboard-addons/wallapop`.
The integrated state is `<deployment-root>/addons/<instance>/state`.
`SWITCHBOARD_ADDON_STATE_DIR` can select an absolute standalone state directory.

## Credentials and migration

The separate MCP credential is in `state/secrets/mcptoken` (0600).
Wallapop session and credential files, SQLite histories and scanner lock
remain in `state/data/` (mounted at /data). Use an existing session or
native CLI login with `WALLAPOP_CONFIG_DIR` pointed there. Stop the
container before external login/logout or replacing session files; opening
a new MCP session does not reload them. The native HTTP server loads
credentials locally and refreshes only on account operations. Do not expose
write-enabled MCP publicly.

Production migration from the legacy layout is separate; do not copy live
SQLite files or concurrently refresh the same account from two instances.
The existing session adoption utility can be used from a trusted checkout
with the container stopped as part of the migration procedure. No old
installer commands are supported by this package.

## Saved-search monitoring

The local history is account-scoped in the existing persistent `/data` mount. Before enabling the scheduled task, run the diagnostic below in the updated add-on container, with other Wallapop callers paused. It reads real search pages, uses a temporary monitoring database, prints only aggregate timings and field counts (not tokens, listing contents or cursor values), then verifies replay without upstream calls.

```sh
python -m wallapop_mcp.benchmark_monitor
```

Use `--second-scan` for a second fresh scan. Gateway tool calls have a 60-second deadline in current Switchboard Core; compare full-scan wall time with that deadline, including shared REST pacing and concurrent scanner activity. For larger search sets, use explicit search_ids and stable per-selection run IDs, or raise the upstream deadline after measuring. Do not change the monitoring rule until the live scan is validated.


## Local tracked searches

Defaults are unchanged: enabled scanner, 2 seconds shared REST pacing,
30 days retention. To override them, create optional
`state/settings.json` (0600) owned by the deployment user:

```json
{"monitor_enabled": true, "rate_pace": 2, "retention_days": 30}
```

All fields are optional. Set `monitor_enabled` to false to hide tracked
tools without deleting their data. Redeploy to apply changes (standalone:
rerun its installer). These settings translate to the existing native HTTP
environment variables; the direct Docker/CLI interfaces are unchanged.
See [tracked searches](docs/TRACKED_SEARCHES.md).

## Deployment test

`python3 scripts/smoke_deployment.py` with
`SWITCHBOARD_TEST_DEPLOYMENT_DOCKER=1` on an isolated non-root Docker host.
No external marketplace calls or real account are needed.
