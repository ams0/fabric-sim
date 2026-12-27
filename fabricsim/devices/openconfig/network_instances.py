"""``openconfig-network-instance``: VRFs, static routes, BGP and route redistribution."""

from __future__ import annotations

import ipaddress
from typing import Any

from ...policy import is_number
from ..sonic_checks import ESI_TYPES
from .interfaces import drop_empty_l3, ensure_l3, interface_key, l3_table
from .schema import (Box, Keys, Leaf, Lst, bad, bool_leaf, const_leaf, enum_leaf, field_leaf, int_leaf, key_leaf,
                     list_leaf, row_keys, strip, to_uint)

L3_ROWS = ("INTERFACE", "VLAN_INTERFACE", "PORTCHANNEL_INTERFACE", "LOOPBACK_INTERFACE", "VLAN_SUB_INTERFACE")
AFI = {"IPV4_UNICAST": "ipv4_unicast", "IPV6_UNICAST": "ipv6_unicast", "L2VPN_EVPN": "l2vpn_evpn"}
AFI_BACK = {v: k for k, v in AFI.items()}
SOURCES = {"DIRECTLY_CONNECTED": "connected", "STATIC": "static", "ATTACHED_HOST": "attached-host"}
SOURCES_BACK = {v: k for k, v in SOURCES.items()}
FAMILIES = {"IPV4": "ipv4", "IPV6": "ipv6"}


def _afi(v: str) -> str:
    return AFI.get(strip(v), strip(v))


# ---- instances and their interfaces ----------------------------------------------

def _instances(db: dict, k: Keys) -> list[tuple[str]]:
    return [("default",)] + [(v,) for v in db.get("VRF", {})]


def _create_instance(db: dict, k: Keys) -> None:
    if k["ni"] != "default":
        db.setdefault("VRF", {}).setdefault(k["ni"], {})


def _delete_instance(db: dict, k: Keys) -> None:
    db.get("VRF", {}).pop(k["ni"], None)


def _bound(db: dict, k: Keys) -> list[tuple[str]]:
    return [(name,) for t in L3_ROWS for name, f in db.get(t, {}).items()
            if "|" not in name and (f.get("vrf_name") or "default") == k["ni"]]


def _bind(db: dict, k: Keys) -> None:
    if interface_key(k["port"]) == "eth0":
        raise ValueError("the management interface cannot be bound to a network instance")
    row = ensure_l3(db, k["port"])
    if k["ni"] == "default":
        row.pop("vrf_name", None)
    else:
        row["vrf_name"] = k["ni"]


def _unbind(db: dict, k: Keys) -> None:
    ensure_l3(db, k["port"]).pop("vrf_name", None)
    drop_empty_l3(db, k["port"])


BOUND_INTERFACES = Box({"interface": Lst(("id",), ("port",), Box({"config": Box({
    "id": key_leaf("port"),
    "interface": const_leaf(lambda k: k["port"].partition(".")[0]),
    "subinterface": const_leaf(lambda k: int(k["port"].partition(".")[2] or 0)),
})}), _bound, _bind, _unbind)})


# ---- static routes ---------------------------------------------------------------

def _hops(db: dict, k: Keys) -> list[tuple[str, str]]:
    """(index, address) of each next hop; the index defaults to the address, as SONiC derives it."""
    f = db.get("STATIC_ROUTE", {}).get(f"{k['ni']}|{k['prefix']}", {})
    ips = [x for x in str(f.get("nexthop", "")).split(",") if x]
    names = str(f.get("nexthop_index", "")).split(",")
    return list(zip(names if len(names) == len(ips) and all(names) else ips, ips))


def _save_hops(db: dict, k: Keys, hops: list[tuple[str, str]]) -> None:
    row = db.setdefault("STATIC_ROUTE", {}).setdefault(f"{k['ni']}|{k['prefix']}", {})
    row["nexthop"] = ",".join(ip for _, ip in hops)
    if any(i != ip for i, ip in hops):
        row["nexthop_index"] = ",".join(i for i, _ in hops)
    else:
        row.pop("nexthop_index", None)


def _set_hop(db: dict, k: Keys, v: Any) -> None:
    ip = str(ipaddress.ip_address(str(v)))
    hops = _hops(db, k)
    kept = [(i, ip if i == k["hop"] else old) for i, old in hops]
    _save_hops(db, k, kept if any(i == k["hop"] for i, _ in hops) else hops + [(k["hop"], ip)])


