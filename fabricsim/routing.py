"""BGP / EVPN control plane for SONiC switches (FRR-like, simplified).

Configuration comes from CONFIG_DB tables (as written by SONiC's mgmt framework):

* ``BGP_GLOBALS|<vrf>``               ``local_asn``, ``router_id``
* ``BGP_GLOBALS_AF|<vrf>|<afi_safi>``  ``max_ebgp_paths`` / ``max_ibgp_paths`` (ipv4_unicast),
                                       ``advertise-all-vni`` (l2vpn_evpn, default VRF),
                                       ``advertise-ipv4-unicast`` (l2vpn_evpn, tenant VRF: type-5)
* ``BGP_NEIGHBOR|<vrf>|<ip|EthernetN>`` ``asn`` (number | ``external`` | ``internal``),
                                       ``admin_status``, ``ebgp_multihop``; an interface name
                                       means BGP unnumbered on that routed port
* ``BGP_NEIGHBOR_AF|<vrf>|<nbr>|<afi_safi>`` ``admin_status`` (``true`` activates the AF;
                                       ipv4_unicast is on unless set to ``false``),
                                       ``route_reflector_client``, ``as_override``,
                                       ``route_map_in`` / ``route_map_out``
* ``BGP_GLOBALS_AF_NETWORK|<vrf>|ipv4_unicast|<prefix>`` network statements
* ``ROUTE_REDISTRIBUTE|<vrf>|<connected|static>|bgp|ipv4`` redistribution,
                                       optionally filtered by ``route_map``

Route maps are evaluated by ``fabricsim/policy.py``.

Model and simplifications:

* A session is Established when both sides are configured for each other (address/port,
  ASNs), the transport works (directly connected L2 domain, or for iBGP / ebgp-multihop a
  route to the peer), and neither side is admin down. Otherwise the session reports why.
* Path-vector propagation with AS-path loop prevention, iBGP split horizon and route
  reflection; best path = highest local preference, then shortest AS path, then lowest MED
  (between paths from the same neighbouring AS); equal paths are kept for ECMP up to the
  configured maximum (default 64, like SONiC's FRR template).
* Advertised next hop is always the advertising router's session address
  ("next-hop-self" everywhere); recursive next hops are resolved in the data plane.
* EVPN type-3 (IMET) routes discover remote VTEPs per VNI; a VXLAN VNI is stretched
  between two switches only if each learned the other's type-3 route and the remote VTEP
  address is reachable in the underlay. Type-5 routes carry tenant-VRF prefixes between
  VRFs sharing an L3VNI.
"""

from __future__ import annotations

import hashlib
import ipaddress
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from .policy import DEFAULT_LOCAL_PREF, MATCH_PROTOCOLS, apply_route_maps, as_list

if TYPE_CHECKING:
    from .fabric import FabricModel, L3If

DEFAULT_MAX_PATHS = 64
MAX_EVPN_ROUNDS = 6  # leaking type-5 routes and re-advertising them settles in two or three


def unnumbered_ip(dev: str, port: str) -> ipaddress.IPv4Interface:
    """Stable pseudo address for an unnumbered interface (never routed on)."""
    h = hashlib.sha256(f"{dev}/{port}".encode()).digest()
    return ipaddress.IPv4Interface(f"169.254.{h[0]}.{max(1, h[1])}/32")


@dataclass
class Session:
    device: str
    vrf: str
    neighbor: str            # configured key: IP or EthernetN
    peer: str | None = None  # peer device
    peer_key: str | None = None
    state: str = "Idle"
    reason: str | None = None
    local_asn: int | None = None
    remote_asn: int | None = None
    ibgp: bool = False
    afs: set[str] = field(default_factory=set)
    local_addr: str | None = None   # what the peer sees as our address (IP or our port)
    unnumbered: bool = False
    rr_client: bool = False         # we treat the peer as a route-reflector client
    received: dict[str, int] = field(default_factory=dict)
    router_asn: int | None = None   # the VRF's own AS (local_asn is the neighbor's local-as, if set)
    replace_as: bool = False        # local-as replace-as: hide the VRF's own AS from the peer
    no_prepend: bool = False        # local-as no-prepend: don't add local-as to received paths
    af_cfg: dict[str, dict[str, Any]] = field(default_factory=dict)

    def route_maps(self, af: str, direction: str) -> list[str]:
        return as_list(self.af_cfg.get(af, {}).get(f"route_map_{direction}"))

    def as_dict(self) -> dict[str, Any]:
        return {"device": self.device, "vrf": self.vrf, "neighbor": self.neighbor, "peer": self.peer,
                "state": self.state, "reason": self.reason, "local_asn": self.local_asn,
                "remote_asn": self.remote_asn, "type": "iBGP" if self.ibgp else "eBGP",
                "unnumbered": self.unnumbered, "afs": sorted(self.afs), "received": dict(self.received)}


