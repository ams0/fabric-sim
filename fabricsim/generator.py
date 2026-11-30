"""Generate leaf/spine GPU pod topologies."""

from __future__ import annotations

from typing import Any

from .catalog import GPU_CATALOG, SONIC_HWSKUS, SRX_MODELS, nic_profile


def generate(
    name: str = "gpu-pod",
    spines: int = 2,
    leaves: int = 4,
    gpus_per_leaf: int = 4,
    firewalls: int = 1,
    border_leaves: int = 1,
    internet: bool = True,
    spine_hwsku: str = "Accton-AS9726-32D",
    leaf_hwsku: str = "Accton-AS9726-32D",
    sonic_version: str = "202405",
    srx_model: str = "SRX4600",
    junos_version: str = "23.4R1.10",
    gpu_model: str = "H100",
    gpus_per_node: int | None = None,
    nic_profile_name: str = "frontend-only",
    backend_fabric: bool = False,
    rail_hwsku: str = "Mellanox-SN5600-O64",
    base_port: int = 9000,
    **aliases: Any,
) -> dict[str, Any]:
    """Build a Clos topology.

    Every leaf connects to every spine (leaf uplinks from its highest ports).
    GPU nodes attach to leaves from Ethernet0 upwards. The first
    ``border_leaves`` leaves also connect to the firewalls, and each firewall
    connects to an ``internet`` host.
    """
    if "nic_profile" in aliases:
        nic_profile_name = aliases.pop("nic_profile")
    if aliases:
        raise TypeError(f"unexpected parameters: {sorted(aliases)}")
    if gpus_per_node is None:
        gpus_per_node = GPU_CATALOG.get(gpu_model, {}).get("per_node", 8)
    nics_template = nic_profile(nic_profile_name)
    frontend = next((n["name"] for n in nics_template if n["role"] == "frontend"), nics_template[0]["name"])
    backend = [n["name"] for n in nics_template if n["role"] == "backend"]
    if spines < 0 or leaves < 1 or gpus_per_leaf < 0 or firewalls < 0:
        raise ValueError("invalid counts")
    border_leaves = min(border_leaves, leaves) if firewalls else 0
    leaf_ports = SONIC_HWSKUS.get(leaf_hwsku, {"ports": 32})["ports"]
    spine_ports = SONIC_HWSKUS.get(spine_hwsku, {"ports": 32})["ports"]
    if spines + gpus_per_leaf + firewalls > leaf_ports:
        raise ValueError(f"leaf {leaf_hwsku} has {leaf_ports} ports: not enough for "
                         f"{spines} uplinks + {gpus_per_leaf} GPU nodes + {firewalls} firewall links")
    if leaves > spine_ports:
        raise ValueError(f"spine {spine_hwsku} has {spine_ports} ports: not enough for {leaves} leaves")
    fw_ifaces = SRX_MODELS.get(srx_model, SRX_MODELS["SRX4600"])
    if border_leaves + (1 if internet else 0) > len(fw_ifaces):
        raise ValueError(f"{srx_model} has only {len(fw_ifaces)} interfaces")

    devices: list[dict[str, Any]] = []
    links: list[list[str]] = []
    port = base_port

    def next_port() -> int:
        nonlocal port
        port += 1
        return port

    for s in range(spines):
        devices.append({"name": f"spine{s + 1}", "type": "sonic", "role": "SpineRouter", "hwsku": spine_hwsku,
                        "version": sonic_version, "asn": 65000, "port": next_port(),
                        "mgmt_ip": f"192.168.0.{s + 1}", "loopback": f"10.0.0.{s + 1}/32"})
    node_idx = 0
    for l in range(leaves):
        lname = f"leaf{l + 1}"
        devices.append({"name": lname, "type": "sonic", "role": "BorderLeaf" if l < border_leaves else "LeafRouter",
                        "hwsku": leaf_hwsku, "version": sonic_version, "asn": 65101 + l, "port": next_port(),
                        "mgmt_ip": f"192.168.0.{11 + l}", "loopback": f"10.0.0.{11 + l}/32"})
        for s in range(spines):
            links.append([f"{lname}:Ethernet{(leaf_ports - 1 - s) * 4}", f"spine{s + 1}:Ethernet{l * 4}"])
        for g in range(gpus_per_leaf):
            node_idx += 1
            gname = f"gpu{node_idx:02d}"
            devices.append({"name": gname, "type": "gpu_node", "gpus": gpus_per_node, "gpu_model": gpu_model,
                            "port": next_port(), "mgmt_ip": f"192.168.{1 + node_idx // 250}.{node_idx % 250 or 250}",
                            "nics": [dict(n) for n in nics_template]})
            links.append([f"{gname}:{frontend}", f"{lname}:Ethernet{g * 4}"])
    for f in range(firewalls):
        fname = f"fw{f + 1}"
        devices.append({"name": fname, "type": "srx", "model": srx_model, "version": junos_version,
                        "interfaces": list(fw_ifaces), "port": next_port(), "mgmt_ip": f"192.168.0.{20 + f}"})
        for b in range(border_leaves):
            leaf_port = (leaf_ports - 1 - spines - f) * 4
            links.append([f"leaf{b + 1}:Ethernet{leaf_port}", f"{fname}:{fw_ifaces[b]}"])
        if internet:
            iname = "internet" if firewalls == 1 else f"internet{f + 1}"
            devices.append({"name": iname, "type": "host",
                            "nics": [{"name": "eth0", "address": f"203.0.{113 + f}.10/24",
                                      "gateway": f"203.0.{113 + f}.1"}]})
            links.append([f"{fname}:{fw_ifaces[border_leaves]}", f"{iname}:eth0"])
    if backend_fabric and backend:
        # Rail-optimised backend: NIC i of every node goes to rail switch i.
        # Nodes are split into groups no larger than the rail switch port count.
        rail_ports = SONIC_HWSKUS.get(rail_hwsku, {"ports": 64})["ports"]
        gpu_nodes = [d["name"] for d in devices if d["type"] == "gpu_node"]
        groups = [gpu_nodes[i:i + rail_ports] for i in range(0, len(gpu_nodes), rail_ports)]
        for gi, group in enumerate(groups):
            for r, nic in enumerate(backend):
                rname = f"rail{r + 1}" if len(groups) == 1 else f"rail{gi + 1}-{r + 1}"
                devices.append({"name": rname, "type": "sonic", "role": "LeafRouter", "hwsku": rail_hwsku,
                                "version": sonic_version, "asn": 65500 + gi * 16 + r, "port": next_port(),
                                "backend": True})
                for pi, node in enumerate(group):
                    links.append([f"{node}:{nic}", f"{rname}:Ethernet{pi * 4}"])
    return {"name": name, "devices": devices, "links": links}
