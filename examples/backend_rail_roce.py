"""Backend (RDMA) fabric example: isolate tenants on a rail-optimised fabric
and verify the RoCE path is lossless.

Start a pod with rails and the RoCE QoS template, then run this::

    fabric-sim generate --leaves 2 --gpus-per-leaf 4 --nic-profile hgx-8rail-400g \\
        --backend-fabric --roce-qos > pod.yaml
    fabric-sim serve pod.yaml &
    python examples/backend_rail_roce.py

It only uses vendor APIs: SONiC RESTCONF on every rail switch (one VLAN per
tenant per rail) and the host agent (IP per backend NIC). Then it asks the
simulator for the RoCE reachability/lossless matrix.
"""

from __future__ import annotations

import os
import sys

import httpx

SONIC_AUTH = ("admin", "YourPaSsWoRd")


def main() -> int:
    base = os.environ.get("FABRIC_SIM", "http://127.0.0.1:8080")
    sim = httpx.Client(base_url=base, timeout=30)
    topo = sim.get("/sim/topology").json()
    nodes = sorted(d["name"] for d in topo["devices"] if d["type"] == "gpu_node")
    rails = sorted(d["name"] for d in topo["devices"] if d["type"] == "sonic" and d["name"].startswith("rail"))
    if not rails:
        print("no rail switches in this topology - generate one with --backend-fabric", file=sys.stderr)
        return 1
    half = len(nodes) // 2
    tenants = {"a": (1001, nodes[:half]), "b": (1002, nodes[half:])}
    # which rail port / NIC each node uses, from the cabling
    cabling = {}
    for link in topo["links"]:
        for x, y in ((link["a"], link["b"]), (link["b"], link["a"])):
            dev, port = y.split(":", 1)
            if dev in rails:
                node, nic = x.split(":", 1)
                cabling.setdefault(dev, []).append((node, nic, port))

    for ri, rail in enumerate(rails):
        c = httpx.Client(base_url=f"{base}/devices/{rail}", auth=SONIC_AUTH, timeout=30)
        for t, (vlan, members) in tenants.items():
            ports = [(n, nic, p) for n, nic, p in cabling.get(rail, []) if n in members]
            r = c.patch("/restconf/data/sonic-vlan:sonic-vlan", json={"sonic-vlan:sonic-vlan": {
                "VLAN": {"VLAN_LIST": [{"name": f"Vlan{vlan}", "vlanid": vlan}]},
                "VLAN_MEMBER": {"VLAN_MEMBER_LIST": [{"name": f"Vlan{vlan}", "ifname": p,
                                                      "tagging_mode": "untagged"} for _, _, p in ports]}}})
            r.raise_for_status()
            for n, nic, _ in ports:
                host = httpx.Client(base_url=f"{base}/devices/{n}", timeout=30)
                ti = 1 if t == "a" else 2
                host.put(f"/agent/v1/nics/{nic}", json={
                    "address": f"10.{100 + ri}.{ti}.{nodes.index(n) + 1}/24"}).raise_for_status()

    m = sim.get("/sim/reachability/matrix", params={"protocol": "roce"}).json()
    same = cross = lossless = 0
    for a, row in m["matrix"].items():
        for b, ok in row.items():
            na, nb = a.split(":")[0], b.split(":")[0]
            same_t = (na in tenants["a"][1]) == (nb in tenants["a"][1])
            if ok and same_t:
                same += 1
                lossless += m["lossless"][a][b]
            elif ok and not same_t:
                cross += 1
    print(f"{len(rails)} rails, tenant a={tenants['a'][1]}, tenant b={tenants['b'][1]}")
    print(f"same-tenant RoCE paths reachable: {same}, lossless: {lossless}")
    print(f"cross-tenant RoCE paths reachable: {cross} (must be 0)")
    return 0 if cross == 0 and lossless == same else 1


if __name__ == "__main__":
    sys.exit(main())
