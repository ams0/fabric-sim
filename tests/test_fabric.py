"""Tenant isolation scenarios driven purely through vendor APIs."""

import tenant_isolation as ti
from conftest import SONIC, SRX


def reach(ctl, src, dst, **kw):
    return ctl.post("/sim/reachability", json={"source": src, "destination": dst, **kw}).json()


def test_unconfigured_fabric_is_dark(client, ctl):
    client("gpu01").put("/agent/v1/nics/eth0", json={"address": "10.0.0.1/24"})
    client("gpu02").put("/agent/v1/nics/eth0", json={"address": "10.0.0.2/24"})
    r = reach(ctl, "gpu01", "gpu02")
    assert not r["reachable"] and "ARP failed" in r["reason"]


def test_two_tenants_isolated(client, ctl):
    ti.onboard(client)
    m = ctl.get("/sim/reachability/matrix").json()["matrix"]
    # same tenant, across leaves via VXLAN
    assert m["gpu01:eth0"]["gpu03:eth0"] and m["gpu03:eth0"]["gpu01:eth0"]
    assert m["gpu02:eth0"]["gpu04:eth0"]
    # cross-tenant blocked, in both directions
    for a in ("gpu01:eth0", "gpu03:eth0"):
        for b in ("gpu02:eth0", "gpu04:eth0"):
            assert not m[a][b] and not m[b][a], (a, b)
    # internet egress allowed, unsolicited inbound denied
    assert m["gpu01:eth0"]["internet:eth0"] and m["gpu04:eth0"]["internet:eth0"]
    assert not m["internet:eth0"]["gpu01:eth0"]
    r = reach(ctl, "gpu01", "gpu02")
    assert "default deny" in r["reason"]
    r = reach(ctl, "gpu01", "10.100.0.1")  # ping own gateway (host-inbound ping allowed)
    assert r["reachable"], r


def test_policy_change_opens_path(client, ctl):
    ti.onboard(client)
    fw = client("fw1")
    p = "set security policies from-zone tenant-a to-zone tenant-b policy allow-ssh"
    ti.srx_commit(fw, f"{p} match source-address any\n{p} match destination-address any\n"
                      f"{p} match application junos-ssh\n{p} then permit", "allow ssh a->b")
    assert reach(ctl, "gpu01", "gpu02", protocol="tcp", port=22)["reachable"]
    assert not reach(ctl, "gpu01", "gpu02", protocol="tcp", port=80)["reachable"]
    assert not reach(ctl, "gpu02", "gpu01", protocol="tcp", port=22)["reachable"]


def test_vlan_misconfig_leaks_or_breaks(client, ctl):
    ti.onboard(client)
    # Mistake: put gpu02's port into tenant-a's VLAN -> it joins tenant-a's L2 domain
    c = client("leaf1")
    c.delete("/restconf/data/sonic-vlan:sonic-vlan/VLAN_MEMBER/VLAN_MEMBER_LIST=Vlan200,Ethernet4", auth=SONIC)
    c.post("/restconf/data/sonic-vlan:sonic-vlan/VLAN_MEMBER", auth=SONIC,
           json={"sonic-vlan:VLAN_MEMBER_LIST": [{"name": "Vlan100", "ifname": "Ethernet4"}]})
    client("gpu02").put("/agent/v1/nics/eth0", json={"address": "10.100.0.99/24", "gateway": "10.100.0.1"})
    assert reach(ctl, "gpu02", "gpu01")["reachable"]


def test_link_and_power_failures(client, ctl):
    ti.onboard(client)
    assert reach(ctl, "gpu01", "gpu03")["reachable"]
    link = next(l for l in ctl.get("/sim/topology").json()["links"] if l["a"] == "gpu03:eth0")
    ctl.post(f"/sim/links/{link['id']}/down")
    assert not reach(ctl, "gpu01", "gpu03")["reachable"]
    ctl.post(f"/sim/links/{link['id']}/up")
    client("gpu03").post("/redfish/v1/Systems/1/Actions/ComputerSystem.Reset", auth=("root", "0penBmc"),
                         json={"ResetType": "ForceOff"})
    r = reach(ctl, "gpu01", "10.100.0.11")
    assert not r["reachable"]


