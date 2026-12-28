"""Simulated Juniper SRX firewall exposing the Junos REST API.

Logical systems (``logical-systems``) and tenant systems (``tenants``) each have
their own zones, policies, address books, applications, routing instances and
NAT; operational RPCs take ``logical-system=<name|all>`` or ``tenant=<name|all>``.

Mirrors the Junos REST API (normally on port 3000)::

    GET|POST /rpc/<rpc-name>[@attr=value...][?param=value...]

Supported RPCs:

* ``get-software-information``, ``get-interface-information``,
  ``get-zones-information``, ``get-firewall-policies``,
  ``get-route-information``, ``get-lldp-neighbors-information``,
  ``get-commit-information``
* ``get-configuration`` (``database=candidate|committed``,
  ``format=json|set|text``, ``compare=rollback`` + ``rollback=N``)
* ``lock-configuration`` / ``unlock-configuration``
* ``load-configuration`` (``action=merge|replace|override|set``,
  ``format=set|json``, ``rollback=N``) - body is the configuration
* ``commit-configuration`` (``check`` for commit check, ``log``)

The candidate/committed split, commit validation and rollback history work
like a real device, so automation can be developed against them.
"""

from __future__ import annotations

import copy
import ipaddress
import json
import time
from typing import Any
from urllib.parse import parse_qsl, unquote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from ..common import make_basic_auth
from . import junos_config as jc
from .base import Device

PREDEFINED_APPS: dict[str, list[tuple[str, int | None]]] = {
    "junos-ssh": [("tcp", 22)],
    "junos-http": [("tcp", 80)],
    "junos-https": [("tcp", 443)],
    "junos-dns-udp": [("udp", 53)],
    "junos-dns-tcp": [("tcp", 53)],
    "junos-ntp": [("udp", 123)],
    "junos-icmp-all": [("icmp", None)],
    "junos-icmp-ping": [("icmp", None)],
    "junos-ping": [("icmp", None)],
    "junos-nfs": [("tcp", 2049), ("udp", 2049)],
    "junos-bgp": [("tcp", 179)],
}

PHYS_PREFIXES = ("ge-", "xe-", "et-", "mge-")
LT_IFNAME = "lt-0/0/0"  # logical tunnel: connects systems on one SRX (peer-unit pairs)

# A "system" is the root, a logical system or a tenant system: (kind, name).
ROOT: tuple[str, str] = ("root", "")
SYSTEM_KEYS = {"lsys": "logical-systems", "tsys": "tenants"}
SYSTEM_WORDS = {"lsys": "logical-system", "tsys": "tenant"}
# Security-profile resources whose "maximum" commit check enforces, and how to count them.
PROFILE_LIMITS = ("policy", "zone", "nat-source-rule", "nat-destination-rule", "nat-static-rule")


def jx(v: Any) -> list[dict[str, Any]]:
    """Convert a plain structure into Junos JSON style ([{"data": ...}])."""
    if isinstance(v, dict):
        return [{k: jx(x) for k, x in v.items()}]
    if isinstance(v, list):
        return [jx(i)[0] for i in v]
    return [{"data": "" if v is None else str(v)}]


class JunosRpcError(Exception):
    def __init__(self, message: str, status: int = 400, path: str | None = None):
        super().__init__(message)
        self.message, self.status, self.path = message, status, path

    def response(self) -> JSONResponse:
        err = {"error-type": "protocol", "error-severity": "error", "error-message": self.message}
        if self.path:
            err["error-path"] = self.path
        return JSONResponse({"rpc-error": [err]}, status_code=self.status)


