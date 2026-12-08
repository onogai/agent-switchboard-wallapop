#!/usr/bin/env python3
"""Exercise the actual package installers; no Wallapop API or account."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
LABEL = "com.switchboard.addon.state"
CLIENT = """
import json,sys,urllib.request,urllib.error
from pathlib import Path
p=json.load(sys.stdin)
url=p["url"]
token=Path("/run/secrets/mcptoken").read_text().strip()
headers={"Accept":"application/json, text/event-stream","Content-Type":"application/json"}
def rpc(method, params, auth=token):
    h=headers | ({"Authorization":"Bearer "+auth} if auth else {})
    req=urllib.request.Request(url,json.dumps({"jsonrpc":"2.0","id":1,
        "method":method,"params":params}).encode(),h)
    with urllib.request.urlopen(req,timeout=10) as response:
        return json.load(response)["result"]
init={"protocolVersion":"2025-06-18","capabilities":{},
      "clientInfo":{"name":"native-deployment-smoke","version":"1"}}
for invalid in ("","invalid"):
    try:
        rpc("initialize",init,invalid)
    except urllib.error.HTTPError as error:
        assert error.code==401
    else:
        raise AssertionError("Invalid bearer accepted")
headers["MCP-Protocol-Version"]=rpc("initialize",init)["protocolVersion"]
catalog={t["name"] for t in rpc("tools/list",{})["tools"]}
assert len(catalog)==p["count"], catalog
def call(name,args):
    result=rpc("tools/call",{"name":name,"arguments":args})
    assert not result.get("isError"), name
    return result.get("structuredContent") or json.loads(result["content"][0]["text"])
status=call("account_status",{})
assert status["writes_enabled"] is True and status["logged_in"] is False
if p["count"]==51:
    if p.get("create"):
        data=call("tracked_search_create",{"name":"deployment fixture",
            "queries":[{"keywords":"offline fixture"}],"enabled":False})
        assert data["ok"] and not data["enabled"]
        p["id"]=data["id"]
    searches=call("tracked_search_list",{})["searches"]
    assert [s["id"] for s in searches]==([p["id"]] if p.get("id") else [])
    if p.get("id"):
        data=call("tracked_search_get",{"search_id":p["id"]})
        assert data["ok"] and not data["enabled"]
        assert data["queries"][0]["keywords"]=="offline fixture"
else:
    assert not any(n.startswith("tracked_search_") for n in catalog)