def _need_hop(db: dict, k: Keys) -> None:
    if k["hop"] not in dict(_hops(db, k)):
        raise bad(f"static route {k['prefix']} next-hop {k['hop']}: a next-hop address is mandatory "
                  "(interface-only next hops are not modelled)", "missing-element")


def _need_a_hop(db: dict, k: Keys) -> None:
    if not _hops(db, k):
        raise bad(f"static route {k['prefix']} in {k['ni']} has no next hop", "missing-element")


STATIC_ROUTES = Box({"static": Lst(("prefix",), ("prefix",), Box({
    "config": Box({"prefix": key_leaf("prefix", norm=str)}),
    "next-hops": Box({"next-hop": Lst(("index",), ("hop",), Box({"config": Box({
        "index": key_leaf("hop", norm=str),
        "next-hop": Leaf(lambda db, k: dict(_hops(db, k)).get(k["hop"]), _set_hop),
    })}), lambda db, k: [(i,) for i, _ in _hops(db, k)],
        delete=lambda db, k: _save_hops(db, k, [h for h in _hops(db, k) if h[0] != k["hop"]]),
        check=_need_hop, norm=str)}),
}), lambda db, k: [(p,) for (p,) in row_keys(db, "STATIC_ROUTE", f"{k['ni']}|", 2)],
    delete=lambda db, k: db.get("STATIC_ROUTE", {}).pop(f"{k['ni']}|{k['prefix']}", None),
    check=_need_a_hop, norm=str)}, when=lambda k: k["proto"] == "STATIC")


# ---- attached hosts ----------------------------------------------------------------

def _instance_of(db: dict, name: str) -> str:
    return db.get(l3_table(name), {}).get(name, {}).get("vrf_name") or "default"


def _attached(db: dict, k: Keys) -> list[tuple[str, str]]:
    rows = (key.split("|") for key in db.get("ATTACHED_HOST", {}))
    return [(family.upper(), name) for name, family in rows if _instance_of(db, name) == k["ni"]]


def _attach(db: dict, k: Keys) -> None:
    if k["fam"] not in FAMILIES:
        raise ValueError("address-family must be IPV4 or IPV6")
    if _instance_of(db, k["port"]) != k["ni"]:
        raise ValueError(f"{k['port']} is not in network instance {k['ni']}")
    db.setdefault("ATTACHED_HOST", {}).setdefault(f"{k['port']}|{FAMILIES[k['fam']]}", {})


ATTACHED_HOSTS = Box({"interfaces": Box({"interface": Lst(
    ("address-family", "interface-id"), ("fam", "port"),
    Box({"config": Box({"address-family": key_leaf("fam"), "interface-id": key_leaf("port")})}), _attached, _attach,
    lambda db, k: db.get("ATTACHED_HOST", {}).pop(f"{k['port']}|{FAMILIES[k['fam']]}", None))})},
    when=lambda k: k["proto"] == "ATTACHED_HOST")


# ---- BGP -------------------------------------------------------------------------

GLOBAL, GLOBAL_AF = ("BGP_GLOBALS", "{ni}"), ("BGP_GLOBALS_AF", "{ni}|{af}")
NBR, NBR_AF = ("BGP_NEIGHBOR", "{ni}|{nbr}"), ("BGP_NEIGHBOR_AF", "{ni}|{nbr}|{af}")


def _row(table: str, row: str, **defaults: str):
    """create / delete callbacks for a list entry that is one CONFIG_DB row."""
    def create(db: dict, k: Keys) -> None:
        db.setdefault(table, {}).setdefault(row.format(**k), dict(defaults))

    def delete(db: dict, k: Keys) -> None:
        db.get(table, {}).pop(row.format(**k), None)

    return create, delete


def _evpn(k: Keys) -> bool:
    return k["af"] == "l2vpn_evpn"


def _advertised(db: dict, k: Keys) -> list[tuple[str]]:
    f = db.get("BGP_GLOBALS_AF", {}).get(f"{k['ni']}|l2vpn_evpn", {})
    return [("IPV4_UNICAST",)] if str(f.get("advertise-ipv4-unicast")).lower() == "true" else []


def _advertise(db: dict, k: Keys) -> None:
    if k["adv"] != "ipv4_unicast":
        raise ValueError("only IPV4_UNICAST routes can be advertised as EVPN type-5")
    db["BGP_GLOBALS_AF"][f"{k['ni']}|l2vpn_evpn"]["advertise-ipv4-unicast"] = "true"


