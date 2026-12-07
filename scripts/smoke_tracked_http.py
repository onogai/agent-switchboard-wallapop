"""Real hardened Docker image + actual MCP sessions; deterministic offline REST."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

NAME = "wallapop-tracked-http-test"
URL = "http://127.0.0.1:18769/mcp"
FIXTURE = Path(__file__).resolve().parents[1] / "tests/fixtures/tracked_http"


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


async def wait_for(predicate, seconds=35):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        await asyncio.sleep(.2)
    raise AssertionError("timed out waiting for integration condition")


async def ready():
    def probe():
        try:
            urllib.request.urlopen(URL, timeout=1)
        except urllib.error.HTTPError as error:
            return error.code == 401
        except (OSError, urllib.error.URLError):
            return False
    await wait_for(probe)


def process_count(module):
    # Read actual process argv inside the image (no procps dependency).
    code = """import os,sys
count=0
for name in os.listdir('/proc'):
    if not name.isdigit(): continue
    try:
        args=open('/proc/'+name+'/cmdline','rb').read().split(b'\\0')
    except OSError: continue
    if b'-m' in args and sys.argv[1].encode() in args: count+=1
print(count)
"""
    return int(docker("exec", NAME, "python", "-c", code, module))


def start(state, token_file, enabled):
    docker("run", "-d", "--name", NAME, "--user", f"{os.getuid()}:{os.getgid()}",
           "--read-only", "--tmpfs", "/tmp:rw,nosuid,noexec,size=128m",
           "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
           "-p", "127.0.0.1:18769:8768",
           "-v", f"{state}:/data", "-v", f"{token_file}:/run/secrets/mcptoken:ro",
           "-v", f"{FIXTURE}:/fixtures:ro", "-e", "PYTHONPATH=/fixtures",
           "-e", f"WALLAPOP_TRACKED_MONITOR_ENABLED={enabled}",
           "wallapop-http:test")


async def call(client, tool_name, **args):
    result = await client.call_tool(tool_name, args)
    assert not result.is_error, tool_name
    data = result.structured_content or json.loads(result.content[0].text)
    assert data["ok"], (tool_name, data)
    return data


async def main():
    with tempfile.TemporaryDirectory() as root:
        state = Path(root) / "data"
        state.mkdir(mode=0o700)
        key = Path(root) / "mcptoken"
        key.write_text(secrets.token_urlsafe(48))
        key.chmod(0o600)
        token = key.read_text()
        def client():
            return Client(StreamableHttpTransport(URL, headers={"Authorization": "Bearer " + token}))
        def status(sid):
            with sqlite3.connect(state / "tracked-searches.sqlite3") as db:
                db.row_factory = sqlite3.Row
                return dict(db.execute("SELECT * FROM tracked_searches WHERE id=?", (sid,)).fetchone())
        def count(sid):
            with sqlite3.connect(state / "tracked-searches.sqlite3") as db:
                return db.execute("SELECT count(*) FROM snapshots WHERE tracked_search_id=?", (sid,)).fetchone()[0]
        try:
            start(state, key, "true")
            await ready()
            await wait_for(lambda: process_count("wallapop_mcp.scanner") == 1)
            assert process_count("wallapop_mcp.http_entrypoint") == 1
            async with client() as a, client() as b:
                first = await call(a, "tracked_search_create", name="first", queries=[{"keywords": "test"}])
                sid = first["id"]
                assert (await call(b, "tracked_search_get", search_id=sid))["id"] == sid
                assert process_count("wallapop_mcp.scanner") == 1
            # No MCP sessions: observe actual worker completion from disk.
            await wait_for(lambda: count(sid) == 1)
            assert status(sid)["last_success_at"]
            async with client() as a:
                result = await call(a, "tracked_search_list_snapshots", search_id=sid)
                assert result["total"] == 1 and result["items"][0]["unique_items"] == 1
                slow = await call(a, "tracked_search_create", name="interrupt", queries=[{"keywords": "slow"}])
                slow_id = slow["id"]
            await wait_for(lambda: status(slow_id)["active_scan_id"])
            docker("stop", "-t", "15", NAME)
            assert docker("inspect", "-f", "{{.State.ExitCode}}", NAME) == "0"
            assert count(slow_id) == 0
            docker("start", NAME)
            await ready()
            await wait_for(lambda: count(slow_id) == 1)
            assert count(sid) == 1
            async with client() as a:
                assert (await call(a, "tracked_search_get", search_id=slow_id))["last_success_at"]
            assert process_count("wallapop_mcp.scanner") == 1
            # Unexpected child exit must take down the container, not leave a
            # silently healthy gateway without autonomous monitoring.
            docker("exec", NAME, "python", "-c", """
import os, signal
for p in os.listdir('/proc'):
    if not p.isdigit(): continue
    try:
        args = open('/proc/'+p+'/cmdline','rb').read().split(b'\\0')
    except OSError:
        continue
    if b'-m' in args and b'wallapop_mcp.scanner' in args:
        os.kill(int(p), signal.SIGKILL)
        break
else:
    raise RuntimeError('scanner not found')
""")
            await wait_for(lambda: docker("inspect", "-f", "{{.State.Running}}", NAME) == "false")
            assert docker("inspect", "-f", "{{.State.ExitCode}}", NAME) == "1"
            docker("rm", NAME)
            # The flag off must preserve state and execute the gateway as PID1.
            start(state, key, "false")
            await ready()
            assert process_count("wallapop_mcp.scanner") == 0
            assert process_count("wallapop_mcp.http_entrypoint") == 0
            async with client() as a:
                names = {t.name for t in await a.list_tools()}
                assert "item_search" in names and not any(n.startswith("tracked_search_") for n in names)
            assert count(sid) == 1 and count(slow_id) == 1
            docker("rm", "-f", NAME)
            print("PASS singleton, two MCP sessions, autonomous completion, shutdown/restart, worker failure, disabled mode")
        finally:
            subprocess.run(["docker", "logs", "--tail", "40", NAME], check=False)
            subprocess.run(["docker", "rm", "-f", NAME], check=False)


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), 150))