print(p.get("id") or "")
"""


def run(*args, env=None, data=None, fail=False):
    p = subprocess.run([str(x) for x in args], cwd=ROOT, env=env, input=data,
                       text=True, capture_output=True, timeout=600)
    if bool(p.returncode) != fail:
        print(p.stderr)
        raise RuntimeError(f"{Path(args[0]).name} exit {p.returncode}, expected failure={fail}")
    return p.stdout.strip()


def containers(name, state):
    return run("docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={name}",
               "--filter", f"label={LABEL}={state}").split()


def deploy(name, state, network, standalone=False, fail=False):
    env = os.environ | {"SWITCHBOARD_ADDON_INSTANCE_NAME": name,
                        "SWITCHBOARD_ADDON_STATE_DIR": str(state),
                        "SWITCHBOARD_NETWORK": network,
                        "HOST_UID": str(os.getuid()), "HOST_GID": str(os.getgid())}
    run(ROOT / ("install_standalone.sh" if standalone else "install_addon.sh"), env=env, fail=fail)


def check(name, state, network, *, standalone=False, count=51, **payload):
    container, = containers(name, state)
    row, = json.loads(run("docker", "inspect", container))
    assert row["State"]["Health"]["Status"] == "healthy"
    assert row["Config"]["User"] == f"{os.getuid()}:{os.getgid()}"
    assert row["Config"]["Labels"]["com.docker.compose.service"] == name
    host = row["HostConfig"]
    assert host["ReadonlyRootfs"] and not host["Privileged"] and host["CapDrop"] == ["ALL"]
    assert "no-new-privileges:true" in host["SecurityOpt"]
    mounts = {m["Destination"]: m for m in row["Mounts"] if m["Type"] != "tmpfs"}
    assert set(mounts) == {"/data", "/run/secrets/mcptoken"}
    assert mounts["/data"]["Source"] == str(state / "data") and mounts["/data"]["RW"]
    assert mounts["/run/secrets/mcptoken"]["Source"] == str(state / "secrets/mcptoken")
    assert not mounts["/run/secrets/mcptoken"]["RW"]
    assert name in row["NetworkSettings"]["Networks"][network]["Aliases"]
    ports = row["NetworkSettings"]["Ports"]
    if standalone:
        assert ports["8768/tcp"] == [{"HostIp": "127.0.0.1", "HostPort": "8768"}]
    else:
        assert not any(ports.values())
    return run("docker", "exec", "-i", container, "python", "-c", CLIENT,
               data=json.dumps(dict(url=f"http://{name}:8768/mcp", count=count, **payload)))


def main():
    assert os.environ.get("SWITCHBOARD_TEST_DEPLOYMENT_DOCKER") == "1"
    assert os.getuid() > 0 and os.getgid() > 0
    assert not run("docker", "ps", "-aq") and not run("docker", "volume", "ls", "-q")
    name = "wallaci" + uuid4().hex[:8]
    local = name + "s"
    network, local_network = name + "net", local + "net"
    with tempfile.TemporaryDirectory(prefix="wallapop-deploy-") as directory:
        state, standalone = Path(directory) / name, Path(directory) / local
        run("docker", "network", "create", network)
        try:
            deploy(name, state, network)
            sid = check(name, state, network, create=True)
            assert sid
            token = state / "secrets/mcptoken"
            original = token.read_bytes()
            db = state / "data/tracked-searches.sqlite3"
            assert db.is_file()
            # Preserve a fake browser session without attempting account auth.
            run("docker", "stop", *containers(name, state))
            session = state / "data/session.json"
            session.write_text('{"__Secure-next-auth.session-token":"offline-fixture"}\n')
            session.chmod(0o600)
            saved = session.read_bytes()
            deploy(name, state, network)
            check(name, state, network, id=sid)
            assert session.read_bytes() == saved and token.read_bytes() == original
            print("PASS 51 real MCP tools, bearer auth, retained session and local tracked search", flush=True)

            config = state / "settings.json"
            config.write_text('{"monitor_enabled":false}\n')
            config.chmod(0o600)
            deploy(name, state, network)
            check(name, state, network, count=36)
            assert db.is_file() and token.read_bytes() == original
            config.unlink()
            deploy(name, state, network)
            check(name, state, network, id=sid)
            print("PASS retained configuration and scanner disable/re-enable", flush=True)

            run("docker", "stop", *containers(name, state))
            token.rename(token.with_suffix(".saved"))
            deploy(name, state, network, fail=True)
            assert not token.exists()
            token.with_suffix(".saved").rename(token)
            db.rename(db.with_suffix(".saved"))
            deploy(name, state, network, fail=True)
            assert not db.exists()
            db.with_suffix(".saved").rename(db)
            deploy(name, state, network)
            check(name, state, network, id=sid)
            print("PASS missing retained token/database rejected; corrected retry", flush=True)

            deploy(local, standalone, local_network, standalone=True)
            check(local, standalone, local_network, standalone=True)
            assert (standalone / "secrets/mcptoken").read_bytes() != original
            print("PASS standalone installer, distinct bearer, isolated catalog and loopback port", flush=True)
        finally:
            for n, s in ((name, state), (local, standalone)):
                ids = containers(n, s)
                if ids:
                    run("docker", "rm", "-f", "-v", *ids)
            networks = run("docker", "network", "ls", "--format", "{{.Name}}").splitlines()
            for n in (network, local_network):
                if n in networks:
                    run("docker", "network", "rm", n)
            assert not run("docker", "ps", "-aq") and not run("docker", "volume", "ls", "-q")


if __name__ == "__main__":
    main()
