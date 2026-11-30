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
* **SONiC ACLs**: ingress L3 ACL tables bound to the port where a packet
  enters the switch, evaluated by rule PRIORITY (no match = forward).
* No NAT, no ECMP/failover modelling, no MAC learning/flooding.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .devices.gpu import EndpointDevice
from .devices.sonic import SonicSwitch, VLAN_RE
from .devices.srx import SrxFirewall
from .qos import ROCE_DSCP, ROCE_UDP_PORT, Checks, check_host_nic, check_switch_hop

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
        if not vrf or vrf == "default":
            return ("vrf", "default")
        vni = sw.config_db.get("VRF", {}).get(vrf, {}).get("vni")
        if vni not in (None, "", "0", 0):
            return ("l3vni", str(vni))
        return ("vrf", sw.name, vrf)

    def _build(self) -> None:
        sim = self.sim
        self.lag = sim.lag()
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
                self.tag_map[(sw.name, p)] = m
            # VXLAN: VLANs mapped to the same VNI share a broadcast domain
            if db.get("VXLAN_TUNNEL"):
                for f in db.get("VXLAN_TUNNEL_MAP", {}).values():
                    vm = VLAN_RE.match(str(f.get("vlan", "")))
                    if vm:
                        self.uf.union(("vlan", sw.name, int(vm.group(1))), ("vni", str(f.get("vni"))))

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
            for table, kind in (("VLAN_INTERFACE", "svi"), ("INTERFACE", "routed"), ("LOOPBACK_INTERFACE", "loopback"),
                                ("PORTCHANNEL_INTERFACE", "routed")):
                entries = db.get(table, {})
                for key in entries:
                    parts = key.split("|")
                    if len(parts) != 2:
                        continue
                    name, prefix = parts
                    vrf = entries.get(name, {}).get("vrf_name")
                    if kind == "svi":
                        vm = VLAN_RE.match(name)
                        if not vm:
                            continue
                        node = ("vlan", sw.name, int(vm.group(1)))
                    elif kind == "routed":
                        node = ("routed", sw.name, name)
                    else:
                        node = ("loopback", sw.name, name)
                    self.ifs.append(L3If(
                        id=f"{sw.name}:{name}", device=sw.name, kind=kind, ip=ipaddress.ip_interface(prefix),
                        domain=self.uf.find(node), vrf=self.vrf_group(sw, vrf),
                        meta={"vrf_name": vrf or "default", "node": node},
                    ))

        # SRX units
        for fw in (d for d in sim.devices.values() if isinstance(d, SrxFirewall)):
            for u in fw.units():
                if u["tagged"] and u["vlan"] is None:
                    continue
                tag = u["vlan"] if u["tagged"] else None
                node, entry = self._attach(fw.name, u["phys"], tag)
                for a in u["addresses"]:
                    self.ifs.append(L3If(
                        id=f"{fw.name}:{u['name']}", device=fw.name, kind="srx", ip=a,
                        domain=self.uf.find(node), vrf=fw.routing_instance_of(u["name"]), entry_port=entry,
                        unit=u["name"], meta={"node": node},
                    ))

        # host NICs
        for ep in (d for d in sim.devices.values() if isinstance(d, EndpointDevice)):
            for l3 in ep.l3_interfaces():
                phys = l3["nic"]
                if l3.get("members"):  # bond: traffic leaves through a forwarding member
                    node, entry = ("isolated", ep.name, l3["nic"], l3["vlan"]), None
                    phys = l3["members"][0]
                    for mem in l3["members"]:
                        if self.lag.forwarding(ep.name, mem):
                            n2, e2 = self._attach(ep.name, mem, l3["vlan"])
                            if n2[0] != "isolated":
                                node, entry, phys = n2, e2, mem
                                break
                else:
                    node, entry = self._attach(ep.name, l3["nic"], l3["vlan"])
                nic_id = f"{ep.name}:{l3['nic']}" + (f".{l3['vlan']}" if l3["vlan"] else "")
                self.ifs.append(L3If(
                    id=nic_id, device=ep.name, kind="endpoint", ip=l3["ip"], domain=self.uf.find(node),
                    entry_port=entry, gateway=l3["gateway"],
                    meta={"nic": l3["nic"], "vlan": l3["vlan"], "node": node, "phys_nic": phys},
                ))
        self._build_adjacency()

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
        by_vni: dict[str, list[Any]] = {}
        for sw in self._switches():
            if sw.config_db.get("VXLAN_TUNNEL"):
                for f in sw.config_db.get("VXLAN_TUNNEL_MAP", {}).values():
                    vm = VLAN_RE.match(str(f.get("vlan", "")))
                    if vm:
                        by_vni.setdefault(str(f.get("vni")), []).append(("vlan", sw.name, int(vm.group(1))))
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
    def in_domain(self, domain: Any, ip: Any, exclude: L3If | None = None) -> list[L3If]:
        return [i for i in self.ifs if i.domain == domain and i.ip.ip == ip and i is not exclude]

    def resolve(self, spec: str, want_endpoint: bool = True) -> L3If:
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
        return cands[0]

    def acl_verdict(self, entry: tuple[str, str], src: Any, dst: Any, proto: str, port: int | None) -> tuple[bool, str | None]:
        sw = self.sim.devices[entry[0]]
        db = sw.config_db
        pc = self.lag.group_of(*entry) if self.lag.forwarding(*entry) else None
        for tname, t in db.get("ACL_TABLE", {}).items():
            bound = _ports_list(t.get("ports"))
            if entry[1] not in bound and (pc is None or pc not in bound):
                continue
            if str(t.get("stage", "ingress")).lower() != "ingress" or t.get("type", "L3") not in ("L3", "L3V6"):
                continue
            rules = []
            for key, r in db.get("ACL_RULE", {}).items():
                tbl, _, rname = key.partition("|")
                if tbl == tname:
                    rules.append((int(r.get("PRIORITY", 0)), rname, r))
            for _, rname, r in sorted(rules, key=lambda x: -x[0]):
                if "SRC_IP" in r and src not in ipaddress.ip_network(r["SRC_IP"], strict=False):
                    continue
                if "DST_IP" in r and dst not in ipaddress.ip_network(r["DST_IP"], strict=False):
                    continue
                if "IP_PROTOCOL" in r and int(r["IP_PROTOCOL"]) != PROTO_NUM.get(proto, -1):
                    continue
                if "L4_DST_PORT" in r and (port is None or int(r["L4_DST_PORT"]) != int(port)):
                    continue
                action = r.get("PACKET_ACTION", "FORWARD")
                if action == "DROP":
                    return False, f"{sw.name} ACL {tname}|{rname} DROP on {entry[1]}"
                return True, f"{sw.name} ACL {tname}|{rname} {action}"
        return True, None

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
        m = model or self.model()
        protocol = (protocol or "icmp").lower()
        port = int(port) if port not in (None, "") else None
        # RoCEv2 is UDP/4791 for firewalls and ACLs, plus lossless-path checks.
        l4, l4port = ("udp", ROCE_UDP_PORT) if protocol == "roce" else (protocol, port)
        try:
            s = m.resolve(src)
            d_ip = m.resolve(dst).ip.ip if not _is_ip(dst) else ipaddress.ip_address(dst)
        except LookupError as e:
            return {"reachable": False, "reason": str(e), "forward": [], "return": [], "path": []}
        segs: list[dict[str, Any]] = []
        ok, fwd, reason, target = self._walk(m, s, d_ip, l4, l4port, stateful_return=False, segments=segs)
        result: dict[str, Any] = {
            "source": s.describe(), "destination": str(d_ip), "protocol": protocol, "port": l4port,
            "reachable": ok, "forward": fwd, "return": [], "reason": reason, "path": segs,
        }
        if ok and target is not None and target.kind == "endpoint":
            rok, back, rreason, _ = self._walk(m, target, s.ip.ip, l4, None, stateful_return=True)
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
    def _walk(self, m: FabricModel, src_if: L3If, dst: Any, proto: str, port: int | None,
              stateful_return: bool, segments: list | None = None
              ) -> tuple[bool, list[dict[str, Any]], str | None, L3If | None]:
        hops: list[dict[str, Any]] = []
        segments = segments if segments is not None else []
        src_ip = src_if.ip.ip
        out_if = src_if
        if dst in src_if.ip.network:
            next_ip = dst
        elif src_if.kind == "endpoint":
            if src_if.gateway is None:
                return False, hops, f"{src_if.id}: no route to {dst} (no default gateway)", None
            next_ip = src_if.gateway
        else:
            return False, hops, "unsupported source", None

        for _ in range(16):
            cands = m.in_domain(out_if.domain, next_ip, exclude=out_if)
            if not cands:
                return False, hops, f"{out_if.id}: {next_ip} not reachable at L2 (ARP failed)", None
            if out_if.entry_port:
                allowed, why = m.acl_verdict(out_if.entry_port, src_ip, dst, proto, port)
                if why:
                    hops.append({"device": out_if.entry_port[0], "action": why})
                if not allowed:
                    return False, hops, why, None
            here = out_if.entry_port[0] if out_if.entry_port else out_if.device
            cands.sort(key=lambda c: (c.meta.get("node") or (None, None))[1] != here)
            target = cands[0]
            hops.append({"device": target.device, "action": f"L2 {out_if.id} -> {target.id}"})
            segments.append({"from": out_if.id, "to": target.id, "kind": target.kind,
                             "hops": m.l2_path(out_if, target)})

            if target.ip.ip == dst:
                if target.kind == "srx":
                    fw: SrxFirewall = self.sim.devices[target.device]  # type: ignore[assignment]
                    zone = fw.zone_of(target.unit or "")
                    svc = "ping" if proto == "icmp" else PORT_SERVICE.get(port or 0, "any-service")
                    if not zone or not fw.zone_allows_host_inbound(zone, svc, target.unit):
                        return False, hops, f"{fw.name}: host-inbound {svc} not allowed on {target.unit}", None
                hops.append({"device": target.device, "action": f"delivered to {target.id}"})
                return True, hops, None, target

            if target.kind == "endpoint":
                return False, hops, f"{target.id} is a host, not a router", None

            if target.kind in ("svi", "routed", "loopback"):
                res = self._switch_route(m, target, dst)
            else:
                res = self._srx_route(m, target, src_ip, dst, proto, port, stateful_return)
            if isinstance(res, str):
                return False, hops, res, None
            hop, out_if, next_ip, local = res
            hops.append(hop)
            if local is not None:
                hops.append({"device": local.device, "action": f"delivered to {local.id}"})
                return True, hops, None, local
        return False, hops, "TTL exceeded (routing loop?)", None

    def _switch_route(self, m: FabricModel, rin: L3If, dst: Any):
        group = rin.vrf
        connected = [i for i in m.ifs if i.kind in ("svi", "routed", "loopback") and i.vrf == group]
        for i in connected:
            if i.ip.ip == dst:
                return ({"device": i.device, "action": f"local address in VRF {i.meta['vrf_name']}"}, i, dst, i)
        static = []
        for sw in m._switches():
            for key, f in sw.config_db.get("STATIC_ROUTE", {}).items():
                vrf, _, prefix = key.partition("|")
                if m.vrf_group(sw, vrf) == group:
                    nhs = [n for n in str(f.get("nexthop", "")).split(",") if n]
                    static.append((ipaddress.ip_network(prefix), nhs))
        r = m.lpm(dst, connected, static)
        vrf_name = rin.meta.get("vrf_name")
        if r is None:
            return f"{rin.device}: no route to {dst} in VRF {vrf_name}"
        if r[0] == "connected":
            outs = [i for i in connected if dst in i.ip.network]
            outs.sort(key=lambda i: (not m.in_domain(i.domain, dst), i.device != rin.device))
            out = outs[0]
            return ({"device": rin.device, "action": f"route {dst} via connected {out.id} (VRF {vrf_name})"},
                    out, dst, None)
        _, net, nhs = r
        nh = ipaddress.ip_address(nhs[0])
        outs = [i for i in connected if nh in i.ip.network]
        if not outs:
            return f"{rin.device}: static route {net} next-hop {nh} unresolved in VRF {vrf_name}"
        outs.sort(key=lambda i: (not m.in_domain(i.domain, nh), i.device != rin.device))
        return ({"device": rin.device, "action": f"route {dst} via static {net} next-hop {nh} (VRF {vrf_name})"},
                outs[0], nh, None)

    def _srx_route(self, m: FabricModel, rin: L3If, src: Any, dst: Any, proto: str, port: int | None,
                   stateful_return: bool):
        fw: SrxFirewall = self.sim.devices[rin.device]  # type: ignore[assignment]
        in_zone = fw.zone_of(rin.unit or "")
        if not in_zone:
            return f"{fw.name}: {rin.unit} is not in a security zone (dropped)"
        ri = rin.vrf
        connected = [i for i in m.ifs if i.device == fw.name and i.kind == "srx" and i.vrf == ri]
        for i in connected:
            if i.ip.ip == dst:
                svc = "ping" if proto == "icmp" else PORT_SERVICE.get(port or 0, "any-service")
                if not fw.zone_allows_host_inbound(in_zone, svc, rin.unit):
                    return f"{fw.name}: host-inbound {svc} not allowed in zone {in_zone}"
                return ({"device": fw.name, "action": f"local address {i.unit}"}, i, dst, i)
        r = m.lpm(dst, connected, fw.static_routes(ri))
        if r is None:
            return f"{fw.name}: no route to {dst} in routing-instance {ri}"
        if r[0] == "connected":
            out, next_ip = r[1], dst
        else:
            _, net, nhs = r
            nh_raw = nhs[0]
            try:
                next_ip = ipaddress.ip_address(nh_raw)
            except ValueError:
                return f"{fw.name}: interface next-hop {nh_raw} not supported by simulator"
            outs = [i for i in connected if next_ip in i.ip.network]
            if not outs:
                return f"{fw.name}: next-hop {next_ip} unresolved in routing-instance {ri}"
            out = outs[0]
        out_zone = fw.zone_of(out.unit or "")
        if not out_zone:
            return f"{fw.name}: egress {out.unit} is not in a security zone (dropped)"
        if stateful_return:
            return ({"device": fw.name, "action": f"{in_zone} -> {out_zone}: existing session (stateful return)"},
                    out, next_ip, None)
        for pol in fw.policies(in_zone, out_zone):
            if not any(src in n for a in pol["source"] for n in fw.resolve_address(a, in_zone)):
                continue
            if not any(dst in n for a in pol["destination"] for n in fw.resolve_address(a, out_zone)):
                continue
            if not any(fw.application_matches(a, proto, port) for a in pol["application"]):
                continue
            if pol["action"] != "permit":
                return f"{fw.name}: policy {pol['name']} ({in_zone} -> {out_zone}) {pol['action']}"
            return ({"device": fw.name, "action": f"policy {pol['name']} ({in_zone} -> {out_zone}) permit, "
                                                   f"egress {out.unit}"}, out, next_ip, None)
        return f"{fw.name}: no policy matched {in_zone} -> {out_zone} (default deny)"


def _is_ip(s: Any) -> bool:
    try:
        ipaddress.ip_address(str(s))
        return True
    except ValueError:
        return False
