"""VRF route leaking, EVPN multihoming, attached hosts and the management interface."""

import copy

import pytest
from fastapi.testclient import TestClient

from fabricsim.app import build_control_app
from fabricsim.devices.sonic import RestconfError
from fabricsim.generator import generate
from fabricsim.simulator import Simulator

BASE = generate(spines=2, leaves=2, gpus_per_leaf=2, firewalls=0, bgp_evpn=True)
NIS = "openconfig-network-instance:network-instances"
IFS = "openconfig-interfaces:interfaces"
SONIC = ("admin", "YourPaSsWoRd")
ESI = "00f20000f20000000001"
AF = "BGP_GLOBALS_AF"


@pytest.fixture
def sim():
    return Simulator(copy.deepcopy(BASE))


@pytest.fixture
def ctl(sim):
    return TestClient(build_control_app(sim))


def configure(sim, dev, **tables):
    db = copy.deepcopy(sim.devices[dev].config_db)
    for table, rows in tables.items():
        for key, f in rows.items():
            db.setdefault(table, {}).setdefault(key, {}).update(f)
    sim.devices[dev].commit(db)


def remove(sim, dev, table, *keys):
    db = copy.deepcopy(sim.devices[dev].config_db)
    for key in keys:
        del db[table][key]
    sim.devices[dev].commit(db)


def rib(sim, dev, vrf="default"):
    return {r["prefix"]: r for r in sim.control_plane().device_view(dev)["rib"].get(vrf, [])}


def host(ctl, name, address, gateway, nic="eth0"):
    r = ctl.put(f"/devices/{name}/agent/v1/nics/{nic}", json={"address": address, "gateway": gateway})
    assert r.status_code == 200, r.text


def trace(ctl, a, b):
    return ctl.post("/sim/reachability", json={"source": a, "destination": b}).json()


def oc(ctl, method, dev, path, body=None):
    return ctl.request(method, f"/devices/{dev}/restconf/data/{path}", auth=SONIC, json=body)


def vrf(name, vid, port, gateway, vni, asn="65101"):
    """One tenant VRF with one VLAN and BGP that redistributes connected routes and speaks EVPN."""
    return {"VRF": {name: {"vni": str(vni)}}, "VLAN": {f"Vlan{vid}": {"vlanid": str(vid)}},
            "VLAN_MEMBER": {f"Vlan{vid}|{port}": {"tagging_mode": "untagged"}},
            "VLAN_INTERFACE": {f"Vlan{vid}": {"vrf_name": name}, f"Vlan{vid}|{gateway}": {}},
            "BGP_GLOBALS": {name: {"local_asn": asn}},
            AF: {f"{name}|ipv4_unicast": {}, f"{name}|l2vpn_evpn": {"advertise-ipv4-unicast": "true"}},
            "ROUTE_REDISTRIBUTE": {f"{name}|connected|bgp|ipv4": {}}}


# ---- VRF route leaking -----------------------------------------------------------

@pytest.fixture
def tenants(sim, ctl):
    """gpu01 in VrfA and gpu02 in VrfB on leaf1, gpu03 in VrfB on leaf2."""
    configure(sim, "leaf1", **vrf("VrfA", 10, "Ethernet0", "10.1.0.1/24", 3010))
    configure(sim, "leaf1", **vrf("VrfB", 20, "Ethernet4", "10.2.0.1/24", 3020))
    configure(sim, "leaf2", **vrf("VrfB", 21, "Ethernet0", "10.3.0.1/24", 3020, "65102"))
    host(ctl, "gpu01", "10.1.0.11/24", "10.1.0.1")
    host(ctl, "gpu02", "10.2.0.11/24", "10.2.0.1")
    host(ctl, "gpu03", "10.3.0.11/24", "10.3.0.1")


def leak(sim, a="VrfB", b="VrfA", **fields):
    configure(sim, "leaf1", **{AF: {"VrfA|ipv4_unicast": {"import_vrf": [a], **fields},
                                    "VrfB|ipv4_unicast": {"import_vrf": [b]}}})


