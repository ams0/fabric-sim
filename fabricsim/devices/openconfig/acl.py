"""``openconfig-acl``: L3 ACLs bound to ports, PortChannels, VLANs and sub-interfaces."""

from __future__ import annotations

import ipaddress
from typing import Any

from ...policy import as_list, is_number
from .schema import Box, Keys, Leaf, Lst, const_leaf, enum_leaf, field_leaf, key_leaf, row_keys, strip

MAX_PRIORITY = 65535  # rules run lowest sequence first; CONFIG_DB runs highest PRIORITY first
TYPES = {"ACL_IPV4": "L3", "ACL_IPV6": "L3V6"}
TYPES_BACK = {v: k for k, v in TYPES.items()}
PROTOCOLS = {"IP_ICMP": 1, "IP_TCP": 6, "IP_UDP": 17}
PROTOCOLS_BACK = {v: k for k, v in PROTOCOLS.items()}
RULE = ("ACL_RULE", "{acl}|{rule}")


# ---- ACL sets --------------------------------------------------------------------

def _tables(db: dict, k: Keys) -> list[tuple[str, str]]:
    return [(n, TYPES_BACK[f.get("type", "L3")]) for n, f in db.get("ACL_TABLE", {}).items()
            if f.get("type", "L3") in TYPES_BACK]


def _create_table(db: dict, k: Keys) -> None:
    if k["type"] not in TYPES:
        raise ValueError(f"ACL type {k['type']} is not modelled (use {' or '.join(TYPES)})")
    row = db.setdefault("ACL_TABLE", {}).setdefault(
        k["acl"], {"type": TYPES[k["type"]], "stage": "ingress", "ports": []})
    if row.get("type", "L3") != TYPES[k["type"]]:
        raise ValueError(f"ACL {k['acl']} exists with type {TYPES_BACK.get(row.get('type', 'L3'), row.get('type'))}")


# ---- entries ---------------------------------------------------------------------

def _sequence(fields: dict) -> int:
    return MAX_PRIORITY - int(fields.get("PRIORITY", 0))


def _entries(db: dict, k: Keys) -> list[tuple[int]]:
    return sorted((_sequence(db["ACL_RULE"][f"{k['acl']}|{r}"]),) for (r,) in row_keys(db, "ACL_RULE", f"{k['acl']}|", 2))


def _rule(db: dict, k: Keys) -> str:
    """CONFIG_DB key of the rule with this sequence number, whatever its name (it may come from sonic-acl)."""
    seq = int(k["seq"])
    return next((f"{k['acl']}|{r}" for (r,) in row_keys(db, "ACL_RULE", f"{k['acl']}|", 2)
                 if _sequence(db["ACL_RULE"][f"{k['acl']}|{r}"]) == seq), f"{k['acl']}|RULE_{seq}")


def _create_entry(db: dict, k: Keys) -> None:
    if not is_number(k["seq"]) or not 1 <= int(k["seq"]) <= MAX_PRIORITY:
        raise ValueError(f"sequence-id must be 1-{MAX_PRIORITY}")
    db.setdefault("ACL_RULE", {}).setdefault(_rule(db, k), {"PRIORITY": str(MAX_PRIORITY - int(k["seq"]))})


def _rule_leaf(leaf: Leaf) -> Leaf:
    """Resolve the rule's row before using a leaf bound to ``RULE``."""
    def at(db: dict, k: Keys) -> Keys:
        return {**k, "rule": _rule(db, k).partition("|")[2]}
    return Leaf(lambda db, k: leaf.get(db, at(db, k)), lambda db, k, v: leaf.set(db, at(db, k), v),
                lambda db, k: leaf.clear(db, at(db, k)))


def _network(version: int):
    def enc(v: Any) -> str:
        net = ipaddress.ip_network(str(v), strict=False)
        if net.version != version:
            raise ValueError(f"{v} is not an IPv{version} prefix")
        return str(net)
    return enc


def _protocol(v: Any) -> str:
    name = strip(v)
    number = PROTOCOLS.get(name, name)
    if not is_number(number) or int(number) > 255:
        raise ValueError(f"protocol {name} is not supported (use {', '.join(PROTOCOLS)} or a number)")
    return str(number)


def _match(version: int) -> Box:
    return Box({"config": Box({
        "source-address": _rule_leaf(field_leaf(*RULE, "SRC_IP", _network(version))),
        "destination-address": _rule_leaf(field_leaf(*RULE, "DST_IP", _network(version))),
        "protocol": _rule_leaf(field_leaf(*RULE, "IP_PROTOCOL", _protocol,
                                          lambda v: PROTOCOLS_BACK.get(int(v), int(v)))),
    })}, when=lambda k: k["type"] == ("ACL_IPV4" if version == 4 else "ACL_IPV6"))


