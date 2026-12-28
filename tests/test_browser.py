"""The online demo runs the simulator in the browser, without a server (fabricsim/browser.py)."""

import asyncio
import json
import subprocess
import sys

from conftest import ROOT

from fabricsim.browser import BrowserSim


def test_runs_without_the_network_libraries():
    """uvicorn, asyncssh, grpcio and protobuf are not loaded in the browser."""
    code = ("import sys\n"
            "for m in ('uvicorn', 'asyncssh', 'grpc', 'google.protobuf', 'websockets'): sys.modules[m] = None\n"
            "import asyncio\n"
            "from fabricsim.browser import BrowserSim\n"
            "print(asyncio.run(BrowserSim('default').request('GET', '/sim/status'))[0])")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert (out.returncode, out.stdout.strip()) == (0, "200"), out.stderr


def test_requests():
    async def run():
        sim = BrowserSim("evpn-irb-vrf")
        status, text = await sim.request("GET", "/sim/reachability/matrix?protocol=tcp&port=443")
        assert status == 200 and json.loads(text)

        status, text = await sim.request("POST", "/sim/reachability",
                                         json.dumps({"source": "gpu01", "destination": "internet"}))
        assert status == 200 and json.loads(text)["reachable"] is True

        status, text = await sim.request("GET", "/sim/devices/nope/config")
        assert (status, json.loads(text)) == (404, {"detail": "unknown device nope"})

    asyncio.run(run())


def test_applying_a_topology_starts_no_listeners():
    async def run():
        sim = BrowserSim("default")
        spec = json.loads((await sim.request("GET", "/sim/examples/vlans-l2"))[1])["spec"]
        assert (await sim.request("PUT", "/sim/topology/spec", json.dumps(spec)))[0] == 200
        status = json.loads((await sim.request("GET", "/sim/status"))[1])
        assert status["name"] == spec["name"]
        assert all(d["listening"] == {} and not d["listen_error"] for d in status["devices"])

    asyncio.run(run())


def test_terminal_channel():
    async def run():
        out, closed = [], asyncio.Event()
        ch = BrowserSim("default").connect("/sim/devices/leaf1/terminal?cols=100&rows=30", out.append, closed.set)
        ch.send(json.dumps({"type": "input", "data": "show version\r"}))
        ch.send(json.dumps({"type": "input", "data": "exit\r"}))
        await asyncio.wait_for(closed.wait(), 10)
        assert "SONiC Software Version" in "".join(out) and "logout" in "".join(out)

        closed.clear()
        ch = BrowserSim("default").connect("/sim/devices/leaf1/terminal", out.append, closed.set)
        ch.close()
        await asyncio.wait_for(closed.wait(), 10)

    asyncio.run(run())
