"""Link aggregation (LACP / static LAG / MCLAG) state model.

Computes, from configuration and cabling, what LACP would negotiate:

* every member of a SONiC ``PORTCHANNEL`` or of a host bond gets a state:

  - ``bundled``   - collecting/distributing, carries traffic
  - ``standby``   - LACP partner is a different aggregator than the active one
                    (e.g. a host bond cabled to two switches without MCLAG)
  - ``suspended`` - LACP configured but no LACP partner on the far end
  - ``active`` / ``backup`` - host ``active-backup`` bond members
  - ``down``      - link or admin down

* an MCLAG domain is ``up`` when two switches have matching ``MCLAG_DOMAIN``
  entries (same domain id, mirrored source/peer IPs) and the peer link is up.
  PortChannels of the same name listed in ``MCLAG_INTERFACE`` on both peers then
  present a single LACP system, so a host bond spanning both switches bundles.

* PortChannels on different switches with the same EVPN Ethernet segment (ESI) and
  the same ``system_mac`` do the same without a peer link (EVPN multihoming).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .simulator import Simulator


@dataclass
class LagState:
    # (device, port) -> {"group": name, "state": ..., "partner": "dev:group" | None}
    port_state: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    # (device, group) -> {"oper_up": bool, "members": {...}, "mclag": domain | None, "kind": "portchannel|bond"}
    groups: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    # (switch, domain_id) -> {"state": "up|down", "peer": name | None, "reason": str | None}
    mclag: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)

    def forwarding(self, dev: str, port: str) -> bool | None:
        """None if the port is not a LAG member; else whether it carries traffic.

        No member does while its PortChannel is down (shut, or fewer than ``min_links`` members left)."""
        st = self.port_state.get((dev, port))
        if st is None:
            return None
        return st["state"] in ("bundled", "active") and self.groups[(dev, st["group"])]["oper_up"]

    def group_of(self, dev: str, port: str) -> str | None:
        st = self.port_state.get((dev, port))
        return st["group"] if st else None


def compute(sim: "Simulator") -> LagState:
    from .devices.gpu import EndpointDevice
    from .devices.sonic import SonicSwitch
    from .devices.sonic_checks import ethernet_segment

    out = LagState()
    switches = {n: d for n, d in sim.devices.items() if isinstance(d, SonicSwitch)}

    # ---- MCLAG domains ---------------------------------------------------------
    def link_up_between(a: str, ports: list[str], b: str) -> bool:
        for p in ports:
            peer = sim.peer(a, p)
            if peer and peer[0] == b and sim.devices[a].port_oper_up(p):
                return True
        return False

    def pc_members(sw: SonicSwitch, pc: str) -> list[str]:
        return [k.partition("|")[2] for k in sw.config_db.get("PORTCHANNEL_MEMBER", {}) if k.partition("|")[0] == pc]

    mclag_peer: dict[tuple[str, str], str] = {}  # (switch, domain) -> peer switch
    for name, sw in switches.items():
        for did, f in sw.config_db.get("MCLAG_DOMAIN", {}).items():
            peer_name, reason = None, None
            for oname, osw in switches.items():
                if oname == name:
                    continue
                of = osw.config_db.get("MCLAG_DOMAIN", {}).get(did)
                if of and of.get("source_ip") == f.get("peer_ip") and of.get("peer_ip") == f.get("source_ip"):
                    peer_name = oname
                    break
            if peer_name is None:
                reason = f"no switch with MCLAG domain {did} and source_ip {f.get('peer_ip')}"
            else:
                pl = f.get("peer_link")
                pl_ports = pc_members(sw, pl) if pl in sw.config_db.get("PORTCHANNEL", {}) else [pl] if pl else []
                if not pl:
                    reason = "peer_link not configured"
                elif not link_up_between(name, pl_ports, peer_name):
                    reason = f"peer link {pl} has no working member towards {peer_name}"
            state = "up" if reason is None else "down"
            out.mclag[(name, did)] = {"state": state, "peer": peer_name, "reason": reason}
            if state == "up":
                mclag_peer[(name, did)] = peer_name

    def system_id(sw_name: str, pc: str) -> Any:
        """LACP actor identity of a PortChannel (shared by MCLAG peers and by an Ethernet segment)."""
        sw = switches[sw_name]
        segment = ethernet_segment(sw.config_db, pc)
        if segment:
            return ("esi", *segment)
        for key in sw.config_db.get("MCLAG_INTERFACE", {}):
            did, _, ifn = key.partition("|")
            if ifn == pc and (sw_name, did) in mclag_peer:
                peer = mclag_peer[(sw_name, did)]
                if pc in switches[peer].config_db.get("PORTCHANNEL", {}):
                    return ("mclag", did, frozenset((sw_name, peer)), pc)
        return ("pc", sw_name, pc)

    # ---- LAG groups ------------------------------------------------------------
    # group key -> (device, group name, kind, lacp: bool, members)
    groups: list[tuple[str, str, str, bool, list[str], dict[str, Any]]] = []
    member_group: dict[tuple[str, str], tuple[str, str]] = {}
    for name, sw in switches.items():
        for pc, f in sw.config_db.get("PORTCHANNEL", {}).items():
            members = pc_members(sw, pc)
            lacp = str(f.get("static", "false")).lower() != "true"
            groups.append((name, pc, "portchannel", lacp, members, f))
            for m in members:
                member_group[(name, m)] = (name, pc)
    for name, ep in sim.devices.items():
        if not isinstance(ep, EndpointDevice):
            continue
        for b, bcfg in ep.bonds.items():
            lacp = bcfg["mode"] == "802.3ad"
            groups.append((name, b, "bond", lacp, list(bcfg["members"]), bcfg))
            for m in bcfg["members"]:
                member_group[(name, m)] = (name, b)

    def actor_id(dev: str, group: str) -> Any:
        if dev in switches:
            return system_id(dev, group)
        return ("bond", dev, group)

    def lacp_group(dev: str, group: str) -> bool:
        for g in groups:
            if g[0] == dev and g[1] == group:
                return g[3]
        return False

    for dev, group, kind, lacp, members, cfg in groups:
        states: dict[str, dict[str, Any]] = {}
        candidates: dict[Any, list[str]] = {}
        d = sim.devices[dev]
        for m in members:
            peer = sim.peer(dev, m)
            if peer is None or not d.port_oper_up(m):
                states[m] = {"state": "down", "partner": None}
                continue
            pgroup = member_group.get(peer)
            if kind == "bond" and not lacp:
                states[m] = {"state": "up", "partner": f"{pgroup[0]}:{pgroup[1]}" if pgroup else None}
                continue
            if not lacp:  # static PortChannel: forwards whenever the link is up
                states[m] = {"state": "bundled", "partner": f"{pgroup[0]}:{pgroup[1]}" if pgroup else None}
                continue
            if pgroup is None or not lacp_group(*pgroup):
                states[m] = {"state": "suspended", "partner": None,
                             "reason": "no LACP partner (far end is not an 802.3ad bond/PortChannel)"}
                continue
            pid = actor_id(*pgroup)
            candidates.setdefault(pid, []).append(m)
            states[m] = {"state": "pending", "partner": f"{pgroup[0]}:{pgroup[1]}"}
        if candidates:
            # LACP selects one aggregator: the partner system with the most links (ties: first port).
            order = {m: i for i, m in enumerate(members)}
            best = max(candidates.items(), key=lambda kv: (len(kv[1]), -min(order[x] for x in kv[1])))[0]
            for pid, ms in candidates.items():
                for m in ms:
                    if pid == best:
                        states[m]["state"] = "bundled"
                    else:
                        states[m].update(state="standby",
                                         reason="partner is a different LACP system than the selected aggregator")
        if kind == "bond" and not lacp:
            up = [m for m in members if states[m]["state"] == "up"]
            for m in members:
                if states[m]["state"] == "up":
                    if cfg["mode"] == "active-backup":
                        states[m]["state"] = "active" if m == up[0] else "backup"
                    else:  # balance-xor: all up links forward
                        states[m]["state"] = "active"
        for m, st in states.items():
            out.port_state[(dev, m)] = {"group": group, **st}
        fwd = sum(1 for st in states.values() if st["state"] in ("bundled", "active"))
        min_links = int(cfg.get("min_links", 1) or 1) if kind == "portchannel" else 1
        shut = kind == "portchannel" and cfg.get("admin_status", "up") == "down"
        mclag = esi = None
        if dev in switches:
            sid = system_id(dev, group)
            esi = sid[1] if sid[0] == "esi" else None
            mclag = sid[1] if sid[0] == "mclag" else None
        out.groups[(dev, group)] = {
            "kind": kind, "lacp": lacp, "oper_up": fwd >= min_links and fwd > 0 and not shut,
            "members": {m: st["state"] for m, st in states.items()}, "mclag_domain": mclag,
            "esi": esi,
            "mode": cfg.get("mode") if kind == "bond" else ("lacp" if lacp else "static"),
        }
    return out
