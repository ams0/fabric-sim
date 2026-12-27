"""CONFIG_DB checks for EVPN multihoming, attached hosts, VRF route leaking and the management interface."""

from __future__ import annotations

import ipaddress
import re
from typing import Any

from ..policy import as_list, is_number

MGMT_PORT = "eth0"  # called Management0 in OpenConfig and the CLI
ESI_TYPES = {"TYPE_0_OPERATOR_CONFIGURED": 0, "TYPE_1_LACP_BASED": 1, "TYPE_3_MAC_BASED": 3}
MAC_RE = re.compile(r"[0-9a-f]{12}")
ESI_RE = re.compile(r"[0-9a-f]{20}")


def _hex(v: Any) -> str:
    return re.sub(r"[:.-]", "", str(v or "")).lower()


def ethernet_segment(db: dict, port_channel: str) -> tuple[str, str] | None:
    """(ESI, LACP system MAC) of the Ethernet segment on a PortChannel, as bare hex.

    Switches that present the same pair to a host look like one LACP system.
    """
    row = next((f for name, f in db.get("EVPN_ETHERNET_SEGMENT", {}).items()
                if f.get("ifname", name) == port_channel), None)
    if row is None:
        return None
    mac = _hex(db.get("PORTCHANNEL", {}).get(port_channel, {}).get("system_mac"))
    esi = _hex(row.get("esi"))
    if esi == "auto":  # types 1 and 3 are derived from the system MAC and the channel number
        kind = ESI_TYPES.get(str(row.get("esi_type")), 3)
        esi = f"{kind:02x}{mac}{int(re.sub(r'[^0-9]', '', port_channel) or 0) & 0xFFFFFF:06x}"
    return esi, mac


def _ethernet_segments(db: dict) -> list[str]:
    errs: list[str] = []
    seen: dict[str, str] = {}
    mclag = {k.partition("|")[2] for k in db.get("MCLAG_INTERFACE", {})}
    for name, f in db.get("EVPN_ETHERNET_SEGMENT", {}).items():
        where, pc = f"EVPN_ETHERNET_SEGMENT {name}", str(f.get("ifname", name))
        kind = str(f.get("esi_type", "TYPE_0_OPERATOR_CONFIGURED"))
        if pc not in db.get("PORTCHANNEL", {}):
            errs.append(f"{where}: PORTCHANNEL {pc} does not exist")
            continue
        if pc in mclag:
            errs.append(f"{where}: {pc} is an MCLAG interface")
        if kind not in ESI_TYPES:
            errs.append(f"{where}: esi_type must be one of {', '.join(ESI_TYPES)}")
            continue
        mac = db["PORTCHANNEL"][pc].get("system_mac")
        if str(f.get("esi", "")).lower() == "auto":
            if kind == "TYPE_0_OPERATOR_CONFIGURED" or not mac:
                errs.append(f"{where}: an AUTO esi needs type 1 or 3 and a system_mac on {pc}")
                continue
        elif not ESI_RE.fullmatch(_hex(f.get("esi"))) or int(_hex(f.get("esi"))[:2], 16) != ESI_TYPES[kind]:
            errs.append(f"{where}: esi must be 10 bytes of hex starting with {ESI_TYPES[kind]:02x}, got {f.get('esi')!r}")
            continue
        if not is_number(f.get("df_pref", 0)) or int(f.get("df_pref", 0)) > 65535:
            errs.append(f"{where}: df_pref must be 0-65535")
        esi = (ethernet_segment(db, pc) or ("", ""))[0]
        if seen.setdefault(esi, name) != name:
            errs.append(f"{where}: esi is already used by {seen[esi]}")
    for name, f in db.get("EVPN_MH_GLOBAL", {}).items():
        if name != "default":
            errs.append(f"EVPN_MH_GLOBAL {name}: only the default network instance has these settings")
        errs += [f"EVPN_MH_GLOBAL {name}: {k} must be 0-3600 seconds" for k, v in f.items()
                 if not is_number(v) or int(v) > 3600]
    for pc, f in db.get("PORTCHANNEL", {}).items():
        if f.get("system_mac") and not MAC_RE.fullmatch(_hex(f["system_mac"])):
            errs.append(f"PORTCHANNEL {pc}: invalid system_mac {f['system_mac']}")
    return errs


def _attached_hosts(db: dict, l3_tables: tuple[str, ...]) -> list[str]:
    errs = []
    for key in db.get("ATTACHED_HOST", {}):
        name, _, family = key.partition("|")
        if family not in ("ipv4", "ipv6"):
            errs.append(f"ATTACHED_HOST {key}: expected <interface>|ipv4 or ipv6")
        if name.startswith("Loopback") or not any(name in db.get(t, {}) for t in l3_tables):
            errs.append(f"ATTACHED_HOST {key}: {name} is not a routed interface")
    return errs


def _imports(db: dict) -> list[str]:
    errs = []
    vrfs = {"default", *db.get("VRF", {})}
    for key, f in db.get("BGP_GLOBALS_AF", {}).items():
        vrf = key.partition("|")[0]
        for src in as_list(f.get("import_vrf")):
            if src == vrf:
                errs.append(f"BGP_GLOBALS_AF {key}: import_vrf cannot name its own VRF")
            elif src not in vrfs:
                errs.append(f"BGP_GLOBALS_AF {key}: import_vrf {src} does not exist")
    return errs


def _management(db: dict) -> list[str]:
    errs = [f"MGMT_PORT {k}: the management port is {MGMT_PORT}" for k in db.get("MGMT_PORT", {}) if k != MGMT_PORT]
    for key, f in db.get("MGMT_INTERFACE", {}).items():
        name, _, prefix = key.partition("|")
        if name != MGMT_PORT:
            errs.append(f"MGMT_INTERFACE {key}: the management port is {MGMT_PORT}")
        try:
            net = ipaddress.ip_interface(prefix).network
            if f.get("gwaddr") and ipaddress.ip_address(str(f["gwaddr"])) not in net:
                errs.append(f"MGMT_INTERFACE {key}: gwaddr {f['gwaddr']} is not in {net}")
        except ValueError as e:
            errs.append(f"MGMT_INTERFACE {key}: {e}")
    return errs


def validate(db: dict, l3_tables: tuple[str, ...]) -> list[str]:
    return _ethernet_segments(db) + _attached_hosts(db, l3_tables) + _imports(db) + _management(db)
