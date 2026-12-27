"""Writable OpenConfig: what is written lands in CONFIG_DB, reads back, and changes reachability."""

import copy
import json

import pytest
from fastapi.testclient import TestClient

from conftest import SONIC
from fabricsim.app import build_control_app
from fabricsim.generator import generate
from fabricsim.simulator import Simulator

IFS = "openconfig-interfaces:interfaces"
NIS = "openconfig-network-instance:network-instances"
ACL = "openconfig-acl:acl"
POL = "openconfig-routing-policy:routing-policy"
BASE = generate(spines=2, leaves=2, gpus_per_leaf=2, firewalls=0, bgp_evpn=True)


class Leaf:
    def __init__(self, app, sim, name):
        self.http = TestClient(app, base_url=f"http://testserver/devices/{name}")
        self.sim, self.name = sim, name

    @property
    def db(self):
        return self.sim.devices[self.name].config_db

    def call(self, method, path, body=None):
        return self.http.request(method, f"/restconf/data/{path}", auth=SONIC,
                                 content=None if body is None else json.dumps(body))

    def ok(self, method, path, body=None):
        r = self.call(method, path, body)
        assert r.status_code in (200, 201, 204), r.text
        return r.json() if method == "GET" else r.status_code

    def error(self, method, path, body=None):
        r = self.call(method, path, body)
        assert r.status_code >= 400, "expected an error"
        return r.status_code, r.json()["ietf-restconf:errors"]["error"][0]["error-message"]


@pytest.fixture
def sim():
    return Simulator(copy.deepcopy(BASE))


@pytest.fixture
def ctl(sim):
    return TestClient(build_control_app(sim))


@pytest.fixture
def leaf1(sim, ctl):
    return Leaf(ctl.app, sim, "leaf1")


@pytest.fixture
def leaf2(sim, ctl):
    return Leaf(ctl.app, sim, "leaf2")


def access(port, vid):
    return {"name": port, "config": {"name": port}, "openconfig-if-ethernet:ethernet": {
        "openconfig-vlan:switched-vlan": {"config": {"interface-mode": "ACCESS", "access-vlan": vid}}}}


def vlan(vid, address=None):
    name = f"Vlan{vid}"
    entry = {"name": name, "config": {"name": name, "enabled": True}}
    if address:
        ip, _, plen = address.partition("/")
        entry["openconfig-vlan:routed-vlan"] = {"openconfig-if-ip:ipv4": {"addresses": {"address": [
            {"ip": ip, "config": {"ip": ip, "prefix-length": int(plen)}}]}}}
    return entry


def interfaces(*entries):
    return {IFS: {"interface": list(entries)}}


def segment(leaf, address="10.9.0.1/24"):
    """gpu ports Ethernet0 and Ethernet4 of ``leaf`` in one VLAN."""
    leaf.ok("PATCH", IFS, interfaces(vlan(100, address), access("Ethernet0", 100), access("Ethernet4", 100)))


# ---- interfaces ------------------------------------------------------------------

def test_vlan_and_access_port_round_trip(leaf1):
    segment(leaf1)
    assert leaf1.db["VLAN"]["Vlan100"]["vlanid"] == 100
    assert leaf1.db["VLAN_MEMBER"]["Vlan100|Ethernet0"] == {"tagging_mode": "untagged"}
    assert "Vlan100|10.9.0.1/24" in leaf1.db["VLAN_INTERFACE"]
    got = leaf1.ok("GET", f"{IFS}/interface=Ethernet0/ethernet/switched-vlan/config")
    assert got == {"openconfig-interfaces:config": {"interface-mode": "ACCESS", "access-vlan": 100}}
    addr = leaf1.ok("GET", f"{IFS}/interface=Vlan100/routed-vlan/ipv4/addresses/address=10.9.0.1")
    assert addr["openconfig-interfaces:address"][0]["config"]["prefix-length"] == 24


def test_get_keeps_operational_state_next_to_config(leaf1):
    entry = leaf1.ok("GET", f"{IFS}/interface=Ethernet0")["openconfig-interfaces:interface"][0]
    assert entry["state"]["oper-status"] and "counters" in entry["state"]


