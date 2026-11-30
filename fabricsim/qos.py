"""RoCEv2 QoS: a reference SONiC lossless template and the per-hop checker.

The template mirrors what SONiC ships for RDMA (the "AZURE" maps):
DSCP 26 -> TC 3 (RoCE data), DSCP 48 -> TC 6 (CNP), PFC on priorities 3,4,
lossless ingress buffers on PG 3-4, ECN marking (WRED ``ecn_all``) on
queues 3-4 and the PFC watchdog.
"""

from __future__ import annotations

from typing import Any

from .devices.sonic import parse_index_range

ROCE_DSCP = 26
ROCE_UDP_PORT = 4791
LOSSLESS_PRIORITIES = "3,4"


def roce_qos_template(ports: list[str], speed_mbps: int = 400000) -> dict[str, dict[str, dict[str, Any]]]:
    """CONFIG_DB tables enabling lossless RoCE on ``ports``."""
    dscp = {str(d): "1" for d in range(64)}
    dscp.update({"26": "3", "24": "3", "48": "6", "46": "5"})
    prof = f"pg_lossless_{speed_mbps}_5m_profile"
    db: dict[str, dict[str, dict[str, Any]]] = {
        "DSCP_TO_TC_MAP": {"AZURE": dscp},
        "TC_TO_QUEUE_MAP": {"AZURE": {str(i): str(i) for i in range(8)}},
        "TC_TO_PRIORITY_GROUP_MAP": {"AZURE": {str(i): ("3" if i == 3 else "4" if i == 4 else "0") for i in range(8)}},
        "WRED_PROFILE": {"AZURE_LOSSLESS": {
            "wred_green_enable": "true", "wred_yellow_enable": "true", "wred_red_enable": "true", "ecn": "ecn_all",
            "green_min_threshold": "250000", "green_max_threshold": "2097152", "green_drop_probability": "5",
            "yellow_min_threshold": "1048576", "yellow_max_threshold": "2097152", "yellow_drop_probability": "5",
            "red_min_threshold": "1048576", "red_max_threshold": "2097152", "red_drop_probability": "5"}},
        "SCHEDULER": {"scheduler.0": {"type": "DWRR", "weight": "14"},
                      "scheduler.1": {"type": "DWRR", "weight": "15"}},
        "BUFFER_POOL": {
            "ingress_lossless_pool": {"type": "ingress", "mode": "dynamic", "size": "59001152", "xoff": "7428992"},
            "egress_lossless_pool": {"type": "egress", "mode": "static", "size": "60817392"},
            "egress_lossy_pool": {"type": "egress", "mode": "dynamic", "size": "50085888"}},
        "BUFFER_PROFILE": {
            prof: {"pool": "ingress_lossless_pool", "xon": "19456", "xoff": "155648", "size": "19456",
                   "dynamic_th": "0"},
            "ingress_lossy_profile": {"pool": "ingress_lossless_pool", "size": "0", "dynamic_th": "3"},
            "egress_lossless_profile": {"pool": "egress_lossless_pool", "size": "0", "static_th": "60817392"},
            "egress_lossy_profile": {"pool": "egress_lossy_pool", "size": "1518", "dynamic_th": "3"}},
        "PORT_QOS_MAP": {}, "QUEUE": {}, "BUFFER_PG": {}, "PFC_WD": {},
    }
    for p in ports:
        db["PORT_QOS_MAP"][p] = {"dscp_to_tc_map": "AZURE", "tc_to_queue_map": "AZURE", "tc_to_pg_map": "AZURE",
                                 "pfc_enable": LOSSLESS_PRIORITIES}
        db["QUEUE"][f"{p}|3-4"] = {"wred_profile": "AZURE_LOSSLESS", "scheduler": "scheduler.1"}
        db["QUEUE"][f"{p}|0-2"] = {"scheduler": "scheduler.0"}
        db["QUEUE"][f"{p}|5-6"] = {"scheduler": "scheduler.0"}
        db["BUFFER_PG"][f"{p}|3-4"] = {"profile": prof}
        db["BUFFER_PG"][f"{p}|0"] = {"profile": "ingress_lossy_profile"}
        db["PFC_WD"][p] = {"action": "drop", "detection_time": "200", "restoration_time": "200"}
    return db


def merge_tables(db: dict, extra: dict) -> None:
    for t, entries in extra.items():
        db.setdefault(t, {}).update(entries)


# ---- checker ------------------------------------------------------------------

def _lookup_range(table: dict, port: str, idx: int) -> dict[str, Any] | None:
    """Find TABLE|port|<range> whose range covers idx (QUEUE / BUFFER_PG)."""
    for key, f in table.items():
        p, _, rng = key.partition("|")
        if p == port:
            try:
                if idx in parse_index_range(rng):
                    return f
            except ValueError:
                continue
    return None


