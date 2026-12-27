"""``openconfig-interfaces``: ports, PortChannels, VLANs, loopbacks and 802.1Q sub-interfaces."""

from __future__ import annotations

import ipaddress
import re
from typing import Any

from ...policy import is_number
from ..sonic_checks import MGMT_PORT
from .schema import (Box, Keys, Leaf, Lst, bad, bool_leaf, const_leaf, field_leaf, int_leaf, key_leaf, list_leaf,
                     row_keys, strip, to_bool, to_uint)

SUB_RE = re.compile(r"^(Ethernet|PortChannel)\d+\.\d+$")
KINDS = (("Ethernet", "PORT", "INTERFACE", "ethernetCsmacd"),
         ("PortChannel", "PORTCHANNEL", "PORTCHANNEL_INTERFACE", "ieee8023adLag"),
         ("Vlan", "VLAN", "VLAN_INTERFACE", "l3ipvlan"),
         (MGMT_PORT, "MGMT_PORT", "MGMT_INTERFACE", "ethernetCsmacd"),
         ("Loopback", "LOOPBACK_INTERFACE", "LOOPBACK_INTERFACE", "softwareLoopback"))


def _kind(name: str) -> tuple[str, str, str, str]:
    for kind in KINDS:
        if name.startswith(kind[0]):
            return kind
    raise ValueError(f"unknown interface type {name!r} (use Ethernet, PortChannel, Vlan, Loopback or Management0)")


def interface_key(name: str) -> str:
    """OpenConfig interface name -> CONFIG_DB name: only the management port differs."""
    return MGMT_PORT if strip(name) == "Management0" else strip(name)


def interface_name(key: str) -> str:
    return "Management0" if key == MGMT_PORT else key


def l3_table(name: str) -> str:
    """CONFIG_DB table holding the L3 configuration (VRF, addresses) of an interface."""
    return "VLAN_SUB_INTERFACE" if SUB_RE.match(name) else _kind(name)[2]


def ensure_l3(db: dict, name: str) -> dict[str, Any]:
    if name == MGMT_PORT:  # its table only holds addresses
        return {}
    return db.setdefault(l3_table(name), {}).setdefault(name, {})


def drop_empty_l3(db: dict, name: str) -> None:
    """Remove an L3 row that no longer configures anything, so the port is a plain port again."""
    table = db.get(l3_table(name), {})
    if table.get(name) == {} and not any(k.startswith(f"{name}|") for k in table):
        del table[name]


def _is(*kinds: str):
    return lambda k: any(k["if"].startswith(x) for x in kinds)


# ---- interface list --------------------------------------------------------------

def _interfaces(db: dict, k: Keys) -> list[tuple[str]]:
    loops = {key.split("|")[0]: None for key in db.get("LOOPBACK_INTERFACE", {})}
    return [(n,) for t in ("PORT", "PORTCHANNEL", "VLAN") for n in db.get(t, {})] + [(n,) for n in loops] \
        + [(interface_name(MGMT_PORT),)]


def _create_interface(db: dict, k: Keys) -> None:
    name = k["if"]
    prefix, table, _, _ = _kind(name)
    if name in db.get(table, {}):
        return
    if prefix == MGMT_PORT and name == prefix:
        db.setdefault(table, {})[name] = {"admin_status": "up"}
        return
    if prefix == "Ethernet":
        raise ValueError(f"port {name} does not exist on this platform")
    number = name[len(prefix):]
    if not is_number(number):
        raise ValueError(f"invalid interface name {name!r}")
    db.setdefault(table, {})[name] = {"Vlan": {"vlanid": int(number)}, "PortChannel": {"admin_status": "up"}}.get(prefix, {})


def _delete_interface(db: dict, k: Keys) -> None:
    prefix, table, _, _ = _kind(k["if"])
    drop_empty_l3(db, k["if"])
    if prefix != "Ethernet":  # a physical port only loses its configuration
        db.get(table, {}).pop(k["if"], None)


def _phys(k: Keys) -> str:
    return _kind(k["if"])[1]


def _reset(table: Any, fld: str, enc: Any, dec: Any, default: Any, port_default: str) -> Leaf:
    """A field every physical port must keep: clearing it restores the default."""
    leaf = field_leaf(table, "{if}", fld, enc, dec, default)

    def clear(db: dict, k: Keys) -> None:
        if k["if"].startswith("Ethernet"):
            db["PORT"][k["if"]][fld] = port_default
        else:
            leaf.clear(db, k)

    return Leaf(leaf.get, leaf.set, clear)


# ---- switchport ------------------------------------------------------------------