def test_patch_merges_put_replaces_delete_removes(leaf1):
    path = f"{IFS}/interface=Ethernet0/ethernet/switched-vlan/config"
    leaf1.ok("PATCH", IFS, interfaces(*[vlan(v) for v in (10, 11, 12, 13)]))
    leaf1.ok("PATCH", path, {"config": {"interface-mode": "TRUNK", "trunk-vlans": ["10..11"]}})
    leaf1.ok("PATCH", path, {"trunk-vlans": [12]})  # the bare content is accepted too
    vids = lambda: sorted(k.split("|")[0] for k in leaf1.db.get("VLAN_MEMBER", {}) if k.endswith("|Ethernet0"))
    assert vids() == ["Vlan10", "Vlan11", "Vlan12"]
    leaf1.ok("PUT", path, {"config": {"interface-mode": "TRUNK", "trunk-vlans": [13]}})
    assert vids() == ["Vlan13"]
    leaf1.ok("DELETE", path)
    assert vids() == []


def test_post_creates_and_conflicts(leaf1):
    assert leaf1.ok("POST", IFS, {"interface": [vlan(200)]}) == 201
    status, message = leaf1.error("POST", IFS, {"interface": [vlan(200)]})
    assert status == 409 and "already exists" in message


def test_port_settings_and_reset(leaf1):
    path = f"{IFS}/interface=Ethernet0"
    leaf1.ok("PATCH", f"{path}/config", {"config": {"mtu": 1500, "enabled": False, "description": "x"}})
    assert (leaf1.db["PORT"]["Ethernet0"]["mtu"], leaf1.db["PORT"]["Ethernet0"]["admin_status"]) == ("1500", "down")
    leaf1.ok("DELETE", path)
    port = leaf1.db["PORT"]["Ethernet0"]
    assert port["mtu"] == "9100" and port["admin_status"] == "up" and "description" not in port


def test_portchannel_members(leaf1):
    leaf1.ok("PATCH", IFS, interfaces(
        {"name": "PortChannel5", "config": {"name": "PortChannel5"}, "aggregation": {"config": {"min-links": 1}}},
        {"name": "Ethernet0", "ethernet": {"config": {"openconfig-if-aggregate:aggregate-id": "PortChannel5"}}}))
    assert "PortChannel5|Ethernet0" in leaf1.db["PORTCHANNEL_MEMBER"]
    leaf1.ok("DELETE", f"{IFS}/interface=Ethernet0/ethernet/config/aggregate-id")
    assert not leaf1.db["PORTCHANNEL_MEMBER"]


def test_static_anycast_gateway_is_the_same_on_both_leaves(sim, leaf1, leaf2):
    for leaf in (leaf1, leaf2):
        leaf.ok("PATCH", IFS, interfaces(vlan(100)))
        leaf.ok("PATCH", f"{NIS}/network-instance=default/global-sag/config", {"config": {"anycast-mac": "00:00:00:11:11:11"}})
        leaf.ok("PATCH", f"{IFS}/interface=Vlan100/routed-vlan/ipv4/sag-ipv4/config",
                {"config": {"static-anycast-gateway": ["10.9.0.1/24"]}})
        assert leaf.db["SAG"]["Vlan100|IPv4"]["gwip"] == ["10.9.0.1/24"]
    svis = [i.id for i in sim.fabric.model().ifs if str(i.ip) == "10.9.0.1/24"]
    assert sorted(svis) == ["leaf1:Vlan100", "leaf2:Vlan100"]


