"""Routing policy: route map evaluation and its effect on BGP, EVPN and traces."""

import copy
import ipaddress

import pytest

from fabricsim.devices.sonic import RestconfError
from fabricsim.generator import generate
from fabricsim.policy import apply_route_maps, validate
from fabricsim.routing import Route, best_paths
from fabricsim.simulator import Simulator

BASE = generate(spines=2, leaves=2, gpus_per_leaf=2, firewalls=0, bgp_evpn=True)
LO2 = "10.0.0.12/32"


def route(prefix="10.1.2.0/24", **kw):
    return Route(ipaddress.ip_network(prefix), kw.pop("proto", "B"), (), **kw)


def run(stmts, r, vrf="default", **sets):
    db = {"ROUTE_MAP_SET": {"M": {}}, "ROUTE_MAP": {f"M|{seq}": f for seq, f in stmts.items()}, **sets}
    assert validate(db) == []
    return apply_route_maps(db, "M", r, vrf)


def prefixes(*rows, **fields):
    return {"PREFIX_SET": {"P": {"mode": "IPv4"}}, "PREFIX": {f"P|{r}": dict(fields) for r in rows}}


@pytest.mark.parametrize("entry,prefix,hit", [
    ("10.1.0.0/16|exact", "10.1.0.0/16", True), ("10.1.0.0/16|exact", "10.1.2.0/24", False),
    ("10.1.0.0/16|16..24", "10.1.2.0/24", True), ("10.1.0.0/16|16..24", "10.1.2.0/25", False),
    ("10.1.0.0/16|16..32", "10.2.0.0/24", False)])
def test_prefix_set_ranges(entry, prefix, hit):
    got, why = run({10: {"route_operation": "permit", "match_prefix_set": "P"}}, route(prefix), **prefixes(entry))
    assert (got is not None) == hit
    assert hit or "no statement matched (implicit deny)" in why


def test_first_matching_statement_in_numeric_order_decides():
    stmts = {100: {"route_operation": "permit"}, 20: {"route_operation": "deny", "match_prefix_set": "P"}}
    assert run(stmts, route(), **prefixes("10.1.0.0/16|16..24")) == (None, "route-map M deny 20")
    assert run(stmts, route("10.9.0.0/24"), **prefixes("10.1.0.0/16|16..24"))[0] is not None


def test_extended_prefix_deny_entry_wins_by_sequence():
    sets = prefixes("20|10.1.0.0/16|16..32")
    sets["PREFIX"]["P|10|10.1.2.0/24|exact"] = {"action": "deny"}
    stmts = {10: {"route_operation": "permit", "match_prefix_set": "P"}}
    assert run(stmts, route(), **sets)[0] is None
    assert run(stmts, route("10.1.3.0/24"), **sets)[0] is not None


def test_community_and_as_path_matching():
    r = route(communities=("65000:1", "65000:2"), as_path=(65000, 65102))
    for members, option, hit in ((["65000:1", "65000:9"], "ANY", True), (["65000:1", "65000:9"], "ALL", False),
                                 (["REGEX:^65000:"], "ANY", True)):
        cs = {"COMMUNITY_SET": {"C": {"community_member": members, "match_action": option}}}
        assert (run({1: {"match_community": "C"}}, r, **cs)[0] is not None) == hit
    for expr, hit in (("_65102_", True), ("^65102", False), ("_6510_", False)):
        paths = {"AS_PATH_SET": {"A": {"as_path_set_member": [expr]}}}
        assert (run({1: {"match_as_path": "A"}}, r, **paths)[0] is not None) == hit


def test_actions_change_attributes():
    r = route(communities=("65000:1",), as_path=(65001,), med=10)
    got, _ = run({1: {"set_local_pref": "200", "set_med": "+5", "set_asn": "65009", "set_repeat_asn": "2",
                      "set_community_inline": ["65000:2"], "set_community_option": "ADD"}}, r)
    assert (got.local_pref, got.med, got.as_path) == (200, 15, (65009, 65009, 65001))
    assert got.communities == ("65000:1", "65000:2") and r.communities == ("65000:1",)
    cs = {"COMMUNITY_SET": {"C": {"community_member": ["65000:1"]}}}
    assert run({1: {"set_community_delete": "C"}}, r, **cs)[0].communities == ()


