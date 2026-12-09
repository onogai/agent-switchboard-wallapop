"""No account/network calls: check auth, MCP contract and a local tool."""
import asyncio
import json
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport


def initialize_wire(url, token, payload):
    """Read the actual initialize result from JSON or legacy SSE transport."""
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
               "Authorization": "Bearer " + token}
    with urllib.request.urlopen(urllib.request.Request(url, payload, headers), timeout=10) as response:
        if response.headers.get_content_type() == "application/json":
            return json.load(response)["result"]
        for line in response:
            if line.startswith(b"data:"):
                return json.loads(line[5:])["result"]
    raise AssertionError("no MCP initialize result")


async def compare_baseline(url, baseline, token, payload):
    current_init = initialize_wire(url, token, payload)
    old_init = initialize_wire(baseline, token, payload)
    assert current_init["instructions"] == old_init["instructions"]
    assert current_init["serverInfo"] == old_init["serverInfo"]

    async def contract(endpoint):
        async with Client(StreamableHttpTransport(endpoint, headers={"Authorization": "Bearer " + token})) as client:
            tools = {t.name: t.model_dump(mode="json", by_alias=True, exclude_none=True)
                     for t in await client.list_tools()}
            results = {}
            for name, args in (
                ("account_status", {}),
                ("tracked_search_list", {}),
                ("tracked_search_get", {"search_id": "missing-fixture"}),
                ("message_unread_count", {}),
            ):
                result = await client.call_tool(name, args, raise_on_error=False)
                results[name] = {
                    "error": result.is_error,
                    "structured": result.structured_content,
                    "content": [c.model_dump(mode="json", by_alias=True, exclude_none=True) for c in result.content],
                }
            return tools, results

    old_tools, old_results = await contract(baseline)
    tools, results = await contract(url)
    assert tools.keys() == old_tools.keys()
    for name in tools:
        assert tools[name] == old_tools[name], f"wire contract changed: {name}"
    for name in results:
        assert results[name] == old_results[name], f"result/error changed: {name}"
    print(f"PASS baseline wire comparison: {len(tools)} complete schemas/annotations, instructions, {len(results)} results/errors")


async def main():
    url = sys.argv[1]
    token = Path(sys.argv[2]).read_text().strip()
    payload = json.dumps({"jsonrpc":"2.0","id":1,"method":"initialize","params":{
        "protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"smoke","version":"1"}}}).encode()
    for auth in ("", "Bearer invalid"):
        headers = {"Accept":"application/json, text/event-stream","Content-Type":"application/json"}
        if auth:
            headers["Authorization"] = auth
        try:
            urllib.request.urlopen(urllib.request.Request(url, payload, headers), timeout=10)
        except urllib.error.HTTPError as error:
            assert error.code == 401, error.code
        else:
            raise AssertionError("Unauthenticated request accepted")
    expected = set(json.loads(sys.argv[3]))
    assert expected, "No tools registered"
    assert {"saved_search_list", "saved_search_results", "saved_search_scan"} <= expected
    start = time.monotonic()
    async with Client(StreamableHttpTransport(url, headers={"Authorization":"Bearer "+token})) as client:
        names = {tool.name for tool in await client.list_tools()}
        assert names == expected, (names - expected, expected - names)
        for _ in range(2):
            result = await client.call_tool("account_status", {})
            assert not result.is_error
            data = result.structured_content or json.loads(result.content[0].text)
            assert data["writes_enabled"] is True
            assert data["logged_in"] is False
    print(f"PASS auth, {len(names)} tools, repeated local status; {time.monotonic()-start:.2f}s")
    for index in range(2):
        start = time.monotonic()
        async with Client(StreamableHttpTransport(url, headers={"Authorization": "Bearer " + token})) as client:
            result = await client.call_tool("account_status", {})
            assert not result.is_error
            data = result.structured_content or json.loads(result.content[0].text)
            assert data["writes_enabled"] is True
            assert data["logged_in"] is False
        print(f"PASS fresh session {index+1}; {time.monotonic()-start:.2f}s")
    if len(sys.argv) > 4:
        await compare_baseline(url, sys.argv[4], token, payload)


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), 60))
