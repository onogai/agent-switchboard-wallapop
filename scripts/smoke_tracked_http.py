"""Real hardened Docker image + actual MCP sessions; deterministic offline REST."""
import asyncio
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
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


def server_process_count():
    # Read actual process argv inside the image (no procps dependency).
    code = """import os
count=0
for name in os.listdir('/proc'):
    if not name.isdigit(): continue
    try:
        args=open('/proc/'+name+'/cmdline','rb').read().split(b'\\0')
    except OSError: continue
    if b'-m' in args and b'wallapop_mcp.http_entrypoint' in args: count+=1
print(count)
"""
    return int(docker("exec", NAME, "python", "-c", code))


def start(state, token_file, enabled):
    docker("run", "-d", "--name", NAME, "--user", f"{os.getuid()}:{os.getgid()}",
           "--read-only", "--tmpfs", "/tmp:rw,nosuid,noexec,size=128m",
           "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
           "-p", "127.0.0.1:18769:8768", "--add-host", "host.docker.internal:host-gateway",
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
        (state / "session.json").write_text(json.dumps({"__Secure-next-auth.session-token": "fixture-cookie"}))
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
        received = []
        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                sid = self.path.removeprefix("/wake/")
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                received.append((sid, body, count(sid), status(sid)["active_scan_id"]))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *args):
                pass

        receiver = ThreadingHTTPServer(("0.0.0.0", 0), Receiver)
        receiver_thread = threading.Thread(target=receiver.serve_forever, daemon=True)
        receiver_thread.start()
        try:
            start(state, key, "true")
            await ready()
            assert server_process_count() == 1
            assert not (state / "refresh-attempted").exists()
            async with client() as a:
                account = await a.call_tool("message_unread_count", {}, raise_on_error=False)
                assert account.is_error
            assert (state / "refresh-attempted").exists()
            docker("exec", NAME, "python", "-c",
                   "import shutil; assert not shutil.which('node') and not shutil.which('supergateway')")
            async with client() as a, client() as b:
                first = await call(a, "tracked_search_create", name="first", queries=[{"keywords": "test"}],
                                   enabled=False)
                sid = first["id"]
                webhook = f"http://host.docker.internal:{receiver.server_port}/wake/{sid}"
                subscription = await call(a, "tracked_search_set_subscription", search_id=sid,
                                          url=webhook, event_types=["new", "price_drop"])
                assert subscription["configured"] and "url" not in subscription
                assert (await call(b, "tracked_search_get_subscription", search_id=sid)) == subscription
                assert (await call(b, "tracked_search_get", search_id=sid))["id"] == sid
                await call(a, "tracked_search_update", search_id=sid, enabled=True)
            # No MCP sessions: observe actual worker completion from disk.
            await wait_for(lambda: count(sid) == 1)
            assert status(sid)["last_success_at"]
            await wait_for(lambda: len(received) == 1)
            assert received == [(sid, b"", 1, None)]
            async with client() as a:
                result = await call(a, "tracked_search_list_snapshots", search_id=sid)
                assert result["total"] == 1 and result["items"][0]["unique_items"] == 1
                await call(a, "tracked_search_set_checkpoint", search_id=sid, name="consumer",
                           snapshot_id=result["items"][0]["snapshot_id"])
                await call(a, "tracked_search_scan", search_id=sid)
            await wait_for(lambda: count(sid) == 2)
            async with client() as a:
                assert len(received) == 1
                assert (await call(a, "tracked_search_delete_subscription", search_id=sid))["deleted"]
                await call(a, "tracked_search_update", search_id=sid, queries=[{"keywords": "changed"}])
            await wait_for(lambda: count(sid) == 3)
            async with client() as a:
                latest = (await call(a, "tracked_search_list_snapshots", search_id=sid))["items"][0]["snapshot_id"]
                baseline = (await call(a, "tracked_search_list_checkpoints", search_id=sid))["checkpoints"][0]["snapshot_id"]
                diff = await call(a, "tracked_search_compare_snapshots", search_id=sid,
                                  from_snapshot_id=baseline, to_snapshot_id=latest, kinds=["new"])
                assert diff["total"] == 1 and diff["items"][0]["id"] == "changed-item"
                assert not (await call(a, "tracked_search_get_subscription", search_id=sid))["configured"]
                assert len(received) == 1
                slow = await call(a, "tracked_search_create", name="interrupt", queries=[{"keywords": "slow"}])
                slow_id = slow["id"]
            await wait_for(lambda: status(slow_id)["active_scan_id"])
            async with client() as a, client() as b:
                # The foreground REST call deliberately blocks; local status and
                # the tracked DB must still be responsive on the other client.
                blocked = asyncio.create_task(call(a, "item_search", keywords="foreground"))
                await asyncio.sleep(.2)
                local = await asyncio.wait_for(call(b, "tracked_search_get", search_id=slow_id), 2)
                assert local["running"]
                assert not blocked.done()
                await blocked
            # A second slow scan ensures shutdown really interrupts collection.
            async with client() as a:
                interrupt = await call(a, "tracked_search_create", name="shutdown", queries=[{"keywords": "blocked"}])
                interrupt_id = interrupt["id"]
            await wait_for(lambda: (state / "blocked-request").exists())
            assert status(interrupt_id)["active_scan_id"]
            stopped_at = time.monotonic()
            docker("stop", "-t", "15", NAME)
            assert time.monotonic() - stopped_at < 15
            assert docker("inspect", "-f", "{{.State.ExitCode}}", NAME) in ("0", "143")
            assert count(interrupt_id) == 0
            docker("start", NAME)
            await ready()
            await wait_for(lambda: count(interrupt_id) == 1)
            assert count(slow_id) == 1
            assert count(sid) == 3
            async with client() as a:
                assert (await call(a, "tracked_search_get", search_id=slow_id))["last_success_at"]
            assert server_process_count() == 1
            # Trigger an unexpected scanner exception in the test-only REST fixture.
            async with client() as a:
                await call(a, "tracked_search_create", name="fatal", queries=[{"keywords": "fatal"}])
            await wait_for(lambda: docker("inspect", "-f", "{{.State.Running}}", NAME) == "false")
            assert docker("inspect", "-f", "{{.State.ExitCode}}", NAME) == "1"
            docker("rm", NAME)
            # The flag off must preserve state and keep the native server.
            start(state, key, "false")
            await ready()
            assert server_process_count() == 1
            async with client() as a:
                names = {t.name for t in await a.list_tools()}
                assert "item_search" in names and not any(n.startswith("tracked_search_") for n in names)
            assert count(sid) == 3 and count(slow_id) == 1 and count(interrupt_id) == 1
            assert len(received) == 1
            docker("rm", "-f", NAME)
            fresh = Path(root) / "disabled"
            fresh.mkdir(mode=0o700)
            start(fresh, key, "false")
            await ready()
            async with client() as a:
                assert len(await a.list_tools()) == 36
            assert not (fresh / "tracked-searches.sqlite3").exists()
            assert not (fresh / "tracked-searches.scanner.lock").exists()
            docker("rm", "-f", NAME)
            print("PASS native HTTP, shared process, concurrent calls, autonomous completion, shutdown/restart, worker failure, disabled mode, post-commit webhook and missed-signal diff")
        finally:
            receiver.shutdown()
            receiver.server_close()
            receiver_thread.join(timeout=2)
            subprocess.run(["docker", "logs", "--tail", "40", NAME], check=False)
            subprocess.run(["docker", "rm", "-f", NAME], check=False)


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), 210))