def test_tagged_subinterface(sim, leaf1):
    sub = {"index": 10, "config": {"index": 10}, "openconfig-vlan:vlan": {"config": {"vlan-id": 10}},
           "openconfig-if-ip:ipv4": {"addresses": {"address": [
               {"ip": "10.8.0.1", "config": {"ip": "10.8.0.1", "prefix-length": 31}}]}}}
    leaf1.ok("PATCH", f"{IFS}/interface=Ethernet0/subinterfaces", {"subinterfaces": {"subinterface": [sub]}})
    assert leaf1.db["VLAN_SUB_INTERFACE"]["Ethernet0.10"]["vlan"] == "10"
    assert "leaf1:Ethernet0.10" in {i.id for i in sim.fabric.model().ifs}
    leaf1.ok("DELETE", f"{IFS}/interface=Ethernet0/subinterfaces/subinterface=10")
    assert not leaf1.db["VLAN_SUB_INTERFACE"]


@pytest.mark.parametrize("path,body,message", [
    (f"{IFS}/interface=Ethernet0/config", {"config": {"loopback-mode": True}}, "loopback-mode is not modelled"),
    (f"{IFS}/interface=Ethernet999", {"interface": [{"name": "Ethernet999"}]}, "does not exist on this platform"),
    (f"{IFS}/interface=Ethernet0/state", {"state": {}}, "read-only"),
    (f"{IFS}/interface=Ethernet0/config", {"config": {"mtu": "big"}}, "mtu"),
    (f"{IFS}/interface=Ethernet0/config", {"config": {"name": "Ethernet4"}}, "does not match the list key"),
    (f"{IFS}/interface=Ethernet0/ethernet/switched-vlan/config", {"config": {"access-vlan": 777}}, "Vlan777"),
    (f"{IFS}/interface=Ethernet0/subinterfaces/subinterface=0/ipv4/addresses/address=10.0.0.1",
     {"address": [{"ip": "10.0.0.1", "config": {"ip": "10.0.0.1"}}]}, "prefix-length is mandatory"),
    (IFS, [1], "expected an object"),
    (f"{IFS}/interface=Ethernet0", [None], "expected an object"),
    (f"{IFS}/interface", {"interface": [None]}, "expected list entries"),
    (f"{IFS}/interface=Ethernet0/config", {"config": 7}, "expected an object"),
    (f"{IFS}/interface=Ethernet0", {"interface": [{"name": "Ethernet0", "config": 7}]}, "expected an object"),
])
def test_errors_leave_the_configuration_alone(leaf1, path, body, message):
    before = copy.deepcopy(leaf1.db)
    status, text = leaf1.error("PATCH", path, body)
    assert 400 <= status < 500 and message in text
    assert leaf1.db == before


# ---- VRFs ------------------------------------------------------------------------

def test_vrf_binding_keeps_addresses_and_isolates(leaf1):
    segment(leaf1)
    vrf = {"name": "VrfA", "config": {"name": "VrfA", "enabled": True}, "interfaces": {"interface": [
        {"id": "Vlan100", "config": {"id": "Vlan100"}}]}}
    leaf1.ok("PATCH", NIS, {NIS: {"network-instance": [vrf]}})
    assert leaf1.db["VLAN_INTERFACE"]["Vlan100"]["vrf_name"] == "VrfA"
    assert "Vlan100|10.9.0.1/24" in leaf1.db["VLAN_INTERFACE"]
    leaf1.ok("DELETE", f"{NIS}/network-instance=VrfA")
    assert "VrfA" not in leaf1.db["VRF"] and "vrf_name" not in leaf1.db["VLAN_INTERFACE"]["Vlan100"]


def test_static_route_next_hops(leaf1):
    base = f"{NIS}/network-instance=default/protocols/protocol=STATIC,static/static-routes/static=10.77.0.0%2F16"

    def hop(ip):
        return {"next-hop": [{"index": ip, "config": {"index": ip, "next-hop": ip}}]}

    leaf1.ok("PATCH", base, {"static": [{"prefix": "10.77.0.0/16", "next-hops": hop("10.0.0.21")}]})
    leaf1.ok("PATCH", f"{base}/next-hops", {"next-hops": hop("10.0.0.22")})
    assert leaf1.db["STATIC_ROUTE"]["default|10.77.0.0/16"]["nexthop"] == "10.0.0.21,10.0.0.22"
    assert "no next hop" in leaf1.error("PATCH", base.replace("77", "78"), {"static": [{"prefix": "10.78.0.0/16"}]})[1]
    leaf1.ok("DELETE", base)
    assert not leaf1.db["STATIC_ROUTE"]


