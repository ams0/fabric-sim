"""NVLink: the GPU-to-GPU links inside a server, and across the servers of an NVL72 rack.

NVLink isn't a network of the fabric engine: it has no IP addresses, switches to configure or firewalls.
A GPU model either has it (``nvlink`` in the catalog) or not. Between servers it only exists inside an
NVLink domain, which is one rack of GB200/GB300 compute trays: nodes that share ``nvlink_domain`` in the
topology.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .catalog import NVL_RACK_GPUS, NVL_RACK_NODES
from .devices.gpu import GpuNode

if TYPE_CHECKING:
    from .simulator import Simulator


def check(sim: "Simulator") -> str | None:
    """Why the NVLink domains of the topology can't exist, or None."""
    domains: dict[str, list[GpuNode]] = {}
    for d in _nodes(sim):
        if d.nvlink_domain is None:
            continue
        if not d.gpu_info.get("nvl_rack"):
            return f"{d.name}: nvlink_domain needs a GPU model built for NVL72 racks (GB200 or GB300), not {d.gpu_model}"
        domains.setdefault(d.nvlink_domain, []).append(d)
    for name, nodes in domains.items():
        models = sorted({d.gpu_model for d in nodes})
        if len(models) > 1:
            return f"NVLink domain {name} mixes {' and '.join(models)}: a rack has one GPU model"
        gpus = sum(len(d.gpus) for d in nodes)
        if len(nodes) > NVL_RACK_NODES or gpus > NVL_RACK_GPUS:
            return (f"NVLink domain {name} has {len(nodes)} nodes with {gpus} GPUs: "
                    f"an NVL72 rack holds {NVL_RACK_NODES} nodes and {NVL_RACK_GPUS} GPUs")
    return None


def _nodes(sim: "Simulator") -> list[GpuNode]:
    return [d for d in sim.devices.values() if isinstance(d, GpuNode)]


def trace(sim: "Simulator", src: str, dst: str) -> dict[str, Any]:
    """Can the GPUs of two nodes reach each other over NVLink? Same shape as a fabric trace."""
    a, b = (str(x).partition(":")[0] for x in (src, dst))
    reason = _blocked(sim, a, b)
    out: dict[str, Any] = {"source": a, "destination": b, "protocol": "nvlink", "port": None,
                           "reachable": reason is None, "reason": reason, "forward": [], "return": [],
                           "path": [], "nat": []}
    if reason is None:
        node = sim.devices[a]
        via = f"NVLink domain {node.nvlink_domain}" if a != b else "the server's own NVLink"
        out["forward"] = [{"device": a, "action": f"GPU memory access over {via}"},
                          {"device": b, "action": "delivered to GPU"}]
        out["nvlink"] = node.nvlink_info()
    return out


def _blocked(sim: "Simulator", a: str, b: str) -> str | None:
    for name in (a, b):
        d = sim.devices.get(name)
        if d is None:
            return f"unknown device {name} (NVLink traces go between GPU nodes, by name)"
        if not isinstance(d, GpuNode):
            return f"{name} is not a GPU node"
        if not d.gpus or not d.gpu_info.get("nvlink"):
            return f"{name}: {d.gpu_model} has no NVLink" if d.gpus else f"{name} has no GPUs"
        if not d.is_operational():
            return f"{name} is not running (powered off or installing its OS)"
    if a == b:
        return None
    da, db = sim.devices[a].nvlink_domain, sim.devices[b].nvlink_domain
    for name, dom in ((a, da), (b, db)):
        if dom is None:
            return f"{name}: NVLink stays inside the server (not in an NVLink domain)"
    return None if da == db else f"{a} and {b} are in different NVLink domains ({da}, {db})"


def matrix(sim: "Simulator", devices: list[str] | None = None) -> dict[str, Any]:
    nodes = [d for d in _nodes(sim) if not devices or d.name in devices]
    return {"endpoints": [{"id": d.name, "ip": "", "nvlink_domain": d.nvlink_domain} for d in nodes],
            "matrix": {a.name: {b.name: _blocked(sim, a.name, b.name) is None for b in nodes if a is not b}
                       for a in nodes}}
