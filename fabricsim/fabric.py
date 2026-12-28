"""Fabric data-plane model: computes reachability from device configuration.

This is what makes the simulator useful for multi-tenancy work: after your
GPUaaS software has programmed switches and firewalls through their APIs,
ask the fabric whether tenant A can reach tenant B (it should not) and
whether each tenant reaches its gateway / the internet (it should).

Model (deliberately simplified, but driven only by real device config):

* **L2 domains** are built from SONiC ``VLAN_MEMBER`` (tagged/untagged),
  routed ports (``INTERFACE``), physical cabling, port admin/oper state and
  VXLAN ``VXLAN_TUNNEL_MAP`` (VLANs mapped to the same VNI on any switch are
  one domain - an idealised EVPN underlay is assumed).
* **L3 interfaces**: host NIC addresses (optionally on a VLAN sub-interface),
  SONiC ``VLAN_INTERFACE`` / ``INTERFACE`` / ``LOOPBACK_INTERFACE`` addresses
  and SRX ``interfaces ... unit N family inet address``.
* **Switch routing** is per VRF. VRFs with the same ``vni`` (L3VNI) on
  different switches form one routing table; the default VRF is global.
  Routes: connected subnets + ``STATIC_ROUTE``.
* **SRX**: per routing-instance connected + static routes, security zones,
  ordered zone-pair policies (address-book, address-sets, applications),
  default deny, host-inbound-traffic for traffic to the firewall itself.
  Return traffic is allowed statefully (policies are not re-evaluated).
* **SONiC ACLs**: L3 ACL tables bound to the port, PortChannel, VLAN or sub-interface
  where a packet enters (ingress) or leaves (egress) a switch, evaluated by rule
  PRIORITY (no match = forward).
* NAT (SRX source/destination/static, stateful) and ECMP (flow-hashed) are modelled; MAC
  learning and flooding are not.
"""

from __future__ import annotations

import dataclasses
import ipaddress
import zlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from . import nvlink
from .devices.gpu import EndpointDevice
from .devices.sonic import SonicSwitch, VLAN_RE, l3_addresses, sub_interface_vlan
from .devices.srx import LT_IFNAME, ROOT, SrxFirewall
from .qos import ROCE_DSCP, ROCE_UDP_PORT, Checks, check_host_nic, check_switch_hop
from .routing import compute as routing_compute, unnumbered_ip

if TYPE_CHECKING:
    from .simulator import Simulator

PROTO_NUM = {"icmp": 1, "tcp": 6, "udp": 17}
PORT_SERVICE = {22: "ssh", 80: "http", 443: "https", 830: "netconf", 179: "bgp", 53: "dns"}


@dataclass
class L3If:
    id: str
    device: str
    kind: str  # endpoint | svi | routed | loopback | srx
    ip: Any  # IPv4Interface / IPv6Interface
    domain: Any
    vrf: Any = None  # switch: VRF group; srx: routing-instance
    entry_port: tuple[str, str] | None = None  # switch port where frames from this if enter
    gateway: Any = None
    unit: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def describe(self) -> str:
        return f"{self.id} ({self.ip})"


class UnionFind:
    def __init__(self) -> None:
        self.parent: dict[Any, Any] = {}

    def find(self, x: Any) -> Any:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: Any, b: Any) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _ports_list(v: Any) -> list[str]:
    if isinstance(v, str):
        return [p.strip() for p in v.split(",") if p.strip()]
    return list(v or [])


