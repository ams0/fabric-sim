"""Backend (GPU-to-GPU) network designs for the pod generator, configured for lossless RoCE.

=============  ==========================================================================
single         one switch for every backend NIC, one VLAN and gateway per rail
rails          one switch per rail (NIC i of every node), no routing between rails
rails-spines   rail switches in groups, joined by backend spines (eBGP unnumbered, ECMP)
=============  ==========================================================================

Every rail of every switch gets its own subnet, 172.16.N.0/24: gateway .1 (where there is routing),
nodes from .11.
"""

from __future__ import annotations

from typing import Any, Callable

from .catalog import SONIC_HWSKUS
from .qos import merge_tables, roce_qos_template

DESIGNS = ("none", "single", "rails", "rails-spines")
ROCE_NIC_QOS = {"trust": "dscp", "pfc": [3], "ecn": True, "roce_dscp": 26}
SPINE_ASN, RAIL_ASN = 64600, 64601

NewSwitch = Callable[[str, str, int], dict[str, Any]]  # (name, role, asn) -> device spec, already in the topology


def eth(i: int) -> str:
    return f"Ethernet{i * 4}"


def backend_nics(node: dict[str, Any]) -> list[dict[str, Any]]:
    return [n for n in node["nics"] if n.get("role") == "backend"]


def bgp_speaker(db: dict[str, Any], asn: int, router_id: str, evpn: bool = False) -> None:
    db["BGP_GLOBALS"] = {"default": {"local_asn": str(asn), "router_id": router_id}}
    db["BGP_GLOBALS_AF"] = {"default|ipv4_unicast": {}, **({"default|l2vpn_evpn": {}} if evpn else {})}
    db["ROUTE_REDISTRIBUTE"] = {"default|connected|bgp|ipv4": {}}


def bgp_unnumbered(db: dict[str, Any], port: str, evpn: bool = False) -> None:
    db.setdefault("INTERFACE", {})[port] = {}
    db.setdefault("BGP_NEIGHBOR", {})[f"default|{port}"] = {"asn": "external", "admin_status": "up"}
    for af in ("ipv4_unicast", "l2vpn_evpn") if evpn else ("ipv4_unicast",):
        db.setdefault("BGP_NEIGHBOR_AF", {})[f"default|{port}|{af}"] = {"admin_status": "true"}


def build_backend(design: str, nodes: list[dict[str, Any]], hwsku: str, spines: int, new_switch: NewSwitch,
                  links: list[list[str]]) -> None:
    """Add the switches, cables and day-0 configuration that connect the backend NICs of ``nodes``."""
    if design not in DESIGNS:
        raise ValueError(f"unknown backend {design!r} (use {', '.join(DESIGNS)})")
    nodes = [d for d in nodes if backend_nics(d)]
    if design == "none":
        if nodes:
            raise ValueError(f"{nodes[0]['name']} has backend NICs for RoCE: choose a backend design")
        return
    if not nodes:
        raise ValueError(f"backend {design!r} has nothing to connect: no node group uses roce")
    ports = SONIC_HWSKUS.get(hwsku, {"ports": 64})["ports"]
    routed = design != "rails"
    if design == "single":
        total = sum(len(backend_nics(d)) for d in nodes)
        if total > ports:
            raise ValueError(f"a single backend switch needs {total} ports but {hwsku} has {ports}: "
                             "use rails or rails-spines")
        plan = [("backend1", [(d, r) for d in nodes for r in range(len(backend_nics(d)))])]
    else:
        if design == "rails-spines" and not 1 <= spines < ports:
            raise ValueError(f"backend_spines must be between 1 and {ports - 1}")
        room = ports - spines if design == "rails-spines" else ports
        if design == "rails" and len(nodes) > room:
            raise ValueError(f"{len(nodes)} nodes don't fit on a rail switch: {hwsku} has {ports} ports; use rails-spines")
        pods = [nodes[i:i + room] for i in range(0, len(nodes), room)]
        plan = [(f"rail{r + 1}" if len(pods) == 1 else f"rail{p + 1}-{r + 1}",
                 [(d, r) for d in pod if len(backend_nics(d)) > r])
                for p, pod in enumerate(pods) for r in range(max(len(backend_nics(d)) for d in pod))]
        if design == "rails-spines" and len(plan) > ports:
            raise ValueError(f"{len(plan)} rail switches don't fit on a backend spine: {hwsku} has {ports} ports")

    subnet = 0
    switches = []
    for k, (name, attached) in enumerate(plan):
        sw = new_switch(name, "LeafRouter", RAIL_ASN + k)
        db = sw["config_db"] = {}
        switches.append(sw)
        subnets: dict[int, int] = {}  # rail -> subnet number; only the single switch carries several rails
        for i, (node, rail) in enumerate(attached):
            if rail not in subnets:
                subnets[rail] = subnet
                subnet += 1
            net = f"172.{16 + subnets[rail] // 256}.{subnets[rail] % 256}"
            vlan = f"Vlan{101 + rail}"
            db.setdefault("VLAN", {})[vlan] = {"vlanid": str(101 + rail)}
            members = db.setdefault("VLAN_MEMBER", {})
            nic = backend_nics(node)[rail]
            host = 11 + sum(m.startswith(f"{vlan}|") for m in members)
            members[f"{vlan}|{eth(i)}"] = {"tagging_mode": "untagged"}
            nic.update(address=f"{net}.{host}/24", mtu=9000, qos=dict(ROCE_NIC_QOS))
            if routed:
                nic["gateway"] = f"{net}.1"
                db.setdefault("VLAN_INTERFACE", {}).update({vlan: {}, f"{vlan}|{net}.1/24": {}})
            merge_tables(db, roce_qos_template([eth(i)], int(nic["speed_gbps"]) * 1000))
            links.append([f"{node['name']}:{nic['name']}", f"{name}:{eth(i)}"])
        if routed:  # with BGP on, the switch has its own routing table, apart from the frontend's
            bgp_speaker(db, sw["asn"], sw["loopback"].split("/")[0])
    if design == "rails-spines":
        speed = SONIC_HWSKUS.get(hwsku, {"speed": 400000})["speed"]
        for s in range(spines):
            spine = new_switch(f"backend-spine{s + 1}", "SpineRouter", SPINE_ASN)
            db = spine["config_db"] = roce_qos_template([eth(k) for k in range(len(switches))], speed)
            bgp_speaker(db, SPINE_ASN, spine["loopback"].split("/")[0])
            for k, rail_sw in enumerate(switches):
                up = eth(ports - 1 - s)
                bgp_unnumbered(db, eth(k))
                bgp_unnumbered(rail_sw["config_db"], up)
                merge_tables(rail_sw["config_db"], roce_qos_template([up], speed))
                links.append([f"{rail_sw['name']}:{up}", f"{spine['name']}:{eth(k)}"])