class Checks:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.ecn = True

    def add(self, device: str, where: str, check: str, ok: bool, detail: str, severity: str = "fail") -> None:
        self.items.append({"device": device, "where": where, "check": check, "ok": ok,
                           "severity": "ok" if ok else severity, "detail": detail})

    @property
    def lossless(self) -> bool:
        return not any(i["severity"] == "fail" for i in self.items)


def check_host_nic(c: Checks, dev: str, nic: dict[str, Any], prio: int, role: str) -> None:
    q = nic.get("qos") or {}
    where = nic["name"]
    c.add(dev, where, "trust", q.get("trust") == "dscp",
          f"{role} NIC trusts {q.get('trust', 'pcp')}" + ("" if q.get("trust") == "dscp" else
                                                          " - DSCP-based PFC needs `trust dscp`"))
    pfc = q.get("pfc") or []
    c.add(dev, where, "pfc", prio in pfc, f"{role} NIC PFC priorities {pfc or 'none'} (RoCE uses {prio})")
    ok_ecn = bool(q.get("ecn"))
    c.add(dev, where, "ecn", ok_ecn, f"{role} NIC ECN/DCQCN {'enabled' if ok_ecn else 'disabled'}", "warn")
    c.ecn &= ok_ecn
    mtu = int(nic.get("mtu", 1500))
    c.add(dev, where, "mtu", mtu >= 4200, f"{role} NIC MTU {mtu} (RoCE 4096-byte MTU needs >= 4200)", "warn")


def check_switch_hop(c: Checks, sw: Any, in_port: str | None, out_port: str | None, dscp: int,
                     host_mtu: int) -> None:
    db = sw.config_db
    qmap = db.get("PORT_QOS_MAP", {})
    tc = None
    if in_port:
        qm = qmap.get(in_port, {})
        dmap = db.get("DSCP_TO_TC_MAP", {}).get(qm.get("dscp_to_tc_map", ""), None)
        if dmap is None:
            c.add(sw.name, in_port, "dscp_to_tc", False, "no dscp_to_tc_map: RoCE traffic lands in TC 0 (lossy)")
            tc = 0
        else:
            tc = int(dmap.get(str(dscp), 0))
            c.add(sw.name, in_port, "dscp_to_tc", True, f"DSCP {dscp} -> TC {tc}")
        pfc = parse_index_range(qm.get("pfc_enable", "")) if qm.get("pfc_enable") else set()
        c.add(sw.name, in_port, "pfc_ingress", tc in pfc,
              f"ingress PFC on {sorted(pfc) or 'no priorities'} (needs {tc})")
        pgmap = db.get("TC_TO_PRIORITY_GROUP_MAP", {}).get(qm.get("tc_to_pg_map", ""), {})
        pg = int(pgmap.get(str(tc), 0))
        bpg = _lookup_range(db.get("BUFFER_PG", {}), in_port, pg)
        prof = db.get("BUFFER_PROFILE", {}).get(bpg.get("profile", "")) if bpg else None
        lossless_buf = bool(prof and prof.get("xoff"))
        c.add(sw.name, in_port, "lossless_buffer", lossless_buf,
              f"PG {pg} buffer profile {bpg.get('profile') if bpg else 'missing'}"
              + ("" if lossless_buf else " - no xoff headroom, frames are dropped under congestion"))
        mtu = int(db.get("PORT", {}).get(in_port, {}).get("mtu", 9100))
        c.add(sw.name, in_port, "mtu", mtu >= host_mtu, f"port MTU {mtu} vs host MTU {host_mtu}")
    if out_port:
        qm = qmap.get(out_port, {})
        if tc is None:  # routed ingress (SVI): assume the ingress mapping of the egress port
            dmap = db.get("DSCP_TO_TC_MAP", {}).get(qm.get("dscp_to_tc_map", ""), {})
            tc = int(dmap.get(str(dscp), 0))
        pfc = parse_index_range(qm.get("pfc_enable", "")) if qm.get("pfc_enable") else set()
        c.add(sw.name, out_port, "pfc_egress", tc in pfc,
              f"egress PFC on {sorted(pfc) or 'no priorities'} (needs {tc} to honour pause frames)")
        qmapq = db.get("TC_TO_QUEUE_MAP", {}).get(qm.get("tc_to_queue_map", ""), {})
        q = int(qmapq.get(str(tc), tc))
        queue = _lookup_range(db.get("QUEUE", {}), out_port, q)
        wred = db.get("WRED_PROFILE", {}).get(queue.get("wred_profile", "")) if queue else None
        ecn = bool(wred and wred.get("ecn", "ecn_none") != "ecn_none")
        c.add(sw.name, out_port, "ecn", ecn,
              f"queue {q} " + (f"WRED {queue.get('wred_profile')} ecn={wred.get('ecn')}" if wred else
                               "has no WRED/ECN profile - no congestion signalling (DCQCN)"), "warn")
        c.ecn &= ecn
        mtu = int(db.get("PORT", {}).get(out_port, {}).get("mtu", 9100))
        c.add(sw.name, out_port, "mtu", mtu >= host_mtu, f"port MTU {mtu} vs host MTU {host_mtu}")