class FabricModel:
    """Snapshot of the fabric built from current device state."""

    def __init__(self, sim: "Simulator"):
        self.sim = sim
        self.uf = UnionFind()
        self.tag_map: dict[tuple[str, str], dict[Any, Any]] = {}
        self.ifs: list[L3If] = []
        self._build()

    # ---- construction --------------------------------------------------
    def _switches(self):
        return [d for d in self.sim.devices.values() if isinstance(d, SonicSwitch)]

    def vrf_group(self, sw: SonicSwitch, vrf: str | None) -> Any:
        if (sw.name, vrf or "default") in self.speakers:
            return ("vrf", sw.name, vrf or "default")  # BGP routes per switch, no idealised sharing
        if not vrf or vrf == "default":
            return ("vrf", "default")
        vni = sw.config_db.get("VRF", {}).get(vrf, {}).get("vni")
        if vni not in (None, "", "0", 0):
            return ("l3vni", str(vni))
        return ("vrf", sw.name, vrf)

    def _build(self) -> None:
        sim = self.sim
        self.lag = sim.lag()
        self.cp = None
        self.speakers = {(sw.name, vrf) for sw in self._switches() for vrf in sw.config_db.get("BGP_GLOBALS", {})}
        bgp_switches = {d for d, v in self.speakers if v == "default"}
        self.vni_members: dict[str, set[Any]] = {}
        for sw in self._switches():
            db = sw.config_db
            routed = {k.split("|")[0] for k in db.get("INTERFACE", {})} | \
                {k.split("|")[0] for k in db.get("PORTCHANNEL_INTERFACE", {})}
            for p in sw.port_names:
                m: dict[Any, Any] = {}
                # A LAG member port behaves like its PortChannel, and only while bundled.
                src = p
                fwd = self.lag.forwarding(sw.name, p)
                if fwd is not None:
                    src = self.lag.group_of(sw.name, p) if fwd else None
                if sw.port_admin_up(p) and src is not None:
                    if src in routed:
                        m[None] = ("routed", sw.name, src)
                    for key, f in db.get("VLAN_MEMBER", {}).items():
                        vlan, _, ifname = key.partition("|")
                        if ifname != src:
                            continue
                        vm = VLAN_RE.match(vlan)
                        if not vm:
                            continue
                        vid = int(vm.group(1))
                        tag = None if f.get("tagging_mode", "untagged") == "untagged" else vid
                        m[tag] = ("vlan", sw.name, vid)
                    for name, f in db.get("VLAN_SUB_INTERFACE", {}).items():
                        if "|" not in name and name.partition(".")[0] == src:
                            m[sub_interface_vlan(name, f)] = ("routed", sw.name, name)
                self.tag_map[(sw.name, p)] = m
            # VXLAN without a control plane: VLANs mapped to the same VNI share a broadcast domain
            # (idealised). Switches running BGP only join a VNI once EVPN has discovered the peers.
            if db.get("VXLAN_TUNNEL") and sw.name not in bgp_switches:
                for f in db.get("VXLAN_TUNNEL_MAP", {}).values():
                    vm = VLAN_RE.match(str(f.get("vlan", "")))
                    if vm:
                        self._join_vni(("vlan", sw.name, int(vm.group(1))), str(f.get("vni")))

        # switch-to-switch cabling
        for link in sim.links:
            if not link.up:
                continue
            (da, pa), (db_, pb) = link.a, link.b
            if (da, pa) in self.tag_map and (db_, pb) in self.tag_map:
                if not sim.devices[da].port_oper_up(pa):
                    continue
                ma, mb = self.tag_map[(da, pa)], self.tag_map[(db_, pb)]
                for tag in set(ma) & set(mb):
                    self.uf.union(ma[tag], mb[tag])

        # switch L3 interfaces
        for sw in self._switches():
            db = sw.config_db
            for table, name, prefix in l3_addresses(db):
                kind = {"VLAN_INTERFACE": "svi", "LOOPBACK_INTERFACE": "loopback"}.get(table, "routed")
                fields = db.get(table, {}).get(name, {})
                admin = db.get("VLAN", {}).get(name, {}) if kind == "svi" else fields
                if str(admin.get("admin_status", "up")).lower() == "down":
                    continue  # port and PortChannel state is handled by oper_up
                if kind == "svi":
                    vm = VLAN_RE.match(name)
                    if not vm:
                        continue
                    node = ("vlan", sw.name, int(vm.group(1)))
                else:
                    node = (kind, sw.name, name)
                self.ifs.append(L3If(
                    id=f"{sw.name}:{name}", device=sw.name, kind=kind, ip=ipaddress.ip_interface(prefix),
                    domain=self.uf.find(node), vrf=self.vrf_group(sw, fields.get("vrf_name")),
                    meta={"vrf_name": fields.get("vrf_name") or "default", "node": node},
                ))

        # BGP unnumbered: routed ports without an IPv4 address on BGP speakers
        for sw in self._switches():
            if sw.name not in bgp_switches:
                continue
            entries = {**sw.config_db.get("INTERFACE", {}), **sw.config_db.get("VLAN_SUB_INTERFACE", {})}
            with_ip = {k.split("|")[0] for k in entries if "|" in k}
            for port in entries:
                if "|" in port or port in with_ip or entries[port].get("admin_status") == "down":
                    continue
                node = ("routed", sw.name, port)
                self.ifs.append(L3If(
                    id=f"{sw.name}:{port}", device=sw.name, kind="routed", ip=unnumbered_ip(sw.name, port),
                    domain=self.uf.find(node), vrf=self.vrf_group(sw, entries[port].get("vrf_name")),
                    meta={"vrf_name": entries[port].get("vrf_name") or "default", "node": node, "unnumbered": True},
                ))

        # SRX units (root, logical systems and tenant systems; lt-0/0/0 peer units share a segment)
        for fw in (d for d in sim.devices.values() if isinstance(d, SrxFirewall)):
            for u in fw.units():
                if u["phys"] == LT_IFNAME:
                    node: Any = ("lt", fw.name, *sorted([u["name"], u["peer"]])) if u["peer"] else \
                        ("isolated", fw.name, u["name"], None)
                    entry = None
                else:
                    if u["tagged"] and u["vlan"] is None:
                        continue
                    node, entry = self._attach(fw.name, u["phys"], u["vlan"] if u["tagged"] else None)
                ri = fw.routing_instance_of(u["name"])
                system = u["system"]
                for a in u["addresses"]:
                    self.ifs.append(L3If(
                        id=f"{fw.name}:{u['name']}", device=fw.name, kind="srx", ip=a,
                        domain=self.uf.find(node), entry_port=entry, unit=u["name"],
                        vrf=ri if system == ROOT else f"{fw.system_label(system)}/{ri}",
                        meta={"node": node, "system": system, "ri": ri},
                    ))

        # host NICs
        for ep in (d for d in sim.devices.values() if isinstance(d, EndpointDevice)):
            for l3 in ep.l3_interfaces():
                phys = l3["nic"]
                legs = []  # every segment the host is attached to; a multihomed bond has one per switch
                if l3.get("members"):  # bond: traffic leaves through a forwarding member
                    node, entry = ("isolated", ep.name, l3["nic"], l3["vlan"]), None
                    phys = l3["members"][0]
                    for mem in l3["members"]:
                        if self.lag.forwarding(ep.name, mem):
                            n2, e2 = self._attach(ep.name, mem, l3["vlan"])
                            if n2[0] != "isolated":
                                if not legs:
                                    node, entry, phys = n2, e2, mem
                                legs.append((n2, e2, mem))
                else:
                    node, entry = self._attach(ep.name, l3["nic"], l3["vlan"])
                    legs = [(node, entry, phys)]
                nic_id = f"{ep.name}:{l3['nic']}" + (f".{l3['vlan']}" if l3["vlan"] else "")
                self.ifs.append(L3If(
                    id=nic_id, device=ep.name, kind="endpoint", ip=l3["ip"], domain=self.uf.find(node),
                    entry_port=entry, gateway=l3["gateway"],
                    meta={"nic": l3["nic"], "vlan": l3["vlan"], "node": node, "phys_nic": phys, "legs": legs},
                ))
        if self.speakers:
            self.cp = routing_compute(self)
            self._evpn_unions()
            for i in self.ifs:
                i.domain = self.uf.find(i.meta["node"])
        self._build_adjacency()

    def _join_vni(self, vlan_node: Any, vni: str) -> None:
        self.uf.union(vlan_node, ("vni", vni))
        self.vni_members.setdefault(vni, set()).add(vlan_node)

    def _evpn_unions(self) -> None:
        """Stretch a VNI between two BGP switches when each learned the other's EVPN type-3 route."""
        cp = self.cp
        vlans: dict[str, dict[str, int]] = {}
        for sw in self._switches():
            for f in sw.config_db.get("VXLAN_TUNNEL_MAP", {}).values():
                vm = VLAN_RE.match(str(f.get("vlan", "")))
                if vm:
                    vlans.setdefault(sw.name, {})[str(f.get("vni"))] = int(vm.group(1))
        for dev, per_vni in cp.remote_vteps.items():
            for vni, peers in per_vni.items():
                for origin, _vtep in peers:
                    mutual = any(o == dev for o, _ in cp.remote_vteps.get(origin, {}).get(vni, []))
                    if mutual and vni in vlans.get(dev, {}) and vni in vlans.get(origin, {}):
                        self._join_vni(("vlan", dev, vlans[dev][vni]), vni)
                        self._join_vni(("vlan", origin, vlans[origin][vni]), vni)

    def _build_adjacency(self) -> None:
        """Switch-level L2 graph (for physical path tracing / per-hop checks)."""
        self.adj: dict[Any, list[tuple[Any, tuple]]] = {}
        for link in self.sim.links:
            if not link.up:
                continue
            (da, pa), (db_, pb) = link.a, link.b
            if (da, pa) in self.tag_map and (db_, pb) in self.tag_map and self.sim.devices[da].port_oper_up(pa):
                ma, mb = self.tag_map[(da, pa)], self.tag_map[(db_, pb)]
                for tag in set(ma) & set(mb):
                    self.adj.setdefault(ma[tag], []).append((mb[tag], ("link", da, pa, db_, pb)))
                    self.adj.setdefault(mb[tag], []).append((ma[tag], ("link", db_, pb, da, pa)))
        by_vni = {vni: sorted(nodes, key=str) for vni, nodes in self.vni_members.items()}
        for vni, nodes in by_vni.items():
            for a in nodes:
                for b in nodes:
                    if a != b:
                        self.adj.setdefault(a, []).append((b, ("vxlan", vni)))

    def l2_path(self, src: L3If, dst: L3If) -> list[dict[str, Any]]:
        """Switch hops (switch, in port, out port) between two L3 interfaces of one L2 domain."""
        start, goal = src.meta.get("node"), dst.meta.get("node")
        if not start or not goal or start[0] not in ("vlan", "routed") or goal[0] not in ("vlan", "routed"):
            return []
        prev: dict[Any, tuple[Any, tuple] | None] = {start: None}
        queue = [start]
        while queue and goal not in prev:
            nxt = []
            for n in queue:
                for n2, edge in self.adj.get(n, []):
                    if n2 not in prev:
                        prev[n2] = (n, edge)
                        nxt.append(n2)
            queue = nxt
        if goal not in prev:
            return []
        chain: list[tuple[Any, tuple | None]] = []
        n = goal
        while n is not None:
            p = prev[n]
            chain.append((n, p[1] if p else None))
            n = p[0] if p else None
        chain.reverse()
        hops: list[dict[str, Any]] = []
        in_port = src.entry_port[1] if src.entry_port and src.entry_port[0] == start[1] else None
        for i, (node, _edge) in enumerate(chain):
            out_edge = chain[i + 1][1] if i + 1 < len(chain) else None
            if out_edge is None:
                out_port = dst.entry_port[1] if dst.entry_port and dst.entry_port[0] == node[1] else None
            elif out_edge[0] == "link":
                out_port = out_edge[2]
            else:
                out_port = None
            hops.append({"switch": node[1], "segment": f"Vlan{node[2]}" if node[0] == "vlan" else node[2],
                         "in": in_port, "out": out_port,
                         "via": "vxlan" if out_edge and out_edge[0] == "vxlan" else None})
            if out_edge and out_edge[0] == "link":
                in_port = out_edge[4]
            else:
                in_port = None
        return hops

    def _attach(self, dev: str, port: str, tag: Any) -> tuple[Any, tuple[str, str] | None]:
        """Domain node reached by frames sent from dev:port with VLAN ``tag``."""
        isolated = ("isolated", dev, port, tag)
        peer = self.sim.peer(dev, port)
        if peer is None or not self.sim.devices[dev].port_oper_up(port):
            return isolated, None
        if peer in self.tag_map:
            node = self.tag_map[peer].get(tag)
            return (node if node is not None else isolated), peer
        a, b = sorted([(dev, port), peer])
        return ("link", a, b, tag), None

    # ---- lookups -----------------------------------------------------
    def oper_up(self, i: L3If) -> bool:
        """Whether a switch L3 interface is up (routed ports and PortChannels need a live link)."""
        node = i.meta.get("node")
        if i.kind != "routed" or not node or node[0] != "routed":
            return True
        dev, port = node[1], node[2].partition(".")[0]  # a sub-interface follows its parent
        if port.startswith("PortChannel"):
            return bool(self.lag.groups.get((dev, port), {}).get("oper_up"))
        return self.sim.peer(dev, port) is not None and self.sim.devices[dev].port_oper_up(port)

    def in_domain(self, domain: Any, ip: Any, exclude: L3If | None = None, near: str | None = None) -> list[L3If]:
        """Interfaces with address ``ip`` in an L2 domain; ``near`` is the switch the traffic comes from."""
        found = (self._reached_in(i, domain, near) for i in self.ifs if i.ip.ip == ip and i is not exclude)
        return [i for i in found if i is not None]

    def _reached_in(self, i: L3If, domain: Any, near: str | None) -> L3If | None:
        """``i`` as seen from ``domain``. A bond to several switches is in the domain of each of them, and a
        switch with its own link to the bond uses that one."""
        legs = [leg for leg in i.meta.get("legs") or [] if self.uf.find(leg[0]) == domain]
        if len(i.meta.get("legs") or []) < 2 or not legs:
            return i if i.domain == domain else None
        node, entry, phys = next((leg for leg in legs if leg[0][1] == near), legs[0])
        if node == i.meta["node"]:
            return i
        return dataclasses.replace(i, domain=domain, entry_port=entry, meta={**i.meta, "node": node, "phys_nic": phys})

    def proxy_arp(self, domain: Any, ip: Any) -> list[L3If]:
        """SRX units answering ARP for ``ip`` via ``security nat proxy-arp``."""
        out = []
        for i in self.ifs:
            if i.kind == "srx" and i.domain == domain:
                fw = self.sim.devices[i.device]
                if any(u == i.unit and a == ip for u, a in fw.proxy_arp()):
                    out.append(i)
        return out

    def nat_hint(self, ip: Any) -> str:
        for fw in (d for d in self.sim.devices.values() if isinstance(d, SrxFirewall)):
            for kind, system in ((k, s) for s in fw.systems() for k in ("destination", "static")):
                for r in fw.nat_rules(kind, system=system):
                    if any(ip in ipaddress.ip_network(d, strict=False) for d in r["dst"]):
                        return (f" - {fw.name} NATs {ip} ({kind} rule {r['name']}) but has no proxy-arp entry for it"
                                f" (set {fw.system_path(system)}security nat proxy-arp interface <unit>"
                                f" address {ip}/32)")
        return ""

    def resolve(self, spec: str, want_endpoint: bool = True, towards: ipaddress.IPv4Address | None = None) -> L3If:
        """The interface ``spec`` names. For a device with several, the one a host would use: the one on the
        subnet of ``towards``, or else one that is not a backend (GPU-to-GPU) NIC."""
        spec = str(spec)
        try:
            ip = ipaddress.ip_address(spec)
            cands = [i for i in self.ifs if i.ip.ip == ip]
            cands.sort(key=lambda i: i.kind != "endpoint")
            if not cands:
                raise LookupError(f"no interface owns address {ip}")
            return cands[0]
        except ValueError:
            pass
        dev, _, nic = spec.partition(":")
        if dev not in self.sim.devices:
            raise LookupError(f"unknown device {dev}")
        cands = [i for i in self.ifs if i.device == dev and (not nic or i.id == spec or i.meta.get("nic") == nic
                                                             or i.unit == nic)]
        if want_endpoint:
            cands = [i for i in cands if i.kind == "endpoint"] or cands
        if not cands:
            d = self.sim.devices[dev]
            if isinstance(d, EndpointDevice) and not d.is_operational():
                raise LookupError(f"{dev} is not running (powered off or OS not installed)")
            raise LookupError(f"{spec} has no IP address configured")
        return min(cands, key=lambda i: (towards is None or towards not in i.ip.network, self._is_backend(i)))

    def _is_backend(self, i: L3If) -> bool:
        nics = getattr(self.sim.devices[i.device], "nics", {})
        return nics.get(i.meta.get("phys_nic") or "", {}).get("role") == "backend"

    def _acl_bindings(self, dev: str, port: str | None, node: Any) -> set[str]:
        """Names an ACL can be bound to for a packet on ``port`` in segment ``node`` of switch ``dev``."""
        names = {port} if port else set()
        if port and self.lag.forwarding(dev, port):
            names.add(self.lag.group_of(dev, port))
        if node and len(node) > 2 and node[1] == dev:
            names.add(f"Vlan{node[2]}" if node[0] == "vlan" else node[2])
        return names

    def acl_points(self, out_if: L3If, target: L3If) -> list[tuple[str, set[str], str]]:
        """(switch, interfaces, stage) of every ACL check when ``out_if`` sends to ``target``."""
        points = []
        routers = ("svi", "routed")
        if out_if.kind in routers:
            points.append((out_if.device, self._acl_bindings(out_if.device, None, out_if.meta["node"]), "egress"))
        if out_if.entry_port:
            dev, port = out_if.entry_port
            points.append((dev, self._acl_bindings(dev, port, out_if.meta["node"]), "ingress"))
        elif target.kind in routers:
            points.append((target.device, self._acl_bindings(target.device, None, target.meta["node"]), "ingress"))
        if target.entry_port:
            dev, port = target.entry_port
            names = self._acl_bindings(dev, port, target.meta["node"])
            points.append((dev, names - (points[0][1] if points and points[0][0::2] == (dev, "egress") else set()),
                           "egress"))
        return points

    def acl_verdict(self, dev: str, names: set[str], stage: str, src: Any, dst: Any, proto: str,
                    port: int | None) -> tuple[bool, str | None]:
        """First matching rule of each ACL bound to ``names``; any drop wins, no match forwards."""
        sw = self.sim.devices[dev]
        db = sw.config_db
        note = None
        for tname, t in db.get("ACL_TABLE", {}).items():
            bound = sorted(names & set(_ports_list(t.get("ports"))))
            if not bound or str(t.get("stage", "ingress")).lower() != stage or t.get("type", "L3") not in ("L3", "L3V6"):
                continue
            rules = []
            for key, r in db.get("ACL_RULE", {}).items():
                tbl, _, rname = key.partition("|")
                if tbl == tname:
                    rules.append((int(r.get("PRIORITY", 0)), rname, r))
            for _, rname, r in sorted(rules, key=lambda x: -x[0]):
                if not _acl_rule_matches(r, src, dst, proto, port):
                    continue
                action = r.get("PACKET_ACTION", "FORWARD")
                if action == "DROP":
                    where = bound[0] + (" (egress)" if stage == "egress" else "")
                    return False, f"{sw.name} ACL {tname}|{rname} DROP on {where}"
                note = note or f"{sw.name} ACL {tname}|{rname} {action}"
                break
        return True, note

    def lpm(self, dst: Any, connected: list[L3If], static: list[tuple[Any, list[str]]]):
        best = None  # (prefixlen, is_connected, payload)
        for i in connected:
            if dst in i.ip.network:
                cand = (i.ip.network.prefixlen, 1, ("connected", i))
                if best is None or cand[:2] > best[:2]:
                    best = cand
        for net, nhs in static:
            if dst in net and nhs:
                cand = (net.prefixlen, 0, ("static", net, nhs))
                if best is None or cand[:2] > best[:2]:
                    best = cand
        return best[2] if best else None


