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
        self._servers: dict[int, tuple[uvicorn.Server, asyncio.Task]] = {}
        self.generation = 0

    # ---- topology replacement ------------------------------------------
    def check_spec(self, spec: dict[str, Any]) -> Simulator:
        new = Simulator(spec)
        seen: dict[int, str] = {}
        for d in new.devices.values():
            if d.port is None:
                continue
            if not 1 <= int(d.port) <= 65535:
                raise TopologyError(f"{d.name}: port {d.port} out of range")
            if d.port == self.control_port:
                raise TopologyError(f"{d.name}: port {d.port} is used by the control API")
            if d.port in seen:
                raise TopologyError(f"{d.name}: port {d.port} already used by {seen[d.port]}")
            seen[d.port] = d.name
        return new

    def apply(self, spec: dict[str, Any], preserve_state: bool = True) -> Simulator:
        new = self.check_spec(spec)
        if preserve_state:
            old = self.sim
            for name, d in new.devices.items():
                od = old.devices.get(name)
                if od is not None and od.type == d.type:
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

    async def sync_servers(self) -> None:
        desired = {d.port: n for n, d in self.sim.devices.items() if d.port}
        self.port_map = desired
        self.port_errors = {}
        for port in [p for p in self._servers if p not in desired]:
            server, task = self._servers.pop(port)
            server.should_exit = True
            with contextlib.suppress(Exception):
                await asyncio.wait_for(task, 5)
        for port, name in desired.items():
            if port in self._servers:
                continue
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    s.bind((self.host, port))
            except OSError as e:
                self.port_errors[name] = f"cannot listen on {self.host}:{port}: {e.strerror}"
                continue
            server = _NoSignalServer(uvicorn.Config(self._port_app(port), host=self.host, port=port,
                                                    log_level=self.log_level, lifespan="off"))
            self._servers[port] = (server, asyncio.get_running_loop().create_task(self._run(server, name)))

    async def _run(self, server: uvicorn.Server, name: str) -> None:
        try:
            await server.serve()
        except BaseException as e:  # noqa: BLE001 - uvicorn may sys.exit on bind errors
            self.port_errors[name] = f"listener stopped: {e!r}"

    async def stop_servers(self) -> None:
        for server, _ in self._servers.values():
            server.should_exit = True
        await asyncio.gather(*(t for _, t in self._servers.values()), return_exceptions=True)
        self._servers.clear()

    def listening(self) -> dict[str, int]:
        return {self.port_map[p]: p for p in self._servers if p in self.port_map}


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