class SrxFirewall(Device):
    type = "srx"
    default_username = "root"
    default_password = "Juniper123"

    # ---- state ---------------------------------------------------------
    def reset(self) -> None:
        self.model = self.spec.get("model", "SRX4600")
        self.version = self.spec.get("version", "23.4R1.10")
        from ..catalog import SRX_MODELS
        self.phys_interfaces = list(self.spec.get("interfaces") or SRX_MODELS.get(self.model, SRX_MODELS["SRX4600"]))
        base: jc.Tree = {}
        jc.set_path(base, ["system", "host-name", self.spec.get("hostname", self.name)])
        jc.set_path(base, ["system", "services", "rest", "http", "port", "3000"])
        if self.spec.get("initial_config"):
            jc.apply_set_commands(base, self.spec["initial_config"])
        self.committed: jc.Tree = base
        self.candidate: jc.Tree = copy.deepcopy(base)
        self.history: list[dict[str, Any]] = [
            {"config": copy.deepcopy(base), "user": "root", "time": time.time(), "log": "factory"}
        ]
        self.lock_owner: str | None = None

    def export_state(self) -> dict[str, Any]:
        return {"committed": copy.deepcopy(self.committed), "candidate": copy.deepcopy(self.candidate)}

    def import_state(self, state: dict[str, Any]) -> None:
        self.committed = copy.deepcopy(state.get("committed", self.committed))
        self.candidate = copy.deepcopy(state.get("candidate", self.committed))

    def interfaces(self) -> list[str]:
        return list(self.phys_interfaces)

    def port_admin_up(self, port: str) -> bool:
        return not jc.has(self.committed, "interfaces", port, "disable")

    def summary(self) -> dict[str, Any]:
        s = super().summary()
        s.update(model=self.model, version=self.version,
                 uncommitted_changes=not jc.same(self.candidate, self.committed), locked_by=self.lock_owner)
        return s

    def system_description(self) -> str:
        return f"Juniper Networks, Inc. {self.model.lower()} internet router, kernel JUNOS {self.version}"

    # ---- logical systems / tenant systems ------------------------------
    def systems(self, cfg: jc.Tree | None = None) -> list[tuple[str, str]]:
        cfg = self.committed if cfg is None else cfg
        return [ROOT] + [(kind, name) for kind, key in SYSTEM_KEYS.items() for name in jc.node(cfg, key)]

    @staticmethod
    def system_tree(system: tuple[str, str], cfg: jc.Tree) -> jc.Tree:
        return cfg if system == ROOT else jc.node(cfg, SYSTEM_KEYS[system[0]], system[1])

    @staticmethod
    def system_label(system: tuple[str, str]) -> str:
        """'' for the root, else 'logical-system X' / 'tenant X' (as in Junos show commands)."""
        return "" if system == ROOT else f"{SYSTEM_WORDS[system[0]]} {system[1]}"

    @staticmethod
    def system_path(system: tuple[str, str]) -> str:
        """Config path prefix for commit-check messages: '' or 'logical-systems X '."""
        return "" if system == ROOT else f"{SYSTEM_KEYS[system[0]]} {system[1]} "

    def _tenant_units(self, cfg: jc.Tree) -> dict[str, tuple[str, str]]:
        """Root-level units handed to a tenant system through its routing-instance."""
        out: dict[str, tuple[str, str]] = {}
        for t, tcfg in jc.node(cfg, "tenants").items():
            for ricfg in jc.node(tcfg, "routing-instances").values():
                for ifu in jc.node(ricfg, "interface"):
                    out.setdefault(ifu, ("tsys", t))
        return out

    # ---- vendor-neutral accessors used by the fabric engine ------------
    def units(self, cfg: jc.Tree | None = None) -> list[dict[str, Any]]:
        """Logical units of every system. Physical properties (vlan-tagging) live at the root."""
        cfg = self.committed if cfg is None else cfg
        assigned = self._tenant_units(cfg)
        out = []
        for system in self.systems(cfg):
            for ifname, ifcfg in jc.node(self.system_tree(system, cfg), "interfaces").items():
                root_if = jc.node(cfg, "interfaces", ifname)
                tagged = any(k in c for c in (ifcfg, root_if) for k in ("vlan-tagging", "flexible-vlan-tagging"))
                for unit, ucfg in jc.node(ifcfg, "unit").items():
                    name = f"{ifname}.{unit}"
                    vlan = jc.value(ucfg, "vlan-id")
                    peer = jc.value(ucfg, "peer-unit")
                    addrs = []
                    for a in jc.values(ucfg, "family", "inet", "address"):
                        try:
                            addrs.append(ipaddress.ip_interface(a))
                        except ValueError:
                            pass
                    out.append({
                        "name": name,
                        "phys": ifname,
                        "unit": unit,
                        "tagged": tagged,
                        "vlan": int(vlan) if vlan and vlan.isdigit() else None,
                        "addresses": addrs,
                        "system": assigned.get(name, system) if system == ROOT else system,
                        "peer": f"{ifname}.{peer}" if ifname == LT_IFNAME and peer else None,
                    })
        return out

    def system_of(self, unit: str, cfg: jc.Tree | None = None) -> tuple[str, str]:
        """The system that owns a unit (cheap: no address parsing, called per packet hop)."""
        cfg = self.committed if cfg is None else cfg
        ifname, _, u = unit.rpartition(".")
        for system in self.systems(cfg):  # same precedence as units()
            if jc.has(self.system_tree(system, cfg), "interfaces", ifname, "unit", u):
                return self._tenant_units(cfg).get(unit, ROOT) if system == ROOT else system
        return ROOT

    def zone_of(self, unit: str, cfg: jc.Tree | None = None) -> str | None:
        cfg = self.committed if cfg is None else cfg
        tree = self.system_tree(self.system_of(unit, cfg), cfg)
        for z, zcfg in jc.node(tree, "security", "zones", "security-zone").items():
            if unit in jc.node(zcfg, "interfaces"):
                return z
        return None

    def zone_allows_host_inbound(self, zone: str, service: str, unit: str | None = None,
                                 system: tuple[str, str] = ROOT) -> bool:
        """Interface-level host-inbound-traffic overrides the zone-level setting."""
        z = jc.node(self.system_tree(system, self.committed), "security", "zones", "security-zone", zone)
        svcs = jc.node(z, "host-inbound-traffic", "system-services")
        if unit and jc.has(z, "interfaces", unit, "host-inbound-traffic"):
            svcs = jc.node(z, "interfaces", unit, "host-inbound-traffic", "system-services")
        return "all" in svcs or service in svcs

    def routing_instance_of(self, unit: str, cfg: jc.Tree | None = None) -> str:
        """Routing instance of a unit, within the unit's own system."""
        cfg = self.committed if cfg is None else cfg
        tree = self.system_tree(self.system_of(unit, cfg), cfg)
        for ri, ricfg in jc.node(tree, "routing-instances").items():
            if unit in jc.node(ricfg, "interface"):
                return ri
        return "default"

    def static_routes(self, ri: str, system: tuple[str, str] = ROOT
                      ) -> list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, list[str]]]:
        tree = self.system_tree(system, self.committed)
        base = jc.node(tree, "routing-options") if ri == "default" else \
            jc.node(tree, "routing-instances", ri, "routing-options")
        out = []
        for prefix, rcfg in jc.node(base, "static", "route").items():
            try:
                out.append((ipaddress.ip_network(prefix, strict=False), jc.values(rcfg, "next-hop")))
            except ValueError:
                pass
        return out

    def policies(self, from_zone: str, to_zone: str, system: tuple[str, str] = ROOT) -> list[dict[str, Any]]:
        tree = self.system_tree(system, self.committed)
        pols = jc.node(tree, "security", "policies", "from-zone", from_zone, "to-zone", to_zone, "policy")
        out = []
        for name, p in pols.items():
            then = jc.node(p, "then")
            action = "permit" if "permit" in then else "reject" if "reject" in then else "deny"
            out.append({
                "name": name,
                "source": jc.values(p, "match", "source-address") or ["any"],
                "destination": jc.values(p, "match", "destination-address") or ["any"],
                "application": jc.values(p, "match", "application") or ["any"],
                "action": action,
            })
        return out

    def resolve_address(self, name: str, zone: str | None, depth: int = 0,
                        system: tuple[str, str] = ROOT) -> list[Any]:
        """Address-book name -> list of networks (handles address-sets)."""
        if name in ("any", "any-ipv4", "any-ipv6"):
            return [ipaddress.ip_network("0.0.0.0/0")] if name != "any-ipv6" else [ipaddress.ip_network("::/0")]
        if depth > 8:
            return []
        tree = self.system_tree(system, self.committed)
        books = [jc.node(tree, "security", "address-book", "global")]
        for bname, b in jc.node(tree, "security", "address-book").items():
            if bname != "global":
                books.append(b)
        if zone:
            books.append(jc.node(tree, "security", "zones", "security-zone", zone, "address-book"))
        nets: list[Any] = []
        for b in books:
            if name in jc.node(b, "address"):
                for v in jc.values(b, "address", name):
                    try:
                        nets.append(ipaddress.ip_network(v, strict=False))
                    except ValueError:
                        pass
            if name in jc.node(b, "address-set"):
                for member in jc.values(b, "address-set", name, "address"):
                    nets.extend(self.resolve_address(member, zone, depth + 1, system))
                for member in jc.values(b, "address-set", name, "address-set"):
                    nets.extend(self.resolve_address(member, zone, depth + 1, system))
        return nets

    def application_matches(self, app: str, proto: str, port: int | None, system: tuple[str, str] = ROOT) -> bool:
        if app == "any":
            return True
        defs = PREDEFINED_APPS.get(app)
        if defs is None:
            tree = self.system_tree(system, self.committed)
            a = jc.node(tree, "applications", "application", app)
            if not a:
                aset = jc.values(tree, "applications", "application-set", app, "application")
                return any(self.application_matches(x, proto, port, system) for x in aset)
            p = jc.value(a, "protocol")
            dp = jc.value(a, "destination-port")
            defs = [(p or "any", int(dp) if dp and dp.isdigit() else None)]
        for p, dp in defs:
            if p not in ("any", proto):
                continue
            if dp is None or port is None or dp == port:
                return True
        return False

    # ---- commit validation ---------------------------------------------
    # ---- NAT ---------------------------------------------------------------
    @staticmethod
    def _addr_range(start: str, end: str | None) -> list[Any]:
        """Pool/proxy-arp address: a prefix, or 'A to B' range -> list of host addresses (capped)."""
        net = ipaddress.ip_network(start, strict=False)
        if end:
            a = int(net.network_address)
            b = int(ipaddress.ip_network(end, strict=False).network_address)
            return [ipaddress.ip_address(x) for x in range(a, min(b, a + 1023) + 1)]
        if net.num_addresses == 1:
            return [net.network_address]
        return list(net.hosts())[:1024] or [net.network_address]

    def nat_pools(self, kind: str, cfg: jc.Tree | None = None,
                  system: tuple[str, str] = ROOT) -> dict[str, dict[str, Any]]:
        cfg = self.system_tree(system, self.committed if cfg is None else cfg)
        pools = {}
        for name, pcfg in jc.node(cfg, "security", "nat", kind, "pool").items():
            addrs: list[Any] = []
            for a, acfg in jc.node(pcfg, "address").items():
                try:
                    addrs += self._addr_range(a, jc.value(acfg, "to"))
                except ValueError:
                    pass
            port = jc.value(pcfg, "address", next(iter(jc.node(pcfg, "address")), ""), "port") \
                if jc.node(pcfg, "address") else None
            pools[name] = {"addresses": addrs, "port": int(port) if port and port.isdigit() else None}
        return pools

    def nat_rules(self, kind: str, cfg: jc.Tree | None = None,
                  system: tuple[str, str] = ROOT) -> list[dict[str, Any]]:
        """Ordered NAT rules of one kind (source|destination|static) with their rule-set context."""
        cfg = self.system_tree(system, self.committed if cfg is None else cfg)
        out = []
        for rs, rscfg in jc.node(cfg, "security", "nat", kind, "rule-set").items():
            ctx = {"from_zone": jc.values(rscfg, "from", "zone"), "to_zone": jc.values(rscfg, "to", "zone"),
                   "from_interface": jc.values(rscfg, "from", "interface")}
            for rname, r in jc.node(rscfg, "rule").items():
                m = jc.node(r, "match")
                then = jc.node(r, "then")
                rule = {"rule_set": rs, "name": rname, **ctx,
                        "src": jc.values(m, "source-address") or ["0.0.0.0/0"],
                        "dst": jc.values(m, "destination-address") or ["0.0.0.0/0"],
                        "dst_port": jc.value(m, "destination-port"), "action": "off", "pool": None, "prefix": None}
                body = jc.node(then, f"{kind}-nat")
                if "off" in body:
                    rule["action"] = "off"
                elif "interface" in body:
                    rule["action"] = "interface"
                elif "pool" in body:
                    rule["action"], rule["pool"] = "pool", jc.value(body, "pool")
                elif "prefix" in body:
                    rule["action"], rule["prefix"] = "prefix", jc.value(body, "prefix")
                out.append(rule)
        return out

    def proxy_arp(self, systems: list[tuple[str, str]] | None = None) -> list[tuple[str, Any]]:
        """(unit, address) proxy-ARP entries of the given systems (default: all)."""
        out = []
        for system in self.systems() if systems is None else systems:
            tree = self.system_tree(system, self.committed)
            for unit, ucfg in jc.node(tree, "security", "nat", "proxy-arp", "interface").items():
                for a, acfg in jc.node(ucfg, "address").items():
                    try:
                        for ip in self._addr_range(a, jc.value(acfg, "to")):
                            out.append((unit, ip))
                    except ValueError:
                        pass
        return out

    def _nat_check(self, cfg: jc.Tree, zones: dict, units: set[str], system: tuple[str, str] = ROOT) -> list[str]:
        errs: list[str] = []
        path = self.system_path(system)
        for kind in ("source", "destination", "static"):
            pools = self.nat_pools(kind, cfg, system) if kind != "static" else {}
            for pname, p in pools.items():
                if not p["addresses"]:
                    errs.append(f"{path}nat {kind} pool {pname}: address is mandatory")
            for r in self.nat_rules(kind, cfg, system):
                where = f"{path}nat {kind} rule-set {r['rule_set']} rule {r['name']}"
                for z in r["from_zone"] + r["to_zone"]:
                    if z not in zones:
                        errs.append(f"{where}: zone {z} is not defined")
                for i in r["from_interface"]:
                    if i not in units:
                        errs.append(f"{where}: interface {i} is not configured")
                if not (r["from_zone"] or r["from_interface"]):
                    errs.append(f"{where}: rule-set needs 'from zone' or 'from interface'")
                if kind == "source" and not r["to_zone"]:
                    errs.append(f"{where}: source NAT rule-set needs 'to zone'")
                for a in r["src"] + r["dst"] + ([r["prefix"]] if r["prefix"] else []):
                    try:
                        ipaddress.ip_network(a, strict=False)
                    except ValueError:
                        errs.append(f"{where}: invalid address {a}")
                if r["action"] == "pool" and r["pool"] not in pools:
                    errs.append(f"{where}: pool {r['pool']} is not defined")
                if kind == "static" and r["action"] == "prefix" and r["dst"] and r["prefix"]:
                    try:
                        if ipaddress.ip_network(r["dst"][0], strict=False).prefixlen != \
                                ipaddress.ip_network(r["prefix"], strict=False).prefixlen:
                            errs.append(f"{where}: static-nat prefix length must match the destination-address")
                    except ValueError:
                        pass
        for unit in jc.node(self.system_tree(system, cfg), "security", "nat", "proxy-arp", "interface"):
            if unit not in units:
                errs.append(f"{path}nat proxy-arp: interface {unit} is not configured")
        return errs

    def _where(self, system: tuple[str, str]) -> str:
        return "the root" if system == ROOT else self.system_label(system)

    def commit_check(self, cfg: jc.Tree) -> list[str]:
        errs: list[str] = []
        all_units = self.units(cfg)
        owner: dict[str, tuple[str, str]] = {}
        for u in all_units:
            if u["name"] in owner and owner[u["name"]] != u["system"]:
                errs.append(f"{self.system_path(u['system'])}interfaces {u['name']}: "
                            f"already configured in {self._where(owner[u['name']])}")
            owner.setdefault(u["name"], u["system"])
        errs += self._interface_check(cfg)
        errs += self._lt_check(all_units)
        for system in self.systems(cfg):
            errs += self._system_check(cfg, system, owner)
        errs += self._tenant_check(cfg)
        errs += self._profile_check(cfg)
        return errs

    def _interface_check(self, cfg: jc.Tree) -> list[str]:
        errs: list[str] = []
        for system in self.systems(cfg):
            path = self.system_path(system)
            for ifname, ifcfg in jc.node(self.system_tree(system, cfg), "interfaces").items():
                if ifname.startswith(PHYS_PREFIXES) and ifname not in self.phys_interfaces:
                    errs.append(f"{path}interfaces {ifname}: interface does not exist on this {self.model}")
                if ifname.startswith("lt-") and ifname != LT_IFNAME:
                    errs.append(f"{path}interfaces {ifname}: interface does not exist on this {self.model} "
                                f"(the logical tunnel is {LT_IFNAME})")
                root_if = jc.node(cfg, "interfaces", ifname)
                tagged = any(k in c for c in (ifcfg, root_if) for k in ("vlan-tagging", "flexible-vlan-tagging"))
                for unit, ucfg in jc.node(ifcfg, "unit").items():
                    vlan = jc.value(ucfg, "vlan-id")
                    if vlan is not None:
                        if not tagged:
                            errs.append(f"{path}interfaces {ifname} unit {unit}: "
                                        f"vlan-id requires vlan-tagging on {ifname}")
                        if not vlan.isdigit() or not 1 <= int(vlan) <= 4094:
                            errs.append(f"{path}interfaces {ifname} unit {unit}: vlan-id {vlan} out of range")
                    elif tagged and unit != "0":
                        errs.append(f"{path}interfaces {ifname} unit {unit}: vlan-id required on tagged interface")
                    for a in jc.values(ucfg, "family", "inet", "address"):
                        try:
                            ipaddress.IPv4Interface(a)
                        except ValueError:
                            errs.append(f"{path}interfaces {ifname} unit {unit}: invalid address {a}")
        return errs

    def _lt_check(self, units: list[dict[str, Any]]) -> list[str]:
        errs: list[str] = []
        lt = {u["name"]: u for u in units if u["phys"] == LT_IFNAME}
        for name, u in lt.items():
            where = f"{self.system_path(u['system'])}interfaces {LT_IFNAME} unit {u['unit']}"
            peer = u["peer"]
            if not peer:
                errs.append(f"{where}: peer-unit is mandatory")
            elif peer == name:
                errs.append(f"{where}: peer-unit cannot be the unit itself")
            elif peer not in lt:
                errs.append(f"{where}: peer-unit {peer.split('.')[-1]} is not configured")
            elif lt[peer]["peer"] != name:
                errs.append(f"{where}: peer-unit {peer.split('.')[-1]} does not point back to unit {u['unit']}")
        return errs

    def _system_check(self, cfg: jc.Tree, system: tuple[str, str], owner: dict[str, tuple[str, str]]) -> list[str]:
        """Zones, routing instances, routes, address books, policies and NAT of one system."""
        errs: list[str] = []
        tree = self.system_tree(system, cfg)
        path = self.system_path(system)
        units = {n for n, s in owner.items() if s == system}

        def unit_problem(ifu: str) -> str | None:
            if ifu not in owner:
                return "is not configured"
            if owner[ifu] != system:
                return f"belongs to {self._where(owner[ifu])}"
            return None

        seen_zone: dict[str, str] = {}
        zones = jc.node(tree, "security", "zones", "security-zone")
        for z, zcfg in zones.items():
            for ifu in jc.node(zcfg, "interfaces"):
                problem = unit_problem(ifu)
                if problem:
                    errs.append(f"{path}security-zone {z}: interface {ifu} {problem}")
                if ifu in seen_zone:
                    errs.append(f"{path}security-zone {z}: interface {ifu} already in zone {seen_zone[ifu]}")
                seen_zone[ifu] = z
        seen_ri: dict[str, str] = {}
        for ri, ricfg in jc.node(tree, "routing-instances").items():
            if not jc.value(ricfg, "instance-type"):
                errs.append(f"{path}routing-instances {ri}: instance-type is mandatory")
            for ifu in jc.node(ricfg, "interface"):
                problem = unit_problem(ifu)
                if problem:
                    errs.append(f"{path}routing-instances {ri}: interface {ifu} {problem}")
                if ifu in seen_ri:
                    errs.append(f"{path}routing-instances {ri}: interface {ifu} already in {seen_ri[ifu]}")
                seen_ri[ifu] = ri
        route_bases = [(f"{path}routing-options", jc.node(tree, "routing-options"))] + [
            (f"{path}routing-instances {ri} routing-options", jc.node(r, "routing-options"))
            for ri, r in jc.node(tree, "routing-instances").items()
        ]
        for label, base in route_bases:
            for prefix, rcfg in jc.node(base, "static", "route").items():
                try:
                    ipaddress.ip_network(prefix)
                except ValueError:
                    errs.append(f"{label} static route {prefix}: invalid prefix")
                for nh in jc.values(rcfg, "next-hop"):
                    try:
                        ipaddress.ip_address(nh)
                    except ValueError:
                        if nh not in units:
                            errs.append(f"{label} static route {prefix}: invalid next-hop {nh}")
        # address books
        books = {"global": jc.node(tree, "security", "address-book", "global")}
        for z, zcfg in zones.items():
            books[z] = jc.node(zcfg, "address-book")
        for bname, b in books.items():
            for aname, acfg in jc.node(b, "address").items():
                for v in acfg:
                    try:
                        ipaddress.ip_network(v, strict=False)
                    except ValueError:
                        errs.append(f"{path}address-book {bname} address {aname}: invalid prefix {v}")
        known_apps = set(PREDEFINED_APPS) | set(jc.node(tree, "applications", "application")) | \
            set(jc.node(tree, "applications", "application-set")) | {"any"}
        for fz, fcfg in jc.node(tree, "security", "policies", "from-zone").items():
            for tz, tcfg in jc.node(fcfg, "to-zone").items():
                for zname in (fz, tz):
                    if zname not in zones and zname != "junos-host":
                        errs.append(f"{path}policies from-zone {fz} to-zone {tz}: zone {zname} is not defined")
                for pname, p in jc.node(tcfg, "policy").items():
                    where = f"{path}policy {pname} (from-zone {fz} to-zone {tz})"
                    m = jc.node(p, "match")
                    for field, zname in (("source-address", fz), ("destination-address", tz)):
                        vals = jc.values(m, field)
                        if not vals:
                            errs.append(f"{where}: match {field} is mandatory")
                        for a in vals:
                            if a in ("any", "any-ipv4", "any-ipv6"):
                                continue
                            known = any(a in jc.node(b, "address") or a in jc.node(b, "address-set")
                                        for bn, b in books.items() if bn in ("global", zname))
                            if not known:
                                errs.append(f"{where}: address {a} not found in address book")
                    apps = jc.values(m, "application")
                    if not apps:
                        errs.append(f"{where}: match application is mandatory")
                    for a in apps:
                        if a not in known_apps:
                            errs.append(f"{where}: application {a} is not defined")
                    if not jc.node(p, "then"):
                        errs.append(f"{where}: 'then' action is mandatory")
        errs += self._nat_check(cfg, zones, units, system)
        return errs

    def _tenant_check(self, cfg: jc.Tree) -> list[str]:
        errs: list[str] = []
        for t, tcfg in jc.node(cfg, "tenants").items():
            ris = jc.node(tcfg, "routing-instances")
            if len(ris) > 1:
                errs.append(f"tenants {t}: a tenant system supports only one routing-instance ({', '.join(ris)})")
            for ri, ricfg in ris.items():
                itype = jc.value(ricfg, "instance-type")
                if itype and itype != "virtual-router":
                    errs.append(f"tenants {t} routing-instances {ri}: instance-type must be virtual-router")
        return errs

    def _profile_check(self, cfg: jc.Tree) -> list[str]:
        """Every logical/tenant system is bound to one security profile and stays within its maximums."""
        errs: list[str] = []
        profiles = jc.node(cfg, "system", "security-profile")
        bound: dict[tuple[str, str], str] = {}
        for pname, pcfg in profiles.items():
            for kind, word in SYSTEM_WORDS.items():
                for name in jc.node(pcfg, word):
                    system = (kind, name)
                    if name not in jc.node(cfg, SYSTEM_KEYS[kind]):
                        errs.append(f"system security-profile {pname}: {word} {name} is not defined")
                    elif system in bound:
                        errs.append(f"system security-profile {pname}: {word} {name} is already bound to "
                                    f"security-profile {bound[system]}")
                    else:
                        bound[system] = pname
        for system in self.systems(cfg)[1:]:
            where = self.system_path(system).strip()
            pname = bound.get(system)
            if pname is None:
                errs.append(f"{where}: not bound to a security profile "
                            f"(set system security-profile <name> {self.system_label(system)})")
                continue
            tree = self.system_tree(system, cfg)
            from_zones = jc.node(tree, "security", "policies", "from-zone").values()
            counts = {
                "policy": sum(len(jc.node(t, "policy")) for f in from_zones for t in jc.node(f, "to-zone").values()),
                "zone": len(jc.node(tree, "security", "zones", "security-zone")),
                **{f"nat-{k}-rule": len(self.nat_rules(k, cfg, system)) for k in ("source", "destination", "static")},
            }
            for res in PROFILE_LIMITS:
                mx = jc.value(profiles[pname], res, "maximum")
                if mx and mx.isdigit() and counts[res] > int(mx):
                    errs.append(f"{where}: {res} count {counts[res]} exceeds security-profile {pname} maximum {mx}")
        return errs

    # ---- RPC implementations -------------------------------------------
    def scope(self, p: dict[str, str]) -> list[tuple[str, str]]:
        """Systems an operational RPC covers: logical-system=<name|all>, tenant=<name|all>, else the root."""
        out: list[tuple[str, str]] = []
        for kind, word in SYSTEM_WORDS.items():
            want = p.get(word)
            if want is None:
                continue
            names = list(jc.node(self.committed, SYSTEM_KEYS[kind]))
            if want == "all":
                out += [(kind, n) for n in names]
            elif want in names:
                out.append((kind, want))
            else:
                raise JunosRpcError(f"{word} {want} does not exist")
        return out or [ROOT]

    def _tag(self, item: dict[str, Any], system: tuple[str, str]) -> dict[str, Any]:
        """Name the system on an entry of a logical/tenant-system RPC reply."""
        if system != ROOT:
            item[f"{SYSTEM_WORDS[system[0]]}-name"] = system[1]
        return item

    def rpc(self, name: str, params: dict[str, str], body: str, user: str):
        handler = getattr(self, "rpc_" + name.replace("-", "_"), None)
        if handler is None:
            raise JunosRpcError(f"syntax error: unknown RPC '{name}'", 400)
        return handler(params, body, user)

    def rpc_get_software_information(self, p, body, user):
        return {"software-information": jx({
            "host-name": jc.value(self.committed, "system", "host-name") or self.name,
            "product-model": self.model.lower(),
            "product-name": self.model.lower(),
            "junos-version": self.version,
        })}

    def rpc_get_chassis_inventory(self, p, body, user):
        return {"chassis-inventory": jx({"chassis": {"name": "Chassis", "serial-number": self.serial,
                                                      "description": self.model}})}

    def rpc_get_interface_information(self, p, body, user):
        want = p.get("interface-name")
        units = self.units()
        if "logical-system" in p or "tenant" in p:
            scope = self.scope(p)
            units = [u for u in units if u["system"] in scope]
        phys = []
        lt = [LT_IFNAME] if any(u["phys"] == LT_IFNAME for u in units) else []
        for ifname in self.phys_interfaces + lt:
            if want and not ifname.startswith(want.split(".")[0]):
                continue
            logical = []
            for u in units:
                if u["phys"] != ifname:
                    continue
                fam = [{"address-family-name": "inet",
                        "interface-address": [{"ifa-local": str(a)} for a in u["addresses"]]}] if u["addresses"] else []
                logical.append(self._tag({"name": u["name"], "address-family": fam,
                                          "link-address": f"VLAN-Tag [ 0x8100.{u['vlan']} ]" if u["vlan"] else ""},
                                         u["system"]))
            phys.append({
                "name": ifname,
                "admin-status": "up" if self.port_admin_up(ifname) else "down",
                "oper-status": "up" if self.port_oper_up(ifname) else "down",
                "current-physical-address": self.port_mac(ifname),
                "logical-interface": logical,
            })
        return {"interface-information": jx({"physical-interface": phys})}

    def rpc_get_zones_information(self, p, body, user):
        zones = []
        for system in self.scope(p):
            tree = self.system_tree(system, self.committed)
            for z, zcfg in jc.node(tree, "security", "zones", "security-zone").items():
                ifs = list(jc.node(zcfg, "interfaces"))
                zones.append(self._tag({
                    "zones-security-zonename": z,
                    "zones-security-interfaces-bound": len(ifs),
                    "zones-security-interfaces": [{"zones-security-interface-name": i} for i in ifs],
                }, system))
        return {"zones-information": jx({"zones-security": zones})}

    def rpc_get_firewall_policies(self, p, body, user):
        contexts = []
        for system in self.scope(p):
            tree = self.system_tree(system, self.committed)
            for fz, fcfg in jc.node(tree, "security", "policies", "from-zone").items():
                for tz in jc.node(fcfg, "to-zone"):
                    pols = [{"policy-information": {
                        "policy-name": pol["name"],
                        "policy-action": {"action-type": pol["action"]},
                        "source-addresses": [{"source-address-name": a} for a in pol["source"]],
                        "destination-addresses": [{"destination-address-name": a} for a in pol["destination"]],
                        "applications": [{"application-name": a} for a in pol["application"]],
                    }} for pol in self.policies(fz, tz, system)]
                    contexts.append(self._tag({"context-information": {"source-zone-name": fz,
                                                                       "destination-zone-name": tz},
                                               "policies": pols}, system))
        return {"security-policies": jx({"security-context": contexts})}

    def rpc_get_route_information(self, p, body, user):
        tables: dict[tuple[tuple[str, str], str], list[dict[str, Any]]] = {}
        units = self.units()
        for system in self.scope(p):
            for u in units:
                if u["system"] != system:
                    continue
                ri = self.routing_instance_of(u["name"])
                tname = (system, "inet.0" if ri == "default" else f"{ri}.inet.0")
                for a in u["addresses"]:
                    tables.setdefault(tname, []).append({"rt-destination": str(a.network),
                                                         "rt-entry": {"protocol-name": "Direct", "nh": {"via": u["name"]}}})
                    tables[tname].append({"rt-destination": f"{a.ip}/32",
                                          "rt-entry": {"protocol-name": "Local", "nh": {"local-interface": u["name"]}}})
            ris = ["default"] + list(jc.node(self.system_tree(system, self.committed), "routing-instances"))
            for ri in ris:
                tname = (system, "inet.0" if ri == "default" else f"{ri}.inet.0")
                for net, nhs in self.static_routes(ri, system):
                    tables.setdefault(tname, []).append({"rt-destination": str(net),
                                                         "rt-entry": {"protocol-name": "Static",
                                                                      "nh": [{"to": n} for n in nhs]}})
        return {"route-information": jx({"route-table": [self._tag({"table-name": t, "rt": rts}, system)
                                                         for (system, t), rts in tables.items()]})}

    def _nat_rule_info(self, kind: str, p: dict[str, str]) -> list[dict[str, Any]]:
        return [self._tag(item, system) for system in self.scope(p) for item in self._nat_rule_items(kind, system)]

    def _nat_rule_items(self, kind: str, system: tuple[str, str]) -> list[dict[str, Any]]:
        info = []
        for r in self.nat_rules(kind, system=system):
            item = {"rule-name": r["name"], "rule-set-name": r["rule_set"],
                    "rule-from-context": "zone" if r["from_zone"] else "interface",
                    "rule-from-context-name": ",".join(r["from_zone"] or r["from_interface"]),
                    "source-address-range-entry": [{"rule-source-address": a} for a in r["src"]],
                    "destination-address-range-entry": [{"rule-destination-address": a} for a in r["dst"]],
                    "rule-action": f"{kind}-nat {r['action']}" + (f" {r['pool'] or r['prefix']}" if r['pool'] or r['prefix'] else "")}
            if r["to_zone"]:
                item.update({"rule-to-context": "zone", "rule-to-context-name": ",".join(r["to_zone"])})
            if r["dst_port"]:
                item["destination-port"] = r["dst_port"]
            info.append(item)
        return info

    def rpc_retrieve_source_nat_rule_information(self, p, body, user):
        return {"source-nat-rule-detail-information": jx({"source-nat-rule-entry": self._nat_rule_info("source", p)})}

    def rpc_retrieve_destination_nat_rule_information(self, p, body, user):
        return {"destination-nat-rule-information": jx({"destination-nat-rule-entry": self._nat_rule_info("destination", p)})}

    def rpc_retrieve_static_nat_rule_information(self, p, body, user):
        return {"static-nat-rule-information": jx({"static-nat-rule-entry": self._nat_rule_info("static", p)})}

    def rpc_get_lldp_neighbors_information(self, p, body, user):
        neigh = []
        for ifname in self.phys_interfaces:
            n = self.lldp_neighbor(ifname)
            if n:
                neigh.append({"lldp-local-port-id": ifname, "lldp-remote-chassis-id-subtype": "Mac address",
                              "lldp-remote-chassis-id": n["chassis_id"], "lldp-remote-port-id": n["port_id"],
                              "lldp-remote-system-name": n["system_name"]})
        return {"lldp-neighbors-information": jx({"lldp-neighbor-information": neigh})}

    def rpc_get_commit_information(self, p, body, user):
        hist = [{"sequence-number": i, "user": h["user"],
                 "date-time": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(h["time"])),
                 "log": h.get("log") or ""}
                for i, h in enumerate(self.history)]
        return {"commit-information": jx({"commit-history": hist})}

    def rpc_get_configuration(self, p, body, user):
        db = p.get("database", "candidate")
        if p.get("compare") == "rollback":
            n = int(p.get("rollback", 0))
            if n >= len(self.history):
                raise JunosRpcError(f"rollback {n} does not exist")
            old = set(jc.to_set_commands(self.history[n]["config"]).splitlines())
            new = set(jc.to_set_commands(self.candidate).splitlines())
            diff = [f"- {line}" for line in sorted(old - new)] + [f"+ {line}" for line in sorted(new - old)]
            return PlainTextResponse("\n".join(diff) + ("\n" if diff else ""))
        cfg = self.committed if db == "committed" else self.candidate
        fmt = p.get("format", "json")
        if fmt == "set":
            return PlainTextResponse(jc.to_set_commands(cfg) + "\n")
        if fmt == "text":
            return PlainTextResponse(jc.to_text(cfg) + "\n")
        return {"configuration": cfg}

    def _check_lock(self, user: str) -> None:
        if self.lock_owner and self.lock_owner != user:
            raise JunosRpcError(f"configuration database locked by {self.lock_owner}", 409)

    def rpc_lock_configuration(self, p, body, user):
        if self.lock_owner and self.lock_owner != user:
            raise JunosRpcError(f"configuration database locked by {self.lock_owner}", 409)
        if not jc.same(self.candidate, self.committed) and not self.lock_owner:
            raise JunosRpcError("configuration database modified", 409)
        self.lock_owner = user
        return {"ok": True}

    def rpc_unlock_configuration(self, p, body, user):
        self.lock_owner = None
        return {"ok": True}

    def rpc_load_configuration(self, p, body, user):
        self._check_lock(user)
        if "rollback" in p:
            n = int(p["rollback"])
            if n >= len(self.history):
                raise JunosRpcError(f"rollback {n} does not exist")
            self.candidate = copy.deepcopy(self.history[n]["config"])
            return {"load-configuration-results": jx({"load-success": ""})}
        fmt = p.get("format", "set" if p.get("action") == "set" else "json")
        action = p.get("action", "set" if fmt == "set" else "merge")
        new = copy.deepcopy(self.candidate)
        warnings: list[str] = []
        try:
            if fmt == "set":
                warnings = jc.apply_set_commands(new, body)
            elif fmt == "text":
                # Junos semantics: override = whole config; merge/replace = merge, where
                # "replace" also swaps out subtrees tagged with "replace:".
                paths, replaces = jc.parse_text(body)
                if action == "override":
                    new = {}
                elif action == "replace":
                    for pth in replaces:
                        jc.delete_path(new, pth)
                for pth in paths:
                    jc.set_path(new, pth)
            elif fmt == "json":
                data = json.loads(body or "{}")
                cfg = data.get("configuration", data)
                if action == "override":
                    new = {}
                jc.deep_merge(new, cfg)
            else:
                raise JunosRpcError(f"unsupported format '{fmt}' (use set, text or json)")
        except (jc.JunosSyntaxError, json.JSONDecodeError) as e:
            raise JunosRpcError(str(e)) from None
        self.candidate = new
        res: dict[str, Any] = {"load-success": ""}
        if warnings:
            res["rpc-warning"] = [{"warning-message": w} for w in warnings]
        return {"load-configuration-results": jx(res)}

    def rpc_commit_configuration(self, p, body, user):
        self._check_lock(user)
        errs = self.commit_check(self.candidate)
        if errs:
            raise JunosRpcError("commit failed: " + "; ".join(errs))
        if "check" in p:
            return {"commit-results": jx({"routing-engine": {"name": "re0", "commit-check-success": ""}})}
        if not jc.same(self.candidate, self.committed):
            self.committed = copy.deepcopy(self.candidate)
            self.history.insert(0, {"config": copy.deepcopy(self.committed), "user": user,
                                    "time": time.time(), "log": p.get("log")})
            del self.history[50:]
        return {"commit-results": jx({"routing-engine": {"name": "re0", "commit-success": ""}})}

    def rpc_discard_changes(self, p, body, user):  # "rollback 0" in CLI
        self._check_lock(user)
        self.candidate = copy.deepcopy(self.committed)
        return {"ok": True}

    # ---- FastAPI app ---------------------------------------------------
    def build_app(self) -> FastAPI:
        app = FastAPI(title=f"SRX {self.name}", description="Simulated Junos REST API")
        auth = make_basic_auth(self.username, self.password, self.auth_enabled, realm=self.name)
        dev = self

        @app.api_route("/rpc/{spec:path}", methods=["GET", "POST"])
        async def rpc(request: Request, spec: str, user: str = Depends(auth)):
            raw = request.scope.get("raw_path", request.url.path.encode()).decode().split("?", 1)[0]
            spec = unquote(raw[raw.find("/rpc/") + 5:])
            name, *attrs = spec.split("@")
            params: dict[str, str] = {}
            for a in attrs:
                k, _, v = a.partition("=")
                params[k] = v.strip('"')
            params.update(dict(parse_qsl(request.url.query, keep_blank_values=True)))
            body = (await request.body()).decode()
            try:
                res = dev.rpc(name.strip("/"), params, body, user)
            except JunosRpcError as e:
                return e.response()
            if isinstance(res, PlainTextResponse):
                return res
            return JSONResponse(res)

        return app
