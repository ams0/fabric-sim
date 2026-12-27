"""Simulated SONiC switch.

State is kept in CONFIG_DB form (``{TABLE: {"key|parts": {field: value}}}``)
and exposed through the SONiC management-framework RESTCONF API using the
``sonic-*`` YANG models, e.g.::

    GET    /restconf/data/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST
    POST   /restconf/data/sonic-vlan:sonic-vlan/VLAN   {"sonic-vlan:VLAN_LIST": [{"name": "Vlan100", "vlanid": 100}]}
    PATCH  /restconf/data/sonic-vlan:sonic-vlan/VLAN_MEMBER/VLAN_MEMBER_LIST=Vlan100,Ethernet0  {...}
    DELETE /restconf/data/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST=Vlan100

Every write is applied to a copy of CONFIG_DB and validated as a whole (the
equivalent of SONiC's CVL) before being committed, so invalid changes are
rejected atomically with a RESTCONF error body.

Read-only OpenConfig views are provided for interfaces and LLDP.
"""

from __future__ import annotations

import copy
import time
import ipaddress
import re
from typing import Any
from urllib.parse import unquote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response

from .. import policy
from . import openconfig, sonic_checks
from .errors import RestconfError
from ..common import make_basic_auth
from .base import Device

# --------------------------------------------------------------------------
# Schema: YANG list -> CONFIG_DB table / key fields / owning module
# --------------------------------------------------------------------------

LISTS: dict[str, dict[str, Any]] = {
    "PORT_LIST": {"table": "PORT", "keys": ["name"], "module": "sonic-port"},
    "VLAN_LIST": {"table": "VLAN", "keys": ["name"], "module": "sonic-vlan"},
    "VLAN_MEMBER_LIST": {"table": "VLAN_MEMBER", "keys": ["name", "ifname"], "module": "sonic-vlan"},
    "VRF_LIST": {"table": "VRF", "keys": ["vrf_name"], "module": "sonic-vrf"},
    "VLAN_INTERFACE_LIST": {"table": "VLAN_INTERFACE", "keys": ["name"], "module": "sonic-vlan-interface"},
    "VLAN_INTERFACE_IPADDR_LIST": {
        "table": "VLAN_INTERFACE",
        "keys": ["name", "ip-prefix"],
        "module": "sonic-vlan-interface",
    },
    "INTERFACE_LIST": {"table": "INTERFACE", "keys": ["name"], "module": "sonic-interface"},
    "INTERFACE_IPADDR_LIST": {"table": "INTERFACE", "keys": ["name", "ip-prefix"], "module": "sonic-interface"},
    "LOOPBACK_INTERFACE_LIST": {
        "table": "LOOPBACK_INTERFACE",
        "keys": ["name"],
        "module": "sonic-loopback-interface",
    },
    "LOOPBACK_INTERFACE_IPADDR_LIST": {
        "table": "LOOPBACK_INTERFACE",
        "keys": ["name", "ip-prefix"],
        "module": "sonic-loopback-interface",
    },
    "VXLAN_TUNNEL_LIST": {"table": "VXLAN_TUNNEL", "keys": ["name"], "module": "sonic-vxlan"},
    "VXLAN_TUNNEL_MAP_LIST": {"table": "VXLAN_TUNNEL_MAP", "keys": ["name", "mapname"], "module": "sonic-vxlan"},
    "VXLAN_EVPN_NVO_LIST": {"table": "VXLAN_EVPN_NVO", "keys": ["name"], "module": "sonic-vxlan"},
    "ACL_TABLE_LIST": {"table": "ACL_TABLE", "keys": ["ACL_TABLE_NAME"], "module": "sonic-acl"},
    "ACL_RULE_LIST": {"table": "ACL_RULE", "keys": ["ACL_TABLE_NAME", "RULE_NAME"], "module": "sonic-acl"},
    "STATIC_ROUTE_LIST": {"table": "STATIC_ROUTE", "keys": ["vrf_name", "prefix"], "module": "sonic-static-route"},
    # Link aggregation / multi-chassis LAG
    "PORTCHANNEL_LIST": {"table": "PORTCHANNEL", "keys": ["name"], "module": "sonic-portchannel"},
    "PORTCHANNEL_MEMBER_LIST": {"table": "PORTCHANNEL_MEMBER", "keys": ["name", "ifname"], "module": "sonic-portchannel"},
    "PORTCHANNEL_INTERFACE_LIST": {"table": "PORTCHANNEL_INTERFACE", "keys": ["name"],
                                   "module": "sonic-portchannel-interface"},
    "PORTCHANNEL_INTERFACE_IPADDR_LIST": {"table": "PORTCHANNEL_INTERFACE", "keys": ["name", "ip-prefix"],
                                          "module": "sonic-portchannel-interface"},
    "MCLAG_DOMAIN_LIST": {"table": "MCLAG_DOMAIN", "keys": ["domain_id"], "module": "sonic-mclag"},
    "MCLAG_INTERFACE_LIST": {"table": "MCLAG_INTERFACE", "keys": ["domain_id", "if_name"], "module": "sonic-mclag"},
    # QoS / RoCE. Map tables keep SONiC's CONFIG_DB shape (e.g. {"name": "AZURE", "26": "3"}).
    "PORT_QOS_MAP_LIST": {"table": "PORT_QOS_MAP", "keys": ["ifname"], "module": "sonic-port-qos-map"},
    "DSCP_TO_TC_MAP_LIST": {"table": "DSCP_TO_TC_MAP", "keys": ["name"], "module": "sonic-dscp-tc-map"},
    "TC_TO_QUEUE_MAP_LIST": {"table": "TC_TO_QUEUE_MAP", "keys": ["name"], "module": "sonic-tc-queue-map"},
    "TC_TO_PRIORITY_GROUP_MAP_LIST": {"table": "TC_TO_PRIORITY_GROUP_MAP", "keys": ["name"],
                                      "module": "sonic-tc-priority-group-map"},
    "QUEUE_LIST": {"table": "QUEUE", "keys": ["ifname", "qindex"], "module": "sonic-queue"},
    "WRED_PROFILE_LIST": {"table": "WRED_PROFILE", "keys": ["name"], "module": "sonic-wred-profile"},
    "SCHEDULER_LIST": {"table": "SCHEDULER", "keys": ["name"], "module": "sonic-scheduler"},
    "BUFFER_POOL_LIST": {"table": "BUFFER_POOL", "keys": ["name"], "module": "sonic-buffer-pool"},
    "BUFFER_PROFILE_LIST": {"table": "BUFFER_PROFILE", "keys": ["name"], "module": "sonic-buffer-profile"},
    "BUFFER_PG_LIST": {"table": "BUFFER_PG", "keys": ["ifname", "pg_num"], "module": "sonic-buffer-pg"},
    "PFC_WD_LIST": {"table": "PFC_WD", "keys": ["ifname"], "module": "sonic-pfcwd"},
    # BGP / EVPN control plane (FRR, via SONiC's bgp yang models)
    "BGP_GLOBALS_LIST": {"table": "BGP_GLOBALS", "keys": ["vrf_name"], "module": "sonic-bgp-global"},
    "BGP_GLOBALS_AF_LIST": {"table": "BGP_GLOBALS_AF", "keys": ["vrf_name", "afi_safi"], "module": "sonic-bgp-global"},
    "BGP_GLOBALS_AF_NETWORK_LIST": {"table": "BGP_GLOBALS_AF_NETWORK", "keys": ["vrf_name", "afi_safi", "ip_prefix"],
                                    "module": "sonic-bgp-global"},
    "BGP_NEIGHBOR_LIST": {"table": "BGP_NEIGHBOR", "keys": ["vrf_name", "neighbor"], "module": "sonic-bgp-neighbor"},
    "BGP_NEIGHBOR_AF_LIST": {"table": "BGP_NEIGHBOR_AF", "keys": ["vrf_name", "neighbor", "afi_safi"],
                             "module": "sonic-bgp-neighbor"},
    "ROUTE_REDISTRIBUTE_LIST": {"table": "ROUTE_REDISTRIBUTE",
                                "keys": ["vrf_name", "src_protocol", "dst_protocol", "addr_family"],
                                "module": "sonic-route-common"},
    # Routing policy (evaluated in fabricsim/policy.py)
    "PREFIX_SET_LIST": {"table": "PREFIX_SET", "keys": ["name"], "module": "sonic-routing-policy-sets"},
    "PREFIX_LIST": {"table": "PREFIX", "keys": ["set_name", "ip_prefix", "masklength_range"],
                    "module": "sonic-routing-policy-sets"},
    "EXTENDED_PREFIX_LIST": {"table": "PREFIX", "keys": ["set_name", "sequence_number", "ip_prefix", "masklength_range"],
                             "module": "sonic-routing-policy-sets"},
    "COMMUNITY_SET_LIST": {"table": "COMMUNITY_SET", "keys": ["name"], "module": "sonic-routing-policy-sets"},
    "AS_PATH_SET_LIST": {"table": "AS_PATH_SET", "keys": ["name"], "module": "sonic-routing-policy-sets"},
    "ROUTE_MAP_SET_LIST": {"table": "ROUTE_MAP_SET", "keys": ["name"], "module": "sonic-route-map"},
    "ROUTE_MAP_LIST": {"table": "ROUTE_MAP", "keys": ["route_map_name", "stmt_name"], "module": "sonic-route-map"},
    # 802.1Q sub-interfaces and static anycast gateways
    "VLAN_SUB_INTERFACE_LIST": {"table": "VLAN_SUB_INTERFACE", "keys": ["id"], "module": "sonic-vlan-sub-interface"},
    "VLAN_SUB_INTERFACE_IPADDR_LIST": {"table": "VLAN_SUB_INTERFACE", "keys": ["id", "ip-prefix"],
                                       "module": "sonic-vlan-sub-interface"},
    "SAG_LIST": {"table": "SAG", "keys": ["ifname", "table_distinguisher"], "module": "sonic-sag"},
    "SAG_GLOBAL_LIST": {"table": "SAG_GLOBAL", "keys": ["table_distinguisher"], "module": "sonic-sag"},
}
LISTS.update({
    "EVPN_ETHERNET_SEGMENT_LIST": {"table": "EVPN_ETHERNET_SEGMENT", "keys": ["name"], "module": "sonic-evpn-mh"},
    "EVPN_MH_GLOBAL_LIST": {"table": "EVPN_MH_GLOBAL", "keys": ["name"], "module": "sonic-evpn-mh"},
    "ATTACHED_HOST_LIST": {"table": "ATTACHED_HOST", "keys": ["ifname", "addr_family"], "module": "sonic-attached-host"},
    "MGMT_PORT_LIST": {"table": "MGMT_PORT", "keys": ["name"], "module": "sonic-mgmt_port"},
    "MGMT_INTERFACE_LIST": {"table": "MGMT_INTERFACE", "keys": ["name", "ip_prefix"], "module": "sonic-mgmt_interface"},
})
L3_TABLES = ("INTERFACE", "VLAN_INTERFACE", "PORTCHANNEL_INTERFACE", "LOOPBACK_INTERFACE", "VLAN_SUB_INTERFACE")
AFI_SAFIS = {"ipv4_unicast", "ipv6_unicast", "l2vpn_evpn"}