# ---- BGP and routing policy ------------------------------------------------------

def test_bgp_built_with_openconfig_comes_up(sim, leaf1):
    """Remove leaf1's BGP and configure it again through OpenConfig only."""
    db = copy.deepcopy(leaf1.db)
    ports = [k.split("|")[1] for k in db["BGP_NEIGHBOR"]]
    for table in ("BGP_NEIGHBOR_AF", "BGP_NEIGHBOR", "BGP_GLOBALS_AF", "BGP_GLOBALS", "ROUTE_REDISTRIBUTE"):
        db.pop(table)
    sim.devices["leaf1"].commit(db)
    afs = {"afi-safi": [{"afi-safi-name": f"openconfig-bgp-types:{a}", "config": {"afi-safi-name": a, "enabled": True}}
                        for a in ("IPV4_UNICAST", "L2VPN_EVPN")]}
    bgp = {"global": {"config": {"as": 65101, "router-id": "10.0.0.11"}, "afi-safis": {"afi-safi": [
        {"afi-safi-name": "IPV4_UNICAST"},
        {"afi-safi-name": "L2VPN_EVPN", "l2vpn-evpn": {"config": {"advertise-all-vni": True}}}]}},
        "neighbors": {"neighbor": [{"neighbor-address": p, "config": {"peer-type": "EXTERNAL", "enabled": True},
                                    "afi-safis": afs} for p in ports]}}
    ni = {"name": "default", "protocols": {"protocol": [
        {"identifier": "openconfig-policy-types:BGP", "name": "bgp", "bgp": bgp}]},
        "table-connections": {"table-connection": [
            {"src-protocol": "DIRECTLY_CONNECTED", "dst-protocol": "BGP", "address-family": "IPV4"}]}}
    leaf1.ok("PATCH", NIS, {NIS: {"network-instance": [ni]}})
    view = sim.control_plane().device_view("leaf1")
    assert {s["state"] for s in view["sessions"]} == {"Established"}
    assert "10.0.0.12/32" in {r["prefix"] for r in view["rib"]["default"]}
    proto = f"{NIS}/network-instance=default/protocols/protocol=BGP,bgp"
    got = leaf1.ok("GET", f"{proto}/bgp/neighbors/neighbor={ports[0]}")["openconfig-network-instance:neighbor"][0]
    assert got["state"]["session-state"] == "ESTABLISHED" and got["config"]["peer-type"] == "EXTERNAL"


def test_policy_applied_to_a_neighbor_filters_routes(sim, leaf1):
    leaf1.ok("PATCH", POL, {POL: {
        "defined-sets": {"prefix-sets": {"prefix-set": [{"name": "LO", "config": {"name": "LO", "mode": "IPV4"},
            "prefixes": {"prefix": [{"ip-prefix": "10.0.0.12/32", "masklength-range": "exact"}]}}]}},
        "policy-definitions": {"policy-definition": [{"name": "IN", "statements": {"statement": [
            {"name": "10", "conditions": {"match-prefix-set": {"config": {"prefix-set": "LO"}}},
             "actions": {"config": {"policy-result": "REJECT_ROUTE"}}},
            {"name": "20", "actions": {"config": {"policy-result": "ACCEPT_ROUTE"}}}]}}]}}})
    for port in [k.split("|")[1] for k in leaf1.db["BGP_NEIGHBOR"]]:
        leaf1.ok("PATCH", f"{NIS}/network-instance=default/protocols/protocol=BGP,bgp/bgp/neighbors/neighbor={port}"
                 "/afi-safis/afi-safi=IPV4_UNICAST/apply-policy/config", {"config": {"import-policy": ["IN"]}})
    prefixes = {r["prefix"] for r in sim.control_plane().device_view("leaf1")["rib"]["default"]}
    assert "10.0.0.12/32" not in prefixes
    status, message = leaf1.error("DELETE", f"{POL}/policy-definitions/policy-definition=IN")
    assert status == 400 and "ROUTE_MAP_SET IN does not exist" in message


