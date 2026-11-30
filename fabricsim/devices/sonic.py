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
import ipaddress
import re
from typing import Any
from urllib.parse import unquote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response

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
}

TABLE_LISTS: dict[str, list[str]] = {}
MODULE_TABLES: dict[str, list[str]] = {}
for _lname, _ldef in LISTS.items():
    TABLE_LISTS.setdefault(_ldef["table"], []).append(_lname)
    tables = MODULE_TABLES.setdefault(_ldef["module"], [])
    if _ldef["table"] not in tables:
        tables.append(_ldef["table"])
TABLE_MODULE = {t: m for m, ts in MODULE_TABLES.items() for t in ts}

VLAN_RE = re.compile(r"^Vlan(\d{1,4})$")


class RestconfError(Exception):
    def __init__(self, status: int, tag: str, message: str, path: str | None = None):
        super().__init__(message)
        self.status, self.tag, self.message, self.path = status, tag, message, path

    def response(self) -> JSONResponse:
        err: dict[str, Any] = {"error-type": "application", "error-tag": self.tag, "error-message": self.message}
        if self.path:
            err["error-path"] = self.path
        return JSONResponse({"ietf-restconf:errors": {"error": [err]}}, status_code=self.status)


def _strip(name: str) -> str:
    return name.split(":", 1)[1] if ":" in name else name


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
        for t in db.get("ACL_TABLE", {}).values():
            if isinstance(t.get("ports"), list):
                t["ports"] = [p for p in t["ports"] if not p.startswith("Ethernet") or p in fresh]
        self.config_db = db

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
        untagged: dict[str, str] = {}
        for key, f in db.get("VLAN_MEMBER", {}).items():
            vlan, _, ifname = key.partition("|")
            if vlan not in vlans:
                errs.append(f"VLAN_MEMBER {key}: VLAN {vlan} does not exist")
            if ifname not in port_tbl:
                errs.append(f"VLAN_MEMBER {key}: port {ifname} does not exist")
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
        for table, parent_tbl in (("VLAN_INTERFACE", "VLAN"), ("INTERFACE", "PORT"), ("LOOPBACK_INTERFACE", None)):
            entries = db.get(table, {})
            for key, f in entries.items():
                parts = key.split("|")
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
            for p in f.get("ports", []) or []:
                if p not in port_tbl and not VLAN_RE.match(p):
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
        db = copy.deepcopy(self.config_db)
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
            self.commit(db)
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
            self.commit(db)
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
        self.commit(db)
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

    def oc_interfaces(self) -> dict[str, Any]:
        out = []
        for p in self.port_names:
            f = self.config_db["PORT"].get(p, {})
            cfg = {"name": p, "mtu": int(f.get("mtu", 9100)), "enabled": f.get("admin_status", "up") == "up",
                   "description": f.get("description", "")}
            state = dict(cfg)
            state.update({
                "admin-status": "UP" if cfg["enabled"] else "DOWN",
                "oper-status": "UP" if self.port_oper_up(p) else "DOWN",
                "mac-address": self.port_mac(p),
            })
            out.append({
                "name": p,
                "config": cfg,
                "state": state,
                "openconfig-if-ethernet:ethernet": {"state": {"port-speed": f"SPEED_{int(f.get('speed', 0)) // 1000}GB"}},
            })
        return {"openconfig-interfaces:interfaces": {"interface": out}}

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

        @app.api_route("/restconf/data/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                       dependencies=[Depends(auth)])
        async def restconf(request: Request, path: str):
            sub = raw_after(request, "/restconf/data/")
            try:
                if sub.startswith("openconfig-interfaces:interfaces"):
                    if request.method != "GET":
                        raise RestconfError(405, "operation-not-supported", "read-only in simulator")
                    return JSONResponse(dev.oc_interfaces())
                if sub.startswith("openconfig-system:system") or sub.startswith("openconfig-platform:components"):
                    if request.method != "GET":
                        raise RestconfError(405, "operation-not-supported", "read-only")
                    return JSONResponse(dev.oc_system())
                if sub.startswith("openconfig-lldp:lldp"):
                    if request.method != "GET":
                        raise RestconfError(405, "operation-not-supported", "read-only")
                    return JSONResponse(dev.oc_lldp())
                tgt = dev.parse_path(sub)
                if request.method == "GET":
                    return JSONResponse(dev.get(tgt), media_type="application/yang-data+json")
                body = None
                if request.method != "DELETE":
                    raw_body = await request.body()
                    if raw_body:
                        try:
                            body = await request.json()
                        except ValueError:
                            raise RestconfError(400, "malformed-message", "invalid JSON") from None
                status = dev.write(request.method, tgt, body)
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
