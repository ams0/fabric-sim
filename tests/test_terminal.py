"""Browser terminal WebSocket: built-in console fallback and the SSH bridge."""

import asyncio
import json
import socket
import threading

import pytest
import yaml
from fastapi.testclient import TestClient

from conftest import ROOT
from fabricsim.app import build_control_app
from fabricsim.runtime import Runtime
from fabricsim.simulator import Simulator
from fabricsim.terminal import LineEditor


_pending: dict[int, str] = {}


def read_until(ws, needle, limit=400):
    """Read frames until ``needle`` appears. Output after the needle is kept for the next call,
    so a prompt that arrives in the same frame as earlier output is not lost."""
    buf = _pending.pop(id(ws), "")
    for _ in range(limit):
        if needle in buf:
            break
        m = ws.receive()
        if m.get("type") == "websocket.close":
            break
        buf += m.get("text") or (m.get("bytes") or b"").decode(errors="replace")
    if needle not in buf:
        raise AssertionError(f"{needle!r} not received; got {buf[-500:]!r}")
    cut = buf.index(needle) + len(needle)
    _pending[id(ws)] = buf[cut:]
    return buf[:cut]


def send(ws, data):
    ws.send_text(json.dumps({"type": "input", "data": data}))


def test_line_editor():
    ed = LineEditor()
    echo, lines = ed.feed("show vlx\x7fan\r")
    assert lines == ["show vlan"] and echo.startswith("show vlx\b \b")
    _, lines = ed.feed("\x1b[A\r")  # history recall
    assert lines == ["show vlan"]
    assert ed.feed("abc\x03")[1] == [None]


def test_builtin_console_fallback(ctl):
    with ctl.websocket_connect("/sim/devices/leaf1/terminal?cols=120&rows=30") as ws:
        out = read_until(ws, "admin@leaf1:~$ ")
        assert "built-in console" in out and "SONiC" in out
        send(ws, "show version\r")
        out = read_until(ws, "admin@leaf1:~$ ")
        assert "SONiC Software Version: SONiC.202405" in out and "\r\n" in out
        send(ws, "exit\r")
        assert "logout" in read_until(ws, "logout")


def test_terminal_powered_off_and_unknown(ctl):
    ctl.post("/sim/devices/gpu01/power", json={"action": "off"})
    with ctl.websocket_connect("/sim/devices/gpu01/terminal") as ws:
        assert "not running" in read_until(ws, "not running")
    with ctl.websocket_connect("/sim/devices/nope/terminal") as ws:
        assert "unknown device" in read_until(ws, "unknown device")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live():
    spec = yaml.safe_load((ROOT / "topologies" / "default.yaml").read_text())
    for d in spec["devices"]:
        for k in ("port", "gnmi_port", "netconf_port", "ssh_port"):
            d.pop(k, None)
        if d["name"] in ("fw1", "gpu03"):
            d["ssh_port"] = free_port()
    rt = Runtime(Simulator(spec), host="127.0.0.1")
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    asyncio.run_coroutine_threadsafe(rt.sync_servers(), loop).result(15)
    yield rt
    asyncio.run_coroutine_threadsafe(rt.stop_servers(), loop).result(15)
    loop.call_soon_threadsafe(loop.stop)


def test_ssh_bridge(live):
    ctl = TestClient(build_control_app(live))
    with ctl.websocket_connect("/sim/devices/fw1/terminal?cols=100&rows=30") as ws:
        out = read_until(ws, "root@fw1> ")
        assert "Connecting to fw1 (ssh -p" in out and "JUNOS" in out
        ws.send_text(json.dumps({"type": "resize", "cols": 140, "rows": 40}))
        send(ws, "configure\r")
        read_until(ws, "root@fw1# ")
        send(ws, "set system ntp server 192.0.2.7\r")
        send(ws, "commit and-quit\r")
        assert "commit complete" in read_until(ws, "commit complete")
    assert "192.0.2.7" in live.sim.devices["fw1"].committed["system"]["ntp"]["server"]
    with ctl.websocket_connect("/sim/devices/gpu03/terminal") as ws:
        read_until(ws, "ubuntu@gpu03:~$ ")
        send(ws, "nvidia-smi -L\r")
        assert "NVIDIA H200" in read_until(ws, "GPU 7:")
        read_until(ws, "ubuntu@gpu03:~$ ")
        ws.send_text(json.dumps({"type": "resize", "cols": 150, "rows": 45}))  # must not reprint the prompt
        send(ws, "hostname\r")
        out = read_until(ws, "gpu03\r\n")
        assert "ubuntu@gpu03:~$ ubuntu@gpu03:~$" not in out
