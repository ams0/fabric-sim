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
                                       ``route_reflector_client``
* ``BGP_GLOBALS_AF_NETWORK|<vrf>|ipv4_unicast|<prefix>`` network statements
* ``ROUTE_REDISTRIBUTE|<vrf>|<connected|static>|bgp|ipv4`` redistribution

Model and simplifications:

* A session is Established when both sides are configured for each other (address/port,
  ASNs), the transport works (directly connected L2 domain, or for iBGP / ebgp-multihop a
  route to the peer), and neither side is admin down. Otherwise the session reports why.
* Path-vector propagation with AS-path loop prevention, iBGP split horizon and route
  reflection; best path = shortest AS path, equal paths kept for ECMP up to the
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
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .fabric import FabricModel, L3If

DEFAULT_MAX_PATHS = 64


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

    def as_dict(self) -> dict[str, Any]:
        return {"device": self.device, "vrf": self.vrf, "neighbor": self.neighbor, "peer": self.peer,
                "state": self.state, "reason": self.reason, "local_asn": self.local_asn,
                "remote_asn": self.remote_asn, "type": "iBGP" if self.ibgp else "eBGP",
                "unnumbered": self.unnumbered, "afs": sorted(self.afs), "received": dict(self.received)}


@dataclass(frozen=True)
class NextHop:
    kind: str                 # connected | ip | iface | vxlan
    ip: str | None = None
    iface: str | None = None  # local port (unnumbered)
    device: str | None = None  # peer / origin device
    vtep: str | None = None

    def label(self) -> str:
        if self.kind == "connected":
            return f"connected {self.iface or ''}".strip()
        if self.kind == "iface":
            return f"{self.iface} ({self.device})"
        if self.kind == "vxlan":
            return f"VXLAN {self.device} (VTEP {self.vtep})"
        return f"{self.ip}" + (f" ({self.device})" if self.device else "")


@dataclass(frozen=True)
class Route:
    prefix: Any
    proto: str                  # C (connected) | S (static) | B (BGP)
    nexthops: tuple[NextHop, ...]
    as_path: tuple[int, ...] = ()
    from_peer: str | None = None  # device we learned it from
    from_ibgp: bool = False
    origin: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"prefix": str(self.prefix), "protocol": {"C": "connected", "S": "static", "B": "bgp"}[self.proto],
                "nexthops": [nh.label() for nh in self.nexthops], "as_path": list(self.as_path),
                "learned_from": self.from_peer, "origin": self.origin}


class ControlPlane:
    def __init__(self) -> None:
        self.sessions: list[Session] = []
        # (device, vrf) -> prefix(str) -> Route (best; nexthops = ECMP set)
        self.rib: dict[tuple[str, str], dict[str, Route]] = {}
        # device -> vni -> [(origin device, vtep ip)]
        self.remote_vteps: dict[str, dict[str, list[tuple[str, str]]]] = {}
        self.evpn_received: dict[str, int] = {}
        self.speakers: set[tuple[str, str]] = set()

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
        }


def _t(f: dict, k: str) -> bool:
    return str(f.get(k, "")).lower() in ("true", "enable", "enabled", "1", "yes")