@dataclass(frozen=True)
class NextHop:
    kind: str                 # connected | ip | iface | vxlan | vrf (leaked)
    ip: str | None = None
    iface: str | None = None  # local port (unnumbered)
    device: str | None = None  # peer / origin device
    vtep: str | None = None
    vrf: str | None = None    # source VRF of a leaked route

    def label(self) -> str:
        if self.kind == "connected":
            return f"connected {self.iface or ''}".strip()
        if self.kind == "iface":
            return f"{self.iface} ({self.device})"
        if self.kind == "vxlan":
            return f"VXLAN {self.device} (VTEP {self.vtep})"
        if self.kind == "vrf":
            return f"VRF {self.vrf}"
        return f"{self.ip}" + (f" ({self.device})" if self.device else "")


@dataclass(frozen=True)
class Route:
    prefix: Any
    proto: str                  # C (connected) | S (static) | H (attached host) | B (BGP)
    nexthops: tuple[NextHop, ...]
    as_path: tuple[int, ...] = ()
    from_peer: str | None = None  # device we learned it from
    from_ibgp: bool = False
    origin: str | None = None
    local_pref: int = DEFAULT_LOCAL_PREF
    med: int = 0
    communities: tuple[str, ...] = ()
    via_vrf: str | None = None  # leaked from this VRF of the same switch
    evpn: bool = False          # came from an EVPN type-5 route (never advertised as type-5 again)

    def as_dict(self) -> dict[str, Any]:
        return {"prefix": str(self.prefix), "protocol": MATCH_PROTOCOLS[self.proto],
                "nexthops": [nh.label() for nh in self.nexthops], "as_path": list(self.as_path),
                "learned_from": f"VRF {self.via_vrf}" if self.via_vrf else self.from_peer,
                "origin": self.origin, "local_pref": self.local_pref,
                "med": self.med, "communities": list(self.communities)}


@dataclass(frozen=True)
class EvpnRoute:
    """A type-3 (``prefix`` is None) or type-5 route."""
    vni: str
    prefix: Any
    vtep: str
    origin: str
    proto: str = "B"
    as_path: tuple[int, ...] = ()
    local_pref: int = DEFAULT_LOCAL_PREF
    med: int = 0
    communities: tuple[str, ...] = ()

    @property
    def key(self) -> tuple:
        return self.vni, self.prefix, self.origin


def preference(r: Any) -> tuple[int, int]:
    """Sort key of the BGP decision process (lower is better)."""
    return -r.local_pref, len(r.as_path)


def best_paths(cands: list[Any]) -> list[Any]:
    top = min(preference(c) for c in cands)
    equal = [c for c in cands if preference(c) == top]
    return [c for c in equal if not any(o.as_path[:1] == c.as_path[:1] and o.med < c.med for o in equal)]


def _sub_interface(db: dict, port: str, vlan: int) -> str:
    """The sub-interface of ``port`` with this 802.1Q tag."""
    from .devices.sonic import sub_interface_vlan
    return next((n for n, f in db.get("VLAN_SUB_INTERFACE", {}).items() if "|" not in n
                 and n.partition(".")[0] == port and sub_interface_vlan(n, f) == vlan), f"{port} VLAN {vlan}")


def advertise(sender_db: dict, out: Session, r: Any, af: str, vrf: str) -> tuple[Any, str | None]:
    """``r`` as sent over the sender's session ``out``: (route, None), or (None, reason) when it is not sent."""
    if "no-advertise" in r.communities or ("no-export" in r.communities and not out.ibgp):
        return None, "carries the no-advertise / no-export community"
    sent, why = apply_route_maps(sender_db, out.route_maps(af, "out"), r, vrf)
    if sent is None or out.ibgp:
        return sent, why
    path = sent.as_path
    if _t(out.af_cfg.get(af, {}), "as_override"):
        path = tuple(out.router_asn or 0 if a == out.remote_asn else a for a in path)
    own = (out.local_asn or 0,)
    if out.local_asn != out.router_asn and not out.replace_as:
        own += (out.router_asn or 0,)
    learned = getattr(r, "from_peer", None) is not None
    med = 0 if learned and sent.med == r.med else sent.med  # a learned MED is not passed on to another AS
    return replace(sent, as_path=own + path, local_pref=DEFAULT_LOCAL_PREF, med=med), None