def test_best_path_order():
    a, b = route(as_path=(1, 2), local_pref=200), route(as_path=(1,))
    assert best_paths([a, b]) == [a]
    low, high, other = route(as_path=(1, 9), med=5), route(as_path=(1, 9), med=7), route(as_path=(2, 9), med=9)
    assert best_paths([low, high, other]) == [low, other]  # MED only compares the same neighbouring AS


@pytest.mark.parametrize("db,message", [
    ({"ROUTE_MAP": {"M|10": {}}}, "ROUTE_MAP_SET M does not exist"),
    ({"ROUTE_MAP_SET": {"M": {}}, "ROUTE_MAP": {"M|ten": {}}}, "must be a sequence number"),
    ({"ROUTE_MAP_SET": {"M": {}}, "ROUTE_MAP": {"M|1": {"match_prefix_set": "P"}}}, "PREFIX_SET P does not exist"),
    ({"ROUTE_MAP_SET": {"M": {}}, "ROUTE_MAP": {"M|1": {"set_next_hop": "10.0.0.1"}}}, "not modelled"),
    ({"BGP_NEIGHBOR_AF": {"default|Ethernet0|ipv4_unicast": {"route_map_in": ["X"]}}}, "ROUTE_MAP_SET X does not exist"),
    ({"PREFIX_SET": {"P": {}}, "PREFIX": {"P|10.0.0.0/8|4..9": {}}}, "masklength range"),
    ({"COMMUNITY_SET": {"C": {"community_member": ["REGEX:("]}}}, "invalid regular expression"),
    ({"COMMUNITY_SET": {"C": {"community_member": ["70000:1"]}}}, "invalid community"),
])
def test_validation_errors(db, message):
    assert any(message in e for e in validate(db)), validate(db)


# ---- in the fabric ---------------------------------------------------------------

@pytest.fixture
def sim():
    return Simulator(copy.deepcopy(BASE))


def configure(sim, dev, **tables):
    db = copy.deepcopy(sim.devices[dev].config_db)
    for table, rows in tables.items():
        for key, f in rows.items():
            db.setdefault(table, {}).setdefault(key, {}).update(f)
    sim.devices[dev].commit(db)


def rib(sim, dev, vrf="default"):
    return {r["prefix"]: r for r in sim.control_plane().device_view(dev)["rib"].get(vrf, [])}


def uplinks(sim, leaf):
    return sorted(k.split("|")[1] for k in sim.devices[leaf].config_db["BGP_NEIGHBOR"])


def test_import_policy_filters_and_is_recorded(sim):
    sets = prefixes("10.0.0.12/32|exact")
    maps = {"ROUTE_MAP_SET": {"IN": {}}, "ROUTE_MAP": {"IN|10": {"route_operation": "deny", "match_prefix_set": "P"},
                                                       "IN|20": {"route_operation": "permit"}}}
    first, second = uplinks(sim, "leaf1")
    configure(sim, "leaf1", **sets, **maps, BGP_NEIGHBOR_AF={f"default|{first}|ipv4_unicast": {"route_map_in": ["IN"]}})
    assert len(rib(sim, "leaf1")[LO2]["nexthops"]) == 1  # only through the other spine
    configure(sim, "leaf1", BGP_NEIGHBOR_AF={f"default|{second}|ipv4_unicast": {"route_map_in": ["IN"]}})
    assert LO2 not in rib(sim, "leaf1")
    filtered = sim.control_plane().device_view("leaf1")["filtered"]
    assert {f["prefix"] for f in filtered} == {LO2} and filtered[0]["reason"] == "route-map IN deny 10"


def test_local_pref_prefers_one_spine(sim):
    first, _ = uplinks(sim, "leaf1")
    configure(sim, "leaf1", ROUTE_MAP_SET={"IN": {}}, ROUTE_MAP={"IN|10": {"set_local_pref": "200"}},
              BGP_NEIGHBOR_AF={f"default|{first}|ipv4_unicast": {"route_map_in": ["IN"]}})
    r = rib(sim, "leaf1")[LO2]
    assert r["local_pref"] == 200 and len(r["nexthops"]) == 1