def test_ipv6_prefix_keys_are_not_confused(leaf1):
    rows = [{"ip-prefix": f"2001:db8:{i}::/48", "masklength-range": "exact"} for i in (1, 2)]
    base = f"{POL}/defined-sets/prefix-sets/prefix-set=P6"
    leaf1.ok("PATCH", base, {"prefix-set": [{"name": "P6", "config": {"mode": "IPV6"}, "prefixes": {"prefix": rows}}]})
    got = leaf1.ok("GET", f"{base}/prefixes/prefix=2001%3Adb8%3A2%3A%3A%2F48,exact")
    assert got["openconfig-routing-policy:prefix"][0]["ip-prefix"] == "2001:db8:2::/48"


def test_unmodelled_policy_is_refused(leaf1):
    body = {"actions": {"bgp-actions": {"config": {"set-next-hop": "10.0.0.1"}}}}
    status, message = leaf1.error("PATCH", f"{POL}/policy-definitions/policy-definition=M/statements/statement=10", body)
    assert status == 405 and "set-next-hop is not modelled" in message


# ---- ACLs ------------------------------------------------------------------------

def acl(name="WEB", action="DROP", port=443, **bind):
    entry = {"sequence-id": 10, "config": {"sequence-id": 10},
             "ipv4": {"config": {"source-address": "10.9.0.0/24", "protocol": "openconfig-packet-match-types:IP_TCP"}},
             "transport": {"config": {"destination-port": port}},
             "actions": {"config": {"forwarding-action": f"openconfig-acl:{action}"}}}
    key = {"name": name, "type": "openconfig-acl:ACL_IPV4"}
    stage, port_name = next(iter(bind.items()), (None, None))
    out = {"acl-sets": {"acl-set": [{**key, "config": key, "acl-entries": {"acl-entry": [entry]}}]}}
    if stage:
        ref = {"set-name": name, "type": "ACL_IPV4"}
        out["interfaces"] = {"interface": [{"id": port_name, "config": {"id": port_name},
                                            f"{stage}-acl-sets": {f"{stage}-acl-set": [{**ref, "config": ref}]}}]}
    return {ACL: out}


def test_acl_rows_and_round_trip(leaf1):
    segment(leaf1)
    leaf1.ok("PATCH", ACL, acl(port="8000..8080", ingress="Ethernet0"))
    assert leaf1.db["ACL_TABLE"]["WEB"] == {"type": "L3", "stage": "ingress", "ports": ["Ethernet0"]}
    rule = leaf1.db["ACL_RULE"]["WEB|RULE_10"]
    assert rule == {"PRIORITY": "65525", "SRC_IP": "10.9.0.0/24", "IP_PROTOCOL": "6",
                    "L4_DST_PORT_RANGE": "8000-8080", "PACKET_ACTION": "DROP"}
    got = leaf1.ok("GET", f"{ACL}/acl-sets/acl-set=WEB,ACL_IPV4/acl-entries/acl-entry=10")
    entry = got["openconfig-acl:acl-entry"][0]
    assert entry["transport"]["config"]["destination-port"] == "8000..8080"
    assert entry["actions"]["config"]["forwarding-action"] == "DROP"


def test_acl_has_one_stage_and_a_known_action(leaf1):
    leaf1.ok("PATCH", ACL, acl(ingress="Ethernet0"))
    both = {"interfaces": acl(egress="Ethernet4")[ACL]["interfaces"]}
    assert "already bound for ingress" in leaf1.error("PATCH", ACL, {ACL: both})[1]
    assert "TRANSIT is not supported" in leaf1.error("PATCH", ACL, acl("T", action="TRANSIT"))[1]