def accept(recv_db: dict, s: Session, r: Any, af: str, vrf: str) -> tuple[Any, str | None]:
    """``r`` as accepted by the receiver over its session ``s``; (None, None) for an AS-path loop."""
    if not s.ibgp and (s.local_asn in r.as_path or s.router_asn in r.as_path):
        return None, None
    if s.local_asn != s.router_asn and not s.no_prepend and not s.ibgp:
        r = replace(r, as_path=(s.local_asn or 0,) + r.as_path)
    return apply_route_maps(recv_db, s.route_maps(af, "in"), r, vrf)


class ControlPlane:
    def __init__(self) -> None:
        self.sessions: list[Session] = []
        # (device, vrf) -> prefix(str) -> Route (best; nexthops = ECMP set)
        self.rib: dict[tuple[str, str], dict[str, Route]] = {}
        # device -> vni -> [(origin device, vtep ip)]
        self.remote_vteps: dict[str, dict[str, list[tuple[str, str]]]] = {}
        self.evpn_received: dict[str, int] = {}
        self.speakers: set[tuple[str, str]] = set()
        self.filtered: list[dict[str, Any]] = []  # routes dropped by policy, with the reason

    def note_filtered(self, dev: str, vrf: str, af: str, prefix: Any, direction: str, peer: str | None,
                      reason: str | None) -> None:
        if reason:
            entry = {"device": dev, "vrf": vrf, "afi_safi": af, "prefix": str(prefix) if prefix is not None else None,
                     "direction": direction, "peer": peer, "reason": reason}
            if entry not in self.filtered:
                self.filtered.append(entry)

    def filter_hint(self, vrf: str, dst: Any) -> str:
        """Why policy may have removed the route to ``dst`` (for traces)."""
        for f in self.filtered:
            if f["vrf"] == vrf and f["prefix"] and dst in ipaddress.ip_network(f["prefix"]):
                where = {"in": f"from {f['peer']}", "out": f"to {f['peer']}"}.get(f["direction"], f["direction"])
                return f"; {f['prefix']} was filtered on {f['device']} ({where}: {f['reason']})"
        return ""

    def speaks(self, dev: str, vrf: str | None) -> bool:
        return (dev, vrf or "default") in self.speakers

    def lookup(self, dev: str, vrf: str, dst: Any) -> Route | None:
        best = None
        for r in self.rib.get((dev, vrf), {}).values():
            if dst in r.prefix and (best is None or r.prefix.prefixlen > best.prefix.prefixlen
                                    or (r.prefix.prefixlen == best.prefix.prefixlen and r.proto < best.proto)):
                best = r
        return best

    def device_view(self, dev: str) -> dict[str, Any]:
        return {
            "sessions": [s.as_dict() for s in self.sessions if s.device == dev],
            "rib": {vrf: sorted((r.as_dict() for r in routes.values()), key=lambda x: x["prefix"])
                    for (d, vrf), routes in self.rib.items() if d == dev},
            "remote_vteps": {vni: [{"device": o, "vtep": v} for o, v in lst]
                             for vni, lst in self.remote_vteps.get(dev, {}).items()},
            "filtered": [f for f in self.filtered if f["device"] == dev],
        }


def _t(f: dict, k: str) -> bool:
    return str(f.get(k, "")).lower() in ("true", "enable", "enabled", "1", "yes")


