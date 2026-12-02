"""Runtime: owns the live Simulator and lets the topology be replaced while serving.

* ``DeviceRouter`` serves ``/devices/<name>/...`` by looking the device app up
  per request, so topology changes take effect immediately.
* Devices that declare a ``port`` get their own HTTP listener; listeners are
  started/stopped as devices are added/removed (``sync_servers``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
from typing import Any

import uvicorn
from fastapi import FastAPI

from .simulator import Simulator, TopologyError

log = logging.getLogger("fabricsim")


DAY0_KEYS = ("config_db", "initial_config", "roce_qos", "bonds")


def day0(spec: dict[str, Any]) -> dict[str, Any]:
    """The parts of a device spec that define its initial configuration."""
    out = {k: spec.get(k) for k in DAY0_KEYS}
    out["nic_addresses"] = [
        {k: n.get(k) for k in ("name", "address", "gateway", "vlan")}
        for n in spec.get("nics") or [] if isinstance(n, dict)]
    return out


class _NoSignalServer(uvicorn.Server):
    """Device listeners must not steal SIGINT/SIGTERM from the control server."""

    @contextlib.contextmanager
    def capture_signals(self):  # type: ignore[override]
        yield


class Runtime:
    def __init__(self, sim: Simulator, host: str = "127.0.0.1", control_port: int | None = None,
                 log_level: str = "warning"):
        self.sim = sim
        self.host = host
        self.control_port = control_port
        self.log_level = log_level
        self.device_apps: dict[str, FastAPI] = {n: d.build_app() for n, d in sim.devices.items()}
        self.serve_device_ports = False
        self.port_map: dict[int, str] = {}
        self.port_errors: dict[str, str] = {}
        self._listeners: dict[tuple[str, int], tuple[str, Any, Any]] = {}
        self._sync_lock = asyncio.Lock()
        self.generation = 0

    # ---- topology replacement ------------------------------------------
    def check_spec(self, spec: dict[str, Any]) -> Simulator:
        new = Simulator(spec)
        seen: dict[int, str] = {}
        for d in new.devices.values():
            for label, port in (("port", d.port), ("netconf_port", getattr(d, "netconf_port", None)),
                                ("gnmi_port", getattr(d, "gnmi_port", None)),
                                ("ssh_port", getattr(d, "ssh_port", None))):
                if port is None:
                    continue
                port = int(port)
                if not 1 <= port <= 65535:
                    raise TopologyError(f"{d.name}: {label} {port} out of range")
                if port == self.control_port:
                    raise TopologyError(f"{d.name}: {label} {port} is used by the control API")
                if port in seen:
                    raise TopologyError(f"{d.name}: {label} {port} already used by {seen[port]}")
                seen[port] = f"{d.name} ({label})"
        return new

    def apply(self, spec: dict[str, Any], preserve_state: bool = True) -> Simulator:
        new = self.check_spec(spec)
        if preserve_state:
            old = self.sim
            for name, d in new.devices.items():
                od = old.devices.get(name)
                # carry live state only when the spec's day-0 config for this device is unchanged:
                # a device with new initial config (e.g. a different example topology) starts fresh
                if od is not None and od.type == d.type and day0(od.spec) == day0(d.spec):
                    try:
                        d.import_state(od.export_state())
                    except Exception as e:  # noqa: BLE001 - keep fresh state if incompatible
                        log.warning("could not carry state of %s: %s", name, e)
            old_links = {frozenset((l.a, l.b)): l.up for l in old.links}
            for l in new.links:
                l.up = old_links.get(frozenset((l.a, l.b)), True)
        self.sim = new
        self.device_apps = {n: d.build_app() for n, d in new.devices.items()}
        self.generation += 1
        if self.serve_device_ports:
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().create_task(self.sync_servers())
        return new

    # ---- per-device listeners ----------------------------------------------
    def _port_app(self, port: int):
        runtime = self

        async def app(scope, receive, send):
            if scope["type"] == "lifespan":
                msg = await receive()
                while msg["type"] != "lifespan.shutdown":
                    if msg["type"] == "lifespan.startup":
                        await send({"type": "lifespan.startup.complete"})
                    msg = await receive()
                await send({"type": "lifespan.shutdown.complete"})
                return
            name = runtime.port_map.get(port)
            dapp = runtime.device_apps.get(name) if name else None
            if dapp is None:
                await send({"type": "http.response.start", "status": 503,
                            "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"device removed from topology"})
                return
            await dapp(scope, receive, send)

        return app

    def _desired(self) -> dict[tuple[str, int], str]:
        want: dict[tuple[str, int], str] = {}
        for n, d in self.sim.devices.items():
            if d.port:
                want[("http", int(d.port))] = n
            if getattr(d, "netconf_port", None) and d.type == "srx":
                want[("netconf", int(d.netconf_port))] = n
            if getattr(d, "gnmi_port", None) and d.type == "sonic":
                want[("gnmi", int(d.gnmi_port))] = n
            if getattr(d, "ssh_port", None):
                want[("ssh", int(d.ssh_port))] = n
        return want

    async def sync_servers(self) -> None:
        """Start/stop listeners (HTTP, NETCONF/SSH, gNMI/gRPC) to match the topology."""
        async with self._sync_lock:
            desired = self._desired()
            self.port_map = {p: n for (k, p), n in desired.items() if k == "http"}
            self.port_errors = {}
            for key in [k for k, (name, *_rest) in self._listeners.items() if desired.get(k) != name]:
                await self._stop_listener(key)
            for key, name in desired.items():
                if key in self._listeners:
                    continue
                kind, port = key
                try:
                    if kind == "http":
                        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                            s.bind((self.host, port))
                        server = _NoSignalServer(uvicorn.Config(self._port_app(port), host=self.host, port=port,
                                                                log_level=self.log_level, lifespan="off"))
                        task = asyncio.get_running_loop().create_task(self._run(server, name))
                        self._listeners[key] = (name, server, task)
                    elif kind == "netconf":
                        from .netconf import start_netconf
                        self._listeners[key] = (name, await start_netconf(self, name, self.host, port), None)
                    elif kind == "gnmi":
                        from .gnmi_server import start_gnmi
                        self._listeners[key] = (name, await start_gnmi(self, name, self.host, port), None)
                    elif kind == "ssh":
                        from .ssh_server import start_ssh
                        self._listeners[key] = (name, await start_ssh(self, name, self.host, port), None)
                except (OSError, RuntimeError) as e:
                    msg = getattr(e, "strerror", None) or str(e)
                    prev = self.port_errors.get(name)
                    err = f"cannot listen on {kind} {self.host}:{port}: {msg}"
                    self.port_errors[name] = f"{prev}; {err}" if prev else err

    async def _stop_listener(self, key: tuple[str, int]) -> None:
        name, server, task = self._listeners.pop(key)
        kind = key[0]
        with contextlib.suppress(Exception):
            if kind == "http":
                server.should_exit = True
                await asyncio.wait_for(task, 5)
            elif kind in ("netconf", "ssh"):
                server.close()
                await server.wait_closed()
            elif kind == "gnmi":
                await server.stop(0.5)

    async def _run(self, server: uvicorn.Server, name: str) -> None:
        try:
            await server.serve()
        except BaseException as e:  # noqa: BLE001 - uvicorn may sys.exit on bind errors
            self.port_errors[name] = f"listener stopped: {e!r}"

    async def stop_servers(self) -> None:
        for key in list(self._listeners):
            await self._stop_listener(key)

    def listening(self) -> dict[str, int]:
        return {name: port for (kind, port), (name, *_r) in self._listeners.items() if kind == "http"}

    def listening_all(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for (kind, port), (name, *_r) in self._listeners.items():
            out.setdefault(name, {})[kind] = port
        return out


class DeviceRouter:
    """ASGI app mounted at /devices that dispatches to the current device apps."""

    def __init__(self, runtime: Runtime):
        self.runtime = runtime

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return
        root = scope.get("root_path", "")
        path = scope["path"]
        sub = path[len(root):] if path.startswith(root) else path
        name, _, _rest = sub.lstrip("/").partition("/")
        dapp = self.runtime.device_apps.get(name)
        if dapp is None:
            body = f'{{"detail": "unknown device {name}"}}'.encode()
            await send({"type": "http.response.start", "status": 404,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": body})
            return
        await dapp(dict(scope, root_path=f"{root}/{name}"), receive, send)