def test_deleting_acl_requires_unbinding_rules(leaf1):
    leaf1.ok("PATCH", ACL, acl(ingress="Ethernet0"))
    leaf1.ok("DELETE", f"{ACL}/acl-sets/acl-set=WEB,ACL_IPV4")
    assert not leaf1.db["ACL_TABLE"] and not leaf1.db["ACL_RULE"]


# ---- effect on reachability ------------------------------------------------------

@pytest.fixture
def routed(ctl, leaf1):
    """gpu01 in Vlan100 and gpu02 in Vlan101, both routed by leaf1."""
    leaf1.ok("PATCH", IFS, interfaces(vlan(100, "10.9.0.1/24"), vlan(101, "10.9.1.1/24"),
                                      access("Ethernet0", 100), access("Ethernet4", 101)))
    for node, net in (("gpu01", "10.9.0"), ("gpu02", "10.9.1")):
        TestClient(ctl.app, base_url=f"http://testserver/devices/{node}").put(
            "/agent/v1/nics/eth0", json={"address": f"{net}.10/24", "gateway": f"{net}.1"})

    def reach(dst="10.9.1.10", port=443):
        return ctl.post("/sim/reachability", json={"source": "gpu01", "destination": dst,
                                                   "protocol": "tcp", "port": port}).json()
    return reach


@pytest.mark.parametrize("stage,bound", [("ingress", "Ethernet0"), ("ingress", "Vlan100"),
                                         ("egress", "Ethernet4"), ("egress", "Vlan101")])
def test_acl_blocks_on_ports_and_vlans_in_both_stages(leaf1, routed, stage, bound):
    assert routed()["reachable"]
    leaf1.ok("PATCH", ACL, acl(port="440..450", **{stage: bound}))
    t = routed()
    assert not t["reachable"] and "ACL WEB|RULE_10 DROP" in t["reason"] and bound in t["reason"]
    assert routed(port=22)["reachable"]
    leaf1.ok("DELETE", f"{ACL}/interfaces/interface={bound}")
    assert routed()["reachable"]


@pytest.mark.parametrize("stage,bound", [("ingress", "Vlan101"), ("egress", "Ethernet0")])
def test_acl_on_the_wrong_side_does_not_match(leaf1, routed, stage, bound):
    leaf1.ok("PATCH", ACL, acl(**{stage: bound}))
    assert routed()["reachable"]


def test_vlan_shutdown_removes_its_gateway(leaf1, routed):
    leaf1.ok("PATCH", f"{IFS}/interface=Vlan101/config", {"config": {"enabled": False}})
    assert not routed()["reachable"]


def test_moving_one_vlan_to_a_vrf_isolates_it(leaf1, routed):
    leaf1.ok("PATCH", f"{NIS}/network-instance=VrfB", {"network-instance": [
        {"name": "VrfB", "interfaces": {"interface": [{"id": "Vlan101"}]}}]})
    t = routed()
    assert not t["reachable"] and "no route" in t["reason"]


def test_traffic_over_tagged_subinterfaces(sim, ctl, leaf1, routed):
    spine = Leaf(ctl.app, sim, "spine1")
    for sw, port, ip in ((leaf1, "Ethernet124", "10.8.0.0"), (spine, "Ethernet0", "10.8.0.1")):
        sw.ok("PATCH", f"{IFS}/interface={port}/subinterfaces/subinterface=10", {"subinterface": [
            {"index": 10, "vlan": {"config": {"vlan-id": 10}}, "ipv4": {"addresses": {"address": [
                {"ip": ip, "config": {"ip": ip, "prefix-length": 31}}]}}}]})
    route = {"static": [{"prefix": "10.9.0.0/24", "next-hops": {"next-hop": [
        {"index": "10.8.0.0", "config": {"next-hop": "10.8.0.0"}}]}}]}
    spine.ok("PATCH", f"{NIS}/network-instance=default/protocols/protocol=STATIC,static/static-routes", route)
    assert routed("10.8.0.1")["reachable"], routed("10.8.0.1")["reason"]
    spine.ok("PATCH", f"{IFS}/interface=Ethernet0/subinterfaces/subinterface=10/vlan/config", {"vlan-id": 11})
    assert not routed("10.8.0.1")["reachable"]  # tags no longer match