def test_vrfs_are_isolated_until_both_import(sim, ctl, tenants):
    assert not trace(ctl, "gpu01", "10.2.0.11")["reachable"]
    configure(sim, "leaf1", **{AF: {"VrfA|ipv4_unicast": {"import_vrf": ["VrfB"]}}})
    assert not trace(ctl, "gpu01", "10.2.0.11")["reachable"]  # no way back
    leak(sim)
    t = trace(ctl, "gpu01", "10.2.0.11")
    assert t["reachable"] and "next-hop VRF VrfB" in str(t)
    assert rib(sim, "leaf1", "VrfA")["10.2.0.0/24"]["learned_from"] == "VRF VrfB"


def test_type5_routes_leak_and_the_import_is_not_transitive(sim, ctl, tenants):
    leak(sim)
    assert "10.3.0.0/24" in rib(sim, "leaf1", "VrfA")
    configure(sim, "leaf1", VRF={"VrfC": {}}, BGP_GLOBALS={"VrfC": {"local_asn": "65101"}},
              **{AF: {"VrfC|ipv4_unicast": {"import_vrf": ["VrfA"]}}})
    assert set(rib(sim, "leaf1", "VrfC")) == {"10.1.0.0/24"}


def test_leaked_route_is_advertised_as_type5_so_remote_hosts_can_answer(sim, ctl, tenants):
    leak(sim)
    assert "10.1.0.0/24" in rib(sim, "leaf2", "VrfB")
    assert trace(ctl, "gpu01", "10.3.0.11")["reachable"]


def test_import_policy_matches_the_source_vrf_and_explains_the_drop(sim, ctl, tenants):
    configure(sim, "leaf1", PREFIX_SET={"P": {"mode": "IPv4"}}, PREFIX={"P|10.3.0.0/24|exact": {}},
              ROUTE_MAP_SET={"M": {}},
              ROUTE_MAP={"M|10": {"route_operation": "permit", "match_src_vrf": "VrfB", "match_prefix_set": "P",
                                  "set_local_pref": "300"}})
    leak(sim, import_vrf_route_map="M")
    got = rib(sim, "leaf1", "VrfA")
    assert got["10.3.0.0/24"]["local_pref"] == 300 and "10.2.0.0/24" not in got
    t = trace(ctl, "gpu01", "10.2.0.11")
    assert not t["reachable"] and "no route to 10.2.0.11" in t["reason"] and "route-map M" in t["reason"]
    with pytest.raises(RestconfError, match="import_vrf_route_map"):
        remove(sim, "leaf1", "ROUTE_MAP_SET", "M")


def test_import_through_openconfig(sim, ctl, tenants):
    path = f"{NIS}/network-instance=VrfA/protocols/protocol=BGP,bgp/bgp/global/afi-safis/afi-safi=IPV4_UNICAST" \
           "/import-network-instance/config"
    r = oc(ctl, "PATCH", "leaf1", path, {"config": {"name": ["VrfB"]}})
    assert r.status_code in (201, 204), r.text
    assert sim.devices["leaf1"].config_db[AF]["VrfA|ipv4_unicast"]["import_vrf"] == ["VrfB"]
    assert "VrfB" in oc(ctl, "GET", "leaf1", path).text
    assert "10.2.0.0/24" in rib(sim, "leaf1", "VrfA")


# ---- attached hosts --------------------------------------------------------------

def test_attached_host_routes_reach_the_other_leaf(sim, ctl, tenants):
    r = oc(ctl, "PATCH", "leaf1", f"{NIS}/network-instance=VrfB/protocols/protocol=ATTACHED_HOST,attached-host", {
        "protocol": [{"identifier": "ATTACHED_HOST", "name": "attached-host", "attached-host": {"interfaces": {
            "interface": [{"address-family": "IPV4", "interface-id": "Vlan20",
                           "config": {"address-family": "IPV4", "interface-id": "Vlan20"}}]}}}]})
    assert r.status_code in (201, 204), r.text
    assert rib(sim, "leaf1", "VrfB")["10.2.0.11/32"]["protocol"] == "attached-host"
    assert "10.2.0.11/32" not in rib(sim, "leaf2", "VrfB")  # not redistributed yet
    configure(sim, "leaf1", ROUTE_REDISTRIBUTE={"VrfB|attached-host|bgp|ipv4": {}})
    assert "10.2.0.11/32" in rib(sim, "leaf2", "VrfB")
    assert trace(ctl, "gpu03", "10.2.0.11")["reachable"]
    configure(sim, "leaf1", ROUTE_MAP_SET={"F": {}}, ROUTE_MAP={
        "F|10": {"route_operation": "deny", "match_protocol": "attached-host"}, "F|20": {"route_operation": "permit"}},
        **{AF: {"VrfB|l2vpn_evpn": {"advertise-ipv4-unicast-route-map": ["F"]}}})
    assert "10.2.0.11/32" not in rib(sim, "leaf2", "VrfB") and "10.2.0.0/24" in rib(sim, "leaf2", "VrfB")