def _get_port(db: dict, k: Keys) -> Any:
    f = db.get("ACL_RULE", {}).get(_rule(db, k), {})
    if "L4_DST_PORT_RANGE" in f:
        return str(f["L4_DST_PORT_RANGE"]).replace("-", "..")
    return int(f["L4_DST_PORT"]) if "L4_DST_PORT" in f else None


def _clear_port(db: dict, k: Keys) -> None:
    f = db.get("ACL_RULE", {}).get(_rule(db, k), {})
    f.pop("L4_DST_PORT", None)
    f.pop("L4_DST_PORT_RANGE", None)


def _set_port(db: dict, k: Keys, v: Any) -> None:
    _clear_port(db, k)
    if strip(v) == "ANY":
        return
    lo, sep, hi = str(v).partition("..")
    if not all(0 <= int(p) <= 65535 for p in ((lo, hi) if sep else (lo,))):
        raise ValueError(f"invalid port {v!r}")
    f = db["ACL_RULE"][_rule(db, k)]
    if sep:
        f["L4_DST_PORT_RANGE"] = f"{int(lo)}-{int(hi)}"
    else:
        f["L4_DST_PORT"] = str(int(lo))


ENTRIES = Box({"acl-entry": Lst(("sequence-id",), ("seq",), Box({
    "config": Box({"sequence-id": key_leaf("seq", int), "description": _rule_leaf(field_leaf(*RULE, "DESCRIPTION"))}),
    "ipv4": _match(4),
    "ipv6": _match(6),
    "transport": Box({"config": Box({"destination-port": Leaf(_get_port, _set_port, _clear_port)})}),
    "actions": Box({"config": Box({"forwarding-action": _rule_leaf(enum_leaf(
        *RULE, "PACKET_ACTION", {"ACCEPT": "FORWARD", "DROP": "DROP", "DISCARD": "DROP", "REJECT": "DROP"}))})}),
}), _entries, _create_entry, lambda db, k: db.get("ACL_RULE", {}).pop(_rule(db, k), None))})


# ---- bindings --------------------------------------------------------------------

def _bound_to(db: dict, name: str, stage: str | None = None) -> list[tuple[str, str]]:
    return [(n, TYPES_BACK[f.get("type", "L3")]) for n, f in db.get("ACL_TABLE", {}).items()
            if f.get("type", "L3") in TYPES_BACK and name in as_list(f.get("ports"))
            and stage in (None, str(f.get("stage", "ingress")).lower())]


def _bindings(stage: str) -> Box:
    def bind(db: dict, k: Keys) -> None:
        row = db.get("ACL_TABLE", {}).get(k["acl"])
        if row is None:
            raise ValueError(f"ACL {k['acl']} does not exist")
        if TYPES.get(k["type"]) != row.get("type", "L3"):
            raise ValueError(f"ACL {k['acl']} is not of type {k['type']}")
        ports = as_list(row.get("ports"))
        if ports and str(row.get("stage", "ingress")).lower() != stage:
            raise ValueError(f"ACL {k['acl']} is already bound for {row.get('stage', 'ingress')} traffic; "
                             "a SONiC ACL table has one stage")
        row.update(stage=stage, ports=list(dict.fromkeys(ports + [k["if"]])))

    def unbind(db: dict, k: Keys) -> None:
        row = db.get("ACL_TABLE", {}).get(k["acl"], {})
        row["ports"] = [p for p in as_list(row.get("ports")) if p != k["if"]]

    return Box({f"{stage}-acl-set": Lst(("set-name", "type"), ("acl", "type"), Box({"config": Box({
        "set-name": key_leaf("acl", norm=str), "type": key_leaf("type")})}),
        lambda db, k: _bound_to(db, k["if"], stage), bind, unbind)})


def _acl_interfaces(db: dict, k: Keys) -> list[tuple[str]]:
    return [(p,) for p in dict.fromkeys(p for f in db.get("ACL_TABLE", {}).values() for p in as_list(f.get("ports")))]


ACL = Box({
    "acl-sets": Box({"acl-set": Lst(("name", "type"), ("acl", "type"), Box({
        "config": Box({"name": key_leaf("acl", norm=str), "type": key_leaf("type"),
                       "description": field_leaf("ACL_TABLE", "{acl}", "policy_desc")}),
        "acl-entries": ENTRIES,
    }), _tables, _create_table, lambda db, k: db.get("ACL_TABLE", {}).pop(k["acl"], None))}),
    "interfaces": Box({"interface": Lst(("id",), ("if",), Box({
        "config": Box({"id": key_leaf("if")}),
        "interface-ref": Box({"config": Box({
            "interface": const_leaf(lambda k: k["if"].partition(".")[0]),
            "subinterface": const_leaf(lambda k: int(k["if"].partition(".")[2] or 0)),
        })}),
        "ingress-acl-sets": _bindings("ingress"),
        "egress-acl-sets": _bindings("egress"),
    }), _acl_interfaces)}),
})