def test_bgp_unnumbered_over_tagged_subinterfaces(sim, ctl, leaf1, routed):
    spine = Leaf(ctl.app, sim, "spine1")
    for sw, port, asn, vlan_id in ((leaf1, "Ethernet124", 65101, 20), (spine, "Ethernet0", 65000, 20)):
        name = f"{port}.{vlan_id}"
        sw.ok("PATCH", f"{IFS}/interface={port}/subinterfaces/subinterface={vlan_id}", {"subinterface": [
            {"index": vlan_id, "vlan": {"config": {"vlan-id": vlan_id}}, "ipv6": {"config": {"enabled": True}}}]})
        afs = {"afi-safi": [{"afi-safi-name": "IPV4_UNICAST", "config": {"enabled": True}}]}
        sw.ok("PATCH", f"{NIS}/network-instance=VrfX", {"network-instance": [{
            "name": "VrfX", "interfaces": {"interface": [{"id": name}]},
            "protocols": {"protocol": [{"identifier": "BGP", "name": "bgp", "bgp": {
                "global": {"config": {"as": asn}, "afi-safis": {"afi-safi": [{"afi-safi-name": "IPV4_UNICAST"}]}},
                "neighbors": {"neighbor": [{"neighbor-address": name, "config": {"peer-type": "EXTERNAL"},
                                            "afi-safis": afs}]}}}]},
            "table-connections": {"table-connection": [
                {"src-protocol": "DIRECTLY_CONNECTED", "dst-protocol": "BGP", "address-family": "IPV4"}]}}]})
    session = next(s for s in sim.control_plane().device_view("leaf1")["sessions"] if s["vrf"] == "VrfX")
    assert session["state"] == "Established" and session["neighbor"] == "Ethernet124.20", session
    # gpu01's VLAN joins the VRF, and the spine has a loopback in it: traffic follows the BGP route
    leaf1.ok("PATCH", f"{NIS}/network-instance=VrfX/interfaces/interface=Vlan100", {"interface": [{"id": "Vlan100"}]})
    spine.ok("PATCH", IFS, interfaces({"name": "Loopback7", "subinterfaces": {"subinterface": [{"index": 0, "ipv4": {
        "addresses": {"address": [{"ip": "10.7.7.7", "config": {"ip": "10.7.7.7", "prefix-length": 32}}]}}}]}}))
    spine.ok("PATCH", f"{NIS}/network-instance=VrfX/interfaces/interface=Loopback7", {"interface": [{"id": "Loopback7"}]})
    t = routed("10.7.7.7")
    assert t["reachable"], t["reason"]
    spine.ok("PATCH", f"{IFS}/interface=Ethernet0/subinterfaces/subinterface=20/vlan/config", {"vlan-id": 21})
    session = next(s for s in sim.control_plane().device_view("leaf1")["sessions"] if s["vrf"] == "VrfX")
    assert session["state"] == "Active" and "VLAN 20" in session["reason"]


def test_match_options_that_are_not_modelled_are_refused(leaf1):
    base = f"{POL}/policy-definitions/policy-definition=M/statements/statement=10/conditions"
    leaf1.ok("PATCH", f"{base}/config", {"config": {"install-protocol-eq": "ATTACHED_HOST"}})
    message = leaf1.error("PATCH", f"{base}/match-prefix-set/config", {"config": {"match-set-options": "INVERT"}})[1]
    assert "use ANY" in message


# ---- hostile input (security audit) ----------------------------------------------

def q(text):
    from urllib.parse import quote
    return quote(text, safe="")


def matching(expr):
    return {POL: {"defined-sets": {"bgp-defined-sets": {"as-path-sets": {"as-path-set": [
        {"as-path-set-name": "A", "config": {"as-path-set-member": [expr]}}]}}}}}


def med(value):
    return {"statement": [{"name": "10", "actions": {"bgp-actions": {"config": {"set-med": value}}}}]}


