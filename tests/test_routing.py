"""BGP/EVPN control plane, ECMP and the EVPN-driven data plane."""

import copy

import pytest
from fastapi.testclient import TestClient

from conftest import SONIC
from fabricsim.app import build_control_app
from fabricsim.generator import generate
from fabricsim.simulator import Simulator

BASE = generate(spines=2, leaves=2, gpus_per_leaf=2, firewalls=0, bgp_evpn=True)


@pytest.fixture
def fab():
    sim = Simulator(copy.deepcopy(BASE))
    app = build_control_app(sim)
    ctl = TestClient(app)

    def dev(n):
        return TestClient(app, base_url=f"http://testserver/devices/{n}")

    return sim, ctl, dev


def patch(dev, name, module, body):
    r = dev(name).patch(f"/restconf/data/{module}:{module}", auth=SONIC, json={f"{module}:{module}": body})
    assert r.status_code in (201, 204), r.text


def tenant_l2(dev, vlan=100, vni=10100, nodes=(("leaf1", "Ethernet0"), ("leaf2", "Ethernet0"))):
    for leaf, port in nodes:
        patch(dev, leaf, "sonic-vlan", {"VLAN": {"VLAN_LIST": [{"name": f"Vlan{vlan}", "vlanid": vlan}]},
                                        "VLAN_MEMBER": {"VLAN_MEMBER_LIST": [
                                            {"name": f"Vlan{vlan}", "ifname": port, "tagging_mode": "untagged"}]}})
        patch(dev, leaf, "sonic-vxlan", {"VXLAN_TUNNEL_MAP": {"VXLAN_TUNNEL_MAP_LIST": [
            {"name": "vtep1", "mapname": f"map_{vni}_Vlan{vlan}", "vlan": f"Vlan{vlan}", "vni": vni}]}})


def reach(ctl, a, b, **kw):
    return ctl.post("/sim/reachability", json={"source": a, "destination": b, **kw}).json()


def sessions(ctl):
    return {(s["device"], s["neighbor"]): s for s in ctl.get("/sim/routing").json()["sessions"]}


def test_underlay_sessions_and_ecmp_routes(fab):
    sim, ctl, dev = fab
    ss = sessions(ctl)
    assert len(ss) == 8 and all(s["state"] == "Established" for s in ss.values())
    s = ss[("leaf1", "Ethernet124")]
    assert s["peer"] == "spine1" and s["unnumbered"] and s["afs"] == ["ipv4_unicast", "l2vpn_evpn"]
    rib = ctl.get("/sim/devices/leaf1/routing").json()["rib"]["default"]
    lo2 = next(r for r in rib if r["prefix"] == "10.0.0.12/32")
    assert lo2["protocol"] == "bgp" and len(lo2["nexthops"]) == 2 and lo2["as_path"] == [65000, 65102]


def test_session_failure_reasons(fab):
    sim, ctl, dev = fab
    nb = "/restconf/data/sonic-bgp-neighbor:sonic-bgp-neighbor/BGP_NEIGHBOR/BGP_NEIGHBOR_LIST"
    dev("spine1").patch(f"{nb}=default,Ethernet0", auth=SONIC,
                        json={"sonic-bgp-neighbor:BGP_NEIGHBOR_LIST": [{"asn": 65999}]})
    s = sessions(ctl)[("spine1", "Ethernet0")]
    assert s["state"] == "OpenSent" and "remote-as mismatch" in s["reason"]
    r = dev("leaf2").delete(f"{nb}=default,Ethernet120", auth=SONIC)  # leaf2's uplink to spine2
    assert r.status_code in (204, 400)
    if r.status_code == 400:  # neighbor AF entries reference it: delete them first, like CVL requires
        for af in ("ipv4_unicast", "l2vpn_evpn"):
            dev("leaf2").delete("/restconf/data/sonic-bgp-neighbor:sonic-bgp-neighbor/BGP_NEIGHBOR_AF/"
                                f"BGP_NEIGHBOR_AF_LIST=default,Ethernet120,{af}", auth=SONIC)
        assert dev("leaf2").delete(f"{nb}=default,Ethernet120", auth=SONIC).status_code == 204
    s = sessions(ctl)[("spine2", "Ethernet4")]
    assert s["state"] == "Active" and "no neighbor on Ethernet120" in s["reason"]
    bad = dev("leaf1").patch(nb, auth=SONIC, json={"sonic-bgp-neighbor:BGP_NEIGHBOR_LIST": [
        {"vrf_name": "default", "neighbor": "not-an-ip", "asn": "external"}]})
    assert bad.status_code == 400