def _asn(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def compute(m: "FabricModel") -> ControlPlane:
    from .devices.sonic import sub_interface_vlan

    cp = ControlPlane()
    switches = {sw.name: sw for sw in m._switches()}
    for name, sw in switches.items():
        for vrf in sw.config_db.get("BGP_GLOBALS", {}):
            cp.speakers.add((name, vrf))
    if not cp.speakers:
        return cp

    ifs_by_dev: dict[str, list["L3If"]] = {}
    for i in m.ifs:
        ifs_by_dev.setdefault(i.device, []).append(i)

    def vrf_of(i: "L3If") -> str:
        return i.meta.get("vrf_name") or "default"

    def local_routes(dev: str, vrf: str) -> dict[str, Route]:
        out: dict[str, Route] = {}
        for i in ifs_by_dev.get(dev, []):
            if (i.kind in ("svi", "routed", "loopback") and vrf_of(i) == vrf and not i.meta.get("unnumbered")
                    and m.oper_up(i)):  # a down routed port withdraws its connected route
                net = i.ip.network
                out[str(net)] = Route(net, "C", (NextHop("connected", iface=i.id.split(":", 1)[1]),), origin=dev)
        db = switches[dev].config_db
        for key, f in db.get("STATIC_ROUTE", {}).items():
            v, _, prefix = key.partition("|")
            if v == vrf:
                try:
                    net = ipaddress.ip_network(prefix)
                except ValueError:
                    continue
                nhs = tuple(NextHop("ip", ip=n) for n in str(f.get("nexthop", "")).split(",") if n)
                if nhs and str(net) not in out:
                    out[str(net)] = Route(net, "S", nhs, origin=dev)
        for i in ifs_by_dev.get(dev, []):
            if vrf_of(i) == vrf and f"{i.id.split(':', 1)[1]}|ipv4" in db.get("ATTACHED_HOST", {}):
                for net in attached_hosts(i):
                    out.setdefault(str(net), Route(net, "H", (NextHop("connected", iface=i.id.split(":", 1)[1]),),
                                                   origin=dev))
        return out

    def attached_hosts(i: "L3If") -> list[Any]:
        """/32s of the hosts behind this switch's interface ``i``, not counting those reached over EVPN."""
        return [ipaddress.ip_network(h.ip.ip) for h in m.ifs
                if h.kind in ("endpoint", "srx") and h.ip.version == 4 and h.ip.ip in i.ip.network
                and m.uf.find(i.meta["node"]) in {m.uf.find(n) for n in
                                                  [leg[0] for leg in h.meta.get("legs") or []] or [h.meta["node"]]}]

    def originated(dev: str, vrf: str, local: dict[str, Route]) -> dict[str, Route]:
        db = switches[dev].config_db
        out: dict[str, Route] = {}
        for key in db.get("BGP_GLOBALS_AF_NETWORK", {}):
            parts = key.split("|")
            if len(parts) == 3 and parts[0] == vrf and parts[1] == "ipv4_unicast":
                try:
                    net = ipaddress.ip_network(parts[2])
                except ValueError:
                    continue
                if _t(db.get("BGP_GLOBALS", {}).get(vrf, {}), "network_import_check") and str(net) not in local:
                    continue  # the network is not in the routing table
                out[str(net)] = Route(net, "B", (), origin=dev)
        redist = {k.split("|")[1]: f for k, f in db.get("ROUTE_REDISTRIBUTE", {}).items()
                  if k.split("|")[0] == vrf and k.split("|")[2:3] == ["bgp"]}
        for p, r in local.items():
            source = MATCH_PROTOCOLS[r.proto]
            if source not in redist:
                continue
            sent, why = apply_route_maps(db, redist[source].get("route_map"), r, vrf)
            if sent is None:
                cp.note_filtered(dev, vrf, "ipv4_unicast", r.prefix, f"redistribute {source}", None, why)
                continue
            out[p] = replace(sent, proto="B", nexthops=(), origin=dev)
        return out

    def owner_of(ip: str, vrf: str) -> "L3If | None":
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return None
        for i in m.ifs:
            if i.ip.ip == addr and i.device in switches and vrf_of(i) == vrf and (i.device, vrf) in cp.speakers:
                return i
        return None

    def max_paths(dev: str, vrf: str, ibgp: bool) -> int:
        f = switches[dev].config_db.get("BGP_GLOBALS_AF", {}).get(f"{vrf}|ipv4_unicast", {})
        v = f.get("max_ibgp_paths" if ibgp else "max_ebgp_paths")
        return _asn(v) or DEFAULT_MAX_PATHS

    def reachable(dev: str, vrf: str, ip: str) -> bool:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False
        for r in cp.rib.get((dev, vrf), {}).values():
            if addr in r.prefix and r.nexthops:
                return True
        return False

    # ---- sessions -----------------------------------------------------------
    def build_sessions() -> list[Session]:
        out: list[Session] = []
        for name, sw in switches.items():
            db = sw.config_db
            for key, f in db.get("BGP_NEIGHBOR", {}).items():
                vrf, _, nbr = key.partition("|")
                s = Session(name, vrf, nbr)
                out.append(s)
                g = db.get("BGP_GLOBALS", {}).get(vrf)
                if g is None:
                    s.reason = f"no BGP instance (BGP_GLOBALS|{vrf})"
                    continue
                s.router_asn = _asn(g.get("local_asn"))
                s.local_asn = _asn(f.get("local_asn")) or s.router_asn
                s.replace_as, s.no_prepend = _t(f, "local_as_replace_as"), _t(f, "local_as_no_prepend")
                if str(f.get("admin_status", "up")).lower() in ("down", "false"):
                    s.state, s.reason = "Idle (Admin)", "neighbor is shut down"
                    continue
                want = str(f.get("asn", f.get("peer_type", ""))).lower()
                af_cfg = {k.split("|")[2]: v for k, v in db.get("BGP_NEIGHBOR_AF", {}).items()
                          if k.split("|")[0] == vrf and k.split("|")[1] == nbr}
                my_afs = {"ipv4_unicast"} if str(af_cfg.get("ipv4_unicast", {}).get("admin_status", "true")).lower() \
                    != "false" else set()
                if _t(af_cfg.get("l2vpn_evpn", {}), "admin_status"):
                    my_afs.add("l2vpn_evpn")
                s.af_cfg = af_cfg
                s.rr_client = any(_t(v, "route_reflector_client") for v in (f, *af_cfg.values()))
                peer_if: Any = None
                port, _, sub = nbr.partition(".")
                if port in sw.port_names:  # BGP unnumbered
                    s.unnumbered = True
                    table = "VLAN_SUB_INTERFACE" if sub else "INTERFACE"
                    if not any(k.split("|")[0] == nbr for k in db.get(table, {})):
                        s.state, s.reason = "Idle", f"{nbr} is not a routed interface (add {table}|{nbr})"
                        continue
                    peer = m.sim.peer(name, port)
                    if peer is None or not sw.port_oper_up(port) or peer[0] not in switches:
                        s.state, s.reason = "Active", f"{nbr} has no link to a switch (link down?)"
                        continue
                    s.peer, s.peer_key = peer
                    if sub:
                        s.peer_key = _sub_interface(switches[s.peer].config_db, s.peer_key,
                                                    sub_interface_vlan(nbr, db["VLAN_SUB_INTERFACE"].get(nbr, {})))
                    pdb = switches[s.peer].config_db
                    if f"{vrf}|{s.peer_key}" not in pdb.get("BGP_NEIGHBOR", {}):
                        s.state, s.reason = "Active", f"{s.peer} has no neighbor on {s.peer_key}"
                        continue
                    s.local_addr = nbr
                else:
                    peer_if = owner_of(nbr, vrf)
                    if peer_if is None:
                        s.state, s.reason = "Active", f"no BGP speaker owns {nbr} in VRF {vrf}"
                        continue
                    s.peer = peer_if.device
                    pdb = switches[s.peer].config_db
                    mine = [i for i in ifs_by_dev.get(name, []) if vrf_of(i) == vrf and not i.meta.get("unnumbered")]
                    source = f.get("local_addr")  # update-source
                    if source and not any(str(i.ip.ip) == source for i in mine):
                        s.state, s.reason = "Idle", f"local address {source} is not configured in VRF {vrf}"
                        continue
                    rev = [i for i in mine if f"{vrf}|{i.ip.ip}" in pdb.get("BGP_NEIGHBOR", {})
                           and (not source or str(i.ip.ip) == source)]
                    if not rev:
                        s.state, s.reason = "Active", f"{s.peer} has no neighbor pointing to {name}"
                        continue
                    s.peer_key = str(rev[0].ip.ip)
                    s.local_addr = str(rev[0].ip.ip)
                    direct = any(nbr_ip_in(i, nbr) and m.uf.find(i.meta["node"]) == m.uf.find(peer_if.meta["node"])
                                 for i in mine)
                    if not direct:
                        multihop = _t(f, "ebgp_multihop") or _t(f, "disable_ebgp_connected_route_check") or want == "internal" or \
                            _asn(want) == s.local_asn
                        if not multihop:
                            s.state, s.reason = "Active", f"{nbr} is not directly connected (set ebgp_multihop)"
                            continue
                        if not (reachable(name, vrf, nbr) and reachable(s.peer, vrf, s.local_addr)):
                            s.state, s.reason = "Active", f"no route to {nbr} (or back) in VRF {vrf}"
                            continue
                pg = pdb.get("BGP_GLOBALS", {}).get(vrf)
                if pg is None:
                    s.state, s.reason = "Active", f"{s.peer} has no BGP instance in VRF {vrf}"
                    continue
                pf = pdb["BGP_NEIGHBOR"][f"{vrf}|{s.peer_key}"]
                s.remote_asn = _asn(pf.get("local_asn")) or _asn(pg.get("local_asn"))
                if str(pf.get("admin_status", "up")).lower() in ("down", "false"):
                    s.state, s.reason = "Active", f"{s.peer} has the session shut down"
                    continue
                pwant = str(pf.get("asn", pf.get("peer_type", ""))).lower()
                bad = None
                for exp, actual, who in ((want, s.remote_asn, s.peer), (pwant, s.local_asn, name)):
                    if exp == "external" and actual == (s.local_asn if who == s.peer else s.remote_asn):
                        bad = f"{who} is in the same AS but the peer is configured as external"
                    elif exp == "internal" and actual != (s.local_asn if who == s.peer else s.remote_asn):
                        bad = f"{who} is in AS {actual} but the peer is configured as internal"
                    elif exp not in ("external", "internal") and _asn(exp) != actual:
                        bad = f"remote-as mismatch: expected {exp or '?'} for {who}, it is AS {actual}"
                    if bad:
                        break
                if bad:
                    s.state, s.reason = "OpenSent", bad
                    continue
                paf = {k.split("|")[2]: v for k, v in pdb.get("BGP_NEIGHBOR_AF", {}).items()
                       if k.split("|")[0] == vrf and k.split("|")[1] == s.peer_key}
                peer_afs = {"ipv4_unicast"} if str(paf.get("ipv4_unicast", {}).get("admin_status", "true")).lower() \
                    != "false" else set()
                if _t(paf.get("l2vpn_evpn", {}), "admin_status"):
                    peer_afs.add("l2vpn_evpn")
                s.afs = my_afs & peer_afs
                s.ibgp = s.local_asn == s.remote_asn
                s.state, s.reason = "Established", None
        return out

    def nbr_ip_in(i: "L3If", ip: str) -> bool:
        try:
            return ipaddress.ip_address(ip) in i.ip.network
        except ValueError:
            return False

    # ---- propagation ----------------------------------------------------------
    imports = {(d, v): (as_list(f.get("import_vrf")), f.get("import_vrf_route_map")) for d, v in cp.speakers
               for f in [switches[d].config_db.get("BGP_GLOBALS_AF", {}).get(f"{v}|ipv4_unicast", {})]
               if f.get("import_vrf")}

    def leak(best: dict, incoming: dict, dropped: list[tuple]) -> None:
        """``import vrf``: offer each source VRF's BGP routes to the importing VRF. Leaked routes don't leak on."""
        for (dev, vrf), (sources, route_map) in imports.items():
            for src in sources:
                for p, cands in best.get((dev, src), {}).items():
                    if cands[0].via_vrf:
                        continue
                    got, why = apply_route_maps(switches[dev].config_db, route_map, cands[0], src)
                    if got is None:
                        dropped.append((dev, vrf, "ipv4_unicast", cands[0].prefix, f"import from {src}", None, why))
                        continue
                    incoming.setdefault((dev, vrf), {}).setdefault(p, []).append(replace(
                        got, nexthops=(NextHop("vrf", vrf=src),), via_vrf=src, from_peer=None, from_ibgp=False))

    def propagate(sessions: list[Session], type5: dict[tuple[str, str], list[Route]]) -> None:
        cp.filtered = []
        local = {(d, v): local_routes(d, v) for d, v in cp.speakers}
        orig = {(d, v): originated(d, v, local[(d, v)]) for d, v in cp.speakers}
        # bgp table: (dev, vrf) -> prefix -> list[Route] (candidates)
        best_b: dict[tuple[str, str], dict[str, list[Route]]] = {k: {p: [r] for p, r in o.items()}
                                                               for k, o in orig.items()}
        est = [s for s in sessions if s.state == "Established" and "ipv4_unicast" in s.afs]
        by_pair = {(s.device, s.peer, s.vrf): s for s in est}
        for _ in range(len(switches) * 2 + 4):
            changed = False
            dropped: list[tuple] = []
            incoming: dict[tuple[str, str], dict[str, list[Route]]] = {
                k: {p: [r] for p, r in o.items()} for k, o in orig.items()}
            for s in est:
                rev = by_pair.get((s.peer, s.device, s.vrf))
                if rev is None:
                    continue
                # advertise from s.peer (sender) to s.device (receiver) using the receiver's session s
                sender, recv = s.peer, s.device
                for p, cands in best_b.get((sender, s.vrf), {}).items():
                    for r in cands[:1]:
                        if r.from_peer == recv:
                            continue
                        if rev.ibgp and r.from_ibgp and not (rev.rr_client or by_pair.get(
                                (sender, r.from_peer, s.vrf), Session("", "", "")).rr_client):
                            continue
                        sent, why = advertise(switches[sender].config_db, rev, r, "ipv4_unicast", s.vrf)
                        if sent is None:
                            dropped.append((sender, s.vrf, "ipv4_unicast", r.prefix, "out", recv, why))
                            continue
                        nh = NextHop("iface", iface=s.neighbor, device=sender) if s.unnumbered \
                            else NextHop("ip", ip=s.neighbor, device=sender)
                        got, why = accept(switches[recv].config_db, s, replace(
                            sent, nexthops=(nh,), from_peer=sender, from_ibgp=s.ibgp, via_vrf=None, evpn=False),
                            "ipv4_unicast", s.vrf)
                        if got is None:
                            dropped.append((recv, s.vrf, "ipv4_unicast", r.prefix, "in", sender, why))
                            continue
                        incoming.setdefault((recv, s.vrf), {}).setdefault(p, []).append(got)
            leak(best_b, incoming, dropped)
            for key, routes in type5.items():
                for r in routes:
                    incoming.setdefault(key, {}).setdefault(str(r.prefix), []).append(r)
            new_best: dict[tuple[str, str], dict[str, list[Route]]] = {}
            for key, table in incoming.items():
                nb: dict[str, list[Route]] = {}
                for p, cands in table.items():
                    if p in orig.get(key, {}):
                        nb[p] = [orig[key][p]]
                        continue
                    best = sorted(best_paths(cands), key=lambda c: (c.from_peer or ""))
                    limit = max_paths(key[0], key[1], best[0].from_ibgp)
                    nb[p] = best[:limit]
                new_best[key] = nb
            if new_best != best_b:
                best_b, changed = new_best, True
            if not changed:
                break
        for d in dropped:
            cp.note_filtered(*d)
        # install: local (C/S) beats BGP
        for key in cp.speakers:
            rib = dict(local[key])
            for p, cands in best_b.get(key, {}).items():
                if p in rib:
                    continue
                learned = [c for c in cands if c.from_peer or c.via_vrf]
                if not learned:
                    continue
                nhs = tuple(dict.fromkeys(nh for c in learned for nh in c.nexthops))
                c0 = learned[0]
                rib[p] = replace(c0, nexthops=nhs)
            cp.rib[key] = rib
        for s in est:
            s.received["ipv4_unicast"] = sum(1 for r in cp.rib.get((s.device, s.vrf), {}).values()
                                             if r.proto == "B" and any(nh.device == s.peer for nh in r.nexthops))

    # iterate: multihop sessions depend on routes learned over direct sessions
    sessions: list[Session] = []
    prev = None
    for _ in range(4):
        sessions = build_sessions()
        sig = tuple((s.device, s.vrf, s.neighbor, s.state) for s in sessions)
        propagate(sessions, {})
        if sig == prev:
            break
        prev = sig
    cp.sessions = sessions
    # type-5 routes join the VRFs' BGP tables, from where they can be leaked or advertised, and so on
    type5: dict[tuple[str, str], list[Route]] = {}
    for _ in range(MAX_EVPN_ROUNDS):
        learned = _evpn(cp, switches, sessions, reachable)
        if learned == type5:
            break
        type5 = learned
        propagate(sessions, type5)
    return cp


def _evpn(cp: ControlPlane, switches: dict, sessions: list[Session], reachable) -> dict[tuple[str, str], list[Route]]:
    """Exchange EVPN routes: sets ``remote_vteps`` and returns the type-5 routes to install per (switch, VRF)."""
    cp.remote_vteps = {}
    type5: dict[tuple[str, str], list[Route]] = {}
    est = [s for s in sessions if s.state == "Established" and "l2vpn_evpn" in s.afs]
    if not est:
        return type5
    tables = _evpn_originate(cp, switches)
    _evpn_propagate(cp, switches, est, tables)
    for dev in sorted(tables):
        learned = sorted((r for r in tables[dev].values() if r.origin != dev and reachable(dev, "default", r.vtep)),
                         key=lambda r: (r.origin, r.vni, str(r.prefix)))
        for r in learned:
            if r.prefix is None:
                cp.remote_vteps.setdefault(dev, {}).setdefault(r.vni, []).append((r.origin, r.vtep))
        vrfs = {str(f.get("vni")): v for v, f in switches[dev].config_db.get("VRF", {}).items() if f.get("vni")}
        for r in learned:
            if r.prefix is not None and (dev, vrfs.get(r.vni)) in cp.speakers:
                type5.setdefault((dev, vrfs[r.vni]), []).append(Route(
                    r.prefix, "B", (NextHop("vxlan", device=r.origin, vtep=r.vtep),), r.as_path, r.origin, False,
                    r.origin, r.local_pref, r.med, r.communities, evpn=True))
    for s in est:
        s.received["l2vpn_evpn"] = sum(1 for r in tables.get(s.device, {}).values() if r.origin != s.device)
    return type5


def _evpn_originate(cp: ControlPlane, switches: dict) -> dict[str, dict[tuple, EvpnRoute]]:
    """Type-3 routes for every mapped VNI, and type-5 routes for the prefixes of VRFs with an L3VNI."""
    from .devices.sonic import VLAN_RE

    tables: dict[str, dict[tuple, EvpnRoute]] = {}

    def add(name: str, r: EvpnRoute) -> None:
        tables.setdefault(name, {})[r.key] = r

    for name, sw in switches.items():
        db = sw.config_db
        tun = next(iter(db.get("VXLAN_TUNNEL", {}).values()), None)
        if not tun or not db.get("VXLAN_EVPN_NVO") or (name, "default") not in cp.speakers:
            continue
        vtep = str(tun.get("src_ip"))
        if _t(db.get("BGP_GLOBALS_AF", {}).get("default|l2vpn_evpn", {}), "advertise-all-vni"):
            for f in db.get("VXLAN_TUNNEL_MAP", {}).values():
                if VLAN_RE.match(str(f.get("vlan", ""))):
                    add(name, EvpnRoute(str(f.get("vni")), None, vtep, name))
        for vrf, vf in db.get("VRF", {}).items():
            af = db.get("BGP_GLOBALS_AF", {}).get(f"{vrf}|l2vpn_evpn", {})
            if not vf.get("vni") or not _t(af, "advertise-ipv4-unicast"):
                continue
            for r in cp.rib.get((name, vrf), {}).values():
                if r.evpn or (r.proto == "H" and f"{vrf}|attached-host|bgp|ipv4" not in db.get("ROUTE_REDISTRIBUTE", {})):
                    continue
                sent, why = apply_route_maps(db, af.get("advertise-ipv4-unicast-route-map"), r, vrf)
                if sent is None:
                    cp.note_filtered(name, vrf, "l2vpn_evpn", r.prefix, "advertise type-5", None, why)
                    continue
                add(name, EvpnRoute(str(vf["vni"]), r.prefix, vtep, name, "B", sent.as_path, sent.local_pref, sent.med,
                                    sent.communities))
    return tables


def _evpn_propagate(cp: ControlPlane, switches: dict, est: list[Session],
                    tables: dict[str, dict[tuple, EvpnRoute]]) -> None:
    """Flood EVPN routes over the sessions, keeping the best path per (VNI, prefix, origin)."""
    by_pair = {(s.device, s.peer): s for s in est}
    dropped: list[tuple] = []
    for _ in range(len(switches) * 2 + 4):
        changed, dropped = False, []
        snapshot = {k: dict(v) for k, v in tables.items()}
        for s in est:
            rev = by_pair.get((s.peer, s.device))
            if rev is None:
                continue
            for key, route in snapshot.get(s.peer, {}).items():
                if route.origin == s.device:
                    continue
                sent, why = advertise(switches[s.peer].config_db, rev, route, "l2vpn_evpn", "default")
                if sent is None:
                    dropped.append((s.peer, route, "out", s.device, why))
                    continue
                got, why = accept(switches[s.device].config_db, s, sent, "l2vpn_evpn", "default")
                if got is None:
                    dropped.append((s.device, route, "in", s.peer, why))
                    continue
                mine = tables.setdefault(s.device, {})
                if key not in mine or preference(got) < preference(mine[key]):
                    mine[key] = got
                    changed = True
        if not changed:
            break
    for dev, route, direction, peer, why in dropped:
        vrf = next((v for v, f in switches[dev].config_db.get("VRF", {}).items() if str(f.get("vni")) == route.vni),
                   "default")
        cp.note_filtered(dev, vrf, "l2vpn_evpn", route.prefix, direction, peer, why)
