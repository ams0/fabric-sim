"""Control-plane API of the simulator (not a vendor API).

* ``/sim/...``            topology, reachability, state snapshot/restore, link failures
* ``/devices/{name}/...`` every device's vendor API, also reachable on its own port
"""

from __future__ import annotations

from typing import Any

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from . import __version__
from .simulator import Simulator


def build_control_app(sim: Simulator, device_apps: dict[str, FastAPI] | None = None) -> FastAPI:
    app = FastAPI(title="fabric-sim", version=__version__,
                  description="Simulated SONiC / SRX / GPU-node fabric for GPUaaS development")
    device_apps = device_apps or {n: d.build_app() for n, d in sim.devices.items()}

    @app.get("/", response_class=HTMLResponse)
    async def index():
        rows = "".join(
            f"<tr><td>{d.name}</td><td>{d.type}</td><td>{d.port or ''}</td>"
            f"<td><a href='/devices/{d.name}/docs'>/devices/{d.name}</a></td></tr>"
            for d in sim.devices.values()
        )
        return f"""<!doctype html><html><head><meta charset="utf-8"><title>fabric-sim</title>
<style>body{{font-family:Arial,sans-serif;margin:2rem;color:#000}}h1{{color:#233123}}
table{{border-collapse:collapse}}td,th{{border:1px solid #D9D9D9;padding:.4rem .8rem;text-align:left}}
th{{background:#E4EFE4}}a{{color:#2B4E2B}}</style></head><body>
<h1>fabric-sim: {sim.name}</h1><p><a href="/docs">Control API docs</a></p>
<table><tr><th>Device</th><th>Type</th><th>Own port</th><th>API (mounted)</th></tr>{rows}</table></body></html>"""

    @app.get("/sim/topology")
    async def topology():
        return sim.describe()

    @app.get("/sim/devices")
    async def devices():
        return [d.summary() for d in sim.devices.values()]

    @app.get("/sim/devices/{name}")
    async def device(name: str):
        if name not in sim.devices:
            raise HTTPException(404, f"unknown device {name}")
        return sim.devices[name].summary()

    @app.post("/sim/reachability")
    async def reachability(body: dict[str, Any] = Body(..., examples=[{"source": "gpu01", "destination": "gpu03",
                                                                       "protocol": "icmp"}])):
        if "source" not in body or "destination" not in body:
            raise HTTPException(400, "source and destination are required")
        return sim.fabric.trace(body["source"], body["destination"], body.get("protocol", "icmp"), body.get("port"))

    @app.get("/sim/reachability/matrix")
    async def matrix(devices: str | None = None, protocol: str = "icmp", port: int | None = None):
        return sim.fabric.matrix(devices.split(",") if devices else None, protocol, port)

    @app.get("/sim/l3-interfaces")
    async def l3():
        m = sim.fabric.model()
        return [{"id": i.id, "device": i.device, "kind": i.kind, "ip": str(i.ip), "domain": str(i.domain),
                 "vrf": str(i.vrf) if i.vrf is not None else None} for i in m.ifs]

    @app.post("/sim/links/{lid}/{state}")
    async def set_link(lid: str, state: str):
        if state not in ("up", "down"):
            raise HTTPException(400, "state must be up or down")
        try:
            sim.link(lid).up = state == "up"
        except KeyError:
            raise HTTPException(404, f"unknown link {lid}") from None
        return sim.link(lid).as_dict()

    @app.post("/sim/reset")
    async def reset():
        sim.reset()
        return {"status": "reset"}

    @app.get("/sim/state")
    async def get_state():
        return sim.export_state()

    @app.put("/sim/state")
    async def put_state(state: dict[str, Any] = Body(...)):
        sim.import_state(state)
        return {"status": "restored"}

    for name, dapp in device_apps.items():
        app.mount(f"/devices/{name}", dapp)
    return app
