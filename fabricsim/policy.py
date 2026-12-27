"""Routing policy for SONiC switches: prefix, community and AS-path sets, and route maps.

CONFIG_DB tables (as written by SONiC's mgmt framework):

* ``PREFIX_SET|<set>``                      ``mode`` (``IPv4`` / ``IPv6``)
* ``PREFIX|<set>|<prefix>|<range>``         a permitted prefix; range is ``exact`` or ``24..32``
* ``PREFIX|<set>|<seq>|<prefix>|<range>``   the same with an order and an ``action`` (permit / deny)
* ``COMMUNITY_SET|<set>``                   ``community_member`` (list; ``REGEX:<re>`` allowed),
                                            ``match_action`` (``ANY`` / ``ALL``), ``action``
* ``AS_PATH_SET|<set>``                     ``as_path_set_member`` (list of regular expressions), ``action``
* ``ROUTE_MAP_SET|<map>``                   declares a route map
* ``ROUTE_MAP|<map>|<seq>``                 a statement: ``route_operation`` plus the ``match_*`` and
                                            ``set_*`` fields in ``STATEMENT_FIELDS``

Evaluation follows FRR: statements run in sequence order, the first one whose conditions all match
decides, and a route that matches no statement is denied.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import replace
from typing import Any

DEFAULT_LOCAL_PREF = 100
WELL_KNOWN_COMMUNITIES = {"no-export", "no-advertise", "local-as", "no-peer"}
COMMUNITY_RE = re.compile(r"[0-9]{1,5}:[0-9]{1,5}")
MATCH_PROTOCOLS = {"C": "connected", "S": "static", "H": "attached-host", "B": "bgp"}
STATEMENT_FIELDS = {
    "route_operation", "match_prefix_set", "match_community", "match_as_path", "match_protocol", "match_src_vrf",
    "match_local_pref", "match_med",
    "set_local_pref", "set_med", "set_asn", "set_repeat_asn",
    "set_community_inline", "set_community_ref", "set_community_option", "set_community_delete",
}
SET_REFERENCES = {"match_prefix_set": "PREFIX_SET", "match_community": "COMMUNITY_SET", "match_as_path": "AS_PATH_SET",
                  "set_community_ref": "COMMUNITY_SET", "set_community_delete": "COMMUNITY_SET"}


MAX_REGEX_LENGTH = 128
MAX_QUANTIFIERS = 3
MAX_PREPEND = 10


def is_number(v: Any) -> bool:
    """A plain decimal of at most 10 digits (``str.isdigit`` also accepts characters that ``int`` rejects)."""
    return re.fullmatch(r"[0-9]{1,10}", str(v)) is not None


def as_list(v: Any) -> list[str]:
    """CONFIG_DB leaf-list: a list, or a comma separated string."""
    if v in (None, ""):
        return []
    return [str(x) for x in v] if isinstance(v, (list, tuple)) else [x.strip() for x in str(v).split(",") if x.strip()]


def community(v: Any) -> str:
    """``openconfig-bgp-types:NO_EXPORT`` / ``no-export`` / ``65000:1`` -> canonical form."""
    s = str(v)
    if s.startswith("REGEX:"):
        return s
    low = s.rsplit(":", 1)[-1].lower().replace("_", "-")
    return low if low in WELL_KNOWN_COMMUNITIES else s


def _len_range(rng: str, net: Any) -> tuple[int, int]:
    if rng == "exact":
        return net.prefixlen, net.prefixlen
    lo, sep, hi = rng.partition("..")
    if not sep or not is_number(lo) or not is_number(hi) or not net.prefixlen <= int(lo) <= int(hi) <= net.max_prefixlen:
        raise ValueError(f"masklength range {rng!r} must be 'exact' or '<min>..<max>' within "
                         f"{net.prefixlen}..{net.max_prefixlen}")
    return int(lo), int(hi)


def _prefix_entries(db: dict, name: str) -> list[tuple[int, str, str, str]]:
    """(sequence, prefix, range, action), in evaluation order; unnumbered entries come last."""
    out = []
    for key, f in db.get("PREFIX", {}).items():
        parts = key.split("|")
        if parts[0] != name:
            continue
        if len(parts) == 4:
            out.append((int(parts[1]), parts[2], parts[3], str(f.get("action", "permit")).lower()))
        elif len(parts) == 3:
            out.append((1 << 32, parts[1], parts[2], str(f.get("action", "permit")).lower()))
    return sorted(out)


def _match_prefix(db: dict, name: str, route: Any) -> bool:
    net = route.prefix
    if net is None:  # EVPN type-3 routes carry no prefix
        return False
    for _, prefix, rng, action in _prefix_entries(db, name):
        want = ipaddress.ip_network(prefix)
        lo, hi = _len_range(rng, want)
        if want.version == net.version and net.subnet_of(want) and lo <= net.prefixlen <= hi:
            return action == "permit"
    return False


def _has_community(member: str, communities: tuple[str, ...]) -> bool:
    m = community(member)
    if m.startswith("REGEX:"):
        return any(re.search(m[6:], c) for c in communities)
    return m in communities


def _match_community(db: dict, name: str, route: Any) -> bool:
    f = db.get("COMMUNITY_SET", {}).get(name, {})
    members = as_list(f.get("community_member"))
    if not members or str(f.get("action", "permit")).lower() == "deny":
        return False
    test = all if str(f.get("match_action", "ANY")).upper() == "ALL" else any
    return test(_has_community(m, route.communities) for m in members)


def _as_path_regex(expr: str) -> re.Pattern[str]:
    return re.compile(expr.replace("_", r"(?:^|\s|$)"))


def _match_as_path(db: dict, name: str, route: Any) -> bool:
    f = db.get("AS_PATH_SET", {}).get(name, {})
    if str(f.get("action", "permit")).lower() == "deny":
        return False
    path = " ".join(str(a) for a in route.as_path)
    return any(_as_path_regex(m).search(path) for m in as_list(f.get("as_path_set_member")))


def _matches(db: dict, f: dict, route: Any, vrf: str) -> bool:
    checks = (
        ("match_prefix_set", lambda v: _match_prefix(db, v, route)),
        ("match_community", lambda v: _match_community(db, v, route)),
        ("match_as_path", lambda v: _match_as_path(db, v, route)),
        ("match_protocol", lambda v: MATCH_PROTOCOLS.get(route.proto) == str(v).lower()),
        ("match_src_vrf", lambda v: v == vrf),
        ("match_local_pref", lambda v: route.local_pref == int(v)),
        ("match_med", lambda v: route.med == int(v)),
    )
    return all(test(f[fld]) for fld, test in checks if f.get(fld) not in (None, ""))


def _new_med(v: Any, current: int) -> int:
    s = str(v)
    return max(0, current + int(s)) if s[:1] in "+-" else int(s)


def _apply_sets(db: dict, f: dict, route: Any) -> Any:
    changes: dict[str, Any] = {}
    if f.get("set_local_pref") not in (None, ""):
        changes["local_pref"] = int(f["set_local_pref"])
    if f.get("set_med") not in (None, ""):
        changes["med"] = _new_med(f["set_med"], route.med)
    if f.get("set_asn") not in (None, ""):
        changes["as_path"] = (int(f["set_asn"]),) * int(f.get("set_repeat_asn") or 1) + route.as_path
    comms = route.communities
    if f.get("set_community_delete"):
        drop = as_list(db["COMMUNITY_SET"][f["set_community_delete"]].get("community_member"))
        comms = tuple(c for c in comms if not any(_has_community(d, (c,)) for d in drop))
    given = as_list(f.get("set_community_inline"))
    if f.get("set_community_ref"):
        given = given + as_list(db["COMMUNITY_SET"][f["set_community_ref"]].get("community_member"))
    if given:
        named = [community(c) for c in given]
        option = str(f.get("set_community_option", "REPLACE")).upper()
        if option == "REMOVE":
            comms = tuple(c for c in comms if c not in named)
        else:
            comms = tuple(dict.fromkeys((*(comms if option == "ADD" else ()), *named)))
    if comms != route.communities:
        changes["communities"] = comms
    return replace(route, **changes) if changes else route


def statements(db: dict, name: str) -> list[tuple[int, dict]]:
    rows = ((k.split("|"), f) for k, f in db.get("ROUTE_MAP", {}).items())
    return sorted(((int(p[1]), f) for p, f in rows if p[0] == name), key=lambda x: x[0])


def apply_route_maps(db: dict, maps: Any, route: Any, vrf: str = "default") -> tuple[Any, str | None]:
    """Run ``route`` through the named route map(s): (resulting route, None) or (None, why it was denied)."""
    for name in as_list(maps):
        for seq, f in statements(db, name):
            if not _matches(db, f, route, vrf):
                continue
            if str(f.get("route_operation", "permit")).lower() == "deny":
                return None, f"route-map {name} deny {seq}"
            route = _apply_sets(db, f, route)
            break
        else:
            return None, f"route-map {name}: no statement matched (implicit deny)"
    return route, None


# ---- validation ------------------------------------------------------------------

def _validate_sets(db: dict) -> list[str]:
    errs: list[str] = []
    for name, f in db.get("PREFIX_SET", {}).items():
        if str(f.get("mode", "IPv4")).lower() not in ("ipv4", "ipv6"):
            errs.append(f"PREFIX_SET {name}: mode must be IPv4 or IPv6")
    for key, f in db.get("PREFIX", {}).items():
        parts = key.split("|")
        if parts[0] not in db.get("PREFIX_SET", {}):
            errs.append(f"PREFIX {key}: PREFIX_SET {parts[0]} does not exist")
        if len(parts) not in (3, 4) or (len(parts) == 4 and not is_number(parts[1])):
            errs.append(f"PREFIX {key}: expected <set>|[<sequence>|]<prefix>|<masklength range>")
            continue
        if str(f.get("action", "permit")).lower() not in ("permit", "deny"):
            errs.append(f"PREFIX {key}: action must be permit or deny")
        try:
            _len_range(parts[-1], ipaddress.ip_network(parts[-2]))
        except ValueError as e:
            errs.append(f"PREFIX {key}: {e}")
    for name, f in db.get("COMMUNITY_SET", {}).items():
        if str(f.get("match_action", "ANY")).upper() not in ("ANY", "ALL"):
            errs.append(f"COMMUNITY_SET {name}: match_action must be ANY or ALL")
        errs += [f"COMMUNITY_SET {name}: {e}" for e in _community_errors(f.get("community_member"), regex=True)]
    for name, f in db.get("AS_PATH_SET", {}).items():
        for m in as_list(f.get("as_path_set_member")):
            errs += [f"AS_PATH_SET {name}: {e}" for e in _regex_errors(m)]
    return errs


def _regex_errors(expr: str) -> list[str]:
    """Refuse invalid expressions, and those that could backtrack for ever: they run on every query."""
    if len(expr) > MAX_REGEX_LENGTH:
        return [f"regular expression longer than {MAX_REGEX_LENGTH} characters"]
    if re.search(r"\)[*+{]|\(\?", expr) or len(re.findall(r"[*+?{]", expr)) > MAX_QUANTIFIERS:
        return [f"regular expression {expr!r} is too complex for the simulator: repeated groups, '(?' and more than "
                f"{MAX_QUANTIFIERS} quantifiers are not supported"]
    try:
        _as_path_regex(expr)
    except (re.error, OverflowError, RecursionError) as e:
        return [f"invalid regular expression {expr!r}: {e}"]
    return []


def _community_errors(members: Any, regex: bool = False) -> list[str]:
    errs = []
    for m in as_list(members):
        c = community(m)
        if c.startswith("REGEX:") and regex:
            errs += _regex_errors(c[6:])
        elif c not in WELL_KNOWN_COMMUNITIES and not (
                COMMUNITY_RE.fullmatch(c) and all(int(x) <= 65535 for x in c.split(":"))):
            errs.append(f"invalid community {m!r}")
    return errs


def _validate_statement(db: dict, key: str, f: dict) -> list[str]:
    errs = [f"ROUTE_MAP {key}: {fld} is not modelled by the simulator" for fld in f if fld not in STATEMENT_FIELDS]
    if str(f.get("route_operation", "permit")).lower() not in ("permit", "deny"):
        errs.append(f"ROUTE_MAP {key}: route_operation must be permit or deny")
    for fld, table in SET_REFERENCES.items():
        if f.get(fld) and str(f[fld]) not in db.get(table, {}):
            errs.append(f"ROUTE_MAP {key}: {table} {f[fld]} does not exist")
    for fld in ("match_local_pref", "match_med", "set_local_pref", "set_asn", "set_repeat_asn", "set_med"):
        v = str(f.get(fld, "0"))
        if not is_number(v[1:] if fld == "set_med" and v[:1] in "+-" else v):
            errs.append(f"ROUTE_MAP {key}: {fld} must be a number, got {v!r}")
    if is_number(f.get("set_repeat_asn", 1)) and not 1 <= int(f.get("set_repeat_asn", 1)) <= MAX_PREPEND:
        errs.append(f"ROUTE_MAP {key}: set_repeat_asn must be 1-{MAX_PREPEND}")
    if str(f.get("set_community_option", "REPLACE")).upper() not in ("ADD", "REPLACE", "REMOVE"):
        errs.append(f"ROUTE_MAP {key}: set_community_option must be ADD, REPLACE or REMOVE")
    errs += [f"ROUTE_MAP {key}: {e}" for e in _community_errors(f.get("set_community_inline"))]
    return errs


def _references(db: dict) -> list[tuple[str, Any]]:
    """(where, route map names) for every place a route map can be attached."""
    out = [(f"BGP_NEIGHBOR_AF {k}: {d}", f.get(d)) for k, f in db.get("BGP_NEIGHBOR_AF", {}).items()
           for d in ("route_map_in", "route_map_out")]
    out += [(f"ROUTE_REDISTRIBUTE {k}: route_map", f.get("route_map")) for k, f in db.get("ROUTE_REDISTRIBUTE", {}).items()]
    out += [(f"BGP_GLOBALS_AF {k}: advertise-ipv4-unicast-route-map", f.get("advertise-ipv4-unicast-route-map"))
            for k, f in db.get("BGP_GLOBALS_AF", {}).items()]
    out += [(f"BGP_GLOBALS_AF {k}: import_vrf_route_map", f.get("import_vrf_route_map"))
            for k, f in db.get("BGP_GLOBALS_AF", {}).items()]
    return out


def validate(db: dict) -> list[str]:
    errs = _validate_sets(db)
    maps = db.get("ROUTE_MAP_SET", {})
    for key, f in db.get("ROUTE_MAP", {}).items():
        name, _, seq = key.partition("|")
        if name not in maps:
            errs.append(f"ROUTE_MAP {key}: ROUTE_MAP_SET {name} does not exist")
        if not is_number(seq) or not 1 <= int(seq) <= 65535:
            errs.append(f"ROUTE_MAP {key}: the statement name must be a sequence number (1-65535)")
        errs += _validate_statement(db, key, f)
    for where, names in _references(db):
        errs += [f"{where}: ROUTE_MAP_SET {n} does not exist" for n in as_list(names) if n not in maps]
    return errs