def _members(db: dict, name: str, tagged: bool) -> list[int]:
    return sorted(int(key.partition("|")[0][4:]) for key, f in db.get("VLAN_MEMBER", {}).items()
                  if key.partition("|")[2] == name and (f.get("tagging_mode", "untagged") != "untagged") == tagged)


def _drop_members(db: dict, name: str, tagged: bool) -> None:
    rows = db.get("VLAN_MEMBER", {})
    for key in [key for key, f in rows.items() if key.partition("|")[2] == name
                and (f.get("tagging_mode", "untagged") != "untagged") == tagged]:
        del rows[key]


def _vlan_ids(value: Any) -> list[int]:
    out: set[int] = set()
    for item in value if isinstance(value, list) else [value]:
        lo, sep, hi = str(item).replace("-", "..").partition("..")
        ids = range(int(lo), int(hi) + 1) if sep else [int(lo)]
        if not ids or not 1 <= ids[0] <= ids[-1] <= 4094:
            raise ValueError(f"invalid VLAN {item!r}")
        out.update(ids)
    return sorted(out)


def _untagged_leaf(mode: str) -> Leaf:
    """``access-vlan`` and ``native-vlan`` are both the untagged membership; the port's mode picks the name."""
    def get(db: dict, k: Keys) -> int | None:
        vids = _members(db, k["if"], False)
        return vids[0] if vids and _mode(db, k) == mode else None

    def put(db: dict, k: Keys, v: Any) -> None:
        vid, = _vlan_ids(v)
        _drop_members(db, k["if"], False)
        db.setdefault("VLAN_MEMBER", {})[f"Vlan{vid}|{k['if']}"] = {"tagging_mode": "untagged"}

    return Leaf(get, put, lambda db, k: _drop_members(db, k["if"], False))


def _mode(db: dict, k: Keys) -> str | None:
    if _members(db, k["if"], True):
        return "TRUNK"
    return "ACCESS" if _members(db, k["if"], False) else None


def _set_mode(db: dict, k: Keys, v: Any) -> None:
    if strip(v) not in ("ACCESS", "TRUNK"):
        raise ValueError(f"{v!r} is not ACCESS or TRUNK")
    if strip(v) == "ACCESS":
        _drop_members(db, k["if"], True)


def _add_trunk(db: dict, k: Keys, v: Any) -> None:
    for vid in _vlan_ids(v):
        db.setdefault("VLAN_MEMBER", {})[f"Vlan{vid}|{k['if']}"] = {"tagging_mode": "tagged"}


SWITCHED_VLAN = Box({"config": Box({
    "interface-mode": Leaf(_mode, _set_mode),
    "access-vlan": _untagged_leaf("ACCESS"),
    "native-vlan": _untagged_leaf("TRUNK"),
    "trunk-vlans": Leaf(lambda db, k: _members(db, k["if"], True), _add_trunk,
                        lambda db, k: _drop_members(db, k["if"], True)),
})})


def _channel_of(db: dict, k: Keys) -> str | None:
    return next((key.partition("|")[0] for key in db.get("PORTCHANNEL_MEMBER", {})
                 if key.partition("|")[2] == k["if"]), None)


def _leave_channel(db: dict, k: Keys) -> None:
    pc = _channel_of(db, k)
    if pc:
        del db["PORTCHANNEL_MEMBER"][f"{pc}|{k['if']}"]


def _join_channel(db: dict, k: Keys, v: Any) -> None:
    pc = str(v) if str(v).startswith("PortChannel") else f"PortChannel{v}"
    if pc != _channel_of(db, k):
        _leave_channel(db, k)
        db.setdefault("PORTCHANNEL_MEMBER", {})[f"{pc}|{k['if']}"] = {}


def _speed(v: Any) -> str:
    m = re.fullmatch(r"SPEED_(\d+)(GB|MB)", strip(v))
    if not m:
        raise ValueError(f"{v!r} is not a speed such as SPEED_400GB")
    return str(int(m.group(1)) * (1000 if m.group(2) == "GB" else 1))


ETHERNET = Box({
    "config": Box({
        "auto-negotiate": bool_leaf("PORT", "{if}", "autoneg", "on", "off"),
        "port-speed": Leaf(field_leaf("PORT", "{if}", "speed", _speed, lambda v: f"SPEED_{int(v) // 1000}GB").get,
                           field_leaf("PORT", "{if}", "speed", _speed).set),
        "port-fec": field_leaf("PORT", "{if}", "fec", lambda v: strip(v).removeprefix("FEC_").lower(),
                               lambda v: f"FEC_{str(v).upper()}"),
        "aggregate-id": Leaf(_channel_of, _join_channel, _leave_channel),
    }),
    "switched-vlan": SWITCHED_VLAN,
}, when=_is("Ethernet"))