class Fabric:
    def __init__(self, sim: "Simulator"):
        self.sim = sim

    def model(self) -> FabricModel:
        return FabricModel(self.sim)

    # ---- public API ------------------------------------------------------
    def trace(self, src: str, dst: str, protocol: str = "icmp", port: int | None = None,
              model: FabricModel | None = None) -> dict[str, Any]:
        protocol = (protocol or "icmp").lower()
        if protocol == "nvlink":
            return nvlink.trace(self.sim, src, dst)
        m = model or self.model()
        port = int(port) if port not in (None, "") else None
        # RoCEv2 is UDP/4791 for firewalls and ACLs, plus lossless-path checks.
        l4, l4port = ("udp", ROCE_UDP_PORT) if protocol == "roce" else (protocol, port)
        try:
            d_ip = m.resolve(dst).ip.ip if not _is_ip(dst) else ipaddress.ip_address(dst)
            s = m.resolve(src, towards=d_ip)
        except LookupError as e:
            return {"reachable": False, "reason": str(e), "forward": [], "return": [], "path": [], "nat": []}
        segs: list[dict[str, Any]] = []
        sessions: list[dict[str, Any]] = []
        pkt = Pkt(s.ip.ip, d_ip, l4, l4port)
        ok, fwd, reason, target, seen = self._walk(m, s, pkt, False, segs, sessions)
        result: dict[str, Any] = {
            "source": s.describe(), "destination": str(d_ip), "protocol": protocol, "port": l4port,
            "reachable": ok, "forward": fwd, "return": [], "reason": reason, "path": segs,
            "nat": [{k: (str(v) if v is not None and k != "types" else v) for k, v in x.items()}
                    for x in sessions if x["types"]],
        }
        if ok and target is not None and seen is not None:
            result["delivered"] = {"to": target.id, "src": str(seen.src), "dst": str(seen.dst), "port": seen.port}
        if ok and target is not None and target.kind == "endpoint" and seen is not None:
            reply = Pkt(seen.dst, seen.src, l4, None)
            rok, back, rreason, rtarget, _ = self._walk(m, target, reply, True, None, sessions)
            if rok and rtarget is not None and rtarget.ip.ip != s.ip.ip:
                rok, rreason = False, f"reply was delivered to {rtarget.id} instead of {s.id}"
            result["return"] = back
            if not rok:
                result.update(reachable=False, reason=f"return path failed: {rreason}")
        if protocol == "roce" and result["reachable"]:
            result["roce"] = self._roce_checks(m, s, target, segs)
        return result

    def _roce_checks(self, m: FabricModel, src: L3If, dst: L3If | None, segs: list[dict[str, Any]]) -> dict[str, Any]:
        c = Checks()
        sdev = self.sim.devices[src.device]
        snic = sdev.nics.get(src.meta.get("phys_nic") or "", {}) if isinstance(sdev, EndpointDevice) else {}
        dscp = int((snic.get("qos") or {}).get("roce_dscp", ROCE_DSCP))
        prio = dscp >> 3
        host_mtu = int(snic.get("mtu", 1500))
        if snic:
            check_host_nic(c, src.device, snic, prio, "sender")
        for seg in segs:
            if seg["kind"] == "srx":
                c.add(seg["to"].split(":")[0], seg["to"], "firewall", False,
                      "path traverses a firewall - RoCE needs a lossless switched/routed path")
            for h in seg["hops"]:
                sw = self.sim.devices[h["switch"]]
                check_switch_hop(c, sw, h["in"], h["out"], dscp, host_mtu)
                if h["via"] == "vxlan":
                    c.add(h["switch"], h["segment"], "vxlan", True, "VXLAN tunnel - underlay QoS not modelled", "warn")
        if dst is not None and dst.kind == "endpoint":
            ddev = self.sim.devices[dst.device]
            dnic = ddev.nics.get(dst.meta.get("phys_nic") or "", {}) if isinstance(ddev, EndpointDevice) else {}
            if dnic:
                check_host_nic(c, dst.device, dnic, prio, "receiver")
        return {"lossless": c.lossless, "ecn": c.ecn and c.lossless, "dscp": dscp, "priority": prio,
                "checks": c.items}

    def matrix(self, devices: list[str] | None = None, protocol: str = "icmp", port: int | None = None) -> dict[str, Any]:
        if protocol == "nvlink":
            return nvlink.matrix(self.sim, devices)
        m = self.model()
        eps = [i for i in m.ifs if i.kind == "endpoint" and (not devices or i.device in devices)]
        out: dict[str, dict[str, bool]] = {}
        lossless: dict[str, dict[str, bool]] = {}
        for a in eps:
            out[a.id] = {}
            for b in eps:
                if a.device == b.device:
                    continue
                t = self.trace(a.id, str(b.ip.ip), protocol, port, model=m)
                out[a.id][b.id] = t["reachable"]
                if "roce" in t:
                    lossless.setdefault(a.id, {})[b.id] = t["roce"]["lossless"]
        res: dict[str, Any] = {"endpoints": [{"id": i.id, "ip": str(i.ip)} for i in eps], "matrix": out}
        if protocol == "roce":
            res["lossless"] = lossless
        return res

    # ---- packet walk ---------------------------------------------------
    def _walk(self, m: FabricModel, src_if: L3If, pkt: "Pkt", stateful_return: bool,
              segments: list | None, sessions: list[dict[str, Any]]
              ) -> tuple[bool, list[dict[str, Any]], str | None, L3If | None, "Pkt | None"]:
        hops: list[dict[str, Any]] = []
        segments = segments if segments is not None else []
        out_if = src_if
        override: L3If | None = None
        if pkt.dst in src_if.ip.network:
            next_ip = pkt.dst
        elif src_if.kind == "endpoint":
            if src_if.gateway is None:
                return False, hops, f"{src_if.id}: no route to {pkt.dst} (no default gateway)", None, None
            next_ip = src_if.gateway
        else:
            return False, hops, "unsupported source", None, None

        for _ in range(32):
            if override is not None:
                target, override = override, None
            else:
                here = out_if.entry_port[0] if out_if.entry_port else out_if.device
                cands = m.in_domain(out_if.domain, next_ip, exclude=out_if, near=here)
                if not cands:
                    cands = m.proxy_arp(out_if.domain, next_ip)
                if not cands:
                    hint = m.nat_hint(next_ip)
                    return False, hops, f"{out_if.id}: {next_ip} not reachable at L2 (ARP failed){hint}", None, None
                cands.sort(key=lambda c: (c.meta.get("node") or (None, None))[1] != here)
                target = cands[0]
            for sw_name, names, stage in m.acl_points(out_if, target):
                allowed, why = m.acl_verdict(sw_name, names, stage, pkt.src, pkt.dst, pkt.proto, pkt.port)
                if why:
                    hops.append({"device": sw_name, "action": why})
                if not allowed:
                    return False, hops, why, None, None
            hops.append({"device": target.device, "action": f"L2 {out_if.id} -> {target.id}"})
            segments.append({"from": out_if.id, "to": target.id, "kind": target.kind,
                             "hops": m.l2_path(out_if, target)})

            if target.kind == "srx":
                res = self._srx_route(m, target, pkt, stateful_return, sessions)
            elif target.ip.ip == pkt.dst:
                hops.append({"device": target.device, "action": f"delivered to {target.id}"})
                return True, hops, None, target, pkt
            elif target.kind == "endpoint":
                return False, hops, f"{target.id} is a host, not a router", None, None
            else:
                res = self._switch_route(m, target, pkt)
            if isinstance(res, str):
                return False, hops, res, None, None
            hop, out_if, next_ip, local, pkt, override = res
            hops.extend(hop if isinstance(hop, list) else [hop])
            if local is not None:
                hops.append({"device": local.device, "action": f"delivered to {local.id}"})
                return True, hops, None, local, pkt
        return False, hops, "TTL exceeded (routing loop?)", None, None

    # ---- switches ---------------------------------------------------------
    def _switch_route(self, m: FabricModel, rin: L3If, pkt: "Pkt", depth: int = 0):
        vrf_name = rin.meta.get("vrf_name") or "default"
        if m.cp is not None and m.cp.speaks(rin.device, vrf_name):
            return self._bgp_route(m, rin, pkt, depth)
        dst = pkt.dst
        group = rin.vrf
        connected = [i for i in m.ifs if i.kind in ("svi", "routed", "loopback") and i.vrf == group
                     and not i.meta.get("unnumbered")]
        for i in connected:
            if i.ip.ip == dst:
                return ({"device": i.device, "action": f"local address in VRF {vrf_name}"}, i, dst, i, pkt, None)
        static = []
        for sw in m._switches():
            for key, f in sw.config_db.get("STATIC_ROUTE", {}).items():
                vrf, _, prefix = key.partition("|")
                if m.vrf_group(sw, vrf) == group:
                    nhs = [n for n in str(f.get("nexthop", "")).split(",") if n]
                    static.append((ipaddress.ip_network(prefix), nhs))
        r = m.lpm(dst, connected, static)
        if r is None:
            return f"{rin.device}: no route to {dst} in VRF {vrf_name}"
        if r[0] == "connected":
            outs = [i for i in connected if dst in i.ip.network]
            outs.sort(key=lambda i: (not m.in_domain(i.domain, dst), i.device != rin.device))
            out = outs[0]
            return ({"device": rin.device, "action": f"route {dst} via connected {out.id} (VRF {vrf_name})"},
                    out, dst, None, pkt, None)
        _, net, nhs = r
        options = []
        for raw in nhs:
            nh = ipaddress.ip_address(raw)
            outs = [i for i in connected if nh in i.ip.network]
            outs.sort(key=lambda i: (not m.in_domain(i.domain, nh), i.device != rin.device))
            if outs:
                options.append((raw, outs[0], nh, bool(m.in_domain(outs[0].domain, nh))))
        alive = [o for o in options if o[3]] or options
        if not alive:
            return f"{rin.device}: static route {net} next-hop {nhs[0]} unresolved in VRF {vrf_name}"
        label, out, nh, _ = alive[pick(alive, pkt)]
        hop = {"device": rin.device, "action": f"route {dst} via static {net} next-hop {nh} (VRF {vrf_name})"}
        _ecmp(hop, [o[0] for o in alive], label)
        return (hop, out, nh, None, pkt, None)

    def _bgp_route(self, m: FabricModel, rin: L3If, pkt: "Pkt", depth: int, route: Any = None):
        dev, vrf, dst = rin.device, rin.meta.get("vrf_name") or "default", pkt.dst
        if depth > 4:
            return f"{dev}: recursive route resolution too deep for {dst}"
        mine = [i for i in m.ifs if i.device == dev and (i.meta.get("vrf_name") or "default") == vrf
                and i.kind in ("svi", "routed", "loopback")]
        for i in mine:
            if i.ip.ip == dst:
                return ({"device": dev, "action": f"local address in VRF {vrf}"}, i, dst, i, pkt, None)
        r = route or m.cp.lookup(dev, vrf, dst)
        if r is None:
            return f"{dev}: no route to {dst} in VRF {vrf} (routing table: connected, static, BGP)" + \
                m.cp.filter_hint(vrf, dst)
        numbered = [i for i in mine if not i.meta.get("unnumbered")]
        if r.proto in ("C", "H"):
            outs = [i for i in numbered if dst in i.ip.network]
            outs.sort(key=lambda i: not m.in_domain(i.domain, dst))
            return ({"device": dev, "action": f"route {dst} via connected {outs[0].id} (VRF {vrf})"},
                    outs[0], dst, None, pkt, None)
        proto = "BGP" if r.proto == "B" else "static"
        options: list[tuple[str, Any]] = []  # (label, resolution)
        failed = ""
        for nh in r.nexthops:
            if nh.kind == "ip":
                ip = ipaddress.ip_address(nh.ip)
                outs = [i for i in numbered if ip in i.ip.network and m.in_domain(i.domain, ip)]
                if outs:
                    options.append((nh.label(), ("l2", outs[0], ip, None)))
                    continue
                inner = self._bgp_route(m, rin, Pkt(pkt.src, ip, pkt.proto, pkt.port), depth + 1)
                if not isinstance(inner, str) and inner[3] is None:
                    first = inner[0][0] if isinstance(inner[0], list) else inner[0]
                    via = first["action"].split(" via ", 1)[-1].rsplit(" (VRF", 1)[0]
                    options.append((f"{nh.label()} via {via}",
                                    ("l2", inner[1], inner[2], inner[5])))
            elif nh.kind == "iface":
                port_if = next((i for i in mine if i.meta.get("node") == ("routed", dev, nh.iface)), None)
                peer_if = next((i for i in m.ifs if port_if is not None and i.domain == port_if.domain
                                and i.device != dev), None) if port_if else None
                if port_if is not None and peer_if is not None:
                    options.append((nh.label(), ("l2", port_if, peer_if.ip.ip, peer_if)))
            elif nh.kind == "vrf":  # leaked route: forward as the source VRF would
                source = dataclasses.replace(rin, meta={**rin.meta, "vrf_name": nh.vrf})
                inner = self._bgp_route(m, source, pkt, depth + 1, m.cp.rib.get((dev, nh.vrf), {}).get(str(r.prefix)))
                if isinstance(inner, str):
                    failed = inner
                else:
                    options.append((nh.label(), ("vrf", inner, None, None)))
            elif nh.kind == "vxlan":
                lvni = m.sim.devices[dev].config_db.get("VRF", {}).get(vrf, {}).get("vni")
                rvrf = next((v for v, f in m.sim.devices[nh.device].config_db.get("VRF", {}).items()
                             if str(f.get("vni")) == str(lvni)), None)
                rin2 = next((i for i in m.ifs if i.device == nh.device and rvrf
                             and (i.meta.get("vrf_name") or "default") == rvrf
                             and i.kind in ("svi", "routed", "loopback") and not i.meta.get("unnumbered")), None)
                if rin2 is not None:
                    options.append((nh.label(), ("vxlan", rin2, None, None)))
        if not options and failed:
            return failed
        if not options:
            return f"{dev}: every next hop of {r.prefix} ({proto}) is unreachable"
        label, (kind, a, b, c) = options[pick(options, pkt)]
        hop = {"device": dev, "action": f"route {dst} via {proto} {r.prefix} next-hop {label} (VRF {vrf})"}
        _ecmp(hop, [o[0] for o in options], label)
        if kind == "vrf":
            return ([hop, *(a[0] if isinstance(a[0], list) else [a[0]])],) + a[1:]
        if kind == "vxlan":
            nxt = self._switch_route(m, a, pkt, depth + 1)
            if isinstance(nxt, str):
                return nxt
            h2 = nxt[0] if isinstance(nxt[0], list) else [nxt[0]]
            return ([hop, {"device": a.device, "action": f"VXLAN decap into VRF {a.meta.get('vrf_name')}"}] + h2,) + nxt[1:]
        return (hop, a, b, None, pkt, c)

    # ---- firewalls --------------------------------------------------------
    def _srx_route(self, m: FabricModel, rin: L3If, pkt: "Pkt", stateful_return: bool,
                   sessions: list[dict[str, Any]]):
        fw: SrxFirewall = self.sim.devices[rin.device]  # type: ignore[assignment]
        system = rin.meta.get("system", ROOT)
        label = fw.system_label(system)
        name = f"{fw.name} {label}" if label else fw.name  # "fw1" or "fw1 logical-system A"
        tag = f"[{label}] " if label else ""
        in_zone = fw.zone_of(rin.unit or "")
        if not in_zone:
            return f"{name}: {rin.unit} is not in a security zone (dropped)"
        ri = rin.meta.get("ri", "default")
        notes: list[str] = []
        connected = [i for i in m.ifs if i.device == fw.name and i.kind == "srx" and i.vrf == rin.vrf]
        sess = None
        work = pkt
        if stateful_return:
            sess = next((x for x in sessions if x["fw"] == fw.name and x.get("system", "") == label
                         and x["nat_src"] == pkt.dst and x["nat_dst"] == pkt.src), None)
            if sess is None:
                return f"{name}: no session for the reply {pkt.src} -> {pkt.dst} (the request took another path)"
            if sess["types"]:
                work = Pkt(sess["orig_dst"], sess["orig_src"], pkt.proto, sess["orig_port"])
                notes.append(f"reverse NAT {pkt.src}->{pkt.dst} becomes {work.src}->{work.dst}")
        else:
            work, dnote = self._dnat(fw, in_zone, rin.unit, pkt, system)
            if dnote:
                notes.append(dnote)
        translated = work is not pkt
        if not translated:
            for i in connected:
                if i.ip.ip == pkt.dst:
                    svc = "ping" if pkt.proto == "icmp" else PORT_SERVICE.get(pkt.port or 0, "any-service")
                    if not fw.zone_allows_host_inbound(in_zone, svc, rin.unit, system):
                        return f"{name}: host-inbound {svc} not allowed in zone {in_zone}"
                    return ({"device": fw.name, "action": f"{tag}local address {i.unit}"}, i, pkt.dst, i, pkt, None)
        dst = work.dst
        r = m.lpm(dst, connected, fw.static_routes(ri, system))
        if r is None:
            return f"{name}: no route to {dst} in routing-instance {ri}"
        ecmp_labels: list[str] = []
        if r[0] == "connected":
            out, next_ip = r[1], dst
        else:
            _, net, nhs = r
            options = []
            for nh_raw in nhs:
                try:
                    ip = ipaddress.ip_address(nh_raw)
                except ValueError:
                    continue
                outs = [i for i in connected if ip in i.ip.network]
                if outs:
                    options.append((nh_raw, outs[0], ip, bool(m.in_domain(outs[0].domain, ip))))
            alive = [o for o in options if o[3]] or options
            if not alive:
                return f"{name}: next-hop {nhs[0]} unresolved in routing-instance {ri}"
            _, out, next_ip, _ = alive[pick(alive, work)]
            ecmp_labels = [o[0] for o in alive] if len(alive) > 1 else []
        out_zone = fw.zone_of(out.unit or "")
        if not out_zone:
            return f"{name}: egress {out.unit} is not in a security zone (dropped)"
        if stateful_return:
            hop = {"device": fw.name, "action": f"{tag}{in_zone} -> {out_zone}: existing session (stateful return)"
                   + (f"; {notes[0]}" if notes else "")}
            _ecmp(hop, ecmp_labels, None)
            return (hop, out, next_ip, None, work, None)
        verdict = None
        for pol in fw.policies(in_zone, out_zone, system):
            if not any(work.src in n for a in pol["source"] for n in fw.resolve_address(a, in_zone, system=system)):
                continue
            if not any(dst in n for a in pol["destination"] for n in fw.resolve_address(a, out_zone, system=system)):
                continue
            if not any(fw.application_matches(a, work.proto, work.port, system) for a in pol["application"]):
                continue
            verdict = pol
            break
        if verdict is None:
            return f"{name}: no policy matched {in_zone} -> {out_zone} (default deny)" + \
                (f" [after {notes[0]}]" if notes else "")
        if verdict["action"] != "permit":
            return f"{name}: policy {verdict['name']} ({in_zone} -> {out_zone}) {verdict['action']}"
        final, snote = self._snat(fw, in_zone, out_zone, out, work, system)
        if snote:
            notes.append(snote)
        # Every permitted flow has a session; "types" lists its translations, if any.
        sessions.append({"fw": fw.name, "orig_src": pkt.src, "orig_dst": pkt.dst, "orig_port": pkt.port,
                         "nat_src": final.src, "nat_dst": final.dst, "nat_port": final.port, "types": notes,
                         **({"system": label} if label else {})})
        hop = {"device": fw.name,
               "action": f"{tag}policy {verdict['name']} ({in_zone} -> {out_zone}) permit, egress {out.unit}"
               + "".join(f"; {n}" for n in notes)}
        _ecmp(hop, ecmp_labels, None)
        return (hop, out, next_ip, None, final, None)

    @staticmethod
    def _rule_from(r: dict[str, Any], zone: str, unit: str | None) -> bool:
        return zone in r["from_zone"] or (unit is not None and unit in r["from_interface"])

    def _dnat(self, fw: SrxFirewall, zone: str, unit: str | None, pkt: "Pkt",
              system: tuple[str, str] = ROOT) -> tuple["Pkt", str | None]:
        for r in fw.nat_rules("static", system=system):
            if self._rule_from(r, zone, unit) and r["action"] == "prefix" and r["prefix"]:
                net = ipaddress.ip_network(r["dst"][0], strict=False)
                if pkt.dst in net:
                    to = ipaddress.ip_network(r["prefix"], strict=False)
                    new = to.network_address + (int(pkt.dst) - int(net.network_address))
                    return Pkt(pkt.src, new, pkt.proto, pkt.port), f"static NAT {r['name']}: dst {pkt.dst} -> {new}"
        for r in fw.nat_rules("destination", system=system):
            if not self._rule_from(r, zone, unit) or r["action"] in ("off",):
                if self._rule_from(r, zone, unit) and r["action"] == "off" and \
                        any(pkt.dst in ipaddress.ip_network(d, strict=False) for d in r["dst"]):
                    return pkt, None
                continue
            if any(pkt.dst in ipaddress.ip_network(d, strict=False) for d in r["dst"]) and \
                    (r["dst_port"] is None or (pkt.port is not None and str(pkt.port) == r["dst_port"])):
                pool = fw.nat_pools("destination", system=system).get(r["pool"] or "")
                if not pool or not pool["addresses"]:
                    continue
                new_port = pool["port"] or pkt.port
                new = Pkt(pkt.src, pool["addresses"][0], pkt.proto, new_port)
                port_note = f":{pkt.port}->{new_port}" if new_port != pkt.port else ""
                return new, f"destination NAT {r['name']}: dst {pkt.dst} -> {new.dst}{port_note}"
        return pkt, None

    def _snat(self, fw: SrxFirewall, in_zone: str, out_zone: str, out: L3If, pkt: "Pkt",
              system: tuple[str, str] = ROOT) -> tuple["Pkt", str | None]:
        # reverse static NAT for traffic leaving towards the rule's zone
        for r in fw.nat_rules("static", system=system):
            if out_zone in r["from_zone"] and r["action"] == "prefix" and r["prefix"]:
                inner = ipaddress.ip_network(r["prefix"], strict=False)
                if pkt.src in inner:
                    outer = ipaddress.ip_network(r["dst"][0], strict=False)
                    new = outer.network_address + (int(pkt.src) - int(inner.network_address))
                    return Pkt(new, pkt.dst, pkt.proto, pkt.port), f"static NAT {r['name']}: src {pkt.src} -> {new}"
        for r in fw.nat_rules("source", system=system):
            if not (in_zone in r["from_zone"] and out_zone in r["to_zone"]):
                continue
            if not any(pkt.src in ipaddress.ip_network(a, strict=False) for a in r["src"]):
                continue
            if not any(pkt.dst in ipaddress.ip_network(a, strict=False) for a in r["dst"]):
                continue
            if r["action"] == "off":
                return pkt, None
            if r["action"] == "interface":
                return Pkt(out.ip.ip, pkt.dst, pkt.proto, pkt.port), \
                    f"source NAT {r['name']}: src {pkt.src} -> {out.ip.ip} (interface)"
            pool = fw.nat_pools("source", system=system).get(r["pool"] or "")
            if pool and pool["addresses"]:
                addr = pool["addresses"][pick(pool["addresses"], pkt)]
                return Pkt(addr, pkt.dst, pkt.proto, pkt.port), \
                    f"source NAT {r['name']}: src {pkt.src} -> {addr} (pool {r['pool']})"
        return pkt, None