def test_evpn_stretches_vlan_and_needs_the_control_plane(fab):
    sim, ctl, dev = fab
    tenant_l2(dev)
    dev("gpu01").put("/agent/v1/nics/eth0", json={"address": "10.1.0.1/24"})
    dev("gpu03").put("/agent/v1/nics/eth0", json={"address": "10.1.0.3/24"})
    assert reach(ctl, "gpu01", "10.1.0.3")["reachable"]
    vteps = ctl.get("/sim/devices/leaf1/routing").json()["remote_vteps"]
    assert vteps == {"10100": [{"device": "leaf2", "vtep": "10.0.0.12"}]}
    # without advertise-all-vni on leaf2 there is no type-3 route: the VNI is not stretched
    dev("leaf2").patch("/restconf/data/sonic-bgp-global:sonic-bgp-global/BGP_GLOBALS_AF/BGP_GLOBALS_AF_LIST="
                       "default,l2vpn_evpn/advertise-all-vni", auth=SONIC,
                       json={"sonic-bgp-global:advertise-all-vni": "false"})
    t = reach(ctl, "gpu01", "10.1.0.3")
    assert not t["reachable"] and "ARP failed" in t["reason"]


def test_ecmp_failover_on_spine_loss(fab):
    sim, ctl, dev = fab
    tenant_l2(dev)
    dev("gpu01").put("/agent/v1/nics/eth0", json={"address": "10.1.0.1/24"})
    dev("gpu03").put("/agent/v1/nics/eth0", json={"address": "10.1.0.3/24"})
    links = {(l.a, l.b): l.id for l in sim.links}
    up1 = next(i for (a, b), i in links.items() if a == ("leaf1", "Ethernet124"))  # leaf1 - spine1
    up2 = next(i for (a, b), i in links.items() if a == ("leaf1", "Ethernet120"))  # leaf1 - spine2
    ctl.post(f"/sim/links/{up1}/down")
    rib = ctl.get("/sim/devices/leaf1/routing").json()["rib"]["default"]
    assert next(r for r in rib if r["prefix"] == "10.0.0.12/32")["nexthops"] == ["Ethernet120 (spine2)"]
    assert reach(ctl, "gpu01", "10.1.0.3")["reachable"]  # VTEP still reachable via spine2
    ctl.post(f"/sim/links/{up2}/down")
    s = sessions(ctl)[("leaf1", "Ethernet120")]
    assert s["state"] == "Active"
    assert not reach(ctl, "gpu01", "10.1.0.3")["reachable"]  # both uplinks gone: VTEP unreachable


def test_routed_default_vrf_traffic_uses_ecmp(fab):
    sim, ctl, dev = fab
    for leaf, vlan, port, net in (("leaf1", 300, "Ethernet0", "10.30.0"), ("leaf2", 301, "Ethernet0", "10.31.0")):
        patch(dev, leaf, "sonic-vlan", {"VLAN": {"VLAN_LIST": [{"name": f"Vlan{vlan}", "vlanid": vlan}]},
                                        "VLAN_MEMBER": {"VLAN_MEMBER_LIST": [
                                            {"name": f"Vlan{vlan}", "ifname": port, "tagging_mode": "untagged"}]}})
        patch(dev, leaf, "sonic-vlan-interface", {"VLAN_INTERFACE": {
            "VLAN_INTERFACE_LIST": [{"name": f"Vlan{vlan}"}],
            "VLAN_INTERFACE_IPADDR_LIST": [{"name": f"Vlan{vlan}", "ip-prefix": f"{net}.1/24"}]}})
    dev("gpu01").put("/agent/v1/nics/eth0", json={"address": "10.30.0.10/24", "gateway": "10.30.0.1"})
    dev("gpu03").put("/agent/v1/nics/eth0", json={"address": "10.31.0.10/24", "gateway": "10.31.0.1"})
    chosen = set()
    for port in range(1, 40):
        t = reach(ctl, "gpu01", "10.31.0.10", protocol="tcp", port=port)
        assert t["reachable"], t["reason"]
        hop = next(h for h in t["forward"] if h["device"] == "leaf1" and "ecmp" in h)
        assert len(hop["ecmp"]) == 2
        chosen.add(hop["chosen"])
    assert len(chosen) == 2  # flows spread over both spines
    up1 = next(l.id for l in sim.links if l.a == ("leaf1", "Ethernet124"))
    ctl.post(f"/sim/links/{up1}/down")
    t = reach(ctl, "gpu01", "10.31.0.10", protocol="tcp", port=7)
    assert t["reachable"] and not any("ecmp" in h for h in t["forward"] if h["device"] == "leaf1")
    assert any(h["device"] == "spine2" for h in t["forward"])