AGGREGATION = Box({
    "config": Box({
        "lag-type": field_leaf("PORTCHANNEL", "{if}", "static",
                               lambda v: {"LACP": "false", "STATIC": "true"}[strip(v)] if strip(v) in ("LACP", "STATIC")
                               else _raise(f"{v!r} is not LACP or STATIC"),
                               lambda v: "STATIC" if str(v).lower() == "true" else "LACP"),
        "min-links": int_leaf("PORTCHANNEL", "{if}", "min_links"),
    }),
    "switched-vlan": SWITCHED_VLAN,
}, when=_is("PortChannel"))


def _raise(message: str) -> Any:
    raise ValueError(message)


# ---- addresses -------------------------------------------------------------------

def _l3_name(k: Keys) -> str:
    return k["if"] if k.get("sub", "0") == "0" else f"{k['if']}.{k['sub']}"


def _address_row(db: dict, k: Keys) -> str | None:
    """CONFIG_DB key of address ``k['ip']`` on the interface."""
    return next((f"{name}|{prefix}" for name, prefix in _address_rows(db, k)
                 if prefix.partition("/")[0] == k["ip"]), None)


def _address_rows(db: dict, k: Keys) -> list[tuple[str, str]]:
    name = _l3_name(k)
    return [(name, prefix) for (prefix,) in row_keys(db, l3_table(name), f"{name}|", 2)]


def _delete_address(db: dict, k: Keys) -> None:
    row = _address_row(db, k)
    if row:
        del db[l3_table(_l3_name(k))][row]
    drop_empty_l3(db, _l3_name(k))


def _set_prefix_length(version: int):
    def put(db: dict, k: Keys, v: Any) -> None:
        ip = ipaddress.ip_interface(f"{k['ip']}/{int(v)}")
        if ip.version != version:
            raise ValueError(f"{k['ip']} is not an IPv{version} address")
        name = _l3_name(k)
        old = _address_row(db, k)
        fields = db[l3_table(name)].pop(old) if old else {}
        ensure_l3(db, name)
        db.setdefault(l3_table(name), {})[f"{name}|{ip.with_prefixlen}"] = fields
    return put


def _need_prefix_length(db: dict, k: Keys) -> None:
    if _address_row(db, k) is None:
        raise bad(f"address {k['ip']} on {_l3_name(k)}: prefix-length is mandatory", "missing-element")


def _set_secondary(db: dict, k: Keys, v: Any) -> None:
    row = _address_row(db, k)
    if row is None:
        _need_prefix_length(db, k)
    fields = db[l3_table(_l3_name(k))][row]
    if to_bool(v):
        fields["secondary"] = "true"
    else:
        fields.pop("secondary", None)


def _is_secondary(db: dict, k: Keys) -> bool | None:
    row = _address_row(db, k)
    return db[l3_table(_l3_name(k))][row].get("secondary") == "true" if row else None


def _addresses(version: int) -> Box:
    def rows(db: dict, k: Keys) -> list[tuple[str]]:
        return [(p.partition("/")[0],) for _, p in _address_rows(db, k)
                if ipaddress.ip_interface(p).version == version]

    def prefix_length(db: dict, k: Keys) -> int | None:
        row = _address_row(db, k)
        return int(row.rpartition("/")[2]) if row else None

    return Box({"address": Lst(("ip",), ("ip",), Box({"config": Box({
        "ip": key_leaf("ip", norm=str),
        "prefix-length": Leaf(prefix_length, _set_prefix_length(version)),
        "secondary": Leaf(_is_secondary, _set_secondary),
    })}), rows, delete=_delete_address, check=_need_prefix_length, norm=str)})


def _ipv6_enabled(db: dict, k: Keys) -> bool | None:
    v = db.get(l3_table(_l3_name(k)), {}).get(_l3_name(k), {}).get("ipv6_use_link_local_only")
    return None if v is None else v == "enable"


def _clear_ipv6(db: dict, k: Keys) -> None:
    db.get(l3_table(_l3_name(k)), {}).get(_l3_name(k), {}).pop("ipv6_use_link_local_only", None)
    drop_empty_l3(db, _l3_name(k))


def _enable_ipv6(db: dict, k: Keys, v: Any) -> None:
    if to_bool(v):
        ensure_l3(db, _l3_name(k))["ipv6_use_link_local_only"] = "enable"
    else:
        _clear_ipv6(db, k)


IPV6 = Box({"addresses": _addresses(6),
            "config": Box({"enabled": Leaf(_ipv6_enabled, _enable_ipv6, _clear_ipv6)})})


# ---- sub-interfaces --------------------------------------------------------------