STMTS = f"{POL}/policy-definitions/policy-definition=M/statements"
PREPEND = {"actions": {"bgp-actions": {"set-as-path-prepend": {"config": {"asn": 65001, "repeat-n": 10**7}}}}}


@pytest.mark.parametrize("method,path,body", [
    ("PATCH", POL, matching("^([0-9 ]+)+x$")), ("PATCH", POL, matching("(?x)(a+) +")),
    ("PATCH", POL, matching(".*.*.*.*x")), ("PATCH", POL, matching("a{99999999999999999999}")),
    ("PATCH", POL, matching("(" * 5000 + ")" * 5000)),
    ("PATCH", f"{NIS}/network-instance=default/interfaces/interface={q('Loopback0|10.99.0.1/32|x')}", {}),
    ("PATCH", f"{NIS}/network-instance={q('Vrf1|connected')}", {}),
    ("PATCH", f"{POL}/defined-sets/prefix-sets/prefix-set={q('A|5')}/prefixes/prefix={q('0.0.0.0/0')},0..32", {}),
    ("PATCH", f"{ACL}/acl-sets/acl-set={q('A|x')},ACL_IPV4", {}),
    ("PATCH", STMTS, med("²")), ("PATCH", STMTS, med("+" + "9" * 5000)), ("PATCH", f"{STMTS}/statement={q('²')}", {}),
    ("PATCH", f"{STMTS}/statement=10", PREPEND),
    ("PATCH", f"{IFS}/interface=Ethernet0/config", {"mtu": float("inf")}),
    ("PATCH", f"{IFS}/interface=Ethernet0/config", {"mtu": -5}),
    ("PATCH", IFS, {"interface": [{"name": "Ethernet0", "config": [1]}]}),
    ("POST", f"{IFS}/interface=foo/subinterfaces", {"subinterface": [{"index": 1}]}),
    ("PATCH", f"{IFS}/interface=Ethernet0/ethernet/switched-vlan/config", {"trunk-vlans": ["1..4094"] * 5000}),
])
def test_hostile_writes_are_refused_and_queries_still_work(ctl, leaf1, method, path, body):
    before = copy.deepcopy(leaf1.db)
    assert 400 <= leaf1.error(method, path, body)[0] < 500
    assert leaf1.db == before
    assert ctl.get("/sim/routing").status_code == 200


@pytest.mark.parametrize("table,rows,message", [
    ("LOOPBACK_INTERFACE", {"Loopback0|10.99.0.1/32|x": {}}, "expected <interface>|<ip-prefix>"),
    ("ACL_RULE", {"T|R": {"PRIORITY": "abc"}}, "PRIORITY must be a number"),
    ("ROUTE_MAP", {"M|10": {"match_prefix_set": ["x"]}}, "does not exist"),
])
def test_bad_rows_are_refused_from_any_api(sim, table, rows, message):
    from fabricsim.devices.sonic import RestconfError

    db = copy.deepcopy(sim.devices["leaf1"].config_db)
    db.setdefault(table, {}).update(rows)
    with pytest.raises(RestconfError, match=message.replace("|", r"\|")):
        sim.devices["leaf1"].commit(db)


def test_reads_survive_untyped_sonic_values_and_padded_vlans(sim, leaf1):
    db = copy.deepcopy(leaf1.db)
    db["BGP_GLOBALS_AF"]["default|ipv4_unicast"]["max_ebgp_paths"] = "abc"
    db.setdefault("VLAN", {}).update({"Vlan0100": {"vlanid": 100}, "Vlan101": {"vlanid": 101}})
    db.setdefault("VLAN_MEMBER", {})["Vlan0100|Ethernet0"] = {"tagging_mode": "untagged"}
    sim.devices["leaf1"].commit(db)
    leaf1.ok("GET", NIS)
    leaf1.ok("PATCH", f"{IFS}/interface=Ethernet0/ethernet/switched-vlan/config", {"access-vlan": 101})
    assert list(leaf1.db["VLAN_MEMBER"]) == ["Vlan101|Ethernet0"]
