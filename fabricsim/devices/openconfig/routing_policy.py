"""``openconfig-routing-policy``: prefix / community / AS-path sets and policy definitions (route maps)."""

from __future__ import annotations

from typing import Any

from ...policy import community, is_number
from .schema import Box, Keys, Lst, accept_leaf, enum_leaf, field_leaf, int_leaf, key_leaf, list_leaf, row_keys

ACTIONS = {"PERMIT": "permit", "DENY": "deny"}
STMT = ("ROUTE_MAP", "{map}|{stmt}")
PROTOCOLS = {"DIRECTLY_CONNECTED": "connected", "STATIC": "static", "BGP": "bgp",
             "ATTACHED_HOST": "attached-host"}  # the simulator has no attached-host routes: never matches


def _row(table: str, row: str, **defaults: Any):
    def create(db: dict, k: Keys) -> None:
        db.setdefault(table, {}).setdefault(row.format(**k), dict(defaults))

    def delete(db: dict, k: Keys) -> None:
        db.get(table, {}).pop(row.format(**k), None)

    return create, delete


def _names(table: str):
    return lambda db, k: [(n,) for n in db.get(table, {})]


# ---- defined sets ----------------------------------------------------------------

PREFIX_SETS = Box({"prefix-set": Lst(("name",), ("set",), Box({
    "config": Box({"name": key_leaf("set", norm=str),
                   "mode": enum_leaf("PREFIX_SET", "{set}", "mode", {"IPV4": "IPv4", "IPV6": "IPv6"})}),
    "prefixes": Box({"prefix": Lst(("ip-prefix", "masklength-range"), ("prefix", "range"), Box({"config": Box({
        "ip-prefix": key_leaf("prefix", norm=str), "masklength-range": key_leaf("range", norm=str)})}),
        lambda db, k: [tuple(r) for r in row_keys(db, "PREFIX", f"{k['set']}|", 3)],
        *_row("PREFIX", "{set}|{prefix}|{range}"), norm=str)}),
    "extended-prefixes": Box({"extended-prefix": Lst(
        ("sequence-number", "ip-prefix", "masklength-range"), ("seq", "prefix", "range"), Box({"config": Box({
            "sequence-number": key_leaf("seq", int), "ip-prefix": key_leaf("prefix", norm=str),
            "masklength-range": key_leaf("range", norm=str),
            "action": enum_leaf("PREFIX", "{set}|{seq}|{prefix}|{range}", "action", ACTIONS)})}),
        lambda db, k: [(int(s), p, r) for s, p, r in row_keys(db, "PREFIX", f"{k['set']}|", 4)],
        *_row("PREFIX", "{set}|{seq}|{prefix}|{range}"), norm=str)}),
}), _names("PREFIX_SET"), *_row("PREFIX_SET", "{set}", mode="IPv4"), norm=str)})

COMMUNITY_SETS = Box({"community-set": Lst(("community-set-name",), ("set",), Box({"config": Box({
    "community-set-name": key_leaf("set", norm=str),
    "community-member": list_leaf("COMMUNITY_SET", "{set}", "community_member", community),
    "match-set-options": enum_leaf("COMMUNITY_SET", "{set}", "match_action", {"ANY": "ANY", "ALL": "ALL"}),
    "action": enum_leaf("COMMUNITY_SET", "{set}", "action", ACTIONS),
})}), _names("COMMUNITY_SET"), *_row("COMMUNITY_SET", "{set}"), norm=str)})

AS_PATH_SETS = Box({"as-path-set": Lst(("as-path-set-name",), ("set",), Box({"config": Box({
    "as-path-set-name": key_leaf("set", norm=str),
    "as-path-set-member": list_leaf("AS_PATH_SET", "{set}", "as_path_set_member"),
    "action": enum_leaf("AS_PATH_SET", "{set}", "action", ACTIONS),
})}), _names("AS_PATH_SET"), *_row("AS_PATH_SET", "{set}"), norm=str)})


# ---- policies --------------------------------------------------------------------

MATCH_ANY = accept_leaf("ANY")
COMMUNITY_MATCH = field_leaf(*STMT, "match_community")

CONDITIONS = Box({
    "config": Box({"install-protocol-eq": enum_leaf(*STMT, "match_protocol", PROTOCOLS)}),
    "match-prefix-set": Box({"config": Box({"prefix-set": field_leaf(*STMT, "match_prefix_set"),
                                             "match-set-options": MATCH_ANY})}),
    "match-src-network-instance": Box({"config": Box({"name": field_leaf(*STMT, "match_src_vrf")})}),
    "bgp-conditions": Box({
        "config": Box({"community-set": COMMUNITY_MATCH,
                       "local-pref-eq": int_leaf(*STMT, "match_local_pref"),
                       "med-eq": int_leaf(*STMT, "match_med")}),
        "match-community-set": Box({"config": Box({"community-set": COMMUNITY_MATCH})}),
        "match-as-path-set": Box({"config": Box({"as-path-set": field_leaf(*STMT, "match_as_path"),
                                                  "match-set-options": MATCH_ANY})}),
    }),
})


def _med(v: Any) -> str:
    s = str(v)
    if not is_number(s[1:] if s[:1] in ("+", "-") else s):
        raise ValueError(f"set-med {v!r}: use a number, +n or -n")
    return s


BGP_ACTIONS = Box({
    "config": Box({"set-local-pref": int_leaf(*STMT, "set_local_pref"), "set-med": field_leaf(*STMT, "set_med", _med)}),
    "set-as-path-prepend": Box({"config": Box({"asn": int_leaf(*STMT, "set_asn"),
                                               "repeat-n": int_leaf(*STMT, "set_repeat_asn")})}),
    "set-community": Box({
        "config": Box({"method": accept_leaf("INLINE", "REFERENCE"),
                       "options": enum_leaf(*STMT, "set_community_option",
                                            {"ADD": "ADD", "REPLACE": "REPLACE", "REMOVE": "REMOVE"})}),
        "inline": Box({"config": Box({"communities": list_leaf(*STMT, "set_community_inline", community)})}),
        "reference": Box({"config": Box({"community-set-ref": field_leaf(*STMT, "set_community_ref")})}),
    }),
    "set-community-delete": Box({"config": Box({"community-set-delete": field_leaf(*STMT, "set_community_delete")})}),
})

STATEMENTS = Box({"statement": Lst(("name",), ("stmt",), Box({
    "config": Box({"name": key_leaf("stmt", norm=str)}),
    "conditions": CONDITIONS,
    "actions": Box({
        "config": Box({"policy-result": enum_leaf(*STMT, "route_operation",
                                                  {"ACCEPT_ROUTE": "permit", "REJECT_ROUTE": "deny"})}),
        "bgp-actions": BGP_ACTIONS,
    }),
}), lambda db, k: sorted(((s,) for (s,) in row_keys(db, "ROUTE_MAP", f"{k['map']}|", 2)),
                         key=lambda r: int(r[0]) if is_number(r[0]) else 0),
    *_row(*STMT), norm=str)})

ROUTING_POLICY = Box({
    "defined-sets": Box({"prefix-sets": PREFIX_SETS,
                         "bgp-defined-sets": Box({"community-sets": COMMUNITY_SETS, "as-path-sets": AS_PATH_SETS})}),
    "policy-definitions": Box({"policy-definition": Lst(("name",), ("map",), Box({
        "config": Box({"name": key_leaf("map", norm=str)}),
        "statements": STATEMENTS,
    }), _names("ROUTE_MAP_SET"), *_row("ROUTE_MAP_SET", "{map}"), norm=str)}),
})