def _withdraw(db: dict, k: Keys) -> None:
    db["BGP_GLOBALS_AF"][f"{k['ni']}|l2vpn_evpn"].pop("advertise-ipv4-unicast", None)


def _afi_key(name: str) -> Leaf:
    return key_leaf(name, lambda v: AFI_BACK.get(v, v), _afi)


GLOBAL_AFS = Box({"afi-safi": Lst(("afi-safi-name",), ("af",), Box({
    "config": Box({"afi-safi-name": _afi_key("af"), "enabled": const_leaf(lambda k: True)}),
    "use-multiple-paths": Box({
        "ebgp": Box({"config": Box({"maximum-paths": int_leaf(*GLOBAL_AF, "max_ebgp_paths")})}),
        "ibgp": Box({"config": Box({"maximum-paths": int_leaf(*GLOBAL_AF, "max_ibgp_paths")})}),
    }, when=lambda k: not _evpn(k)),
    "network-config": Box({"network": Lst(("prefix",), ("net",), Box({
        "config": Box({"prefix": key_leaf("net", norm=str)})}),
        lambda db, k: [(p,) for (p,) in row_keys(db, "BGP_GLOBALS_AF_NETWORK", f"{k['ni']}|{k['af']}|", 3)],
        *_row("BGP_GLOBALS_AF_NETWORK", "{ni}|{af}|{net}"), norm=str)}, when=lambda k: not _evpn(k)),
    "import-network-instance": Box({"config": Box({
        "name": list_leaf(*GLOBAL_AF, "import_vrf"),
        "policy-name": field_leaf(*GLOBAL_AF, "import_vrf_route_map"),
    })}, when=lambda k: k["af"] == "ipv4_unicast"),
    "l2vpn-evpn": Box({
        "config": Box({"advertise-all-vni": bool_leaf(*GLOBAL_AF, "advertise-all-vni")}),
        "route-advertise": Box({"route-advertise-list": Lst(("advertise-afi-safi",), ("adv",), Box({"config": Box({
            "advertise-afi-safi": _afi_key("adv"),
            "route-map": list_leaf(*GLOBAL_AF, "advertise-ipv4-unicast-route-map"),
        })}), _advertised, _advertise, _withdraw, norm=_afi)}),
    }, when=_evpn),
}), lambda db, k: [(AFI_BACK.get(a, a),) for (a,) in row_keys(db, "BGP_GLOBALS_AF", f"{k['ni']}|", 2)],
    *_row(*GLOBAL_AF), norm=_afi)})

NEIGHBOR_AFS = Box({"afi-safi": Lst(("afi-safi-name",), ("af",), Box({
    "config": Box({
        "afi-safi-name": _afi_key("af"),
        "enabled": bool_leaf(*NBR_AF, "admin_status"),
        "as-override": bool_leaf(*NBR_AF, "as_override"),
        "route-reflector-client": bool_leaf(*NBR_AF, "route_reflector_client"),
    }),
    "apply-policy": Box({"config": Box({
        "import-policy": list_leaf(*NBR_AF, "route_map_in"),
        "export-policy": list_leaf(*NBR_AF, "route_map_out"),
    })}),
    "ipv4-unicast": Box({"prefix-limit": Box({"config": Box({
        "max-prefixes": int_leaf(*NBR_AF, "max_prefix_limit"),
        "warning-threshold-pct": int_leaf(*NBR_AF, "max_prefix_warning_threshold"),
        "restart-timer": int_leaf(*NBR_AF, "max_prefix_restart_interval"),
    })})}, when=lambda k: k["af"] == "ipv4_unicast"),
}), lambda db, k: [(AFI_BACK.get(a, a),) for (a,) in row_keys(db, "BGP_NEIGHBOR_AF", f"{k['ni']}|{k['nbr']}|", 3)],
    *_row(*NBR_AF), norm=_afi)})


def _set_peer_as(db: dict, k: Keys, v: Any) -> None:
    db["BGP_NEIGHBOR"][NBR[1].format(**k)]["asn"] = str(to_uint(v))


def _peer_as(db: dict, k: Keys) -> int | None:
    asn = str(db.get("BGP_NEIGHBOR", {}).get(NBR[1].format(**k), {}).get("asn", ""))
    return int(asn) if is_number(asn) else None