def test_evpn_type5_routes_between_tenant_vrfs(fab):
    sim, ctl, dev = fab
    for leaf, vlan, port, net in (("leaf1", 110, "Ethernet4", "10.110.0"), ("leaf2", 210, "Ethernet4", "10.210.0")):
        patch(dev, leaf, "sonic-vrf", {"VRF": {"VRF_LIST": [{"vrf_name": "Vrf-a", "vni": 50001}]}})
        patch(dev, leaf, "sonic-bgp-global", {"BGP_GLOBALS": {"BGP_GLOBALS_LIST": [
            {"vrf_name": "Vrf-a", "local_asn": 65101 if leaf == "leaf1" else 65102}]},
            "BGP_GLOBALS_AF": {"BGP_GLOBALS_AF_LIST": [
                {"vrf_name": "Vrf-a", "afi_safi": "l2vpn_evpn", "advertise-ipv4-unicast": "true"}]}})
        patch(dev, leaf, "sonic-vlan", {"VLAN": {"VLAN_LIST": [{"name": f"Vlan{vlan}", "vlanid": vlan}]},
                                        "VLAN_MEMBER": {"VLAN_MEMBER_LIST": [
                                            {"name": f"Vlan{vlan}", "ifname": port, "tagging_mode": "untagged"}]}})
        patch(dev, leaf, "sonic-vlan-interface", {"VLAN_INTERFACE": {
            "VLAN_INTERFACE_LIST": [{"name": f"Vlan{vlan}", "vrf_name": "Vrf-a"}],
            "VLAN_INTERFACE_IPADDR_LIST": [{"name": f"Vlan{vlan}", "ip-prefix": f"{net}.1/24"}]}})
    dev("gpu02").put("/agent/v1/nics/eth0", json={"address": "10.110.0.10/24", "gateway": "10.110.0.1"})
    dev("gpu04").put("/agent/v1/nics/eth0", json={"address": "10.210.0.10/24", "gateway": "10.210.0.1"})
    rib = ctl.get("/sim/devices/leaf1/routing").json()["rib"]["Vrf-a"]
    r = next(x for x in rib if x["prefix"] == "10.210.0.0/24")
    assert r["nexthops"] == ["VXLAN leaf2 (VTEP 10.0.0.12)"]
    t = reach(ctl, "gpu02", "10.210.0.10")
    assert t["reachable"], t["reason"]
    assert any("VXLAN decap into VRF Vrf-a" in h["action"] for h in t["forward"])
    # the default VRF does not see tenant prefixes
    assert not any(x["prefix"] == "10.210.0.0/24" for x in ctl.get("/sim/devices/leaf1/routing").json()["rib"]["default"])


def test_shell_and_openconfig_views(fab):
    sim, ctl, dev = fab
    from fabricsim.shells import shell_for
    sh = shell_for(lambda: sim, sim.devices["leaf1"], "admin")
    out, _ = sh.run("show ip bgp summary")
    assert "local AS number 65101" in out
    assert any(l.split()[:4] == ["Ethernet124", "4", "65000", "spine1"] and " up " in l for l in out.splitlines())
    out, _ = sh.run("show ip route")
    lines = out.splitlines()
    i = next(n for n, l in enumerate(lines) if l.startswith("B>* 10.0.0.12/32"))
    assert "via Ethernet124" in lines[i] and lines[i + 1].strip() == "* via Ethernet120"  # ECMP pair
    oc = dev("leaf1").get("/restconf/data/openconfig-network-instance:network-instances", auth=SONIC).json()
    ni = oc["openconfig-network-instance:network-instances"]["network-instance"]
    default = next(n for n in ni if n["name"] == "default")
    nbrs = default["protocols"]["protocol"][0]["bgp"]["neighbors"]["neighbor"]
    assert {n["state"]["session-state"] for n in nbrs} == {"ESTABLISHED"}
