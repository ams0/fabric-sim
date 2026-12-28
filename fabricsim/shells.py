"""Interactive CLIs served over SSH: SONiC (bash + show/config), Junos and Linux.

Each shell turns one command line into output, acting on the same simulated
state as the device APIs, so ``config vlan add 100`` over SSH is visible over
RESTCONF/gNMI and in the fabric engine, and vice versa.
"""

from __future__ import annotations

import copy
import ipaddress
import json
import re
import shlex
import time
from typing import TYPE_CHECKING, Any, Callable

from . import completion
from .devices import junos_config as jc
from .devices.gpu import DEFAULT_NIC_QOS, EndpointDevice, GpuNode, Server
from .devices.sonic import VLAN_RE, RestconfError, SonicSwitch, l3_addresses
from .devices.srx import LT_IFNAME, ROOT, SYSTEM_KEYS, SYSTEM_WORDS, JunosRpcError, SrxFirewall

if TYPE_CHECKING:
    from .simulator import Simulator


class ShellExit(Exception):
    pass


def table(headers: list[str], rows: list[list[Any]], sep: str = "  ") -> str:
    rows = [[("" if c is None else str(c)) for c in r] for r in rows]
    widths = [max([len(h)] + [len(r[i]) for r in rows]) for i, h in enumerate(headers)]
    line = sep.join(h.ljust(w) for h, w in zip(headers, widths)).rstrip()
    dash = sep.join("-" * w for w in widths)
    body = [sep.join(c.ljust(w) for c, w in zip(r, widths)).rstrip() for r in rows]
    return "\n".join([line, dash] + body)


def apply_pipes(out: str, pipes: list[str], style: str) -> str:
    """Post-process output through '| match/grep/count/head/except' filters."""
    for p in pipes:
        words = p.split()
        if not words:
            continue
        cmd, args = words[0], words[1:]
        lines = out.splitlines()
        pattern = " ".join(args).strip('"\'')
        if cmd in ("match", "grep") or (cmd == "egrep"):
            flags = 0
            if args and args[0] == "-i":
                flags, pattern = re.I, " ".join(args[1:]).strip('"\'')
            lines = [ln for ln in lines if re.search(pattern, ln, flags)]
        elif cmd in ("except",) or (cmd == "grep" and args[:1] == ["-v"]):
            lines = [ln for ln in lines if not re.search(pattern, ln)]
        elif cmd == "count":
            return f"Count: {len(lines)} lines"
        elif cmd in ("wc",) and args[:1] == ["-l"]:
            return str(len(lines))
        elif cmd == "head":
            n = int(args[-1].lstrip("-n")) if args else 10
            lines = lines[:n]
        elif cmd == "tail":
            n = int(args[-1].lstrip("-n")) if args else 10
            lines = lines[-n:]
        elif cmd in ("no-more", "less", "more", "cat"):
            pass
        else:
            return f"{'error' if style == 'junos' else 'shell'}: unsupported pipe '{cmd}'"
        out = "\n".join(lines)
    return out


class Shell:
    """Base class; subclasses implement ``prompt`` and ``exec``."""

    motd = ""

    def __init__(self, sim_getter: Callable[[], "Simulator"], device: str, user: str):
        self._sim = sim_getter
        self.device = device
        self.user = user
        self.started = time.time()

    @property
    def sim(self) -> "Simulator":
        return self._sim()

    @property
    def dev(self) -> Any:
        d = self.sim.devices.get(self.device)
        if d is None:
            raise ShellExit(f"{self.device} was removed from the topology")
        return d

    def prompt(self) -> str:
        return "$ "

    def banner(self) -> str:
        return self.motd

    def run(self, line: str) -> tuple[str, int]:
        """Run one command line. Returns (output, exit status)."""
        line = line.strip()
        if not line:
            return "", 0
        parts = [p.strip() for p in re.split(r"\s\|\s?", line)]
        try:
            out, status = self.exec(parts[0])
        except ShellExit:
            raise
        except Exception as e:  # noqa: BLE001 - never kill the session on a bug
            return f"error: {e}", 1
        if len(parts) > 1:
            out = apply_pipes(out, parts[1:], self.style)
        return out, status

    style = "unix"

    def exec(self, cmd: str) -> tuple[str, int]:
        raise NotImplementedError

    def candidates(self, words: list[str]) -> set[str]:
        """The words that may follow ``words`` on the command line, for tab completion."""
        raise NotImplementedError

    def complete(self, line: str, pos: int) -> completion.Completion | None:
        return completion.complete(self, line, pos)

    def format_choices(self, choices: list[str], width: int = 80) -> str:
        return completion.columns(choices, width)


# ==================================================================================
# SONiC
# ==================================================================================

