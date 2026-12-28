"""Control-plane API of the simulator (not a vendor API).

* ``/sim/...``            topology editing, reachability, state, failure injection
* ``/devices/{name}/...`` every device's vendor API (also on its own port)
* ``/ui/``                React topology designer / control panel (built from ``ui/``)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, WebSocket
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .catalog import catalog
from .docs import page as doc_page, toc as doc_toc, unreleased
from .examples import list_examples, load_example
from .devices.gpu import EndpointDevice, Server
from .devices.srx import SrxFirewall
from .generator import generate
from .runtime import DeviceRouter, Runtime
from .simulator import Simulator, TopologyError

UI_DIST = Path(__file__).parent / "ui_dist"


def build_control_app(target: Simulator | Runtime) -> FastAPI:
    rt = target if isinstance(target, Runtime) else Runtime(target)
    app = FastAPI(title="fabric-sim", version=__version__,
                  description="Simulated SONiC / SRX / GPU-node fabric for GPUaaS development")
    app.state.runtime = rt

    def dev_or_404(name: str):
        d = rt.sim.devices.get(name)
        if d is None:
            raise HTTPException(404, f"unknown device {name}")
        return d

    @app.get("/", include_in_schema=False)
    async def index():
        return RedirectResponse("/ui/")

    # ---- topology ---------------------------------------------------------
    @app.get("/sim/catalog")
    async def get_catalog():
        return catalog()

    @app.get("/sim/topology")
    async def topology():
        return rt.sim.describe()

    @app.get("/sim/topology/spec")
    async def get_spec():
        return rt.sim.topology

    @app.put("/sim/topology/spec")
    async def put_spec(spec: dict[str, Any] = Body(...), preserve_state: bool = True):
        try:
            rt.apply(spec, preserve_state=preserve_state)
        except (TopologyError, ValueError, KeyError, TypeError) as e:
            raise HTTPException(400, f"invalid topology: {e}") from None
        return {"status": "applied", "generation": rt.generation, "devices": len(rt.sim.devices),
                "links": len(rt.sim.links)}

    @app.post("/sim/topology/validate")
    async def validate(spec: dict[str, Any] = Body(...)):
        try:
            new = rt.check_spec(spec)
        except (TopologyError, ValueError, KeyError, TypeError) as e:
            return {"valid": False, "error": str(e)}
        return {"valid": True, "devices": len(new.devices), "links": len(new.links)}

    @app.get("/sim/version")
    async def version():
        return {"version": __version__, "unreleased": unreleased()}

    @app.get("/sim/docs")
    async def docs_toc():
        return doc_toc()

    @app.get("/sim/docs/{slug}")
    async def docs_page(slug: str):
        doc = doc_page(slug)
        if doc is None:
            raise HTTPException(404, f"unknown documentation page {slug}")
        return doc

    @app.get("/sim/examples")
    async def examples():
        return list_examples()

    @app.get("/sim/examples/{example_id}")
    async def example(example_id: str):
        ex = load_example(example_id)
        if ex is None:
            raise HTTPException(404, f"unknown example {example_id}")
        return ex

    @app.post("/sim/generate")
    async def gen(params: dict[str, Any] = Body(default={})):
        try:
            return generate(**params)
        except (TypeError, ValueError) as e:
            raise HTTPException(400, str(e)) from None

    # ---- status / devices -------------------------------------------------
    @app.get("/sim/status")
    async def status():
        sim = rt.sim
        listening = rt.listening()
        listening_all = rt.listening_all()
        lag = sim.lag()
        out = []
        for d in sim.devices.values():
            ifs = []
            for p in d.interfaces():
                peer = sim.peer(d.name, p)
                link = sim._peers.get((d.name, p))
                ls = lag.port_state.get((d.name, p))
                ifs.append({"name": p, "admin_up": d.port_admin_up(p), "oper_up": d.port_oper_up(p),
                            "peer": f"{peer[0]}:{peer[1]}" if peer else None,
                            "link": link.id if link else None,
                            "lag": {"group": ls["group"], "state": ls["state"]} if ls else None})
            s = d.summary()
            s.update(interfaces=ifs, listening_port=listening.get(d.name), listening=listening_all.get(d.name, {}),
                     listen_error=rt.port_errors.get(d.name),
                     lags=[{"name": g, **v} for (dn, g), v in lag.groups.items() if dn == d.name],
                     mclag=[{"domain": dom, **v} for (dn, dom), v in lag.mclag.items() if dn == d.name])
            out.append(s)
        return {"name": sim.name, "generation": rt.generation, "devices": out,
                "links": [l.as_dict() for l in sim.links]}

    @app.get("/sim/devices")
    async def devices():
        return [d.summary() for d in rt.sim.devices.values()]

    @app.get("/sim/devices/{name}")
    async def device(name: str):
        return dev_or_404(name).summary()

    @app.get("/sim/devices/{name}/config")
    async def device_config(name: str):
        d = dev_or_404(name)
        if isinstance(d, SrxFirewall):
            from .devices import junos_config as jc
            return {"format": "junos-set", "committed": jc.to_set_commands(d.committed),
                    "candidate": jc.to_set_commands(d.candidate)}
        if isinstance(d, EndpointDevice):
            return {"format": "nics", "nics": list(d.nics.values())}
        return {"format": "config_db", "config_db": d.export_state().get("config_db")}

    @app.post("/sim/devices/{name}/power")
    async def power(name: str, body: dict[str, Any] = Body(...)):
        d = dev_or_404(name)
        if not isinstance(d, Server):
            raise HTTPException(400, "power control is only available for gpu_node and storage_server devices")
        action = {"on": "On", "off": "ForceOff", "cycle": "PowerCycle"}.get(str(body.get("action")))
        if not action:
            raise HTTPException(400, "action must be on, off or cycle")
        d.reset_action(action)
        return d.summary()

    @app.post("/sim/devices/{name}/roce-qos")
    async def roce_qos(name: str, body: dict[str, Any] = Body(default={})):
        """Simulator helper: load the reference lossless RoCE QoS template on a SONiC switch."""
        import copy as _copy

        from .devices.sonic import RestconfError, SonicSwitch
        from .qos import merge_tables, roce_qos_template

        d = dev_or_404(name)
        if not isinstance(d, SonicSwitch):
            raise HTTPException(400, "RoCE QoS template applies to SONiC switches only")
        ports = body.get("ports") or [p for p in d.port_names if rt.sim.peer(d.name, p)]
        if not ports:
            raise HTTPException(400, "no cabled ports; pass {\"ports\": [...]}")
        speed = int(d.config_db["PORT"].get(ports[0], {}).get("speed", 400000))
        db = _copy.deepcopy(d.config_db)
        merge_tables(db, roce_qos_template(ports, speed))
        try:
            d.commit(db)
        except RestconfError as e:
            raise HTTPException(400, e.message) from None
        return {"device": name, "ports": ports}

    @app.websocket("/sim/devices/{name}/terminal")
    async def terminal(ws: WebSocket, name: str, cols: int = 100, rows: int = 30):
        """Browser terminal: SSH (or the built-in console) to a device over a WebSocket."""
        from .terminal import serve_terminal

        await serve_terminal(ws, rt, name, max(20, min(cols, 500)), max(5, min(rows, 200)))

    # ---- data plane -------------------------------------------------------
    @app.post("/sim/reachability")
    async def reachability(body: dict[str, Any] = Body(..., examples=[{"source": "gpu01", "destination": "gpu03",
                                                                       "protocol": "icmp"}])):
        if "source" not in body or "destination" not in body:
            raise HTTPException(400, "source and destination are required")
        return rt.sim.fabric.trace(body["source"], body["destination"], body.get("protocol", "icmp"),
                                   body.get("port"))

    @app.get("/sim/reachability/matrix")
    async def matrix(devices: str | None = None, protocol: str = "icmp", port: int | None = None):
        return rt.sim.fabric.matrix(devices.split(",") if devices else None, protocol, port)

    @app.get("/sim/l3-interfaces")
    async def l3():
        m = rt.sim.fabric.model()
        return [{"id": i.id, "device": i.device, "kind": i.kind, "ip": str(i.ip), "domain": str(i.domain),
                 "vrf": str(i.vrf) if i.vrf is not None else None} for i in m.ifs]

    @app.get("/sim/routing")
    async def routing():
        """BGP sessions across the fabric (empty when no switch runs BGP)."""
        cp = rt.sim.control_plane()
        if cp is None:
            return {"enabled": False, "sessions": []}
        return {"enabled": True, "sessions": [s.as_dict() for s in cp.sessions]}

    @app.get("/sim/devices/{name}/routing")
    async def device_routing(name: str):
        """Routing table per VRF (connected, static, BGP incl. ECMP sets), BGP sessions and EVPN remote VTEPs."""
        dev_or_404(name)
        cp = rt.sim.control_plane()
        if cp is None:
            return {"enabled": False, "sessions": [], "rib": {}, "remote_vteps": {}, "filtered": []}
        return {"enabled": True, **cp.device_view(name)}

    @app.post("/sim/links/{lid}/{state}")
    async def set_link(lid: str, state: str):
        if state not in ("up", "down"):
            raise HTTPException(400, "state must be up or down")
        try:
            rt.sim.link(lid).up = state == "up"
        except KeyError:
            raise HTTPException(404, f"unknown link {lid}") from None
        return rt.sim.link(lid).as_dict()

    @app.post("/sim/reset")
    async def reset():
        rt.sim.reset()
        return {"status": "reset"}

    @app.get("/sim/state")
    async def get_state():
        return rt.sim.export_state()

    @app.put("/sim/state")
    async def put_state(state: dict[str, Any] = Body(...)):
        rt.sim.import_state(state)
        return {"status": "restored"}

    app.mount("/devices", DeviceRouter(rt))

    if UI_DIST.is_dir():
        app.mount("/ui", StaticFiles(directory=UI_DIST, html=True), name="ui")
    else:
        @app.get("/ui/", response_class=HTMLResponse, include_in_schema=False)
        async def ui_missing():
            return ("<h1>UI not built</h1><p>Run <code>cd ui && npm ci && npm run build</code>, "
                    "or use <code>npm run dev</code> for development. API docs: <a href='/docs'>/docs</a></p>")
    return app