PC_RE = re.compile(r"^PortChannel\d{1,4}$")
ECN_MODES = {"ecn_none", "ecn_green", "ecn_yellow", "ecn_red", "ecn_green_yellow", "ecn_green_red",
             "ecn_yellow_red", "ecn_all"}


def parse_index_range(v: Any) -> set[int]:
    """'3-4' / '3,4' / 3 -> {3, 4}."""
    out: set[int] = set()
    for part in str(v).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.update(range(int(a), int(b) + 1))
        else:
            out.add(int(part))
    return out

TABLE_LISTS: dict[str, list[str]] = {}
MODULE_TABLES: dict[str, list[str]] = {}
for _lname, _ldef in LISTS.items():
    TABLE_LISTS.setdefault(_ldef["table"], []).append(_lname)
    tables = MODULE_TABLES.setdefault(_ldef["module"], [])
    if _ldef["table"] not in tables:
        tables.append(_ldef["table"])
TABLE_MODULE = {t: m for m, ts in MODULE_TABLES.items() for t in ts}

VLAN_RE = re.compile(r"^Vlan(\d{1,4})$")


def _strip(name: str) -> str:
    return name.split(":", 1)[1] if ":" in name else name


def sub_interface_vlan(name: str, fields: dict[str, Any]) -> int:
    """802.1Q tag of ``Ethernet0.10``: the ``vlan`` field, or the number after the dot."""
    return int(fields.get("vlan") or name.partition(".")[2])


def l3_addresses(db: dict) -> list[tuple[str, str, str]]:
    """(table, interface, ip/prefix) of every L3 interface address, static anycast gateways included."""
    out = [(t, *k.split("|", 1)) for t in L3_TABLES for k in db.get(t, {}) if "|" in k]
    out += [("VLAN_INTERFACE", k.split("|")[0], ip) for k, f in db.get("SAG", {}).items()
            for ip in policy.as_list(f.get("gwip"))]
    return out


def _entry_key(lname: str, entry: dict[str, Any]) -> str:
    keys = LISTS[lname]["keys"]
    missing = [k for k in keys if k not in entry]
    if missing:
        raise RestconfError(400, "missing-element", f"{lname}: missing key leaf {missing}")
    return "|".join(str(entry[k]) for k in keys)


def _list_entries(db: dict, lname: str) -> list[dict[str, Any]]:
    ldef = LISTS[lname]
    arity = len(ldef["keys"])
    out = []
    for key, fields in db.get(ldef["table"], {}).items():
        parts = key.split("|")
        if len(parts) != arity:
            continue
        entry = dict(zip(ldef["keys"], parts))
        entry.update(fields)
        out.append(entry)
    return out