def _peer_type(db: dict, k: Keys) -> str | None:
    f = db.get("BGP_NEIGHBOR", {}).get(NBR[1].format(**k), {})
    v = str(f.get("peer_type") or f.get("asn", "")).upper()
    return v if v in ("EXTERNAL", "INTERNAL") else None


NEIGHBORS = Box({"neighbor": Lst(("neighbor-address",), ("nbr",), Box({
    "config": Box({
        "neighbor-address": key_leaf("nbr", norm=str),
        "peer-as": Leaf(_peer_as, _set_peer_as, field_leaf(*NBR, "asn").clear),
        "peer-type": Leaf(_peer_type, enum_leaf(*NBR, "peer_type", {"EXTERNAL": "external", "INTERNAL": "internal"}).set,
                          field_leaf(*NBR, "peer_type").clear),
        "enabled": bool_leaf(*NBR, "admin_status", "up", "down", True),
        "description": field_leaf(*NBR, "name"),
        "local-as": int_leaf(*NBR, "local_asn"),
        "local-as-no-prepend": bool_leaf(*NBR, "local_as_no_prepend"),
        "local-as-replace-as": bool_leaf(*NBR, "local_as_replace_as"),
        "disable-ebgp-connected-route-check": bool_leaf(*NBR, "disable_ebgp_connected_route_check"),
        "capability-extended-nexthop": bool_leaf(*NBR, "capability_ext_nexthop"),
    }),
    "transport": Box({"config": Box({"local-address": field_leaf(*NBR, "local_addr")})}),
    "ebgp-multihop": Box({"config": Box({"enabled": bool_leaf(*NBR, "ebgp_multihop"),
                                         "multihop-ttl": int_leaf(*NBR, "ebgp_multihop_ttl")})}),
    "route-reflector": Box({"config": Box({
        "route-reflector-client": bool_leaf(*NBR, "route_reflector_client")})}),
    "timers": Box({"config": Box({"hold-time": int_leaf(*NBR, "holdtime"),
                                  "keepalive-interval": int_leaf(*NBR, "keepalive")})}),
    "enable-bfd": Box({"config": Box({"enabled": bool_leaf(*NBR, "bfd"),
                                      "bfd-profile": field_leaf(*NBR, "bfd_profile")})}),
    "afi-safis": NEIGHBOR_AFS,
}), lambda db, k: [(n,) for (n,) in row_keys(db, "BGP_NEIGHBOR", f"{k['ni']}|", 2)],
    *_row(*NBR), norm=str)})

BGP = Box({
    "global": Box({
        "config": Box({
            "as": int_leaf(*GLOBAL, "local_asn"),
            "router-id": field_leaf(*GLOBAL, "router_id"),
            "as-notation": field_leaf(*GLOBAL, "as_notation", strip),
            "network-import-check": bool_leaf(*GLOBAL, "network_import_check"),
        }),
        "afi-safis": GLOBAL_AFS,
    }),
    "neighbors": NEIGHBORS,
}, when=lambda k: k["proto"] == "BGP")


# ---- protocols and redistribution ------------------------------------------------

def _protocols(db: dict, k: Keys) -> list[tuple[str, str]]:
    out = [("BGP", "bgp")] if k["ni"] in db.get("BGP_GLOBALS", {}) else []
    if row_keys(db, "STATIC_ROUTE", f"{k['ni']}|", 2):
        out.append(("STATIC", "static"))
    return out + ([("ATTACHED_HOST", "attached-host")] if _attached(db, k) else [])


def _create_protocol(db: dict, k: Keys) -> None:
    if (k["proto"], k["pname"]) not in (("BGP", "bgp"), ("STATIC", "static"), ("ATTACHED_HOST", "attached-host")):
        raise ValueError("only protocols [BGP,bgp], [STATIC,static] and [ATTACHED_HOST,attached-host] are modelled")
    if k["proto"] == "BGP":
        db.setdefault("BGP_GLOBALS", {}).setdefault(k["ni"], {})


def _delete_protocol(db: dict, k: Keys) -> None:
    if k["proto"] == "BGP":
        db.get("BGP_GLOBALS", {}).pop(k["ni"], None)