# ---- EVPN multihoming ------------------------------------------------------------

@pytest.fixture
def multihomed():
    """gpu01 bonded to both leaves and gpu02 on leaf2, one VLAN with an anycast gateway, no VNI, no MCLAG."""
    def leaf(port):
        return {"PORTCHANNEL": {"PortChannel1": {"admin_status": "up", "system_mac": "f2:00:00:00:00:01"}},
                "PORTCHANNEL_MEMBER": {f"PortChannel1|{port}": {}},
                "EVPN_ETHERNET_SEGMENT": {"PortChannel1": {"ifname": "PortChannel1", "esi": ESI,
                                                           "esi_type": "TYPE_0_OPERATOR_CONFIGURED"}},
                "VLAN": {"Vlan100": {"vlanid": "100"}},
                "VLAN_MEMBER": {"Vlan100|PortChannel1": {"tagging_mode": "untagged"},
                                "Vlan100|Ethernet4": {"tagging_mode": "untagged"}},
                "VXLAN_TUNNEL": {"vtep1": {"src_ip": "10.0.0.1"}}}
    return Simulator({"name": "mh", "devices": [
        {"name": "leafA", "type": "sonic", "port": 9701, "config_db": leaf("Ethernet0")},
        {"name": "leafB", "type": "sonic", "port": 9702, "config_db": leaf("Ethernet0")},
        {"name": "gpu1", "type": "gpu_node", "port": 9711, "nics": ["eth0", "eth1"],
         "bonds": [{"name": "bond0", "mode": "802.3ad", "members": ["eth0", "eth1"], "address": "10.0.0.1/24"}]},
        {"name": "gpu2", "type": "gpu_node", "port": 9712, "nics": [{"name": "eth0", "address": "10.0.0.2/24"}]},
    ], "links": [["gpu1:eth0", "leafA:Ethernet0"], ["gpu1:eth1", "leafB:Ethernet0"], ["gpu2:eth0", "leafB:Ethernet4"]]})


def members(sim):
    return sim.lag().groups[("gpu1", "bond0")]["members"]


def test_one_segment_on_two_leaves_bundles_the_bond(multihomed):
    assert members(multihomed) == {"eth0": "bundled", "eth1": "bundled"}
    assert multihomed.lag().groups[("leafB", "PortChannel1")]["esi"] == ESI


@pytest.mark.parametrize("table,change", [
    ("EVPN_ETHERNET_SEGMENT", {"esi": "00f20000f20000000002"}), ("PORTCHANNEL", {"system_mac": "f2:00:00:00:00:02"})])
def test_segments_must_agree(multihomed, table, change):
    configure(multihomed, "leafB", **{table: {"PortChannel1": change}})
    assert members(multihomed) == {"eth0": "bundled", "eth1": "standby"}


def test_a_leaf_uses_its_own_link_to_a_multihomed_host(multihomed):
    ctl = TestClient(build_control_app(multihomed))
    t = trace(ctl, "gpu2", "10.0.0.1")
    assert t["reachable"] and "leafB" in str(t) and "leafA" not in str(t)


def test_failover_to_the_remaining_leaf(multihomed):
    ctl = TestClient(build_control_app(multihomed))
    link = next(x for x in multihomed.links if x.a == ("gpu1", "eth0"))
    ctl.post(f"/sim/links/{link.id}/down")
    assert members(multihomed) == {"eth0": "down", "eth1": "bundled"}
    assert trace(ctl, "gpu1", "10.0.0.2")["reachable"]