@dataclass(frozen=True)
class Pkt:
    src: Any
    dst: Any
    proto: str
    port: int | None


def pick(options: list, pkt: Pkt) -> int:
    """Deterministic per-flow hash (5-tuple style) used for ECMP and NAT pools."""
    if len(options) <= 1:
        return 0
    return zlib.crc32(f"{pkt.src}|{pkt.dst}|{pkt.proto}|{pkt.port}".encode()) % len(options)


def _ecmp(hop: dict[str, Any], labels: list[str], chosen: str | None) -> None:
    if len(labels) > 1:
        hop["ecmp"] = labels
        if chosen is not None:
            hop["chosen"] = chosen
        hop["action"] += f" [ECMP {len(labels)} paths, flow hashed to {chosen or 'one'}]"


def _acl_rule_matches(r: dict[str, Any], src: Any, dst: Any, proto: str, port: int | None) -> bool:
    for fld, ip in (("SRC_IP", src), ("DST_IP", dst)):
        if fld in r and ip not in ipaddress.ip_network(r[fld], strict=False):
            return False
    if "IP_PROTOCOL" in r and int(r["IP_PROTOCOL"]) != PROTO_NUM.get(proto, -1):
        return False
    if "L4_DST_PORT" in r and (port is None or int(r["L4_DST_PORT"]) != int(port)):
        return False
    if "L4_DST_PORT_RANGE" in r:
        lo, _, hi = str(r["L4_DST_PORT_RANGE"]).partition("-")
        return port is not None and int(lo) <= int(port) <= int(hi)
    return True


def _is_ip(s: Any) -> bool:
    try:
        ipaddress.ip_address(str(s))
        return True
    except ValueError:
        return False