class SonicShell(Shell):
    style = "unix"

    def candidates(self, words: list[str]) -> set[str]:
        return completion.sonic_candidates(self, words)

    def banner(self) -> str:
        d: SonicSwitch = self.dev
        return (f"Linux {d.name} 6.1.0-22-2-amd64 #1 SMP Debian x86_64\n"
                "You are on\n"
                "  ____   ___  _   _ _  ____\n"
                " / ___| / _ \\| \\ | (_)/ ___|\n"
                " \\___ \\| | | |  \\| | | |\n"
                "  ___) | |_| | |\\  | | |___\n"
                " |____/ \\___/|_| \\_|_|\\____|\n\n"
                "-- Software for Open Networking in the Cloud --\n\n"
                "Unauthorized access and/or use are prohibited.\n"
                "All access and/or use are subject to monitoring.\n\n"
                f"Help:    https://sonic-net.github.io/SONiC/   (simulated by fabric-sim; type 'help')\n")

    def prompt(self) -> str:
        return f"{self.user}@{self.dev.config_db['DEVICE_METADATA']['localhost']['hostname']}:~$ "

    HELP = """Supported commands (SONiC CLI, simulated):
  show version | show interfaces status | show ip interfaces | show vlan brief
  show interfaces portchannel | show mclag brief | show lldp table | show vrf
  show vxlan tunnel | show vxlan vlanvnimap | show ip route | show acl table | show acl rule
  show qos interface <port> | show runningconfiguration all
  show ip bgp summary [vrf X] | show bgp l2vpn evpn summary | show vxlan remotevtep
  config vlan add|del <vid>
  config vlan member add [-u] <vid> <port|PortChannelN> | config vlan member del <vid> <port>
  config interface ip add|remove <ifname> <ip/len> | config interface vrf bind <ifname> <vrf>
  config interface startup|shutdown <port> | config interface mtu <port> <mtu>
  config vrf add|del <VrfName> | config portchannel add|del <PortChannelN> [--min-links N]
  config portchannel member add|del <PortChannelN> <port>
  config save -y | exit"""

    def exec(self, cmd: str) -> tuple[str, int]:
        try:
            argv = shlex.split(cmd)
        except ValueError as e:
            return f"bash: syntax error: {e}", 2
        while argv and argv[0] == "sudo":
            argv = argv[1:]
        if not argv:
            return "", 0
        if argv[0] in ("exit", "logout", "quit"):
            raise ShellExit()
        if argv[0] in ("help", "?"):
            return self.HELP, 0
        if argv[0] == "show":
            return self.show(argv[1:])
        if argv[0] == "config":
            return self.config(argv[1:])
        if argv[0] == "hostname":
            return self.dev.name, 0
        if argv[0] == "uptime":
            return f" up {int((time.time() - self.sim.started) // 60)} min,  1 user,  load average: 0.21, 0.18, 0.15", 0
        return f"-bash: {argv[0]}: command not found", 127

    # ---- show ----------------------------------------------------------------
    def show(self, a: list[str]) -> tuple[str, int]:
        d: SonicSwitch = self.dev
        db = d.config_db
        key = " ".join(a[:2])
        if a[:1] == ["version"]:
            md = db["DEVICE_METADATA"]["localhost"]
            up = int(time.time() - self.sim.started)
            return (f"\nSONiC Software Version: SONiC.{d.version}\nSONiC OS Version: 12\n"
                    f"Distribution: Debian 12.6\nKernel: 6.1.0-22-2-amd64\nBuild commit: fabricsim\n"
                    f"Platform: {md['platform']}\nHwSKU: {md['hwsku']}\nASIC: broadcom\nASIC Count: 1\n"
                    f"Serial Number: {d.serial}\nUptime: up {up // 60} min\n"), 0
        if key == "interfaces status":
            return self._intf_status(), 0
        if key == "ip interfaces":
            return self._ip_interfaces(), 0
        if key == "vlan brief":
            return self._vlan_brief(), 0
        if key == "interfaces portchannel":
            return self._portchannels(), 0
        if key == "mclag brief":
            return self._mclag(), 0
        if key == "lldp table":
            rows = []
            for p in d.port_names:
                n = d.lldp_neighbor(p)
                if n:
                    rows.append([p, n["system_name"], n["port_id"], "BR" if "SONiC" in n["system_description"]
                                 else "R" if "Juniper" in n["system_description"] else "O", n["port_id"]])
            return table(["LocalPort", "RemoteDevice", "RemotePortID", "Capability", "RemotePortDescr"], rows) + \
                f"\n{'-' * 20}\nTotal entries displayed:  {len(rows)}", 0
        if a[:1] == ["vrf"]:
            rows = []
            for vrf in sorted(db.get("VRF", {})):
                ifs = [k for t in ("VLAN_INTERFACE", "INTERFACE", "PORTCHANNEL_INTERFACE", "LOOPBACK_INTERFACE")
                       for k, f in db.get(t, {}).items() if "|" not in k and f.get("vrf_name") == vrf]
                rows.append([vrf, ",".join(ifs)])
            return table(["VRF", "Interfaces"], rows), 0
        if key == "vxlan tunnel":
            rows = [[n, f.get("src_ip"), "", "", ""] for n, f in db.get("VXLAN_TUNNEL", {}).items()]
            return table(["vxlan tunnel name", "source ip", "destination ip", "tunnel map name", "tunnel map mapping(vni -> vlan)"], rows), 0
        if key == "vxlan vlanvnimap":
            rows = [[f.get("vlan"), f.get("vni")] for f in db.get("VXLAN_TUNNEL_MAP", {}).values()]
            return table(["VLAN", "VNI"], rows) + f"\nTotal count : {len(rows)}", 0
        if key == "ip route":
            return self._routes(a[2:]), 0
        if a[:3] in (["ip", "bgp", "summary"], ["bgp", "summary"]) or a[:4] == ["bgp", "ipv4", "unicast", "summary"]:
            return self._bgp_summary("ipv4_unicast", a[3:] if a[0] == "ip" else a[2:]), 0
        if a[:4] == ["bgp", "l2vpn", "evpn", "summary"]:
            return self._bgp_summary("l2vpn_evpn", []), 0
        if key == "vxlan remotevtep":
            cp = self.sim.control_plane()
            rows = []
            if cp is not None:
                tun = next(iter(d.config_db.get("VXLAN_TUNNEL", {}).values()), {})
                seen: dict[str, list[str]] = {}
                for vni, peers in cp.remote_vteps.get(d.name, {}).items():
                    for origin, vtep in peers:
                        seen.setdefault(vtep, []).append(vni)
                rows = [[tun.get("src_ip", "-"), vtep, "EVPN", "oper_up", ",".join(sorted(v))] for vtep, v in seen.items()]
            return table(["SIP", "DIP", "Creation Source", "OperStatus", "VNIs"], rows) + \
                f"\nTotal count : {len(rows)}", 0
        if key == "acl table":
            rows = [[n, f.get("type", "L3"), ",".join(f.get("ports", []) if isinstance(f.get("ports"), list)
                                                     else [f.get("ports", "")]), f.get("policy_desc", n),
                     f.get("stage", "ingress")] for n, f in db.get("ACL_TABLE", {}).items()]
            return table(["Name", "Type", "Binding", "Description", "Stage"], rows), 0
        if key == "acl rule":
            rows = []
            for k, f in db.get("ACL_RULE", {}).items():
                t, _, r = k.partition("|")
                match = " ".join(f"{m}: {v}" for m, v in f.items() if m not in ("PRIORITY", "PACKET_ACTION"))
                rows.append([t, r, f.get("PRIORITY", ""), f.get("PACKET_ACTION", ""), match])
            return table(["Table", "Rule", "Priority", "Action", "Match"], rows), 0
        if key == "qos interface" and len(a) > 2:
            p = a[2]
            qm = db.get("PORT_QOS_MAP", {}).get(p)
            if not qm:
                return f"No QoS map configured on {p}", 0
            lines = [f"{p}:"] + [f"  {k}: {v}" for k, v in qm.items()]
            for k, f in db.get("QUEUE", {}).items():
                if k.split("|")[0] == p:
                    lines.append(f"  queue {k.split('|')[1]}: " + ", ".join(f"{x}={y}" for x, y in f.items()))
            for k, f in db.get("BUFFER_PG", {}).items():
                if k.split("|")[0] == p:
                    lines.append(f"  pg {k.split('|')[1]}: {f.get('profile')}")
            return "\n".join(lines), 0
        if key in ("runningconfiguration all", "running-config all") or a[:1] == ["runningconfiguration"]:
            return json.dumps(db, indent=4, sort_keys=True), 0
        return f'Error: No such command "{" ".join(a)}".\nTry "show -h" or "help" for help.', 2

    def _vlan_of(self, port: str) -> str:
        db = self.dev.config_db
        lag = self.sim.lag()
        pc = lag.group_of(self.device, port)
        if pc:
            return pc
        if any(k.split("|")[0] == port for k in db.get("INTERFACE", {})):
            return "routed"
        tagged = [k for k, f in db.get("VLAN_MEMBER", {}).items()
                  if k.partition("|")[2] == port and f.get("tagging_mode") == "tagged"]
        return "trunk" if tagged else ""

    def _intf_status(self) -> str:
        d: SonicSwitch = self.dev
        rows = []
        for i, p in enumerate(d.port_names):
            f = d.config_db["PORT"][p]
            speed = int(f.get("speed", 0)) // 1000
            rows.append([p, f.get("lanes", ""), f"{speed}G", f.get("mtu", "9100"), "rs", f.get("alias", ""),
                         self._vlan_of(p), "up" if d.port_oper_up(p) else "down", f.get("admin_status", "up"),
                         f"QSFP-DD" if speed >= 400 else "QSFP28"])
        lag = self.sim.lag()
        for pc, f in d.config_db.get("PORTCHANNEL", {}).items():
            g = lag.groups.get((d.name, pc), {})
            rows.append([pc, "N/A", "N/A", f.get("mtu", "9100"), "N/A", "N/A", "routed" if pc in {
                k.split("|")[0] for k in d.config_db.get("PORTCHANNEL_INTERFACE", {})} else "",
                "up" if g.get("oper_up") else "down", f.get("admin_status", "up"), "N/A"])
        return table(["Interface", "Lanes", "Speed", "MTU", "FEC", "Alias", "Vlan", "Oper", "Admin", "Type"], rows)

    def _ip_interfaces(self) -> str:
        d: SonicSwitch = self.dev
        db = d.config_db
        rows = []
        for t, name, ip in l3_addresses(db):
            vrf = db.get(t, {}).get(name, {}).get("vrf_name", "")
            port = name.partition(".")[0]
            up = d.port_oper_up(port) if port in d.port_names else True
            rows.append([name, vrf, ip, f"up/{'up' if up else 'down'}", "N/A", "N/A"])
        return table(["Interface", "Master", "IPv4 address/mask", "Admin/Oper", "BGP Neighbor", "Neighbor IP"], rows)

    def _vlan_brief(self) -> str:
        db = self.dev.config_db
        rows = []
        for v in sorted(db.get("VLAN", {}), key=lambda x: int(x[4:]) if x[4:].isdigit() else 0):
            ips = [k.split("|")[1] for k in db.get("VLAN_INTERFACE", {}) if k.startswith(v + "|")]
            mems = [(k.partition("|")[2], f.get("tagging_mode", "untagged"))
                    for k, f in db.get("VLAN_MEMBER", {}).items() if k.partition("|")[0] == v]
            if not mems:
                rows.append([v[4:], "\n".join(ips), "", ""])
            for i, (p, mode) in enumerate(mems):
                rows.append([v[4:] if i == 0 else "", ips[0] if i == 0 and ips else "", p, mode])
        return table(["VLAN ID", "IP Address", "Ports", "Port Tagging"], rows)

    def _portchannels(self) -> str:
        d: SonicSwitch = self.dev
        lag = self.sim.lag()
        rows = []
        flags = {"bundled": "S", "standby": "D", "suspended": "D", "down": "D"}
        for i, (pc, f) in enumerate(sorted(d.config_db.get("PORTCHANNEL", {}).items()), 1):
            g = lag.groups.get((d.name, pc), {"members": {}, "oper_up": False, "lacp": True})
            proto = f"{'LACP' if g.get('lacp') else 'NONE'}(A)({'Up' if g['oper_up'] else 'Dw'})"
            ports = " ".join(f"{m}({flags.get(s, 'D')})" for m, s in g["members"].items())
            rows.append([f"{i:04d}", pc, proto, ports])
        return ("Flags: A - active, I - inactive, Up - up, Dw - Down, N/A - not available,\n"
                "       S - selected, D - deselected, * - not synced\n" +
                table(["No.", "Team Dev", "Protocol", "Ports"], rows))

    def _mclag(self) -> str:
        d: SonicSwitch = self.dev
        lag = self.sim.lag()
        out = []
        for did, f in d.config_db.get("MCLAG_DOMAIN", {}).items():
            st = lag.mclag.get((d.name, did), {})
            ifs = [k.partition("|")[2] for k in d.config_db.get("MCLAG_INTERFACE", {}) if k.startswith(did + "|")]
            out += [f"Domain ID            : {did}", f"Role                 : "
                    f"{'active' if st.get('peer') and d.name < st['peer'] else 'standby'}",
                    f"Session Status       : {'up' if st.get('state') == 'up' else 'down'}",
                    f"Peer Link Status     : {'up' if st.get('state') == 'up' else 'down'}",
                    f"Source Address       : {f.get('source_ip')}", f"Peer Address         : {f.get('peer_ip')}",
                    f"Peer Link            : {f.get('peer_link')}", f"Peer Switch          : {st.get('peer') or '-'}",
                    f"Number of MLAG Interfaces: {len(ifs)}"]
            for i in ifs:
                up = lag.groups.get((d.name, i), {}).get("oper_up")
                out.append(f"  {i:<16} local:{'up' if up else 'down'}")
            if st.get("reason"):
                out.append(f"Reason               : {st['reason']}")
            out.append("")
        return "\n".join(out) if out else "No MCLAG domain configured"

    def _bgp_summary(self, af: str, rest: list[str]) -> str:
        d: SonicSwitch = self.dev
        cp = self.sim.control_plane()
        vrf = rest[1] if rest[:1] == ["vrf"] and len(rest) > 1 else "default"
        g = d.config_db.get("BGP_GLOBALS", {}).get(vrf)
        if cp is None or g is None:
            return f"% BGP instance not found (VRF {vrf})"
        rows = []
        for s in cp.sessions:
            if s.device != d.name or s.vrf != vrf:
                continue
            up = s.state == "Established"
            pfx = s.received.get(af, 0) if up and af in s.afs else ("(Policy)" if up else s.state)
            rows.append([s.neighbor, 4, s.remote_asn or "-", s.peer or "-", "up" if up else "never", pfx,
                         s.reason or ""])
        head = (f"{'IPv4 Unicast' if af == 'ipv4_unicast' else 'L2VPN EVPN'} Summary:\n"
                f"BGP router identifier {g.get('router_id', '-')}, local AS number {g.get('local_asn')} vrf-id 0\n"
                f"Peers {len(rows)}\n")
        return head + table(["Neighbor", "V", "AS", "Peer", "Up/Down", "State/PfxRcd", "Reason"], rows)

    def _routes(self, a: list[str]) -> str:
        d: SonicSwitch = self.dev
        db = d.config_db
        want = a[1] if a[:1] == ["vrf"] and len(a) > 1 else "default"
        cp = self.sim.control_plane()
        if cp is not None and cp.speaks(d.name, want):
            lines = ["Codes: K - kernel route, C - connected, S - static, B - BGP, > - selected, * - FIB",
                     f"VRF {want}:", ""]
            for p, r in sorted(cp.rib.get((d.name, want), {}).items(), key=lambda kv: kv[1].prefix):
                tag = r.proto
                if r.proto in ("C", "H"):
                    lines.append(f"C>* {p} is directly connected, {r.nexthops[0].iface}")
                    continue
                dist = "20/0" if r.proto == "B" else "1/0"
                for i, nh in enumerate(r.nexthops):
                    via = f"via {nh.iface}" if nh.kind == "iface" else (f"via {nh.vtep} (vxlan, {nh.device})"
                                                                      if nh.kind == "vxlan" else f"via {nh.ip}")
                    lead = f"{tag}>* {p} [{dist}]" if i == 0 else " " * (len(p) + len(dist) + 7) + "*"
                    lines.append(f"{lead} {via}")
            return "\n".join(lines)
        lines = ["Codes: K - kernel route, C - connected, S - static, B - BGP", ""]
        for t, name, ip in l3_addresses(db):
            if (db.get(t, {}).get(name, {}).get("vrf_name") or "default") == want:
                lines.append(f"C>* {ipaddress.ip_interface(ip).network} is directly connected, {name}")
        for k, f in db.get("STATIC_ROUTE", {}).items():
            vrf, _, prefix = k.partition("|")
            if vrf == want:
                for nh in str(f.get("nexthop", "")).split(","):
                    lines.append(f"S>* {prefix} [1/0] via {nh}")
        return "\n".join(lines)

    # ---- config --------------------------------------------------------------
    def _commit(self, mutate: Callable[[dict], None]) -> tuple[str, int]:
        d: SonicSwitch = self.dev
        db = copy.deepcopy(d.config_db)
        try:
            mutate(db)
            d.commit(db)
        except RestconfError as e:
            return f"Error: {e.message}", 1
        except ValueError as e:
            return f"Error: {e}", 1
        return "", 0

    @staticmethod
    def _vlan(v: str) -> str:
        v = v[4:] if v.lower().startswith("vlan") else v
        if not v.isdigit():
            raise ValueError(f"invalid VLAN id {v}")
        return f"Vlan{int(v)}"

    def config(self, a: list[str]) -> tuple[str, int]:
        usage = 'Error: incomplete command. Try "help".'
        if not a:
            return usage, 2
        if a[0] == "save":
            return "Running command: /usr/local/bin/sonic-cfggen -d --print-data > /etc/sonic/config_db.json\n" \
                   "(fabric-sim: running config is the only config; nothing to save)", 0
        if a[:2] == ["vlan", "add"] and len(a) > 2:
            v = self._vlan(a[2])
            return self._commit(lambda db: db.setdefault("VLAN", {}).__setitem__(v, {"vlanid": v[4:]}))
        if a[:2] == ["vlan", "del"] and len(a) > 2:
            v = self._vlan(a[2])

            def rm(db):
                if v not in db.get("VLAN", {}):
                    raise ValueError(f"{v} does not exist")
                del db["VLAN"][v]
            return self._commit(rm)
        if a[:2] == ["vlan", "member"] and len(a) > 3:
            op, rest = a[2], [x for x in a[3:] if x not in ("-u", "--untagged")]
            untagged = "-u" in a or "--untagged" in a
            if len(rest) < 2:
                return usage, 2
            v, port = self._vlan(rest[0]), rest[1]
            key = f"{v}|{port}"
            if op == "add":
                return self._commit(lambda db: db.setdefault("VLAN_MEMBER", {}).__setitem__(
                    key, {"tagging_mode": "untagged" if untagged else "tagged"}))
            if op == "del":
                def rm(db):
                    if key not in db.get("VLAN_MEMBER", {}):
                        raise ValueError(f"{port} is not a member of {v}")
                    del db["VLAN_MEMBER"][key]
                return self._commit(rm)
        if a[:1] == ["interface"] and len(a) > 2:
            return self._config_interface(a[1:])
        if a[:1] == ["vrf"] and len(a) > 2:
            if a[1] == "add":
                return self._commit(lambda db: db.setdefault("VRF", {}).__setitem__(a[2], {}))
            if a[1] == "del":
                return self._commit(lambda db: db.get("VRF", {}).pop(a[2]))
        if a[:1] == ["portchannel"] and len(a) > 2:
            if a[1] == "add":
                ml = a[a.index("--min-links") + 1] if "--min-links" in a else "1"
                return self._commit(lambda db: db.setdefault("PORTCHANNEL", {}).__setitem__(
                    a[2], {"admin_status": "up", "min_links": ml, "mtu": "9100"}))
            if a[1] == "del":
                return self._commit(lambda db: db.get("PORTCHANNEL", {}).pop(a[2]))
            if a[1] == "member" and len(a) > 4:
                key = f"{a[3]}|{a[4]}"
                if a[2] == "add":
                    return self._commit(lambda db: db.setdefault("PORTCHANNEL_MEMBER", {}).__setitem__(key, {}))
                if a[2] == "del":
                    return self._commit(lambda db: db.get("PORTCHANNEL_MEMBER", {}).pop(key))
        return f'Error: No such command "config {" ".join(a)}".\nTry "help".', 2

    def _config_interface(self, a: list[str]) -> tuple[str, int]:
        d: SonicSwitch = self.dev

        def table_for(ifname: str) -> str:
            if VLAN_RE.match(ifname):
                return "VLAN_INTERFACE"
            if ifname.startswith("PortChannel"):
                return "PORTCHANNEL_INTERFACE"
            if ifname.startswith("Loopback"):
                return "LOOPBACK_INTERFACE"
            return "INTERFACE"

        if a[0] in ("startup", "shutdown"):
            port = a[1]
            if port not in d.port_names:
                return f"Error: Interface {port} is invalid", 1
            return self._commit(lambda db: db["PORT"][port].__setitem__(
                "admin_status", "up" if a[0] == "startup" else "down"))
        if a[0] == "mtu" and len(a) > 2:
            return self._commit(lambda db: db["PORT"][a[1]].__setitem__("mtu", a[2]))
        if a[:2] == ["ip", "add"] and len(a) > 3:
            ifname, ip = a[2], a[3]
            t = table_for(ifname)

            def add(db):
                ipaddress.ip_interface(ip)
                ent = db.setdefault(t, {})
                ent.setdefault(ifname, {})
                ent[f"{ifname}|{ip}"] = {}
            return self._commit(add)
        if a[:2] == ["ip", "remove"] and len(a) > 3:
            ifname, ip = a[2], a[3]
            t = table_for(ifname)

            def rm(db):
                ent = db.get(t, {})
                if f"{ifname}|{ip}" not in ent:
                    raise ValueError(f"{ip} is not configured on {ifname}")
                del ent[f"{ifname}|{ip}"]
                if not any(k.startswith(ifname + "|") for k in ent) and not ent.get(ifname):
                    ent.pop(ifname, None)
            return self._commit(rm)
        if a[:2] == ["vrf", "bind"] and len(a) > 3:
            ifname, vrf = a[2], a[3]
            return self._commit(lambda db: db.setdefault(table_for(ifname), {}).setdefault(ifname, {})
                                .__setitem__("vrf_name", vrf))
        return 'Error: No such command. Try "help".', 2