def test_export_prepend_and_communities_reach_the_other_leaf(sim):
    first, _ = uplinks(sim, "leaf2")
    configure(sim, "leaf2", ROUTE_MAP_SET={"OUT": {}},
              ROUTE_MAP={"OUT|10": {"set_asn": "65102", "set_community_inline": ["65102:7"]}},
              BGP_NEIGHBOR_AF={f"default|{first}|ipv4_unicast": {"route_map_out": ["OUT"]}})
    r = rib(sim, "leaf1")[LO2]
    assert len(r["nexthops"]) == 1 and r["communities"] == []  # the prepended path lost
    configure(sim, "leaf2", BGP_NEIGHBOR_AF={f"default|{u}|ipv4_unicast": {"route_map_out": ["OUT"]}
                                             for u in uplinks(sim, "leaf2")})
    r = rib(sim, "leaf1")[LO2]
    assert len(r["nexthops"]) == 2 and r["communities"] == ["65102:7"] and r["as_path"] == [65000, 65102, 65102]


def test_no_export_community_stops_at_the_spine(sim):
    configure(sim, "leaf2", ROUTE_MAP_SET={"OUT": {}}, ROUTE_MAP={"OUT|10": {"set_community_inline": ["no-export"]}},
              BGP_NEIGHBOR_AF={f"default|{u}|ipv4_unicast": {"route_map_out": ["OUT"]} for u in uplinks(sim, "leaf2")})
    assert LO2 in rib(sim, "spine1") and LO2 not in rib(sim, "leaf1")


def test_redistribution_route_map(sim):
    assert LO2 in rib(sim, "leaf1")
    configure(sim, "leaf2", ROUTE_MAP_SET={"NONE": {}},
              ROUTE_REDISTRIBUTE={"default|connected|bgp|ipv4": {"route_map": ["NONE"]}})
    assert LO2 not in rib(sim, "leaf1")
    filtered = sim.control_plane().device_view("leaf2")["filtered"]
    assert any(f["direction"] == "redistribute connected" and f["prefix"] == LO2 for f in filtered)


def test_evpn_export_policy_blocks_type5_and_the_trace_says_why(sim):
    vrf = {"VRF": {"Vrf1": {"vni": "50001"}}, "BGP_GLOBALS": {"Vrf1": {}},
           "BGP_GLOBALS_AF": {"Vrf1|l2vpn_evpn": {"advertise-ipv4-unicast": "true"}}}
    for i, leaf in enumerate(("leaf1", "leaf2"), 1):
        asn = sim.devices[leaf].config_db["BGP_GLOBALS"]["default"]["local_asn"]
        configure(sim, leaf, **{**vrf, "BGP_GLOBALS": {"Vrf1": {"local_asn": asn}}},
                  VLAN={f"Vlan10{i}": {"vlanid": 100 + i}},
                  VLAN_INTERFACE={f"Vlan10{i}": {"vrf_name": "Vrf1"}, f"Vlan10{i}|10.50.{i}.1/24": {}})
    assert "10.50.2.0/24" in rib(sim, "leaf1", "Vrf1")
    configure(sim, "leaf2", ROUTE_MAP_SET={"T5": {}}, ROUTE_MAP={"T5|10": {"route_operation": "deny"}},
              BGP_GLOBALS_AF={"Vrf1|l2vpn_evpn": {"advertise-ipv4-unicast-route-map": ["T5"]}})
    cp = sim.control_plane()
    assert "10.50.2.0/24" not in rib(sim, "leaf1", "Vrf1")
    hint = cp.filter_hint("Vrf1", ipaddress.ip_address("10.50.2.10"))
    assert "10.50.2.0/24 was filtered on leaf2" in hint and "route-map T5 deny 10" in hint


def test_local_as_replaces_the_asn_seen_by_the_peer(sim):
    configure(sim, "leaf1", BGP_NEIGHBOR={f"default|{u}": {"local_asn": "64999", "local_as_no_prepend": "true",
                                                          "local_as_replace_as": "true"} for u in uplinks(sim, "leaf1")})
    assert {s.remote_asn for s in sim.control_plane().sessions if s.peer == "leaf1"} == {64999}
    assert rib(sim, "leaf2")["10.0.0.11/32"]["as_path"] == [65000, 64999]


def test_invalid_policy_is_rejected_on_commit(sim):
    with pytest.raises(RestconfError, match="ROUTE_MAP_SET GONE does not exist"):
        configure(sim, "leaf1", BGP_NEIGHBOR_AF={
            f"default|{uplinks(sim, 'leaf1')[0]}|ipv4_unicast": {"route_map_in": ["GONE"]}})