def _tagged(k: Keys) -> bool:
    return k["sub"] != "0"


def _sub_rows(db: dict, k: Keys) -> list[tuple[int]]:
    subs = [int(n.partition(".")[2]) for n in db.get("VLAN_SUB_INTERFACE", {})
            if "|" not in n and n.partition(".")[0] == k["if"]]
    base = db.get(l3_table(k["if"]), {})
    routed = any(n.split("|")[0] == k["if"] for n in base)
    return [(i,) for i in ([0] if routed else []) + sorted(subs)]


def _create_sub(db: dict, k: Keys) -> None:
    if not is_number(k["sub"]):
        raise ValueError(f"invalid sub-interface index {k['sub']!r}")
    if not _tagged(k):
        return
    if not k["if"].startswith(("Ethernet", "PortChannel")):
        raise ValueError(f"{k['if']} cannot have 802.1Q sub-interfaces")
    ensure_l3(db, _l3_name(k)).setdefault("admin_status", "up")


def _delete_sub(db: dict, k: Keys) -> None:
    if _tagged(k):
        db.get("VLAN_SUB_INTERFACE", {}).pop(_l3_name(k), None)


SUB = ("VLAN_SUB_INTERFACE", "{if}.{sub}")


def _sub_only(leaf: Leaf, default: Any = None) -> Leaf:
    """A leaf of tagged sub-interfaces; index 0 is the interface itself and accepts only the default."""
    def put(db: dict, k: Keys, v: Any) -> None:
        if _tagged(k):
            leaf.set(db, k, v)
        elif v != default:
            raise ValueError("set this on the interface, not on sub-interface 0")
    return Leaf(lambda db, k: leaf.get(db, k) if _tagged(k) else default, put,
                lambda db, k: leaf.clear(db, k) if _tagged(k) else None)


VLAN_ID = int_leaf(*SUB, "vlan")
SUBINTERFACES = Box({"subinterface": Lst(("index",), ("sub",), Box({
    "config": Box({"index": key_leaf("sub", int),
                   "enabled": _sub_only(bool_leaf(*SUB, "admin_status", "up", "down", True), True),
                   "description": _sub_only(field_leaf(*SUB, "description"))}),
    "vlan": Box({"config": Box({"vlan-id": VLAN_ID}),
                 "match": Box({"single-tagged": Box({"config": Box({"vlan-id": VLAN_ID})})})}, when=_tagged),
    "ipv4": Box({"addresses": _addresses(4)}),
    "ipv6": IPV6,
}), _sub_rows, _create_sub, _delete_sub)}, when=lambda k: not k["if"].startswith("Vlan"))


# ---- SVIs ------------------------------------------------------------------------

def _sag(family: str, version: int) -> Leaf:
    leaf = list_leaf("SAG", "{if}|" + family, "gwip", lambda v: ipaddress.ip_interface(v).with_prefixlen)

    def put(db: dict, k: Keys, v: Any) -> None:
        for ip in v if isinstance(v, list) else [v]:
            if ipaddress.ip_interface(ip).version != version:
                raise ValueError(f"{ip} is not an IPv{version} address")
        ensure_l3(db, k["if"])
        leaf.set(db, k, v)

    def clear(db: dict, k: Keys) -> None:
        db.get("SAG", {}).pop(f"{k['if']}|{family}", None)
        drop_empty_l3(db, k["if"])

    return Leaf(leaf.get, put, clear)


ROUTED_VLAN = Box({
    "ipv4": Box({"addresses": _addresses(4),
                 "sag-ipv4": Box({"config": Box({"static-anycast-gateway": _sag("IPv4", 4)})})}),
    "ipv6": Box({**IPV6.children,
                 "sag-ipv6": Box({"config": Box({"static-anycast-gateway": _sag("IPv6", 6)})})}),
}, when=_is("Vlan"))

INTERFACES = Box({"interface": Lst(("name",), ("if",), Box({
    "config": Box({
        "name": key_leaf("if", interface_name, interface_key),
        "type": const_leaf(lambda k: f"iana-if-type:{_kind(k['if'])[3]}", "l2vlan"),
        "mtu": _reset(_phys, "mtu", lambda v: str(to_uint(v)), int, 9100, "9100"),
        "description": field_leaf(_phys, "{if}", "description"),
        "enabled": _reset(_phys, "admin_status", lambda v: "up" if to_bool(v) else "down", lambda v: v == "up", True, "up"),
    }),
    "ethernet": ETHERNET,
    "aggregation": AGGREGATION,
    "routed-vlan": ROUTED_VLAN,
    "subinterfaces": SUBINTERFACES,
}), _interfaces, _create_interface, _delete_interface, norm=interface_key)})