# ==================================================================================
# Junos
# ==================================================================================

class JunosShell(Shell):
    style = "junos"

    def __init__(self, *a: Any, **kw: Any):
        super().__init__(*a, **kw)
        self.config_mode = False
        self.exclusive = False
        self.edit_path: list[str] = []
        self.system = ROOT  # "set cli logical-system X" / "set cli tenant X"

    def banner(self) -> str:
        return f"--- JUNOS {self.dev.version} built 2024-01-01 00:00:00 UTC (simulated by fabric-sim)\n"

    def prompt(self) -> str:
        host = jc.value(self.dev.committed, "system", "host-name") or self.device
        if self.system != ROOT:
            host += f":{self.system[1]}"
        if self.config_mode:
            where = "[edit" + (" " + " ".join(self.edit_path) if self.edit_path else "") + "]"
            return f"\n{where}\n{self.user}@{host}# "
        return f"{self.user}@{host}> "

    def candidates(self, words: list[str]) -> set[str]:
        return completion.junos_candidates(self, words)

    def format_choices(self, choices: list[str], width: int = 80) -> str:
        return "\n".join(["Possible completions:", *(f"  {c}" for c in choices)])

    def _rpc(self, name: str, params: dict[str, str] | None = None, body: str = "") -> Any:
        return self.dev.rpc(name, params or {}, body, self.user)

    def exec(self, cmd: str) -> tuple[str, int]:
        try:
            argv = shlex.split(cmd)
        except ValueError as e:
            return f"error: syntax error: {e}", 1
        if not argv:
            return "", 0
        if argv[0] in ("?", "help"):
            return self._help(), 0
        if self.config_mode:
            return self._config(argv, cmd)
        if argv[0] in ("exit", "quit", "logout"):
            raise ShellExit()
        if argv[0] in ("configure", "edit"):
            if len(argv) > 1 and argv[1] == "exclusive":
                try:
                    self._rpc("lock-configuration")
                except JunosRpcError as e:
                    return f"error: {e.message}", 1
                self.exclusive = True
            self.config_mode = True
            warn = ""
            if not jc.same(self.dev.candidate, self.dev.committed):
                warn = "The configuration has been changed but not committed\n"
            return warn + "Entering configuration mode", 0
        if argv[0] == "show":
            return self._show(argv[1:])
        if argv[:2] in (["set", "cli"], ["clear", "cli"]):
            return self._cli_context(argv)
        if argv[:2] == ["request", "system"]:
            return "error: not supported by the simulator", 1
        return f"\n{' ' * 0}^\nunknown command.", 1

    def run(self, line: str) -> tuple[str, int]:
        # "| display set" / "| compare" are Junos modifiers, not text filters.
        parts = [p.strip() for p in re.split(r"\s\|\s?", line.strip())]
        mods = [p for p in parts[1:] if p.startswith(("display", "compare"))]
        filters = [p for p in parts[1:] if p not in mods]
        self.mods = mods
        base = parts[0]
        if filters:
            base_out, status = super().run(base)
            return apply_pipes(base_out, filters, self.style), status
        return super().run(base)

    mods: list[str] = []

    def _cli_context(self, argv: list[str]) -> tuple[str, int]:
        kind = {w: k for k, w in SYSTEM_WORDS.items()}.get(argv[2] if len(argv) > 2 else "")
        if kind is None:
            return "\nsyntax error, expecting <logical-system|tenant>.", 1
        word = SYSTEM_WORDS[kind]
        if argv[0] == "clear":
            self.system = ROOT
            return f"Cleared default {word.replace('-', ' ')}", 0
        if len(argv) < 4:
            return f"error: missing {word} name", 1
        if argv[3] not in jc.node(self.dev.committed, SYSTEM_KEYS[kind]):
            return f"error: {word} {argv[3]} does not exist", 1
        self.system = (kind, argv[3])
        return f"{word.replace('-', ' ').capitalize()}: {argv[3]}", 0

    def _context_path(self) -> list[str]:
        return [] if self.system == ROOT else [SYSTEM_KEYS[self.system[0]], self.system[1]]

    def _scope_args(self, a: list[str]) -> tuple[list[str], dict[str, str]]:
        """Strip 'logical-system X' / 'tenant X' from a show command; default to the CLI context."""
        words, params = list(a), {}
        for word in SYSTEM_WORDS.values():
            if word in words and words.index(word) + 1 < len(words):
                i = words.index(word)
                params[word] = words[i + 1]
                del words[i:i + 2]
        if not params and self.system != ROOT:
            params[SYSTEM_WORDS[self.system[0]]] = self.system[1]
        return words, params

    @staticmethod
    def _system_header(fw: SrxFirewall, system: tuple[str, str]) -> list[str]:
        if system == ROOT:
            return []
        return ["", f"{SYSTEM_WORDS[system[0]].replace('-', ' ').capitalize()}: {system[1]}"]

    def _help(self) -> str:
        if self.config_mode:
            return ("Configuration mode (simulated):\n  set <statement>        delete <statement>\n"
                    "  edit <path> / up / top  show [| display set] [| compare]\n"
                    "  commit [check] [comment \"text\"] [and-quit]\n  rollback [n]           run <operational command>\n"
                    "  exit / quit")
        return ("Operational mode (simulated):\n  show version | show interfaces terse | show security zones\n"
                "  show security policies | show route | show lldp neighbors | show system commit\n"
                "  show configuration [| display set] | show chassis hardware\n"
                "  ... logical-system <name|all> | ... tenant <name|all>\n"
                "  set cli logical-system <name> | set cli tenant <name> | clear cli logical-system|tenant\n"
                "  configure [exclusive] | exit\n  Pipes: | match <re> | except <re> | count | display set")

    def _show(self, a: list[str]) -> tuple[str, int]:
        fw: SrxFirewall = self.dev
        a, params = self._scope_args(a)
        try:
            systems = fw.scope(params)
        except JunosRpcError as e:
            return f"error: {e.message}", 1
        scoped = bool(params)
        key = " ".join(a)
        if key.startswith("configuration"):
            path = a[1:]
            full = self._context_path() + path
            tree = jc.node(fw.committed, *full) if full else fw.committed
            if any(m.startswith("display set") for m in self.mods):
                prefix = " ".join(path)
                return "\n".join(("set " + prefix + line[3:]) if prefix else line
                                 for line in jc.to_set_commands(tree).splitlines()), 0
            return jc.to_text(tree), 0
        if key == "version":
            return (f"Hostname: {jc.value(fw.committed, 'system', 'host-name') or fw.name}\n"
                    f"Model: {fw.model.lower()}\nJunos: {fw.version}\n"
                    f"JUNOS Software Release [{fw.version}]"), 0
        if key in ("interfaces terse", "interfaces"):
            rows = []
            units = [u for u in fw.units() if not scoped or u["system"] in systems]
            lt = [LT_IFNAME] if any(u["phys"] == LT_IFNAME for u in units) else []
            for ifname in fw.phys_interfaces + lt:
                admin = "up" if fw.port_admin_up(ifname) else "down"
                link = "up" if fw.port_oper_up(ifname) else "down"
                rows.append([ifname, admin, link, "", ""])
                for u in units:
                    if u["phys"] == ifname:
                        addrs = [str(x) for x in u["addresses"]] or [""]
                        for i, ad in enumerate(addrs):
                            rows.append([u["name"] if i == 0 else "", admin if i == 0 else "",
                                         link if i == 0 else "", "inet" if ad else "", ad])
            return table(["Interface", "Admin", "Link", "Proto", "Local"], rows, sep="   "), 0
        if key == "security zones":
            out = []
            for system in systems:
                tree = fw.system_tree(system, fw.committed)
                out += self._system_header(fw, system)
                for z, zcfg in jc.node(tree, "security", "zones", "security-zone").items():
                    ifs = list(jc.node(zcfg, "interfaces"))
                    out += ["", f"Security zone: {z}", "  Send reset for non-SYN session TCP packets: Off",
                            f"  Interfaces bound: {len(ifs)}", "  Interfaces:"] + [f"    {i}" for i in ifs]
            return "\n".join(out) or "No security zones configured", 0
        if key == "security policies":
            out = []
            for system in systems:
                tree = fw.system_tree(system, fw.committed)
                out += self._system_header(fw, system)
                for fz, fcfg in jc.node(tree, "security", "policies", "from-zone").items():
                    for tz in jc.node(fcfg, "to-zone"):
                        out.append(f"From zone: {fz}, To zone: {tz}")
                        for i, p in enumerate(fw.policies(fz, tz, system), 1):
                            out += [f"  Policy: {p['name']}, State: enabled, Index: {i}, Scope Policy: 0, "
                                    f"Sequence number: {i}",
                                    f"    Source addresses: {', '.join(p['source'])}",
                                    f"    Destination addresses: {', '.join(p['destination'])}",
                                    f"    Applications: {', '.join(p['application'])}",
                                    f"    Action: {p['action']}"]
            out.append("Default policy: deny-all")
            return "\n".join(out), 0
        if key.startswith("route"):
            res = self._rpc("get-route-information", params)
            out = []
            shown: tuple[str, str] | None = None
            for tbl in res["route-information"][0].get("route-table", []):
                name = tbl["table-name"][0]["data"]
                rts = tbl.get("rt", [])
                system = next(((k, tbl[f"{w}-name"][0]["data"]) for k, w in SYSTEM_WORDS.items()
                               if f"{w}-name" in tbl), ROOT)
                if system != shown:
                    out += self._system_header(fw, system)
                    shown = system
                out += ["", f"{name}: {len(rts)} destinations, {len(rts)} routes ({len(rts)} active, 0 holddown, 0 hidden)",
                        "+ = Active Route, - = Last Active, * = Both", ""]
                for rt in rts:
                    e = rt["rt-entry"][0]
                    proto = e["protocol-name"][0]["data"]
                    nh = e["nh"][0]
                    via = nh.get("via", nh.get("to", nh.get("local-interface", [{"data": ""}])))[0]["data"]
                    out.append(f"{rt['rt-destination'][0]['data']:<20}*[{proto}/0] > {'via' if 'via' in nh else 'to'} {via}")
            return "\n".join(out), 0
        if key in ("lldp neighbors",):
            rows = []
            for ifname in fw.phys_interfaces:
                n = fw.lldp_neighbor(ifname)
                if n:
                    rows.append([ifname, "-", n["chassis_id"], n["port_id"], n["system_name"]])
            return table(["Local Interface", "Parent Interface", "Chassis Id", "Port info", "System Name"], rows), 0
        if key.startswith("security nat"):
            kind = a[2] if len(a) > 2 else ""
            if kind not in ("source", "destination", "static"):
                return "\nsyntax error, expecting <source|destination|static>.", 1
            out = []
            for r in (r for system in systems for r in fw.nat_rules(kind, system=system)):
                out += [f"{kind.capitalize()} NAT rule: {r['name']:<24} Rule-set: {r['rule_set']}",
                        f"  From {'zone' if r['from_zone'] else 'interface'}         : {', '.join(r['from_zone'] or r['from_interface'])}"]
                if r["to_zone"]:
                    out.append(f"  To zone              : {', '.join(r['to_zone'])}")
                out += [f"  Source addresses     : {', '.join(r['src'])}",
                        f"  Destination addresses: {', '.join(r['dst'])}" + (f"  port {r['dst_port']}" if r["dst_port"] else ""),
                        f"  Action               : {r['action']}" + (f" {r['pool'] or r['prefix']}" if r['pool'] or r['prefix'] else ""), ""]
            for unit, ip in fw.proxy_arp(systems) if kind != "source" else []:
                out.append(f"  proxy-arp {unit} {ip}")
            return "\n".join(out) or f"No {kind} NAT rules configured", 0
        if key == "system commit":
            return "\n".join(f"{i}   {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(h['time']))} by {h['user']} via cli"
                             + (f"\n    {h['log']}" if h.get("log") else "") for i, h in enumerate(fw.history)), 0
        if key == "chassis hardware":
            return table(["Item", "Version", "Part number", "Serial number", "Description"],
                         [["Chassis", "", "", fw.serial, fw.model]]), 0
        return "\nsyntax error, expecting <command>.", 1

    def _full(self, words: list[str]) -> list[str]:
        return self._context_path() + self.edit_path + words

    def _config(self, argv: list[str], raw: str) -> tuple[str, int]:
        fw: SrxFirewall = self.dev
        verb = argv[0]
        try:
            if verb in ("set", "delete"):
                if len(argv) < 2 and verb == "set":
                    return "error: missing statement", 1
                stmt = " ".join(shlex.quote(w) for w in self._full(argv[1:]))
                res = self._rpc("load-configuration", {"format": "set", "action": "set"}, f"{verb} {stmt}")
                warn = res["load-configuration-results"][0].get("rpc-warning")
                if warn:
                    return "warning: statement not found", 0
                return "", 0
            if verb == "edit":
                self.edit_path = self.edit_path + argv[1:]
                return "", 0
            if verb == "up":
                self.edit_path = self.edit_path[:-1]
                return "", 0
            if verb == "top":
                self.edit_path = []
                return "", 0
            if verb == "show":
                raw = raw + " " + " ".join(self.mods)
                if "compare" in raw:
                    return self._rpc("get-configuration", {"compare": "rollback", "rollback": "0"}).body.decode().rstrip(), 0
                where = self._context_path() + self.edit_path
                tree = jc.node(fw.candidate, *where) if where else fw.candidate
                for w in argv[1:]:
                    if w == "|":
                        break
                    tree = tree.get(w, {})
                if "display set" in raw:
                    return jc.to_set_commands(tree), 0
                return jc.to_text(tree), 0
            if verb == "commit":
                params: dict[str, str] = {}
                if "check" in argv:
                    params["check"] = ""
                if "comment" in argv and argv.index("comment") + 1 < len(argv):
                    params["log"] = argv[argv.index("comment") + 1]
                self._rpc("commit-configuration", params)
                if "check" in argv:
                    return "configuration check succeeds", 0
                msg = "commit complete"
                if "and-quit" in argv:
                    self._leave()
                    msg += "\nExiting configuration mode"
                return msg, 0
            if verb == "rollback":
                n = argv[1] if len(argv) > 1 else "0"
                self._rpc("load-configuration", {"rollback": n})
                return "load complete", 0
            if verb == "run":
                return self._show(argv[2:]) if argv[1:2] == ["show"] else ("error: only 'run show ...'", 1)
            if verb in ("exit", "quit"):
                if self.edit_path and argv[1:] != ["configuration-mode"]:
                    self.edit_path = self.edit_path[:-1]
                    return "", 0
                changed = fw.candidate != fw.committed
                self._leave()
                return ("warning: exiting with uncommitted changes\n" if changed and not self.exclusive
                        else "") + "Exiting configuration mode", 0
        except JunosRpcError as e:
            msg = e.message.replace("commit failed: ", "")
            errors = "\n".join(f"error: {m.strip()}" for m in msg.split("; "))
            if verb == "commit":
                errors += "\nerror: configuration check-out failed"
            return errors, 1
        return f"\n^\nunknown command: {verb}", 1

    def _leave(self) -> None:
        if self.exclusive:
            fw: SrxFirewall = self.dev
            fw.candidate = copy.deepcopy(fw.committed)  # exclusive mode discards uncommitted changes
            self._rpc("unlock-configuration")
            self.exclusive = False
        self.config_mode = False
        self.edit_path = []