def test_segment_through_openconfig(multihomed):
    ctl = TestClient(build_control_app(multihomed))
    path = f"{NIS}/network-instance=default/evpn/ethernet-segments/ethernet-segment=PortChannel1"
    assert ESI in oc(ctl, "GET", "leafA", path).text
    assert oc(ctl, "DELETE", "leafB", path).status_code == 204
    assert members(multihomed)["eth1"] == "standby"
    body = {"ethernet-segment": [{"name": "PortChannel1", "config": {
        "name": "PortChannel1", "interface": "PortChannel1", "esi": ESI, "esi-type": "TYPE_0_OPERATOR_CONFIGURED"}}]}
    assert oc(ctl, "PATCH", "leafB", path, body).status_code == 201
    assert members(multihomed)["eth1"] == "bundled"


# ---- management interface --------------------------------------------------------

def test_management_interface_is_out_of_band(sim, ctl):
    body = {IFS: {"interface": [{"name": "Management0", "config": {"name": "Management0", "description": "oob",
            "enabled": True}, "subinterfaces": {"subinterface": [{"index": 0, "openconfig-if-ip:ipv4": {
                "addresses": {"address": [{"ip": "172.30.0.11", "config": {"ip": "172.30.0.11",
                                                                         "prefix-length": 21}}]}}}]}}]}}
    r = oc(ctl, "PATCH", "leaf1", IFS, body)
    assert r.status_code == 204, r.text
    db = sim.devices["leaf1"].config_db
    assert db["MGMT_INTERFACE"] == {"eth0|172.30.0.11/21": {}} and db["MGMT_PORT"]["eth0"]["description"] == "oob"
    assert "172.30.0.11" in oc(ctl, "GET", "leaf1", f"{IFS}/interface=Management0").text
    assert sim.devices["spine1"].lldp_neighbor("Ethernet0")["management_address"] == "172.30.0.11"
    assert not any(str(i.ip.ip) == "172.30.0.11" for i in sim.fabric.model().ifs)
    r = oc(ctl, "PATCH", "leaf1", f"{IFS}/interface=Management0/subinterfaces",
           {"subinterfaces": {"subinterface": [{"index": 5, "config": {"index": 5}}]}})
    assert r.status_code >= 400


# ---- validation ------------------------------------------------------------------

@pytest.mark.parametrize("tables,message", [
    ({AF: {"default|ipv4_unicast": {"import_vrf": ["VrfX"]}}}, "VrfX does not exist"),
    ({AF: {"default|ipv4_unicast": {"import_vrf": ["default"]}}}, "own VRF"),
    ({"EVPN_ETHERNET_SEGMENT": {"PortChannel9": {"esi": ESI}}}, "PORTCHANNEL PortChannel9 does not exist"),
    ({"PORTCHANNEL": {"PortChannel9": {}}, "EVPN_ETHERNET_SEGMENT": {"PortChannel9": {"esi": "00f2"}}}, "10 bytes"),
    ({"PORTCHANNEL": {"PortChannel9": {}}, "EVPN_ETHERNET_SEGMENT": {"PortChannel9": {"esi": "AUTO"}}}, "AUTO"),
    ({"PORTCHANNEL": {"PortChannel9": {"system_mac": "zz"}}}, "invalid system_mac"),
    ({"EVPN_MH_GLOBAL": {"default": {"startup_delay": "soon"}}}, "0-3600"),
    ({"ATTACHED_HOST": {"Vlan999|ipv4": {}}}, "not a routed interface"),
    ({"ATTACHED_HOST": {"Vlan999": {}}}, "ipv4 or ipv6"),
    ({"MGMT_INTERFACE": {"eth0|10.0.0.300/24": {}}}, "MGMT_INTERFACE"),
    ({"MGMT_INTERFACE": {"eth0|10.0.0.3/24": {"gwaddr": "10.9.0.1"}}}, "not in 10.0.0.0/24"),
    ({"MGMT_PORT": {"eth1": {}}}, "management port is eth0"),
])
def test_invalid_rows_are_refused(sim, tables, message):
    with pytest.raises(RestconfError, match=message):
        configure(sim, "leaf1", **tables)