class SonicSwitch(Device):
    type = "sonic"
    default_username = "admin"
    default_password = "YourPaSsWoRd"

    # ---- state ---------------------------------------------------------
    def reset(self) -> None:
        from ..catalog import SONIC_HWSKUS
        sku = SONIC_HWSKUS.get(self.spec.get("hwsku", "Accton-AS9726-32D"), {})
        nports = int(self.spec.get("ports") or sku.get("ports", 32))
        speed = str(self.spec.get("port_speed") or sku.get("speed", 400000))
        self.version = str(self.spec.get("version", "202405"))
        self.port_names = [f"Ethernet{i * 4}" for i in range(nports)]
        db: dict[str, dict[str, dict[str, Any]]] = {
            "DEVICE_METADATA": {
                "localhost": {
                    "hostname": self.spec.get("hostname", self.name),
                    "hwsku": self.spec.get("hwsku", "Accton-AS9726-32D"),
                    "platform": self.spec.get("platform") or sku.get("platform", "x86_64-accton_as9726_32d-r0"),
                    "mac": self.chassis_mac,
                    "bgp_asn": str(self.spec.get("asn", 65000)),
                    "type": self.spec.get("role", "LeafRouter"),
                }
            },
            "PORT": {},
        }
        for i, p in enumerate(self.port_names):
            db["PORT"][p] = {
                "alias": f"Eth{i + 1}/1",
                "lanes": ",".join(str(i * 8 + j + 1) for j in range(8)),
                "speed": speed,
                "mtu": "9100",
                "admin_status": "up",
                "index": str(i + 1),
            }
        if self.spec.get("loopback"):
            db["LOOPBACK_INTERFACE"] = {"Loopback0": {}, f"Loopback0|{self.spec['loopback']}": {}}
        # roce_qos: [ports] | "all" - day-0 lossless RoCE template (PFC 3, ECN) on those ports
        roce = self.spec.get("roce_qos")
        if roce:
            from ..qos import roce_qos_template
            ports = list(self.port_names) if roce in (True, "all") else [str(p) for p in roce]
            if unknown := [p for p in ports if p not in db["PORT"]]:
                raise ValueError(f"{self.name}: roce_qos lists unknown ports {unknown}")
            for table, entries in roce_qos_template(ports, int(speed)).items():
                db.setdefault(table, {}).update(entries)
        # Optional initial config overlay from topology
        for table, entries in (self.spec.get("config_db") or {}).items():
            db.setdefault(table, {}).update(copy.deepcopy(entries))
        self.config_db = db

    def export_state(self) -> dict[str, Any]:
        return {"config_db": copy.deepcopy(self.config_db)}

    def import_state(self, state: dict[str, Any]) -> None:
        if "config_db" not in state:
            return
        db = copy.deepcopy(state["config_db"])
        # Reconcile with the current platform (port count may have changed).
        fresh = self.config_db["PORT"]
        old = db.get("PORT", {})
        db["PORT"] = {p: {**fresh[p], **old.get(p, {})} for p in self.port_names}
        db["DEVICE_METADATA"] = self.config_db["DEVICE_METADATA"]
        for table in ("VLAN_MEMBER", "INTERFACE"):
            for key in list(db.get(table, {})):
                ifname = key.split("|")[1] if table == "VLAN_MEMBER" else key.split("|")[0]
                if ifname.startswith("Ethernet") and ifname not in fresh:
                    del db[table][key]
        for key in [k for k in db.get("VLAN_SUB_INTERFACE", {}) if k.startswith("Ethernet")
                    and k.split("|")[0].partition(".")[0] not in fresh]:
            del db["VLAN_SUB_INTERFACE"][key]
        for t in db.get("ACL_TABLE", {}).values():
            if isinstance(t.get("ports"), list):
                t["ports"] = [p for p in t["ports"]
                              if not p.startswith("Ethernet") or p.partition(".")[0] in fresh]
        self.config_db = db

    def management_address(self) -> str | None:
        """Address announced in LLDP: the configured one, else the topology's ``mgmt_ip``."""
        rows = (k.partition("|")[2].partition("/")[0] for k in self.config_db.get("MGMT_INTERFACE", {}))
        return next(rows, self.mgmt_ip)

    def interfaces(self) -> list[str]:
        return list(self.port_names)

    def port_admin_up(self, port: str) -> bool:
        return self.config_db.get("PORT", {}).get(port, {}).get("admin_status", "up") == "up"

    def system_description(self) -> str:
        return f"SONiC Software Version: SONiC.{self.version} - HwSku: " + self.config_db["DEVICE_METADATA"]["localhost"]["hwsku"]

    # ---- validation (CVL equivalent) ----------------------------------
    @staticmethod
    def validate(db: dict, ports: list[str]) -> list[str]:
        errs: list[str] = []
        port_tbl = db.get("PORT", {})
        vlans = db.get("VLAN", {})
        vrfs = set(db.get("VRF", {}))

        def vrf_ok(v: str | None) -> bool:
            return not v or v == "default" or v in vrfs

        for p in port_tbl:
            if p not in ports:
                errs.append(f"PORT {p}: no such physical port")
        for name, f in vlans.items():
            m = VLAN_RE.match(name)
            if not m or not 1 <= int(m.group(1)) <= 4094:
                errs.append(f"VLAN {name}: name must be Vlan<1-4094>")
                continue
            if "vlanid" in f and int(f["vlanid"]) != int(m.group(1)):
                errs.append(f"VLAN {name}: vlanid {f['vlanid']} does not match name")
        pcs = db.get("PORTCHANNEL", {})
        pc_of: dict[str, str] = {}
        for name, f in pcs.items():
            if not PC_RE.match(name):
                errs.append(f"PORTCHANNEL {name}: name must be PortChannel<0-9999>")
            if str(f.get("min_links", "1")).isdigit() is False:
                errs.append(f"PORTCHANNEL {name}: min_links must be an integer")
        for key in db.get("PORTCHANNEL_MEMBER", {}):
            pc, _, ifname = key.partition("|")
            if pc not in pcs:
                errs.append(f"PORTCHANNEL_MEMBER {key}: PORTCHANNEL {pc} does not exist")
            if ifname not in port_tbl:
                errs.append(f"PORTCHANNEL_MEMBER {key}: port {ifname} does not exist")
            if ifname in pc_of:
                errs.append(f"PORTCHANNEL_MEMBER {key}: {ifname} already member of {pc_of[ifname]}")
            pc_of[ifname] = pc
            if any(k.partition("|")[2] == ifname for k in db.get("VLAN_MEMBER", {})):
                errs.append(f"PORTCHANNEL_MEMBER {key}: {ifname} has VLAN membership; configure it on {pc} instead")
            if any(k.split("|")[0] == ifname for k in db.get("INTERFACE", {})):
                errs.append(f"PORTCHANNEL_MEMBER {key}: {ifname} is a routed interface")
        untagged: dict[str, str] = {}
        for key, f in db.get("VLAN_MEMBER", {}).items():
            vlan, _, ifname = key.partition("|")
            if vlan not in vlans:
                errs.append(f"VLAN_MEMBER {key}: VLAN {vlan} does not exist")
            if ifname not in port_tbl and ifname not in pcs:
                errs.append(f"VLAN_MEMBER {key}: interface {ifname} does not exist")
            mode = f.get("tagging_mode", "untagged")
            if mode not in ("tagged", "untagged", "priority_tagged"):
                errs.append(f"VLAN_MEMBER {key}: invalid tagging_mode {mode}")
            if mode == "untagged":
                if ifname in untagged:
                    errs.append(f"VLAN_MEMBER {key}: {ifname} already untagged member of {untagged[ifname]}")
                untagged[ifname] = vlan
            if any(k.split("|")[0] == ifname for k in db.get("INTERFACE", {})):
                errs.append(f"VLAN_MEMBER {key}: {ifname} is a routed interface")
        for name, f in db.get("VRF", {}).items():
            if not (name.startswith("Vrf") or name == "mgmt"):
                errs.append(f"VRF {name}: name must start with 'Vrf'")
        vnis: dict[str, str] = {}
        for name, f in db.get("VRF", {}).items():
            if f.get("vni"):
                vnis.setdefault(str(f["vni"]), f"VRF {name}")
        for table, parent_tbl in (("VLAN_INTERFACE", "VLAN"), ("INTERFACE", "PORT"), ("LOOPBACK_INTERFACE", None),
                                  ("PORTCHANNEL_INTERFACE", "PORTCHANNEL"), ("VLAN_SUB_INTERFACE", None)):
            entries = db.get(table, {})
            for key, f in entries.items():
                parts = key.split("|")
                if len(parts) > 2:
                    errs.append(f"{table} {key}: expected <interface>|<ip-prefix>")
                if len(parts) == 1:
                    if parent_tbl and parts[0] not in db.get(parent_tbl, {}):
                        errs.append(f"{table} {key}: {parent_tbl} {parts[0]} does not exist")
                    if not vrf_ok(f.get("vrf_name")):
                        errs.append(f"{table} {key}: VRF {f.get('vrf_name')} does not exist")
                else:
                    if parts[0] not in entries:
                        errs.append(f"{table} {key}: parent interface entry {parts[0]} missing")
                    try:
                        ipaddress.ip_interface(parts[1])
                    except ValueError:
                        errs.append(f"{table} {key}: invalid ip-prefix {parts[1]}")
        tunnels = db.get("VXLAN_TUNNEL", {})
        for name, f in tunnels.items():
            if "src_ip" not in f:
                errs.append(f"VXLAN_TUNNEL {name}: src_ip is mandatory")
        for key, f in db.get("VXLAN_TUNNEL_MAP", {}).items():
            tun = key.split("|")[0]
            if tun not in tunnels:
                errs.append(f"VXLAN_TUNNEL_MAP {key}: tunnel {tun} does not exist")
            if f.get("vlan") not in vlans:
                errs.append(f"VXLAN_TUNNEL_MAP {key}: VLAN {f.get('vlan')} does not exist")
            vni = str(f.get("vni", ""))
            if not vni.isdigit() or not 1 <= int(vni) <= 16777215:
                errs.append(f"VXLAN_TUNNEL_MAP {key}: invalid vni {vni}")
            elif vni in vnis:
                errs.append(f"VXLAN_TUNNEL_MAP {key}: vni {vni} already used by {vnis[vni]}")
            else:
                vnis[vni] = f"VXLAN_TUNNEL_MAP {key}"
        for name, f in db.get("VXLAN_EVPN_NVO", {}).items():
            if f.get("source_vtep") not in tunnels:
                errs.append(f"VXLAN_EVPN_NVO {name}: source_vtep {f.get('source_vtep')} does not exist")
        acl_tables = db.get("ACL_TABLE", {})
        for name, f in acl_tables.items():
            if f.get("type", "L3") not in ("L3", "L3V6", "MIRROR", "L2", "CTRLPLANE"):
                errs.append(f"ACL_TABLE {name}: unsupported type {f.get('type')}")
            ports_v = f.get("ports", []) or []
            for p in (ports_v.split(",") if isinstance(ports_v, str) else ports_v):
                if p not in port_tbl and p not in pcs and not VLAN_RE.match(p) and p not in db.get("VLAN_SUB_INTERFACE", {}):
                    errs.append(f"ACL_TABLE {name}: bound port {p} does not exist")
            if f.get("stage", "ingress").lower() not in ("ingress", "egress"):
                errs.append(f"ACL_TABLE {name}: invalid stage {f.get('stage')}")
        for key, f in db.get("ACL_RULE", {}).items():
            tbl = key.split("|")[0]
            if tbl not in acl_tables:
                errs.append(f"ACL_RULE {key}: ACL_TABLE {tbl} does not exist")
            action = f.get("PACKET_ACTION")
            if action and action not in ("FORWARD", "DROP", "REDIRECT"):
                errs.append(f"ACL_RULE {key}: invalid PACKET_ACTION {action}")
            errs += [f"ACL_RULE {key}: {fld} must be a number, got {f[fld]!r}"
                     for fld in ("PRIORITY", "IP_PROTOCOL", "L4_DST_PORT") if fld in f and not policy.is_number(f[fld])]
            if "L4_DST_PORT_RANGE" in f:
                lo, _, hi = str(f["L4_DST_PORT_RANGE"]).partition("-")
                if not (policy.is_number(lo) and policy.is_number(hi) and int(lo) <= int(hi) <= 65535):
                    errs.append(f"ACL_RULE {key}: invalid L4_DST_PORT_RANGE {f['L4_DST_PORT_RANGE']} (use <first>-<last>)")
            for fld in ("SRC_IP", "DST_IP"):
                if fld in f:
                    try:
                        ipaddress.ip_network(f[fld], strict=False)
                    except ValueError:
                        errs.append(f"ACL_RULE {key}: invalid {fld} {f[fld]}")
        for key, f in db.get("STATIC_ROUTE", {}).items():
            vrf, _, prefix = key.partition("|")
            if not vrf_ok(vrf):
                errs.append(f"STATIC_ROUTE {key}: VRF {vrf} does not exist")
            try:
                ipaddress.ip_network(prefix)
            except ValueError:
                errs.append(f"STATIC_ROUTE {key}: invalid prefix {prefix}")
            for nh in str(f.get("nexthop", "")).split(","):
                if nh:
                    try:
                        ipaddress.ip_address(nh)
                    except ValueError:
                        errs.append(f"STATIC_ROUTE {key}: invalid nexthop {nh}")
        errs += SonicSwitch._validate_gateways(db, port_tbl, pcs)
        errs += policy.validate(db)
        errs += sonic_checks.validate(db, L3_TABLES)
        errs += SonicSwitch._validate_mclag(db, port_tbl, pcs)
        errs += SonicSwitch._validate_bgp(db, port_tbl, pcs)
        errs += SonicSwitch._validate_qos(db, port_tbl, pcs)
        return errs

    @staticmethod
    def _validate_gateways(db: dict, port_tbl: dict, pcs: dict) -> list[str]:
        """Sub-interfaces and static anycast gateways."""
        errs: list[str] = []
        tags: dict[tuple[str, int], str] = {}
        for name, f in db.get("VLAN_SUB_INTERFACE", {}).items():
            if "|" in name:
                continue
            parent, _, index = name.partition(".")
            vlan = str(f.get("vlan") or index)
            if parent not in port_tbl and parent not in pcs:
                errs.append(f"VLAN_SUB_INTERFACE {name}: parent interface {parent} does not exist")
            if not policy.is_number(index) or not policy.is_number(vlan) or not 1 <= int(vlan) <= 4094:
                errs.append(f"VLAN_SUB_INTERFACE {name}: expected <interface>.<number> with a vlan of 1-4094")
                continue
            other = tags.setdefault((parent, int(vlan)), name)
            if other != name:
                errs.append(f"VLAN_SUB_INTERFACE {name}: vlan {vlan} is already used by {other}")
            if db.get("VLAN_MEMBER", {}).get(f"Vlan{vlan}|{parent}", {}).get("tagging_mode") == "tagged":
                errs.append(f"VLAN_SUB_INTERFACE {name}: {parent} is a tagged member of Vlan{vlan}")
        for key, f in db.get("SAG", {}).items():
            ifname = key.partition("|")[0]
            if ifname not in db.get("VLAN_INTERFACE", {}):
                errs.append(f"SAG {key}: VLAN_INTERFACE {ifname} does not exist")
            for ip in policy.as_list(f.get("gwip")):
                try:
                    ipaddress.ip_interface(ip)
                except ValueError:
                    errs.append(f"SAG {key}: invalid gateway address {ip}")
        return errs

    @staticmethod
    def _validate_mclag(db: dict, port_tbl: dict, pcs: dict) -> list[str]:
        errs: list[str] = []
        domains = db.get("MCLAG_DOMAIN", {})
        for did, f in domains.items():
            if not did.isdigit() or not 1 <= int(did) <= 4095:
                errs.append(f"MCLAG_DOMAIN {did}: domain_id must be 1-4095")
            for fld in ("source_ip", "peer_ip"):
                try:
                    ipaddress.IPv4Address(str(f.get(fld, "")))
                except ValueError:
                    errs.append(f"MCLAG_DOMAIN {did}: {fld} is mandatory and must be an IPv4 address")
            pl = f.get("peer_link")
            if pl and pl not in pcs and pl not in port_tbl:
                errs.append(f"MCLAG_DOMAIN {did}: peer_link {pl} does not exist")
        for key in db.get("MCLAG_INTERFACE", {}):
            did, _, ifn = key.partition("|")
            if did not in domains:
                errs.append(f"MCLAG_INTERFACE {key}: MCLAG_DOMAIN {did} does not exist")
            if ifn not in pcs:
                errs.append(f"MCLAG_INTERFACE {key}: PORTCHANNEL {ifn} does not exist")
            elif domains.get(did, {}).get("peer_link") == ifn:
                errs.append(f"MCLAG_INTERFACE {key}: the peer-link cannot be an MCLAG member interface")
        return errs

    @staticmethod
    def _validate_bgp(db: dict, port_tbl: dict, pcs: dict) -> list[str]:
        errs: list[str] = []
        vrfs = set(db.get("VRF", {})) | {"default"}
        glob = db.get("BGP_GLOBALS", {})
        for vrf, f in glob.items():
            if vrf not in vrfs:
                errs.append(f"BGP_GLOBALS {vrf}: VRF does not exist")
            asn = str(f.get("local_asn", ""))
            if not asn.isdigit() or not 1 <= int(asn) <= 4294967295:
                errs.append(f"BGP_GLOBALS {vrf}: local_asn is mandatory (1-4294967295)")
            rid = f.get("router_id")
            if rid:
                try:
                    ipaddress.IPv4Address(rid)
                except ValueError:
                    errs.append(f"BGP_GLOBALS {vrf}: invalid router_id {rid}")
        for key in db.get("BGP_GLOBALS_AF", {}):
            vrf, _, af = key.partition("|")
            if vrf not in glob:
                errs.append(f"BGP_GLOBALS_AF {key}: BGP_GLOBALS {vrf} does not exist")
            if af not in AFI_SAFIS:
                errs.append(f"BGP_GLOBALS_AF {key}: afi_safi must be one of {sorted(AFI_SAFIS)}")
        for key in db.get("BGP_GLOBALS_AF_NETWORK", {}):
            parts = key.split("|")
            if len(parts) != 3 or f"{parts[0]}|{parts[1]}" not in db.get("BGP_GLOBALS_AF", {}) and parts[0] not in glob:
                errs.append(f"BGP_GLOBALS_AF_NETWORK {key}: BGP instance does not exist")
                continue
            try:
                ipaddress.ip_network(parts[2])
            except ValueError:
                errs.append(f"BGP_GLOBALS_AF_NETWORK {key}: invalid prefix {parts[2]}")
        nbrs = db.get("BGP_NEIGHBOR", {})
        for key, f in nbrs.items():
            vrf, _, nbr = key.partition("|")
            if vrf not in glob:
                errs.append(f"BGP_NEIGHBOR {key}: BGP_GLOBALS {vrf} does not exist")
            if nbr not in port_tbl and nbr not in pcs and not VLAN_RE.match(nbr) and nbr not in db.get("VLAN_SUB_INTERFACE", {}):
                try:
                    ipaddress.ip_address(nbr)
                except ValueError:
                    errs.append(f"BGP_NEIGHBOR {key}: neighbor must be an IP address or an interface")
            asn = str(f.get("asn", f.get("peer_type", ""))).lower()
            if asn not in ("external", "internal") and not (asn.isdigit() and 1 <= int(asn) <= 4294967295):
                errs.append(f"BGP_NEIGHBOR {key}: asn must be a number, 'external' or 'internal'")
        for key in db.get("BGP_NEIGHBOR_AF", {}):
            parts = key.split("|")
            if len(parts) != 3 or f"{parts[0]}|{parts[1]}" not in nbrs:
                errs.append(f"BGP_NEIGHBOR_AF {key}: BGP_NEIGHBOR does not exist")
            elif parts[2] not in AFI_SAFIS:
                errs.append(f"BGP_NEIGHBOR_AF {key}: afi_safi must be one of {sorted(AFI_SAFIS)}")
        for key in db.get("ROUTE_REDISTRIBUTE", {}):
            parts = key.split("|")
            if len(parts) != 4 or parts[0] not in glob or parts[1] not in ("connected", "static", "attached-host") \
                    or parts[2] != "bgp" or parts[3] not in ("ipv4", "ipv6"):
                errs.append(f"ROUTE_REDISTRIBUTE {key}: expected <vrf with BGP>|connected|static|attached-host|bgp|ipv4")
        return errs

    @staticmethod
    def _validate_qos(db: dict, port_tbl: dict, pcs: dict) -> list[str]:
        errs: list[str] = []
        maps = {t: db.get(t, {}) for t in ("DSCP_TO_TC_MAP", "TC_TO_QUEUE_MAP", "TC_TO_PRIORITY_GROUP_MAP")}
        bounds = {"DSCP_TO_TC_MAP": (63, 7), "TC_TO_QUEUE_MAP": (7, 7), "TC_TO_PRIORITY_GROUP_MAP": (7, 7)}
        for t, entries in maps.items():
            kmax, vmax = bounds[t]
            for name, f in entries.items():
                for k, v in f.items():
                    if not (str(k).isdigit() and 0 <= int(k) <= kmax and str(v).isdigit() and 0 <= int(v) <= vmax):
                        errs.append(f"{t} {name}: invalid mapping {k} -> {v} (keys 0-{kmax}, values 0-{vmax})")
        field_map = {"dscp_to_tc_map": "DSCP_TO_TC_MAP", "tc_to_queue_map": "TC_TO_QUEUE_MAP",
                     "tc_to_pg_map": "TC_TO_PRIORITY_GROUP_MAP"}
        for ifn, f in db.get("PORT_QOS_MAP", {}).items():
            if ifn != "global" and ifn not in port_tbl and ifn not in pcs:
                errs.append(f"PORT_QOS_MAP {ifn}: interface does not exist")
            for fld, t in field_map.items():
                if fld in f and f[fld] not in maps[t]:
                    errs.append(f"PORT_QOS_MAP {ifn}: {fld} {f[fld]} not found in {t}")
            if "pfc_enable" in f:
                try:
                    if not parse_index_range(f["pfc_enable"]) <= set(range(8)):
                        raise ValueError
                except ValueError:
                    errs.append(f"PORT_QOS_MAP {ifn}: pfc_enable must list priorities 0-7, got {f['pfc_enable']}")
        wred = db.get("WRED_PROFILE", {})
        for name, f in wred.items():
            if f.get("ecn", "ecn_none") not in ECN_MODES:
                errs.append(f"WRED_PROFILE {name}: invalid ecn mode {f.get('ecn')}")
            for color in ("green", "yellow", "red"):
                lo, hi = f.get(f"{color}_min_threshold"), f.get(f"{color}_max_threshold")
                if lo is not None and hi is not None and int(lo) > int(hi):
                    errs.append(f"WRED_PROFILE {name}: {color}_min_threshold > {color}_max_threshold")
                prob = f.get(f"{color}_drop_probability")
                if prob is not None and not 0 <= int(prob) <= 100:
                    errs.append(f"WRED_PROFILE {name}: {color}_drop_probability must be 0-100")
        sched = db.get("SCHEDULER", {})
        for name, f in sched.items():
            if f.get("type", "DWRR") not in ("DWRR", "WRR", "STRICT"):
                errs.append(f"SCHEDULER {name}: type must be DWRR, WRR or STRICT")
        for key, f in db.get("QUEUE", {}).items():
            ifn, _, q = key.partition("|")
            if ifn not in port_tbl:
                errs.append(f"QUEUE {key}: port {ifn} does not exist")
            try:
                if not parse_index_range(q) <= set(range(8)):
                    raise ValueError
            except ValueError:
                errs.append(f"QUEUE {key}: queue index must be within 0-7")
            if "wred_profile" in f and f["wred_profile"] not in wred:
                errs.append(f"QUEUE {key}: WRED_PROFILE {f['wred_profile']} does not exist")
            if "scheduler" in f and f["scheduler"] not in sched:
                errs.append(f"QUEUE {key}: SCHEDULER {f['scheduler']} does not exist")
        pools = db.get("BUFFER_POOL", {})
        for name, f in pools.items():
            if f.get("type", "ingress") not in ("ingress", "egress"):
                errs.append(f"BUFFER_POOL {name}: type must be ingress or egress")
        profiles = db.get("BUFFER_PROFILE", {})
        for name, f in profiles.items():
            if f.get("pool") not in pools:
                errs.append(f"BUFFER_PROFILE {name}: pool {f.get('pool')} does not exist")
        for key, f in db.get("BUFFER_PG", {}).items():
            ifn, _, pg = key.partition("|")
            if ifn not in port_tbl:
                errs.append(f"BUFFER_PG {key}: port {ifn} does not exist")
            try:
                if not parse_index_range(pg) <= set(range(8)):
                    raise ValueError
            except ValueError:
                errs.append(f"BUFFER_PG {key}: priority group must be within 0-7")
            if f.get("profile") not in profiles:
                errs.append(f"BUFFER_PG {key}: BUFFER_PROFILE {f.get('profile')} does not exist")
        for ifn, f in db.get("PFC_WD", {}).items():
            if ifn != "GLOBAL" and ifn not in port_tbl:
                errs.append(f"PFC_WD {ifn}: port does not exist")
            if f.get("action", "drop") not in ("drop", "forward", "alert"):
                errs.append(f"PFC_WD {ifn}: action must be drop, forward or alert")
        return errs

    def commit(self, new_db: dict) -> None:
        errs = self.validate(new_db, self.port_names)
        if errs:
            raise RestconfError(400, "invalid-value", "; ".join(errs))
        self.config_db = new_db

    # ---- RESTCONF path handling ---------------------------------------
    @staticmethod
    def parse_path(raw: str) -> dict[str, Any]:
        """Parse the part after /restconf/data/ into a target descriptor."""
        segs = [s for s in raw.split("/") if s]
        if not segs:
            raise RestconfError(400, "invalid-value", "empty path")
        first = unquote(segs[0])
        if ":" not in first:
            raise RestconfError(400, "unknown-element", f"path must start with module:container, got {first}")
        module, container = first.split(":", 1)
        if module not in MODULE_TABLES or container != module:
            raise RestconfError(404, "invalid-value", f"unsupported module {first}")
        tgt: dict[str, Any] = {"module": module, "level": "module"}
        if len(segs) >= 2:
            table = _strip(unquote(segs[1]))
            if table not in MODULE_TABLES[module]:
                raise RestconfError(404, "invalid-value", f"{table} not in {module}")
            tgt.update(level="table", table=table)
        if len(segs) >= 3:
            lseg = segs[2]
            lname, _, keystr = lseg.partition("=")
            lname = _strip(unquote(lname))
            if lname not in TABLE_LISTS[tgt["table"]]:
                raise RestconfError(404, "invalid-value", f"{lname} not in {tgt['table']}")
            tgt.update(level="list", list=lname)
            if keystr:
                keyvals = [unquote(k) for k in keystr.split(",")]
                if len(keyvals) != len(LISTS[lname]["keys"]):
                    raise RestconfError(400, "invalid-value", f"{lname} expects keys {LISTS[lname]['keys']}")
                tgt.update(level="entry", keyvals=keyvals, key="|".join(keyvals))
        if len(segs) >= 4:
            if tgt["level"] != "entry":
                raise RestconfError(400, "invalid-value", "leaf access requires list keys")
            tgt.update(level="leaf", leaf=_strip(unquote(segs[3])))
        if len(segs) > 4:
            raise RestconfError(404, "invalid-value", "path too deep")
        return tgt

    def _lists_in_scope(self, tgt: dict) -> list[str]:
        if tgt["level"] == "module":
            return [ln for t in MODULE_TABLES[tgt["module"]] for ln in TABLE_LISTS[t]]
        if tgt["level"] == "table":
            return list(TABLE_LISTS[tgt["table"]])
        return [tgt["list"]]

    def get(self, tgt: dict) -> dict[str, Any]:
        m = tgt["module"]
        db = self.config_db

        def table_obj(t: str) -> dict:
            return {ln: _list_entries(db, ln) for ln in TABLE_LISTS[t] if _list_entries(db, ln)}

        lvl = tgt["level"]
        if lvl == "module":
            body = {t: table_obj(t) for t in MODULE_TABLES[m] if table_obj(t)}
            return {f"{m}:{m}": body}
        if lvl == "table":
            return {f"{m}:{tgt['table']}": table_obj(tgt["table"])}
        if lvl == "list":
            return {f"{m}:{tgt['list']}": _list_entries(db, tgt["list"])}
        entry = self._find_entry(tgt)
        if lvl == "entry":
            return {f"{m}:{tgt['list']}": [entry]}
        if tgt["leaf"] not in entry:
            raise RestconfError(404, "invalid-value", f"leaf {tgt['leaf']} not set")
        return {f"{m}:{tgt['leaf']}": entry[tgt["leaf"]]}

    def _find_entry(self, tgt: dict) -> dict[str, Any]:
        ldef = LISTS[tgt["list"]]
        fields = self.config_db.get(ldef["table"], {}).get(tgt["key"])
        if fields is None:
            raise RestconfError(404, "invalid-value", "resource not found")
        entry = dict(zip(ldef["keys"], tgt["keyvals"]))
        entry.update(fields)
        return entry

    def _collect(self, obj: Any, scope_lists: list[str], tgt: dict) -> list[tuple[str, dict]]:
        """Walk a request body and return (list_name, entry) pairs."""
        out: list[tuple[str, dict]] = []
        if not isinstance(obj, dict):
            raise RestconfError(400, "malformed-message", "body must be a JSON object")
        for k, v in obj.items():
            name = _strip(k)
            if name in LISTS:
                if name not in scope_lists:
                    raise RestconfError(400, "invalid-value", f"{name} is outside the target resource")
                if isinstance(v, dict):
                    v = [v]
                for entry in v:
                    if tgt["level"] == "entry":
                        for kf, kv in zip(LISTS[name]["keys"], tgt["keyvals"]):
                            if str(entry.setdefault(kf, kv)) != kv:
                                raise RestconfError(400, "invalid-value", f"key {kf} in body does not match URI")
                    out.append((name, entry))
            elif name in TABLE_LISTS or name in MODULE_TABLES:
                out.extend(self._collect(v, scope_lists, tgt))
            else:
                raise RestconfError(400, "unknown-element", f"unknown element {k}")
        return out

    def write(self, method: str, tgt: dict, body: Any) -> int:
        """Apply one RESTCONF operation atomically (validate + commit)."""
        db = copy.deepcopy(self.config_db)
        status = self.apply_op(db, method, tgt, body)
        self.commit(db)
        return status

    def apply_op(self, db: dict, method: str, tgt: dict, body: Any) -> int:
        """Apply one operation to ``db`` in place without validating/committing."""
        lvl = tgt["level"]

        if method == "DELETE":
            if lvl == "leaf":
                ldef = LISTS[tgt["list"]]
                fields = db.get(ldef["table"], {}).get(tgt["key"])
                if fields is None or tgt["leaf"] not in fields:
                    raise RestconfError(404, "invalid-value", "resource not found")
                del fields[tgt["leaf"]]
            elif lvl == "entry":
                ldef = LISTS[tgt["list"]]
                if tgt["key"] not in db.get(ldef["table"], {}):
                    raise RestconfError(404, "invalid-value", "resource not found")
                del db[ldef["table"]][tgt["key"]]
            else:
                for ln in self._lists_in_scope(tgt):
                    if ln == "PORT_LIST":
                        continue  # physical ports cannot be deleted
                    self._clear_list(db, ln)
            return 204

        if lvl == "leaf":
            if not isinstance(body, dict) or len(body) != 1:
                raise RestconfError(400, "malformed-message", "leaf body must be {\"module:leaf\": value}")
            (k, v), = body.items()
            if _strip(k) != tgt["leaf"]:
                raise RestconfError(400, "invalid-value", "leaf name in body does not match URI")
            ldef = LISTS[tgt["list"]]
            if tgt["leaf"] in ldef["keys"]:
                raise RestconfError(400, "invalid-value", "cannot modify a key leaf")
            fields = db.get(ldef["table"], {}).get(tgt["key"])
            if fields is None:
                if method == "POST":
                    raise RestconfError(404, "invalid-value", "parent entry not found")
                fields = db.setdefault(ldef["table"], {}).setdefault(tgt["key"], {})
            if method == "POST" and tgt["leaf"] in fields:
                raise RestconfError(409, "resource-denied", "leaf already exists")
            fields[tgt["leaf"]] = v
            return 204 if method != "POST" else 201

        scope = self._lists_in_scope(tgt)
        items = self._collect(body or {}, scope, tgt)
        if method == "PUT" and lvl != "entry":
            for ln in scope:
                if ln != "PORT_LIST":
                    self._clear_list(db, ln)
        if method == "PUT" and lvl == "entry":
            db.get(LISTS[tgt["list"]]["table"], {}).pop(tgt["key"], None)
        created = False
        for ln, entry in items:
            ldef = LISTS[ln]
            key = _entry_key(ln, entry)
            fields = {k: v for k, v in entry.items() if k not in ldef["keys"]}
            table = db.setdefault(ldef["table"], {})
            if ln == "PORT_LIST" and key not in table:
                raise RestconfError(400, "invalid-value", f"PORT {key} does not exist on this platform")
            if method == "POST":
                if key in table:
                    raise RestconfError(409, "resource-denied", f"{ln} {key} already exists")
                table[key] = fields
                created = True
            elif method == "PATCH":
                created = created or key not in table
                table.setdefault(key, {}).update(fields)
            else:  # PUT
                created = created or key not in self.config_db.get(ldef["table"], {})
                table[key] = fields
        return 201 if created else 204

    @staticmethod
    def _clear_list(db: dict, lname: str) -> None:
        ldef = LISTS[lname]
        arity = len(ldef["keys"])
        tbl = db.get(ldef["table"], {})
        for key in [k for k in tbl if len(k.split("|")) == arity]:
            del tbl[key]

    # ---- OpenConfig read-only views ----------------------------------
    def summary(self) -> dict[str, Any]:
        s = super().summary()
        md = self.config_db["DEVICE_METADATA"]["localhost"]
        s.update(version=self.version, hwsku=md["hwsku"], role=md["type"], asn=md["bgp_asn"])
        return s

    def oc_system(self) -> dict[str, Any]:
        md = self.config_db["DEVICE_METADATA"]["localhost"]
        return {"openconfig-system:system": {"state": {
            "hostname": md["hostname"], "software-version": f"SONiC.{self.version}",
        }}, "openconfig-platform:components": {"component": [{
            "name": "chassis", "state": {"part-no": md["hwsku"], "serial-no": self.serial,
                                         "software-version": f"SONiC.{self.version}"}}]}}

    def oc_tree(self, root: str) -> dict[str, Any]:
        """A writable OpenConfig model: the configuration, overlaid with operational state where there is any."""
        views = {"interfaces": self.oc_interfaces, "network-instances": self.oc_network_instances}
        state = next(iter(views[root]().values())) if root in views else None
        return openconfig.config_tree(self.config_db, root, state)

    def oc_get(self, root: str, elems: list[openconfig.PathElem]) -> dict[str, Any]:
        doc = self.oc_tree(root)
        if not elems:
            return doc
        value = openconfig.navigate(next(iter(doc.values())), elems)
        name, keys = elems[-1]
        return {f"{openconfig.MODELS[root][0]}:{name}": [value] if keys else value}

    def oc_write(self, method: str, root: str, elems: list[openconfig.PathElem], body: Any) -> int:
        db = copy.deepcopy(self.config_db)
        status = openconfig.apply_op(db, method, root, elems, body)
        self.commit(db)
        return status

    def oc_interfaces(self) -> dict[str, Any]:
        out = []
        for p in self.port_names:
            f = self.config_db["PORT"].get(p, {})
            cfg = {"name": p, "mtu": int(f.get("mtu", 9100)), "enabled": f.get("admin_status", "up") == "up",
                   "description": f.get("description", "")}
            state = dict(cfg)
            up = self.port_oper_up(p)
            state.update({
                "admin-status": "UP" if cfg["enabled"] else "DOWN",
                "oper-status": "UP" if up else "DOWN",
                "mac-address": self.port_mac(p),
                "counters": self._counters(p, int(f.get("speed", 0)), up),
            })
            out.append({
                "name": p,
                "config": cfg,
                "state": state,
                "openconfig-if-ethernet:ethernet": {"state": {"port-speed": f"SPEED_{int(f.get('speed', 0)) // 1000}GB"}},
            })
        lag = self.sim.lag()
        for pc, f in self.config_db.get("PORTCHANNEL", {}).items():
            g = lag.groups.get((self.name, pc), {"oper_up": False, "members": {}})
            cfg = {"name": pc, "mtu": int(f.get("mtu", 9100)), "enabled": f.get("admin_status", "up") == "up",
                   "type": "iana-if-type:ieee8023adLag"}
            out.append({"name": pc, "config": cfg,
                        "state": dict(cfg, **{"admin-status": "UP" if cfg["enabled"] else "DOWN",
                                              "oper-status": "UP" if g["oper_up"] else "DOWN"}),
                        "openconfig-if-aggregate:aggregation": {"state": {
                            "member": list(g["members"]), "lag-type": "LACP" if g.get("lacp", True) else "STATIC"}}})
        mgmt = str(self.config_db.get("MGMT_PORT", {}).get(sonic_checks.MGMT_PORT, {}).get("admin_status", "up")).upper()
        out.append({"name": "Management0", "state": {"name": "Management0", "management": True, "admin-status": mgmt,
                                                     "oper-status": mgmt}})
        for table in ("VLAN", "LOOPBACK_INTERFACE"):
            rows = self.config_db.get(table, {})
            for name in dict.fromkeys(k.split("|")[0] for k in rows):
                status = str(rows.get(name, {}).get("admin_status", "up")).upper()
                out.append({"name": name, "state": {"name": name, "admin-status": status, "oper-status": status}})
        return {"openconfig-interfaces:interfaces": {"interface": out}}

    def _counters(self, port: str, speed_mbps: int, up: bool) -> dict[str, int]:
        """Synthetic, monotonically increasing counters (a few % line rate while up)."""
        if not up:
            return {k: 0 for k in ("in-octets", "out-octets", "in-pkts", "out-pkts", "in-errors", "out-errors",
                                   "in-discards", "out-discards")}
        elapsed = max(0.0, time.time() - self.sim.started)
        load = 0.02 + (sum(map(ord, self.name + port)) % 7) / 100  # 2-8 % utilisation, stable per port
        rate = speed_mbps * 1e6 / 8 * load
        octets = int(elapsed * rate)
        return {"in-octets": octets, "out-octets": int(octets * 0.93), "in-pkts": octets // 4096,
                "out-pkts": int(octets * 0.93) // 4096, "in-errors": 0, "out-errors": 0,
                "in-discards": 0, "out-discards": 0}

    def oc_lacp(self) -> dict[str, Any]:
        lag = self.sim.lag()
        ifs = []
        for pc in self.config_db.get("PORTCHANNEL", {}):
            g = lag.groups.get((self.name, pc), {"members": {}, "oper_up": False, "lacp": True})
            members = []
            for m, st in g["members"].items():
                ps = lag.port_state.get((self.name, m), {})
                members.append({"interface": m, "state": {
                    "interface": m, "synchronization": "IN_SYNC" if st == "bundled" else "OUT_SYNC",
                    "collecting": st == "bundled", "distributing": st == "bundled", "aggregatable": st != "down",
                    "fabricsim-state": st, "partner": ps.get("partner"), "reason": ps.get("reason")}})
            ifs.append({"name": pc, "state": {"name": pc, "lacp-mode": "ACTIVE" if g["lacp"] else "STATIC",
                                              "oper-status": "UP" if g["oper_up"] else "DOWN",
                                              "mclag-domain": g.get("mclag_domain")},
                        "members": {"member": members}})
        return {"openconfig-lacp:lacp": {"interfaces": {"interface": ifs}}}

    def oc_mclag(self) -> dict[str, Any]:
        lag = self.sim.lag()
        doms = []
        for did, f in self.config_db.get("MCLAG_DOMAIN", {}).items():
            st = lag.mclag.get((self.name, did), {})
            ifs = [k.partition("|")[2] for k in self.config_db.get("MCLAG_INTERFACE", {}) if k.partition("|")[0] == did]
            doms.append({"domain-id": int(did) if did.isdigit() else did, "config": dict(f), "state": {
                "oper-status": "OPER_UP" if st.get("state") == "up" else "OPER_DOWN",
                "role": "ACTIVE" if st.get("peer") and self.name < st["peer"] else "STANDBY",
                "peer-switch": st.get("peer"), "reason": st.get("reason")},
                "interfaces": [{"name": i, "oper-status": "UP" if lag.groups.get((self.name, i), {}).get("oper_up")
                                else "DOWN"} for i in ifs]})
        return {"openconfig-mclag:mclag": {"mclag-domains": {"mclag-domain": doms}}}

    def oc_network_instances(self) -> dict[str, Any]:
        """Operational state of OpenConfig network-instances: BGP neighbor state and the AFT (routing table)."""
        cp = self.sim.control_plane()
        view = cp.device_view(self.name) if cp is not None else {"sessions": [], "rib": {}}
        state_map = {"Established": "ESTABLISHED", "Active": "ACTIVE", "OpenSent": "OPENSENT"}
        vrfs = sorted(set(view["rib"]) | {s["vrf"] for s in view["sessions"]} | {"default"})
        out = []
        for vrf in vrfs:
            nbrs = [{"neighbor-address": s["neighbor"], "state": {
                "neighbor-address": s["neighbor"], "peer-as": s["remote_asn"], "local-as": s["local_asn"],
                "session-state": state_map.get(s["state"].split()[0], "IDLE"), "peer-type": "INTERNAL" if s["type"] == "iBGP" else "EXTERNAL",
                "fabricsim-reason": s["reason"]},
                "afi-safis": {"afi-safi": [{"afi-safi-name": "IPV4_UNICAST" if a == "ipv4_unicast" else "L2VPN_EVPN",
                                            "state": {"active": True, "prefixes": {"received": s["received"].get(a, 0)}}}
                                           for a in s["afs"]]}}
                    for s in view["sessions"] if s["vrf"] == vrf]
            entries = [{"prefix": r["prefix"], "state": {"prefix": r["prefix"], "origin-protocol":
                        {"connected": "DIRECTLY_CONNECTED", "static": "STATIC", "bgp": "BGP"}[r["protocol"]]},
                        "next-hops": {"next-hop": [{"index": i, "state": {"ip-address": nh}} for i, nh in enumerate(r["nexthops"])]}}
                       for r in view["rib"].get(vrf, [])]
            ni: dict[str, Any] = {"name": vrf, "config": {"name": vrf, "type": "DEFAULT_INSTANCE" if vrf == "default" else "L3VRF"},
                                  "afts": {"ipv4-unicast": {"ipv4-entry": entries}}}
            if nbrs or (self.name, vrf) in (cp.speakers if cp else set()):
                g = self.config_db.get("BGP_GLOBALS", {}).get(vrf, {})
                ni["protocols"] = {"protocol": [{"identifier": "BGP", "name": "bgp", "bgp": {
                    "global": {"state": {"as": int(g["local_asn"]) if str(g.get("local_asn", "")).isdigit() else None,
                                         "router-id": g.get("router_id")}},
                    "neighbors": {"neighbor": nbrs}}}]}
            out.append(ni)
        return {"openconfig-network-instance:network-instances": {"network-instance": out}}

    def oc_lldp(self) -> dict[str, Any]:
        ifs = []
        for p in self.port_names:
            n = self.lldp_neighbor(p)
            neighbors = []
            if n:
                neighbors.append({
                    "id": n["chassis_id"],
                    "state": {
                        "chassis-id": n["chassis_id"],
                        "chassis-id-type": "MAC_ADDRESS",
                        "port-id": n["port_id"],
                        "port-id-type": "INTERFACE_NAME",
                        "system-name": n["system_name"],
                        "system-description": n["system_description"],
                        "management-address": n["management_address"],
                    },
                })
            ifs.append({"name": p, "neighbors": {"neighbor": neighbors}})
        return {"openconfig-lldp:lldp": {"interfaces": {"interface": ifs}}}

    # ---- FastAPI app ---------------------------------------------------
    def build_app(self) -> FastAPI:
        app = FastAPI(title=f"SONiC {self.name}", description="Simulated SONiC management framework (RESTCONF)")
        auth = make_basic_auth(self.username, self.password, self.auth_enabled, realm=self.name)
        dev = self

        def raw_after(request: Request, marker: str) -> str:
            raw = request.scope.get("raw_path", request.url.path.encode()).decode()
            raw = raw.split("?", 1)[0]
            idx = raw.find(marker)
            return raw[idx + len(marker):]

        async def json_body(request: Request) -> Any:
            if request.method == "DELETE" or not await request.body():
                return None
            try:
                return await request.json()
            except ValueError:
                raise RestconfError(400, "malformed-message", "invalid JSON") from None

        @app.api_route("/restconf/data/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                       dependencies=[Depends(auth)])
        async def restconf(request: Request, path: str):
            sub = raw_after(request, "/restconf/data/")
            try:
                writable = openconfig.parse_restconf(sub)
                if writable:
                    root, elems = writable
                    if request.method == "GET":
                        return JSONResponse(dev.oc_get(root, elems), media_type="application/yang-data+json")
                    return Response(status_code=dev.oc_write(request.method, root, elems, await json_body(request)))
                for prefix, fn in (("openconfig-system:system", dev.oc_system), ("openconfig-platform:components", dev.oc_system),
                                   ("openconfig-lacp:lacp", dev.oc_lacp), ("openconfig-mclag:mclag", dev.oc_mclag),
                                   ("openconfig-lldp:lldp", dev.oc_lldp)):
                    if sub.startswith(prefix):
                        if request.method != "GET":
                            raise RestconfError(405, "operation-not-supported", "read-only")
                        return JSONResponse(fn())
                tgt = dev.parse_path(sub)
                if request.method == "GET":
                    return JSONResponse(dev.get(tgt), media_type="application/yang-data+json")
                status = dev.write(request.method, tgt, await json_body(request))
                return Response(status_code=status)
            except RestconfError as e:
                return e.response()

        @app.get("/restconf/yang-library-version")
        async def yang_lib():
            return {"ietf-restconf:yang-library-version": "2016-06-21"}

        # ---- simulator-only helpers (not part of real SONiC) ----
        @app.get("/_sim/config_db", dependencies=[Depends(auth)])
        async def get_config_db():
            return dev.config_db

        @app.put("/_sim/config_db", dependencies=[Depends(auth)])
        async def put_config_db(request: Request):
            try:
                dev.commit(await request.json())
            except RestconfError as e:
                return e.response()
            return Response(status_code=204)

        return app