# ==================================================================================
# Linux (GPU nodes, hosts)
# ==================================================================================

class LinuxShell(Shell):
    style = "unix"

    def candidates(self, words: list[str]) -> set[str]:
        return completion.linux_candidates(self, words)

    def banner(self) -> str:
        ep = self.dev
        osname = ep.os["image"] if isinstance(ep, Server) else "Ubuntu 24.04 LTS"
        return (f"Welcome to {osname} (GNU/Linux 6.8.0-49-generic x86_64)\n\n"
                f" * Simulated by fabric-sim. Type 'help' for the supported commands.\n")

    def prompt(self) -> str:
        return f"{self.user}@{self.device}:~{'#' if self.user == 'root' else '$'} "

    HELP = """Supported commands (simulated):
  hostname | whoami | uname -a | uptime | cat /etc/os-release | lscpu | free -g | nproc
  nvidia-smi [-L | topo -m | nvlink -s] | rocm-smi | lldpctl | ibv_devices
  lsblk | nvme list
  ip [-br] addr|link [show [dev X]] | ip route
  ip addr add <cidr> dev <nic[.vlan]> | ip addr del <cidr> dev <nic> | ip addr flush dev <nic>
  ip route add default via <gw> [dev <nic>] | ip route del default
  ip link set dev <nic> mtu <n> | ip link add link <nic> name <nic>.<vid> type vlan id <vid>
  ip link add <bond> type bond [mode 802.3ad|active-backup|balance-xor]
  ip link set <nic> master <bond> | ip link set <nic> nomaster | ip link del <bond>
  cat /proc/net/bonding/<bond>
  mlnx_qos -i <nic> [--trust dscp|pcp] [--pfc 0,0,0,1,0,0,0,0]
  echo 1 > /sys/class/net/<nic>/ecn/roce_np/enable/<prio>
  ping [-c N] [-I nic] <ip|host> | traceroute <ip|host> | exit
  Pipes: | grep [-i|-v] <re> | head -n N | tail -n N | wc -l"""

    def exec(self, cmd: str) -> tuple[str, int]:
        ep: EndpointDevice = self.dev
        if not ep.is_operational():
            raise ShellExit("Connection to host lost (powered off)")
        redirect = None
        if ">" in cmd and cmd.strip().startswith("echo"):
            cmd, _, redirect = cmd.partition(">")
            redirect = redirect.strip()
        try:
            argv = shlex.split(cmd)
        except ValueError as e:
            return f"-bash: syntax error: {e}", 2
        while argv and argv[0] == "sudo":
            argv = argv[1:]
        if not argv:
            return "", 0
        c = argv[0]
        if c in ("exit", "logout"):
            raise ShellExit()
        if c in ("help", "?"):
            return self.HELP, 0
        if c == "echo":
            if redirect:
                return self._sysfs_write(redirect, " ".join(argv[1:]))
            return " ".join(argv[1:]), 0
        if c == "hostname":
            return ep.name, 0
        if c == "whoami":
            return self.user, 0
        if c == "uname":
            return (f"Linux {ep.name} 6.8.0-49-generic #49-Ubuntu SMP x86_64 x86_64 x86_64 GNU/Linux"
                    if "-a" in argv else "Linux"), 0
        if c == "uptime":
            return f" up {int((time.time() - self.sim.started) // 60)} min,  1 user,  load average: 0.08, 0.03, 0.01", 0
        if c == "nproc":
            return str(getattr(ep, "cpu_sockets", 1) * getattr(ep, "cpu_cores", 4) * 2), 0
        if c == "free":
            mem = getattr(ep, "memory_gib", 16)
            return table(["", "total", "used", "free", "shared", "buff/cache", "available"],
                         [["Mem:", mem, 12, mem - 14, 0, 2, mem - 12], ["Swap:", 0, 0, 0, "", "", ""]]), 0
        if c == "lscpu":
            return (f"Architecture:            x86_64\nModel name:              {getattr(ep, 'cpu_model', 'Virtual CPU')}\n"
                    f"Socket(s):               {getattr(ep, 'cpu_sockets', 1)}\n"
                    f"Core(s) per socket:      {getattr(ep, 'cpu_cores', 4)}\nThread(s) per core:      2"), 0
        if c == "cat":
            return self._cat(argv[1:])
        if c == "nvidia-smi":
            return self._nvidia_smi(argv[1:])
        if c == "rocm-smi":
            return self._rocm_smi()
        if c == "lsblk":
            return self._lsblk(), 0
        if c == "nvme":
            return self._nvme(argv[1:])
        if c == "lldpctl":
            out = ["-------------------------------------------------------------------------------",
                   "LLDP neighbors:", "-------------------------------------------------------------------------------"]
            for nic in ep.nics:
                n = ep.lldp_neighbor(nic)
                if n:
                    out += [f"Interface:    {nic}, via: LLDP", "  Chassis:",
                            f"    ChassisID:    mac {n['chassis_id']}", f"    SysName:      {n['system_name']}",
                            f"    SysDescr:     {n['system_description']}", "  Port:",
                            f"    PortID:       ifname {n['port_id']}",
                            "-------------------------------------------------------------------------------"]
            return "\n".join(out), 0
        if c == "ibv_devices":
            rows = [[f"mlx5_{i}", n["mac"].replace(":", "")[:16].ljust(16, "0")]
                    for i, n in enumerate(n for n in ep.nics.values() if n.get("role") in ("backend", "storage"))]
            return table(["device", "node GUID"], rows, sep="    "), 0
        if c == "ip":
            return self._ip(argv[1:])
        if c == "mlnx_qos":
            return self._mlnx_qos(argv[1:])
        if c == "ping":
            return self._ping(argv[1:])
        if c == "traceroute":
            return self._traceroute(argv[1:])
        return f"{c}: command not found", 127

    # ---- disks ---------------------------------------------------------------
    def _lsblk(self) -> str:
        def size(n: int) -> str:
            x, units = float(n), iter("BKMGTP")
            unit = next(units)
            while x >= 1024:
                x, unit = x / 1024, next(units)
            return f"{x:.1f}".removesuffix(".0") + unit

        disks = getattr(self.dev, "disks", [])
        scsi = sum(d["type"] != "nvme" for d in disks)  # numbered after them, as a separate block major
        rows = [[d["name"], f"259:{i - scsi}" if d["type"] == "nvme" else f"{8 if i < 16 else 64 + i // 16}:{i % 16 * 16}", "0",
                 size(d["size_bytes"]), "0", "disk", ""]
                for i, d in enumerate(sorted(disks, key=lambda d: d["type"] == "nvme"))]
        return table(["NAME", "MAJ:MIN", "RM", "SIZE", "RO", "TYPE", "MOUNTPOINTS"], rows) if rows else ""

    def _nvme(self, a: list[str]) -> tuple[str, int]:
        if a != ["list"]:
            return "usage: nvme list", 1
        rows = [[f"/dev/{d['name']}", d["serial"], d["model"], "1",
                 f"0.00 B / {d['size_bytes'] / 10**12:.2f} TB", "512 B + 0 B"]
                for d in getattr(self.dev, "disks", []) if d["type"] == "nvme"]
        return table(["Node", "SN", "Model", "Namespace", "Usage", "Format"], rows), 0

    # ---- helpers -------------------------------------------------------------
    def _nic(self, name: str) -> tuple[str, int | None]:
        base, _, vid = name.partition(".")
        ep: EndpointDevice = self.dev
        if base not in ep.nics and base not in ep.bonds:
            raise ValueError(f'Cannot find device "{name}"')
        return base, int(vid) if vid.isdigit() else None

    def _iface(self, name: str) -> dict[str, Any]:
        ep: EndpointDevice = self.dev
        return ep.nics.get(name) or ep.bonds[name]

    def _cat(self, a: list[str]) -> tuple[str, int]:
        ep: EndpointDevice = self.dev
        if not a:
            return "", 0
        f = a[0]
        if f == "/etc/os-release":
            img = ep.os["image"] if isinstance(ep, Server) else "ubuntu-24.04"
            ver = img.split("-")[-1]
            return f'PRETTY_NAME="{img}"\nNAME="{img.split("-")[0].capitalize()}"\nVERSION_ID="{ver}"\nID={img.split("-")[0]}', 0
        if f == "/etc/hostname":
            return ep.name, 0
        m = re.match(r"/proc/net/bonding/(\S+)", f)
        if m and m.group(1) in ep.bonds:
            b = ep.bond_status(m.group(1))
            mode = {"802.3ad": "IEEE 802.3ad Dynamic link aggregation", "active-backup": "fault-tolerance (active-backup)",
                    "balance-xor": "load balancing (xor)"}[b["mode"]]
            out = ["Ethernet Channel Bonding Driver: v6.8.0", "", f"Bonding Mode: {mode}",
                   f"MII Status: {'up' if b['oper_up'] else 'down'}", f"LACP rate: {b.get('lacp_rate', 'fast')}", ""]
            for mname in b["members"]:
                st = b["member_state"][mname]
                out += [f"Slave Interface: {mname}", f"MII Status: {'down' if st == 'down' else 'up'}",
                        f"Permanent HW addr: {ep.nics[mname]['mac']}",
                        f"Aggregator state: {st}", ""]
            return "\n".join(out), 0
        return f"cat: {f}: No such file or directory", 1

    def _sysfs_write(self, path: str, val: str) -> tuple[str, int]:
        m = re.match(r"/sys/class/net/([^/]+)/ecn/roce_(?:np|rp)/enable/(\d)", path)
        if not m:
            return f"-bash: {path}: Permission denied", 1
        nic, _prio = m.groups()
        ep: EndpointDevice = self.dev
        if nic not in ep.nics:
            return f"-bash: {path}: No such file or directory", 1
        ep.set_nic_qos(nic, {"ecn": val.strip() == "1"})
        return "", 0

    def _nvidia_smi(self, a: list[str]) -> tuple[str, int]:
        ep = self.dev
        if not isinstance(ep, GpuNode) or not ep.gpus or ep.gpu_info["vendor"] != "NVIDIA":
            return ("NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver."
                    if isinstance(ep, GpuNode) and ep.gpus and ep.gpu_info["vendor"] == "AMD"
                    else "nvidia-smi: command not found"), 127 if not isinstance(ep, GpuNode) else 9
        if "-L" in a:
            return "\n".join(f"GPU {g['index']}: {g['name']} (UUID: {g['uuid']})" for g in ep.gpus), 0
        if a[:1] == ["nvlink"]:
            return self._nvidia_smi_nvlink(), 0
        if a[:1] == ["topo"]:
            return self._nvidia_smi_topo(), 0
        info = ep.agent_info()
        W = "+-----------------------------------------+------------------------+----------------------+"
        lines = ["+-----------------------------------------------------------------------------------------+",
                 f"| NVIDIA-SMI {info['driver_version']:<23}Driver Version: {info['driver_version']:<15}"
                 f"CUDA Version: {info['cuda_version']:<9}|",
                 "|-----------------------------------------+------------------------+----------------------+",
                 "| GPU  Name                 Persistence-M | Bus-Id          Disp.A | Volatile Uncorr. ECC |",
                 "| Fan  Temp   Perf          Pwr:Usage/Cap |           Memory-Usage | GPU-Util  Compute M. |",
                 "|=========================================+========================+======================|"]
        for g in ep.gpus:
            name = g["name"][:24]
            bus = f"0000{g['pci_bus_id']} Off"
            pwr = f"{int(g['power_draw_w'])}W / {g['power_limit_w']}W"
            mem = f"{g['memory_used_mib']}MiB / {g['memory_total_mib']}MiB"
            util = f"{g['utilization_pct']}%"
            lines.append(f"| {g['index']:>3}  {name:<24}{'On':>10} | {bus:>22} | {'0':>20} |")
            lines.append(f"| N/A   {g['temperature_c']:>2}C    P0{pwr:>24} | {mem:>22} | {util:>8}{'Default':>12} |")
            lines.append(W)
        lines += ["", "+-----------------------------------------------------------------------------------------+",
                  "| Processes:                                                                              |",
                  "|  GPU   GI   CI              PID   Type   Process name                        GPU Memory |",
                  "|=========================================================================================|",
                  "|  No running processes found                                                             |",
                  "+-----------------------------------------------------------------------------------------+"]
        return "\n".join(lines), 0

    def _nvidia_smi_nvlink(self) -> str:
        nv = self.dev.gpu_info.get("nvlink")
        out = []
        for g in self.dev.gpus:
            out.append(f"GPU {g['index']}: {g['name']} (UUID: {g['uuid']})")
            out += ([f"\t Link {i}: {nv['link_gbs']} GB/s" for i in range(nv["links"])] if nv else
                    ["NVML: Unable to retrieve NVLink information as all links are inActive"])
        return "\n".join(out)

    def _nvidia_smi_topo(self) -> str:
        """`nvidia-smi topo -m`: how the GPUs and RDMA NICs of this server connect to each other."""
        ep: GpuNode = self.dev
        nv = ep.gpu_info.get("nvlink")
        nics = [n["name"] for n in ep.nics.values() if n.get("role") in ("backend", "storage")]
        gpus, sockets = len(ep.gpus), max(1, ep.cpu_sockets)

        def place(kind: str, i: int) -> tuple[int, int]:  # (socket, PCIe switch); NIC i sits next to GPU i
            return min(i * sockets // gpus, sockets - 1), i

        items = [("GPU", i) for i in range(gpus)] + [("NIC", i) for i in range(len(nics))]
        rows = []
        for a in items:
            row = [f"{a[0]}{a[1]}"]
            for b in items:
                (sa, pa), (sb, pb) = place(*a), place(*b)
                row.append(" X " if a == b else f"NV{nv['links']}" if nv and a[0] == b[0] == "GPU"
                           else "PIX" if pa == pb else "NODE" if sa == sb else "SYS")
            rows.append(row)
        head = [""] + [r[0] for r in rows]
        out = ["\t".join(r) for r in [head, *rows]]
        out += ["", "Legend:", "", "  X    = Self",
                "  SYS  = Connection traversing PCIe as well as the SMP interconnect between NUMA nodes",
                "  NODE = Connection traversing PCIe as well as the interconnect between PCIe Host Bridges within a NUMA node",
                "  PIX  = Connection traversing at most a single PCIe bridge",
                "  NV#  = Connection traversing a bonded set of # NVLinks"]
        if nics:
            out += ["", "NIC Legend:", ""] + [f"  NIC{i}: {n}" for i, n in enumerate(nics)]
        return "\n".join(out)

    def _rocm_smi(self) -> tuple[str, int]:
        ep = self.dev
        if not isinstance(ep, GpuNode) or ep.gpu_info["vendor"] != "AMD":
            return "rocm-smi: command not found", 127
        rows = [[g["index"], f"{g['temperature_c']}.0°C", f"{g['power_draw_w']}W", "auto", f"{g['power_limit_w']}W",
                 "0%", f"{g['utilization_pct']}%"] for g in ep.gpus]
        return ("========================================= ROCm System Management Interface =========================================\n"
                + table(["Device", "Temp", "AvgPwr", "Fan", "PwrCap", "VRAM%", "GPU%"], rows)
                + "\n=============================================== End of ROCm SMI Log ================================================"), 0

    def _ip(self, a: list[str]) -> tuple[str, int]:
        ep: EndpointDevice = self.dev
        brief = "-br" in a or "-brief" in a
        a = [x for x in a if x not in ("-br", "-brief", "-4")]
        if not a or a[0] in ("a", "addr", "address") and (len(a) == 1 or a[1] in ("show", "s")):
            dev = a[a.index("dev") + 1] if "dev" in a else (a[2] if len(a) > 2 else None)
            return self._ip_addr_show(brief, dev), 0
        if a[0] in ("l", "link") and (len(a) == 1 or a[1] in ("show", "s")):
            return self._ip_link_show(brief), 0
        if a[0] in ("r", "route") and (len(a) == 1 or a[1] in ("show", "list")):
            return self._ip_route(), 0
        try:
            if a[0] in ("a", "addr", "address") and a[1] in ("add", "del", "flush"):
                dev = a[a.index("dev") + 1]
                base, vid = self._nic(dev)
                cur = self._iface(base)
                if a[1] == "add":
                    if cur.get("address"):
                        return "RTNETLINK answers: File exists (fabric-sim models one IPv4 address per interface)", 2
                    self._set_l3(base, {"address": a[2], "gateway": cur.get("gateway"),
                                        "vlan": vid if vid is not None else cur.get("vlan")})
                    return "", 0
                if a[1] == "del" and cur.get("address") != a[2]:
                    return "RTNETLINK answers: Cannot assign requested address", 2
                self._set_l3(base, {"address": None, "gateway": None, "vlan": cur.get("vlan")})
                return "", 0
            if a[0] in ("r", "route") and a[1] in ("add", "replace") and a[2] == "default":
                gw = a[a.index("via") + 1]
                if "dev" in a:
                    base, _ = self._nic(a[a.index("dev") + 1])
                else:
                    base = next((n for n, x in list(ep.nics.items()) + list(ep.bonds.items())
                                 if x.get("address") and ipaddress.ip_address(gw)
                                 in ipaddress.ip_interface(x["address"]).network), None)
                    if base is None:
                        return "Error: Nexthop has invalid gateway.", 2
                cur = self._iface(base)
                self._set_l3(base, {"address": cur.get("address"), "gateway": gw, "vlan": cur.get("vlan")})
                return "", 0
            if a[0] in ("r", "route") and a[1] == "del" and a[2] == "default":
                for name, x in list(ep.nics.items()) + list(ep.bonds.items()):
                    if x.get("gateway"):
                        self._set_l3(name, {"address": x.get("address"), "gateway": None, "vlan": x.get("vlan")})
                return "", 0
            if a[0] in ("l", "link") and a[1] == "set":
                return self._ip_link_set(a[2:])
            if a[0] in ("l", "link") and a[1] == "add":
                if "type" in a and a[a.index("type") + 1] == "vlan":
                    nic = a[a.index("link") + 1]
                    vid = int(a[a.index("id") + 1])
                    base, _ = self._nic(nic)
                    cur = self._iface(base)
                    self._set_l3(base, {"address": cur.get("address"), "gateway": cur.get("gateway"), "vlan": vid})
                    return "", 0
                if "type" in a and a[a.index("type") + 1] == "bond":
                    name = a[2]
                    mode = a[a.index("mode") + 1] if "mode" in a else "balance-rr"
                    mode = {"4": "802.3ad", "1": "active-backup", "2": "balance-xor"}.get(mode, mode)
                    if mode not in ("802.3ad", "active-backup", "balance-xor"):
                        return f"Error: bond mode {mode} not supported by fabric-sim", 2
                    if name in ep.bonds or name in ep.nics:
                        return "RTNETLINK answers: File exists", 2
                    ep.bonds[name] = {"name": name, "mode": mode, "members": [], "address": None, "gateway": None,
                                      "vlan": None, "lacp_rate": "fast"}
                    return "", 0
            if a[0] in ("l", "link") and a[1] in ("del", "delete"):
                if a[2] in ep.bonds:
                    del ep.bonds[a[2]]
                    return "", 0
                base, vid = self._nic(a[2])
                cur = self._iface(base)
                if vid is not None:
                    self._set_l3(base, {"address": cur.get("address"), "gateway": cur.get("gateway"), "vlan": None})
                    return "", 0
                return "RTNETLINK answers: Operation not supported", 2
        except (IndexError, KeyError):
            return "Command line is not complete. Try option \"help\"", 255
        except ValueError as e:
            return str(e), 1
        return 'Object or command not supported by fabric-sim. Try "help".', 255

    def _set_l3(self, name: str, cfg: dict[str, Any]) -> None:
        ep: EndpointDevice = self.dev
        if name in ep.bonds:
            b = ep.bonds[name]
            for k in ("address", "gateway", "vlan"):
                b[k] = cfg.get(k)
            if cfg.get("address"):
                ipaddress.ip_interface(cfg["address"])
            return
        from fastapi import HTTPException

        try:
            ep.set_nic(name, cfg)
        except HTTPException as e:
            raise ValueError(f"Error: {e.detail}") from None

    def _ip_link_set(self, a: list[str]) -> tuple[str, int]:
        ep: EndpointDevice = self.dev
        if a and a[0] == "dev":
            a = a[1:]
        nic = a[0]
        if "mtu" in a:
            mtu = int(a[a.index("mtu") + 1])
            base, _ = self._nic(nic)
            if base in ep.bonds:
                return "", 0
            cur = ep.nics[base]
            self._set_l3(base, {"address": cur.get("address"), "gateway": cur.get("gateway"), "vlan": cur.get("vlan"),
                                "mtu": mtu})
            return "", 0
        if "master" in a:
            bond = a[a.index("master") + 1]
            if bond not in ep.bonds or nic not in ep.nics:
                return f'Cannot find device "{bond if bond not in ep.bonds else nic}"', 1
            other = ep.bond_of(nic)
            if other and other != bond:
                return f"Error: {nic} is already enslaved to {other}", 2
            if nic not in ep.bonds[bond]["members"]:
                ep.bonds[bond]["members"].append(nic)
            return "", 0
        if "nomaster" in a:
            for b in ep.bonds.values():
                if nic in b["members"]:
                    b["members"].remove(nic)
            return "", 0
        if a[1:2] in (["up"], ["down"]):
            return "", 0
        return 'Command not supported by fabric-sim. Try "help".', 255

    def _ip_addr_show(self, brief: bool, only: str | None) -> str:
        ep: EndpointDevice = self.dev
        lag = self.sim.lag()
        out = []
        ifs: list[tuple[str, dict[str, Any], bool]] = [(n, x, False) for n, x in ep.nics.items()] + \
            [(n, x, True) for n, x in ep.bonds.items()]
        if not brief and (only is None or only == "lo"):
            out += ["1: lo: <LOOPBACK,UP,LOWER_UP> mtu 65536 qdisc noqueue state UNKNOWN group default qlen 1000",
                    "    link/loopback 00:00:00:00:00:00 brd 00:00:00:00:00:00",
                    "    inet 127.0.0.1/8 scope host lo"]
        elif brief and only is None:
            out.append(f"{'lo':<16} UNKNOWN        127.0.0.1/8")
        for i, (name, x, is_bond) in enumerate(ifs, 2):
            label = f"{name}.{x['vlan']}" if x.get("vlan") else name
            if only and only not in (name, label):
                continue
            if is_bond:
                up = any(lag.port_state.get((ep.name, m), {}).get("state") in ("bundled", "active")
                         for m in x["members"])
                mac = ep.nics[x["members"][0]]["mac"] if x["members"] else "00:00:00:00:00:00"
            else:
                up = ep.port_oper_up(name)
                mac = x["mac"]
            master = ep.bond_of(name) if not is_bond else None
            state = "UP" if up else "DOWN"
            if brief:
                out.append(f"{label:<16} {state:<14} {x.get('address') or ''}".rstrip())
                continue
            flags = "BROADCAST,MULTICAST" + (",MASTER" if is_bond else ",SLAVE" if master else "") + \
                (",UP,LOWER_UP" if up else ",NO-CARRIER,UP")
            out.append(f"{i}: {label}: <{flags}> mtu {x.get('mtu', 1500)} qdisc mq "
                       + (f"master {master} " if master else "") + f"state {state} group default qlen 1000")
            out.append(f"    link/ether {mac} brd ff:ff:ff:ff:ff:ff")
            if x.get("address"):
                out.append(f"    inet {x['address']} scope global {label}")
        return "\n".join(out)

    def _ip_link_show(self, brief: bool) -> str:
        ep: EndpointDevice = self.dev
        out = []
        for i, (name, x) in enumerate(ep.nics.items(), 2):
            state = "UP" if ep.port_oper_up(name) else "DOWN"
            if brief:
                out.append(f"{name:<16} {state:<14} {x['mac']} <BROADCAST,MULTICAST,UP>")
            else:
                out += [f"{i}: {name}: <BROADCAST,MULTICAST,UP> mtu {x.get('mtu', 1500)} state {state}",
                        f"    link/ether {x['mac']} brd ff:ff:ff:ff:ff:ff"]
        return "\n".join(out)

    def _ip_route(self) -> str:
        ep: EndpointDevice = self.dev
        out = []
        for name, x in list(ep.nics.items()) + list(ep.bonds.items()):
            if ep.bond_of(name) or not x.get("address"):
                continue
            label = f"{name}.{x['vlan']}" if x.get("vlan") else name
            if x.get("gateway"):
                out.insert(0, f"default via {x['gateway']} dev {label} proto static")
            iface = ipaddress.ip_interface(x["address"])
            out.append(f"{iface.network} dev {label} proto kernel scope link src {iface.ip}")
        return "\n".join(out)

    def _mlnx_qos(self, a: list[str]) -> tuple[str, int]:
        ep: EndpointDevice = self.dev
        if "-i" not in a:
            return "Usage: mlnx_qos -i <interface> [--trust pcp|dscp] [--pfc x,x,x,x,x,x,x,x]", 2
        nic = a[a.index("-i") + 1]
        if nic not in ep.nics:
            return f"Netlink error: no such device {nic}", 1
        from fastapi import HTTPException

        cfg: dict[str, Any] = {}
        if "--trust" in a:
            cfg["trust"] = a[a.index("--trust") + 1]
        if "--pfc" in a:
            bits = a[a.index("--pfc") + 1].split(",")
            cfg["pfc"] = [i for i, b in enumerate(bits) if b.strip() == "1"]
        try:
            if cfg:
                ep.set_nic_qos(nic, cfg)
        except HTTPException as e:
            return f"Error: {e.detail}", 1
        q = ep.nics[nic].get("qos") or dict(DEFAULT_NIC_QOS)
        pfc = ["1" if i in q["pfc"] else "0" for i in range(8)]
        return (f"DCBX mode: OS controlled\nPriority trust state: {q['trust']}\nCable len: 7m\nPFC configuration:\n"
                f"\tpriority    0   1   2   3   4   5   6   7\n\tenabled     {'   '.join(pfc)}\n"
                f"ECN (roce_np/rp): {'enabled' if q['ecn'] else 'disabled'}\nRoCE DSCP: {q.get('roce_dscp', 26)}"), 0

    def _ping(self, a: list[str]) -> tuple[str, int]:
        count = int(a[a.index("-c") + 1]) if "-c" in a else 4
        src = a[a.index("-I") + 1] if "-I" in a else None
        dst = [x for i, x in enumerate(a) if not x.startswith("-") and (i == 0 or a[i - 1] not in ("-c", "-I", "-W", "-i"))]
        if not dst:
            return "ping: usage error: Destination address required", 2
        target = dst[-1]
        spec = f"{self.device}:{src}" if src else self.device
        res = self.sim.fabric.trace(spec, target, "icmp")
        ip = res.get("destination", target)
        out = [f"PING {target} ({ip}) 56(84) bytes of data."]
        if res["reachable"]:
            for i in range(1, count + 1):
                out.append(f"64 bytes from {ip}: icmp_seq={i} ttl={64 - max(0, len(res['forward']) // 2 - 1)} "
                           f"time=0.{(37 + i * 13) % 90 + 10:02d} ms")
            out += ["", f"--- {target} ping statistics ---",
                    f"{count} packets transmitted, {count} received, 0% packet loss, time {count - 1}ms"]
            return "\n".join(out), 0
        out.append(f"From {self.device} icmp_seq=1 Destination Host Unreachable")
        out += ["", f"--- {target} ping statistics ---",
                f"{count} packets transmitted, 0 received, +1 errors, 100% packet loss, time {count - 1}ms",
                f"(fabric-sim: {res.get('reason')})"]
        return "\n".join(out), 1

    def _traceroute(self, a: list[str]) -> tuple[str, int]:
        dst = [x for x in a if not x.startswith("-")]
        if not dst:
            return "Usage: traceroute <host>", 2
        res = self.sim.fabric.trace(self.device, dst[-1], "icmp")
        out = [f"traceroute to {dst[-1]} ({res.get('destination', dst[-1])}), 30 hops max, 60 byte packets"]
        hop = 0
        for h in res["forward"]:
            if h["action"].startswith(("route", "policy", "delivered", "local")):
                hop += 1
                out.append(f" {hop}  {h['device']}  ({h['action']})  0.{hop}12 ms")
        if not res["reachable"]:
            out.append(f" {hop + 1}  * * *   (fabric-sim: {res.get('reason')})")
        return "\n".join(out), 0 if res["reachable"] else 1


def shell_for(sim_getter: Callable[[], "Simulator"], device: Any, user: str) -> Shell:
    if isinstance(device, SonicSwitch):
        return SonicShell(sim_getter, device.name, user)
    if isinstance(device, SrxFirewall):
        return JunosShell(sim_getter, device.name, user)
    return LinuxShell(sim_getter, device.name, user)