def _asn(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def compute(m: "FabricModel") -> ControlPlane:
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
        return out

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
                out[str(net)] = Route(net, "B", (), origin=dev)
        redist = {k.split("|")[1] for k in db.get("ROUTE_REDISTRIBUTE", {})
                  if k.split("|")[0] == vrf and k.split("|")[2:3] == ["bgp"]}
        for p, r in local.items():
            if (r.proto == "C" and "connected" in redist) or (r.proto == "S" and "static" in redist):
                out[p] = Route(r.prefix, "B", (), origin=dev)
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
                s.local_asn = _asn(g.get("local_asn"))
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
                s.rr_client = any(_t(v, "route_reflector_client") for v in af_cfg.values())
                peer_if: Any = None
                if nbr in sw.port_names:  # BGP unnumbered
                    s.unnumbered = True
                    if not any(k.split("|")[0] == nbr for k in db.get("INTERFACE", {})):
                        s.state, s.reason = "Idle", f"{nbr} is not a routed interface (add INTERFACE|{nbr})"
                        continue
                    peer = m.sim.peer(name, nbr)
                    if peer is None or not sw.port_oper_up(nbr) or peer[0] not in switches:
                        s.state, s.reason = "Active", f"{nbr} has no link to a switch (link down?)"
                        continue
                    s.peer, s.peer_key = peer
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
                    rev = [i for i in mine if f"{vrf}|{i.ip.ip}" in pdb.get("BGP_NEIGHBOR", {})]
                    if not rev:
                        s.state, s.reason = "Active", f"{s.peer} has no neighbor pointing to {name}"
                        continue
                    s.peer_key = str(rev[0].ip.ip)
                    s.local_addr = str(rev[0].ip.ip)
                    direct = any(nbr_ip_in(i, nbr) and m.uf.find(i.meta["node"]) == m.uf.find(peer_if.meta["node"])
                                 for i in mine)
                    if not direct:
                        multihop = _t(f, "ebgp_multihop") or want == "internal" or \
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
                s.remote_asn = _asn(pg.get("local_asn"))
                pf = pdb["BGP_NEIGHBOR"][f"{vrf}|{s.peer_key}"]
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
    def propagate(sessions: list[Session]) -> None:
        local = {(d, v): local_routes(d, v) for d, v in cp.speakers}
        orig = {(d, v): originated(d, v, local[(d, v)]) for d, v in cp.speakers}
        # bgp table: (dev, vrf) -> prefix -> list[Route] (candidates)
        best_b: dict[tuple[str, str], dict[str, list[Route]]] = {k: {p: [r] for p, r in o.items()}
                                                               for k, o in orig.items()}
        est = [s for s in sessions if s.state == "Established" and "ipv4_unicast" in s.afs]
        by_pair = {(s.device, s.peer, s.vrf): s for s in est}
        for _ in range(len(switches) * 2 + 4):
            changed = False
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
                        path = r.as_path if rev.ibgp else (rev.local_asn or 0,) + r.as_path
                        if not s.ibgp and s.local_asn in path:
                            continue
                        nh = NextHop("iface", iface=s.neighbor, device=sender) if s.unnumbered \
                            else NextHop("ip", ip=s.neighbor, device=sender)
                        incoming.setdefault((recv, s.vrf), {}).setdefault(p, []).append(
                            Route(r.prefix, "B", (nh,), path, sender, s.ibgp, r.origin))
            new_best: dict[tuple[str, str], dict[str, list[Route]]] = {}
            for key, table in incoming.items():
                nb: dict[str, list[Route]] = {}
                for p, cands in table.items():
                    if p in orig.get(key, {}):
                        nb[p] = [orig[key][p]]
                        continue
                    shortest = min(len(c.as_path) for c in cands)
                    best = sorted((c for c in cands if len(c.as_path) == shortest), key=lambda c: (c.from_peer or ""))
                    limit = max_paths(key[0], key[1], best[0].from_ibgp)
                    nb[p] = best[:limit]
                new_best[key] = nb
            if new_best != best_b:
                best_b, changed = new_best, True
            if not changed:
                break
        # install: local (C/S) beats BGP
        for key in cp.speakers:
            rib = dict(local[key])
            for p, cands in best_b.get(key, {}).items():
                if p in rib:
                    continue
                learned = [c for c in cands if c.from_peer]
                if not learned:
                    continue
                nhs = tuple(dict.fromkeys(nh for c in learned for nh in c.nexthops))
                c0 = learned[0]
                rib[p] = Route(c0.prefix, "B", nhs, c0.as_path, c0.from_peer, c0.from_ibgp, c0.origin)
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
        propagate(sessions)
        if sig == prev:
            break
        prev = sig
    cp.sessions = sessions
    _evpn(cp, m, switches, sessions, reachable)
    return cp


def _evpn(cp: ControlPlane, m: "FabricModel", switches: dict, sessions: list[Session], reachable) -> None:
    from .devices.sonic import VLAN_RE

    est = [s for s in sessions if s.state == "Established" and "l2vpn_evpn" in s.afs]
    if not est:
        return
    # originate
    t3: dict[str, set[tuple]] = {}   # device -> {(vni, vtep, origin, as_path)}
    t5: dict[str, set[tuple]] = {}   # device -> {(l3vni, prefix, vtep, origin, as_path)}
    vteps: dict[str, str] = {}
    for name, sw in switches.items():
        db = sw.config_db
        tun = next(iter(db.get("VXLAN_TUNNEL", {}).values()), None)
        if not tun or not db.get("VXLAN_EVPN_NVO") or (name, "default") not in cp.speakers:
            continue
        vteps[name] = str(tun.get("src_ip"))
        if _t(db.get("BGP_GLOBALS_AF", {}).get("default|l2vpn_evpn", {}), "advertise-all-vni"):
            for f in db.get("VXLAN_TUNNEL_MAP", {}).values():
                if VLAN_RE.match(str(f.get("vlan", ""))):
                    t3.setdefault(name, set()).add((str(f.get("vni")), vteps[name], name, ()))
        for vrf, vf in db.get("VRF", {}).items():
            if vf.get("vni") and _t(db.get("BGP_GLOBALS_AF", {}).get(f"{vrf}|l2vpn_evpn", {}), "advertise-ipv4-unicast"):
                for r in cp.rib.get((name, vrf), {}).values():
                    if r.proto in ("C", "S"):
                        t5.setdefault(name, set()).add((str(vf["vni"]), str(r.prefix), vteps[name], name, ()))
    by_pair = {(s.device, s.peer): s for s in est}
    for table in (t3, t5):
        for _ in range(len(switches) * 2 + 4):
            changed = False
            snapshot = {k: set(v) for k, v in table.items()}
            for s in est:
                rev = by_pair.get((s.peer, s.device))
                if rev is None:
                    continue
                for route in snapshot.get(s.peer, set()):
                    *key, origin, path = route
                    if origin == s.device:
                        continue
                    newpath = path if rev.ibgp else (rev.local_asn or 0,) + tuple(path)
                    if not s.ibgp and s.local_asn in newpath:
                        continue
                    if any(tuple(x[:-1]) == tuple(key) + (origin,) for x in table.get(s.device, set())):
                        continue
                    table.setdefault(s.device, set()).add(tuple(key) + (origin, newpath))
                    changed = True
            if not changed:
                break
    for dev, routes in t3.items():
        for vni, vtep, origin, _p in routes:
            if origin != dev and reachable(dev, "default", vtep):
                cp.remote_vteps.setdefault(dev, {}).setdefault(vni, [])
                if (origin, vtep) not in cp.remote_vteps[dev][vni]:
                    cp.remote_vteps[dev][vni].append((origin, vtep))
    for dev, routes in t5.items():
        vrfs = {str(f.get("vni")): v for v, f in switches[dev].config_db.get("VRF", {}).items() if f.get("vni")}
        for l3vni, prefix, vtep, origin, path in routes:
            vrf = vrfs.get(l3vni)
            if origin == dev or vrf is None or (dev, vrf) not in cp.speakers or not reachable(dev, "default", vtep):
                continue
            rib = cp.rib.setdefault((dev, vrf), {})
            if prefix in rib and rib[prefix].proto in ("C", "S"):
                continue
            nh = NextHop("vxlan", device=origin, vtep=vtep)
            if prefix in rib and rib[prefix].proto == "B":
                old = rib[prefix]
                if len(path) > len(old.as_path):
                    continue
                if len(path) == len(old.as_path):
                    rib[prefix] = Route(old.prefix, "B", tuple(dict.fromkeys(old.nexthops + (nh,))), old.as_path,
                                        old.from_peer, old.from_ibgp, old.origin)
                    continue
            rib[prefix] = Route(ipaddress.ip_network(prefix), "B", (nh,), tuple(path), origin, False, origin)
    for s in est:
        s.received["l2vpn_evpn"] = sum(1 for r in t3.get(s.device, set()) | t5.get(s.device, set())
                                       if r[-2] != s.device)