def test_vrf_anycast_gateway_design(client, ctl):
    """Alternative design: SVIs in per-tenant VRFs (L3VNI) on the leaves, ACL on a port."""
    for leaf, vtep in ti.LEAF_VTEPS.items():
        c = client(leaf)
        ti.sonic_ensure_vtep(c, leaf)
        assert c.patch("/restconf/data/sonic-vrf:sonic-vrf/VRF/VRF_LIST", auth=SONIC, json={
            "sonic-vrf:VRF_LIST": [{"vrf_name": "Vrf-a", "vni": 50100}, {"vrf_name": "Vrf-b", "vni": 50200}]
        }).status_code in (201, 204)
        for vrf, vlan, port, net in (("Vrf-a", 110, "Ethernet0", "10.110.0"), ("Vrf-a", 111, "Ethernet4", "10.111.0")) \
                if leaf == "leaf1" else (("Vrf-a", 112, "Ethernet0", "10.112.0"), ("Vrf-b", 210, "Ethernet4", "10.210.0")):
            ti.sonic_add_tenant_vlan(c, vlan, 10000 + vlan, [port], [])
            r = c.patch("/restconf/data/sonic-vlan-interface:sonic-vlan-interface", auth=SONIC, json={
                "sonic-vlan-interface:sonic-vlan-interface": {"VLAN_INTERFACE": {
                    "VLAN_INTERFACE_LIST": [{"name": f"Vlan{vlan}", "vrf_name": vrf}],
                    "VLAN_INTERFACE_IPADDR_LIST": [{"name": f"Vlan{vlan}", "ip-prefix": f"{net}.1/24"}]}}})
            assert r.status_code in (201, 204), r.text
    nodes = {"gpu01": "10.110.0", "gpu02": "10.111.0", "gpu03": "10.112.0", "gpu04": "10.210.0"}
    for n, net in nodes.items():
        client(n).put("/agent/v1/nics/eth0", json={"address": f"{net}.10/24", "gateway": f"{net}.1"})
    # routed within Vrf-a across leaves (L3VNI), Vrf-b isolated
    assert reach(ctl, "gpu01", "gpu02")["reachable"]
    assert reach(ctl, "gpu01", "gpu03")["reachable"]
    r = reach(ctl, "gpu01", "gpu04")
    assert not r["reachable"] and "no route" in r["reason"]
    # ingress ACL on leaf1 Ethernet0 blocking gpu01 -> gpu03 subnet
    c = client("leaf1")
    acl = "/restconf/data/sonic-acl:sonic-acl"
    c.post(acl, auth=SONIC, json={"sonic-acl:sonic-acl": {
        "ACL_TABLE": {"ACL_TABLE_LIST": [{"ACL_TABLE_NAME": "TENANT_A_IN", "type": "L3", "stage": "INGRESS",
                                          "ports": ["Ethernet0"]}]},
        "ACL_RULE": {"ACL_RULE_LIST": [{"ACL_TABLE_NAME": "TENANT_A_IN", "RULE_NAME": "DENY_112", "PRIORITY": 100,
                                        "DST_IP": "10.112.0.0/24", "PACKET_ACTION": "DROP"}]}}})
    r = reach(ctl, "gpu01", "gpu03")
    assert not r["reachable"] and "DENY_112" in r["reason"]
    assert reach(ctl, "gpu01", "gpu02")["reachable"]


def test_state_snapshot_restore(client, ctl):
    ti.onboard(client)
    snap = ctl.get("/sim/state").json()
    ctl.post("/sim/reset")
    assert not reach(ctl, "gpu01", "gpu03")["reachable"]
    ctl.put("/sim/state", json=snap)
    assert reach(ctl, "gpu01", "gpu03")["reachable"]
