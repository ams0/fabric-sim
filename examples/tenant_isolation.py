"""End-to-end example: onboard two tenants and prove they are isolated.

This plays the role of your GPUaaS control plane. It only uses the vendor
APIs (SONiC RESTCONF, Junos REST, host agent), then asks the simulator's
fabric engine for a reachability matrix.

Design used (one of many you can build):
  * each tenant gets a VLAN on the leaves, stretched over VXLAN (VNI) to the
    border leaf, and trunked to the SRX;
  * the SRX is the tenant's default gateway, one security zone per tenant;
  * tenants may reach the internet, never each other (default deny).

Run against a live simulator:
    fabric-sim serve topologies/default.yaml &
    python examples/tenant_isolation.py
"""

from __future__ import annotations

import os
import sys
from typing import Callable

import httpx

SONIC_AUTH = ("admin", "YourPaSsWoRd")
SRX_AUTH = ("root", "Juniper123")
BMC_AUTH = ("root", "0penBmc")

TENANTS = {
    "tenant-a": {"vlan": 100, "vni": 10100, "subnet": "10.100.0", "nodes": {"gpu01": "leaf1:Ethernet0",
                                                                            "gpu03": "leaf2:Ethernet0"}},
    "tenant-b": {"vlan": 200, "vni": 10200, "subnet": "10.200.0", "nodes": {"gpu02": "leaf1:Ethernet4",
                                                                            "gpu04": "leaf2:Ethernet4"}},
}
LEAF_VTEPS = {"leaf1": "10.0.0.11", "leaf2": "10.0.0.12"}
BORDER = ("leaf2", "Ethernet120")
FIREWALL, FW_TRUNK, FW_UPLINK = "fw1", "xe-0/0/0", "xe-0/0/1"

ClientFactory = Callable[[str], httpx.Client]


def ok(r: httpx.Response) -> httpx.Response:
    if r.status_code >= 400:
        raise RuntimeError(f"{r.request.method} {r.request.url} -> {r.status_code}: {r.text}")
    return r


def sonic_ensure_vtep(c: httpx.Client, leaf: str) -> None:
    ok(c.patch("/restconf/data/sonic-vxlan:sonic-vxlan", auth=SONIC_AUTH, json={
        "sonic-vxlan:sonic-vxlan": {
            "VXLAN_TUNNEL": {"VXLAN_TUNNEL_LIST": [{"name": "vtep1", "src_ip": LEAF_VTEPS[leaf]}]},
            "VXLAN_EVPN_NVO": {"VXLAN_EVPN_NVO_LIST": [{"name": "nvo1", "source_vtep": "vtep1"}]},
        }}))


def sonic_add_tenant_vlan(c: httpx.Client, vlan: int, vni: int, untagged: list[str], tagged: list[str]) -> None:
    name = f"Vlan{vlan}"
    ok(c.patch("/restconf/data/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST", auth=SONIC_AUTH,
               json={"sonic-vlan:VLAN_LIST": [{"name": name, "vlanid": vlan}]}))
    members = [{"name": name, "ifname": p, "tagging_mode": "untagged"} for p in untagged] + \
              [{"name": name, "ifname": p, "tagging_mode": "tagged"} for p in tagged]
    if members:
        ok(c.patch("/restconf/data/sonic-vlan:sonic-vlan/VLAN_MEMBER/VLAN_MEMBER_LIST", auth=SONIC_AUTH,
                   json={"sonic-vlan:VLAN_MEMBER_LIST": members}))
    ok(c.patch("/restconf/data/sonic-vxlan:sonic-vxlan/VXLAN_TUNNEL_MAP/VXLAN_TUNNEL_MAP_LIST", auth=SONIC_AUTH,
               json={"sonic-vxlan:VXLAN_TUNNEL_MAP_LIST": [
                   {"name": "vtep1", "mapname": f"map_{vni}_{name}", "vlan": name, "vni": vni}]}))


def srx_commit(c: httpx.Client, set_commands: str, log: str) -> None:
    ok(c.post("/rpc/lock-configuration", auth=SRX_AUTH))
    try:
        ok(c.post("/rpc/load-configuration@action=set@format=set", auth=SRX_AUTH, content=set_commands))
        ok(c.post("/rpc/commit-configuration", params={"log": log}, auth=SRX_AUTH))
    finally:
        ok(c.post("/rpc/unlock-configuration", auth=SRX_AUTH))


def onboard(client: ClientFactory) -> None:
    # 1. Switches: VTEPs + per-tenant VLAN/VNI
    for leaf in LEAF_VTEPS:
        sonic_ensure_vtep(client(leaf), leaf)
    for t in TENANTS.values():
        for leaf in LEAF_VTEPS:
            untagged = [p.split(":")[1] for p in t["nodes"].values() if p.startswith(leaf + ":")]
            tagged = [BORDER[1]] if leaf == BORDER[0] else []
            sonic_add_tenant_vlan(client(leaf), t["vlan"], t["vni"], untagged, tagged)

    # 2. Firewall: uplink + one zone/gateway per tenant
    cmds = [
        f"set interfaces {FW_TRUNK} vlan-tagging",
        f"set interfaces {FW_UPLINK} unit 0 family inet address 203.0.113.1/24",
        f"set security zones security-zone untrust interfaces {FW_UPLINK}.0",
    ]
    for name, t in TENANTS.items():
        v = t["vlan"]
        cmds += [
            f"set interfaces {FW_TRUNK} unit {v} vlan-id {v}",
            f"set interfaces {FW_TRUNK} unit {v} family inet address {t['subnet']}.1/24",
            f"set security zones security-zone {name} interfaces {FW_TRUNK}.{v} host-inbound-traffic system-services ping",
            f"set security policies from-zone {name} to-zone untrust policy {name}-internet match source-address any",
            f"set security policies from-zone {name} to-zone untrust policy {name}-internet match destination-address any",
            f"set security policies from-zone {name} to-zone untrust policy {name}-internet match application any",
            f"set security policies from-zone {name} to-zone untrust policy {name}-internet then permit",
        ]
    srx_commit(client(FIREWALL), "\n".join(cmds), "onboard tenants")

    # 3. Hosts: what the tenant OS / cloud-init would do
    for t in TENANTS.values():
        for i, node in enumerate(sorted(t["nodes"]), start=11):
            ok(client(node).put("/agent/v1/nics/eth0", json={
                "address": f"{t['subnet']}.{i}/24", "gateway": f"{t['subnet']}.1"}))


def main() -> int:
    base = os.environ.get("FABRIC_SIM", "http://127.0.0.1:8080")
    clients: dict[str, httpx.Client] = {}

    def client(dev: str) -> httpx.Client:
        if dev not in clients:
            clients[dev] = httpx.Client(base_url=f"{base}/devices/{dev}", timeout=10)
        return clients[dev]

    onboard(client)
    sim = httpx.Client(base_url=base)
    m = ok(sim.get("/sim/reachability/matrix", params={"devices": "gpu01,gpu02,gpu03,gpu04,internet"})).json()
    ids = [e["id"] for e in m["endpoints"]]
    print("reachability (row -> column):")
    print(" " * 16 + " ".join(f"{i:>15}" for i in ids))
    for a in ids:
        print(f"{a:>15} " + " ".join(f"{'-' if a == b else ('yes' if m['matrix'][a].get(b) else 'no'):>15}"
                                     for b in ids))
    trace = ok(sim.post("/sim/reachability", json={"source": "gpu01", "destination": "gpu02"})).json()
    print("\ngpu01 -> gpu02:", trace["reason"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