PROTOCOLS = Box({"protocol": Lst(("identifier", "name"), ("proto", "pname"), Box({
    "config": Box({"identifier": key_leaf("proto"), "name": key_leaf("pname"), "enabled": const_leaf(lambda k: True)}),
    "static-routes": STATIC_ROUTES,
    "attached-host": ATTACHED_HOSTS,
    "bgp": BGP,
}), _protocols, _create_protocol, _delete_protocol)})


def _tables(db: dict, k: Keys) -> list[tuple[str, str, str]]:
    return [(SOURCES_BACK[src], "BGP", fam.upper())
            for src, dst, fam in row_keys(db, "ROUTE_REDISTRIBUTE", f"{k['ni']}|", 4) if src in SOURCES_BACK]


def _connection(k: Keys) -> str:
    if k["src"] not in SOURCES or k["dst"] != "BGP" or k["fam"] not in FAMILIES:
        raise ValueError("only DIRECTLY_CONNECTED, STATIC or ATTACHED_HOST to BGP can be redistributed")
    return f"{k['ni']}|{SOURCES[k['src']]}|bgp|{FAMILIES[k['fam']]}"


REDISTRIBUTION_MAP = Leaf(
    lambda db, k: db.get("ROUTE_REDISTRIBUTE", {}).get(_connection(k), {}).get("route_map"),
    lambda db, k, v: db["ROUTE_REDISTRIBUTE"][_connection(k)].update(route_map=[str(x) for x in (
        v if isinstance(v, list) else [v])]),
    lambda db, k: db.get("ROUTE_REDISTRIBUTE", {}).get(_connection(k), {}).pop("route_map", None))

TABLE_CONNECTIONS = Box({"table-connection": Lst(
    ("src-protocol", "dst-protocol", "address-family"), ("src", "dst", "fam"),
    Box({"config": Box({"src-protocol": key_leaf("src"), "dst-protocol": key_leaf("dst"),
                        "address-family": key_leaf("fam"), "import-policy": REDISTRIBUTION_MAP})}),
    _tables, lambda db, k: db.setdefault("ROUTE_REDISTRIBUTE", {}).setdefault(_connection(k), {}) and None,
    lambda db, k: db.get("ROUTE_REDISTRIBUTE", {}).pop(_connection(k), None))})

SEGMENT = ("EVPN_ETHERNET_SEGMENT", "{es}")
MULTIHOMING = ("EVPN_MH_GLOBAL", "{ni}")
EVPN = Box({"evpn-mh": Box({"config": Box({
    "startup-delay": int_leaf(*MULTIHOMING, "startup_delay"),
    "mac-holdtime": int_leaf(*MULTIHOMING, "mac_holdtime"),
    "neigh-holdtime": int_leaf(*MULTIHOMING, "neigh_holdtime"),
})}), "ethernet-segments": Box({"ethernet-segment": Lst(("name",), ("es",), Box({
    "config": Box({
        "name": key_leaf("es"),
        "esi-type": enum_leaf(*SEGMENT, "esi_type", {t: t for t in ESI_TYPES}),
        "esi": field_leaf(*SEGMENT, "esi", strip),
        "interface": field_leaf(*SEGMENT, "ifname"),
    }),
    "df-election": Box({"config": Box({"preference": int_leaf(*SEGMENT, "df_pref")})}),
}), lambda db, k: [(n,) for n in db.get("EVPN_ETHERNET_SEGMENT", {})], *_row(*SEGMENT))},
    when=lambda k: k["ni"] == "default")})

NETWORK_INSTANCES = Box({"network-instance": Lst(("name",), ("ni",), Box({
    "config": Box({
        "name": key_leaf("ni"),
        "type": const_leaf(lambda k: "DEFAULT_INSTANCE" if k["ni"] == "default" else "L3VRF"),
        "enabled": const_leaf(lambda k: True),
        "description": Leaf(lambda db, k: db.get("VRF", {}).get(k["ni"], {}).get("description"),
                            lambda db, k, v: db.get("VRF", {}).get(k["ni"], {}).update(description=str(v)),
                            lambda db, k: db.get("VRF", {}).get(k["ni"], {}).pop("description", None)),
    }),
    "global-sag": Box({"config": Box({"anycast-mac": field_leaf("SAG_GLOBAL", "IP", "gwmac")})}),
    "interfaces": BOUND_INTERFACES,
    "evpn": EVPN,
    "protocols": PROTOCOLS,
    "table-connections": TABLE_CONNECTIONS,
}), _instances, _create_instance, _delete_instance)})
