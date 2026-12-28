"""Tab completion for the simulated CLIs (``shells.py``).

Each CLI has a grammar: one command per line, where ``a|b`` offers alternatives and ``<kind>`` is an
argument. A kind listed in the shell's sources is completed from live device state; any other
argument accepts whatever is typed and offers nothing. Keep the grammars in step with the
commands in ``shells.py``.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
from typing import TYPE_CHECKING, Any, Callable, Iterable, NamedTuple

from .devices import junos_config as jc
from .devices.gpu import EndpointDevice, GpuNode
from .devices.srx import LT_IFNAME, PREDEFINED_APPS, SYSTEM_KEYS, SYSTEM_WORDS

if TYPE_CHECKING:
    from .shells import Shell

log = logging.getLogger("fabricsim.completion")

Sources = dict[str, Callable[[list[str]], Iterable[str]]]  # kind -> names, given the words typed before it
Grammar = list[list[str]]


class Completion(NamedTuple):
    line: str
    pos: int
    choices: list[str]  # to show when the word is ambiguous and nothing could be added


def grammar(text: str) -> Grammar:
    return [ln.split() for ln in text.splitlines() if ln.strip()]


def candidates(rules: Grammar, words: list[str], sources: Sources) -> set[str]:
    """What may follow ``words``. A keyword wins over an argument in the same place."""
    for i, word in enumerate(words):
        rules = [r for r in rules if len(r) > i]
        literal = [r for r in rules if not r[i].startswith("<") and word in r[i].split("|")]
        rules = literal or [r for r in rules if r[i].startswith("<") and not word.startswith("-")]
    out: set[str] = set()
    for token in {r[len(words)] for r in rules if len(r) > len(words)}:
        if not token.startswith("<"):
            out.update(token.split("|"))
        elif token in sources:
            out.update(sources[token](words))
    return out


def natural(name: str) -> list[Any]:
    return [(1, int(x), "") if x.isdigit() else (0, 0, x) for x in re.split(r"(\d+)", name) if x]


def complete(shell: "Shell", line: str, pos: int) -> Completion | None:
    """Complete the word before ``pos``. None if nothing fits."""
    head, tail = line[:pos], line[pos:]
    prefix = re.search(r"\S*$", head).group()
    try:
        words = shlex.split(head[:len(head) - len(prefix)])
        names = {n if re.fullmatch(r"[^\s\"';{}\[\]#]+", n) else f'"{n}"' for n in shell.candidates(words)}
    except ValueError:  # inside an open quote
        return None
    except Exception:  # noqa: BLE001 - never kill the session on a bug or a removed device
        log.debug("completion failed for %r", line, exc_info=True)
        return None
    found = sorted((n for n in names if n.startswith(prefix)), key=natural)
    if not found:
        return None
    word = found[0] + ("" if tail.startswith(" ") else " ") if len(found) == 1 else os.path.commonprefix(found)
    new_head = head[:len(head) - len(prefix)] + word
    return Completion(new_head + tail, len(new_head), found if word == prefix else [])


def columns(names: list[str], width: int) -> str:
    """Lay names out in columns, top to bottom, as bash does."""
    cell = max(map(len, names)) + 2
    rows = -(-len(names) // max(1, (width or 80) // cell))
    return "\n".join("".join(n.ljust(cell) for n in names[r::rows]).rstrip() for r in range(rows))


def after_pipe(words: list[str]) -> list[str] | None:
    """The words after the last pipe, or None if there is no pipe."""
    return words[len(words) - words[::-1].index("|"):] if "|" in words[1:] else None


UNIX_PIPES = grammar("""
grep -i|-v
head|tail -n
wc -l
""")


# ---- SONiC ---------------------------------------------------------------------------

SONIC = grammar("""
show version|vrf
show interfaces status|portchannel
show ip interfaces
show ip route vrf <vrf>
show ip bgp summary vrf <vrf>
show bgp summary
show bgp ipv4 unicast summary
show bgp l2vpn evpn summary
show vlan brief
show mclag brief
show lldp table
show vxlan tunnel|vlanvnimap|remotevtep
show acl table|rule
show qos interface <port>
show runningconfiguration all
config vlan add <new>
config vlan del <vid>
config vlan member add <vid> <member>
config vlan member add -u <vid> <member>
config vlan member del <vid> <vlan-member>
config interface startup|shutdown <port>
config interface mtu <port> <mtu>
config interface ip add <l3> <cidr>
config interface ip remove <l3> <address>
config interface vrf bind <l3> <vrf>
config vrf add <new>
config vrf del <vrf>
config portchannel add <new> --min-links <n>
config portchannel del <lag>
config portchannel member add <lag> <port>
config portchannel member del <lag> <lag-member>
config save -y
sudo|help|hostname|uptime|exit
""")


def without_sudo(words: list[str]) -> list[str]:
    while words[:1] == ["sudo"]:
        words = words[1:]
    return words


def sonic_candidates(shell: "Shell", words: list[str]) -> set[str]:
    pipe = after_pipe(words)
    if pipe is not None:
        return candidates(UNIX_PIPES, pipe, {})
    dev = shell.dev
    db = dev.config_db

    def keys(table: str) -> list[str]:
        return list(db.get(table, {}))

    def under(table: str, name: str) -> list[str]:
        return [k.partition("|")[2] for k in keys(table) if k.startswith(name + "|")]

    def addresses(w: list[str]) -> list[str]:
        return [a for t in ("INTERFACE", "VLAN_INTERFACE", "PORTCHANNEL_INTERFACE", "LOOPBACK_INTERFACE")
                for a in under(t, w[-1])]

    lags, ports = keys("PORTCHANNEL"), list(dev.port_names)
    loopbacks = [k for k in keys("LOOPBACK_INTERFACE") if "|" not in k]
    return candidates(SONIC, without_sudo(words), {
        "<port>": lambda w: ports,
        "<lag>": lambda w: lags,
        "<member>": lambda w: ports + lags,
        "<l3>": lambda w: ports + lags + keys("VLAN") + loopbacks,
        "<vid>": lambda w: [v.removeprefix("Vlan") for v in keys("VLAN")],
        "<vrf>": lambda w: keys("VRF"),
        "<vlan-member>": lambda w: under("VLAN_MEMBER", "Vlan" + w[-1].removeprefix("Vlan")),
        "<lag-member>": lambda w: under("PORTCHANNEL_MEMBER", w[-1]),
        "<address>": addresses,
    })


# ---- Linux ---------------------------------------------------------------------------

LINUX = grammar("""
sudo|help|hostname|whoami|uptime|nproc|lscpu|lsblk|lldpctl|ibv_devices|exit
uname -a
free -g
nvme list
cat <file>
echo 0|1 > <ecn>
ip addr|link|route|-br
ip -br addr|link show
ip -br addr show dev <if>
ip addr show dev <if>
ip addr add <cidr> dev <if>
ip addr del <address> dev <if>
ip addr flush dev <if>
ip link show
ip link add <new> type bond mode 802.3ad|active-backup|balance-xor
ip link add link <if> name <new> type vlan id <vid>
ip link set dev <if> mtu|master|nomaster|up|down
ip link set <if> mtu <n>
ip link set <if> master <bond>
ip link set <if> nomaster|up|down
ip link set dev <if> master <bond>
ip link del <bond>
ip route show
ip route add default via <gw> dev <if>
ip route del default
mlnx_qos -i <nic> --trust dscp|pcp
mlnx_qos -i <nic> --pfc <bits>
ping <host>
ping -c <n> <host>
ping -c <n> -I <if> <host>
ping -I <if> <host>
ping -I <if> -c <n> <host>
traceroute <host>
""")
NVIDIA = grammar("""
nvidia-smi -L
nvidia-smi topo -m
nvidia-smi nvlink -s
""")


def linux_candidates(shell: "Shell", words: list[str]) -> set[str]:
    pipe = after_pipe(words)
    if pipe is not None:
        return candidates(UNIX_PIPES, pipe, {})
    ep: EndpointDevice = shell.dev
    vendor = ep.gpu_info["vendor"] if isinstance(ep, GpuNode) and ep.gpus else None
    rules = LINUX + {"NVIDIA": NVIDIA, "AMD": [["rocm-smi"]]}.get(vendor, [])
    ifaces = {**ep.nics, **ep.bonds}
    return candidates(rules, without_sudo(words), {
        "<nic>": lambda w: ep.nics,
        "<bond>": lambda w: ep.bonds,
        "<if>": lambda w: ifaces,
        "<address>": lambda w: [x["address"] for x in ifaces.values() if x.get("address")],
        "<host>": lambda w: [n for n, d in shell.sim.devices.items() if isinstance(d, EndpointDevice) and n != ep.name],
        "<file>": lambda w: ["/etc/os-release", "/etc/hostname", *(f"/proc/net/bonding/{b}" for b in ep.bonds)],
        "<ecn>": lambda w: [f"/sys/class/net/{n}/ecn/roce_{side}/enable/3" for n in ep.nics for side in ("np", "rp")],
    })


# ---- Junos ---------------------------------------------------------------------------

JUNOS_SHOW = grammar("""
show version
show interfaces|route
show interfaces terse logical-system|tenant <system>
show security zones|policies logical-system|tenant <system>
show security nat source|destination|static rule all
show route logical-system|tenant <system>
show lldp neighbors
show system commit
show chassis hardware
""")
JUNOS_OPERATIONAL = JUNOS_SHOW + grammar("""
configure exclusive
set cli logical-system|tenant <system>
clear cli logical-system|tenant
help|exit|quit
""")
JUNOS_CONFIGURE = grammar("""
set|delete|edit|show|up|top|run|help|quit
commit check|comment|and-quit
commit comment <text> and-quit
rollback <n>
exit configuration-mode
""")
JUNOS_PIPES = grammar("""
match|except|count|no-more
display set
""")

# The statements that affect the simulation (docs/srx.md). <name> is completed from what is configured there.
JUNOS_STATEMENTS = grammar("""
system host-name <value>
system ntp server <value>
system security-profile <name> policy|zone maximum <n>
system security-profile <name> logical-system|tenant <system>
interfaces <ifd> vlan-tagging|disable
interfaces <ifd> unit <name> vlan-id|peer-unit <n>
interfaces <ifd> unit <name> encapsulation <value>
interfaces <ifd> unit <name> family inet address <value>
security zones security-zone <name> interfaces <unit> host-inbound-traffic system-services <service>
security zones security-zone <name> host-inbound-traffic system-services <service>
security zones security-zone <name> address-book address <name> <value>
security zones security-zone <name> address-book address-set <name> address|address-set <address>
security address-book <book> address <name> <value>
security address-book <book> address-set <name> address|address-set <address>
security policies from-zone <zone> to-zone <zone> policy <name> match source-address|destination-address <address>
security policies from-zone <zone> to-zone <zone> policy <name> match application <application>
security policies from-zone <zone> to-zone <zone> policy <name> then permit|deny|reject
security nat source pool <name> address <value> to <value>
security nat destination pool <name> address <value> port <n>
security nat source|destination|static rule-set <name> from zone <zone>
security nat source|destination|static rule-set <name> from interface <unit>
security nat source rule-set <name> to zone <zone>
security nat source|destination|static rule-set <name> rule <name> match source-address|destination-address <value>
security nat destination rule-set <name> rule <name> match destination-port <n>
security nat source rule-set <name> rule <name> then source-nat interface|off
security nat source rule-set <name> rule <name> then source-nat pool <pool>
security nat destination rule-set <name> rule <name> then destination-nat off
security nat destination rule-set <name> rule <name> then destination-nat pool <pool>
security nat static rule-set <name> rule <name> then static-nat prefix <value>
security nat proxy-arp interface <unit> address <value> to <value>
applications application <name> protocol tcp|udp|icmp
applications application <name> destination-port <n>
applications application-set <name> application <application>
routing-options static route <name> next-hop <value>
routing-instances <name> instance-type virtual-router
routing-instances <name> interface <unit>
routing-instances <name> routing-options static route <name> next-hop <value>
logical-systems|tenants <name>
""")


def _statement_candidates(shell: Any, path: list[str]) -> set[str]:
    """What may follow ``path`` (from the root of the configuration) in a set or edit command."""
    fw, tree = shell.dev, shell.dev.candidate
    system = tree
    if path[:1] and path[0] in SYSTEM_KEYS.values() and len(path) > 1:
        system, path = jc.node(tree, *path[:2]), path[2:]

    def units(_: list[str]) -> list[str]:
        return [f"{ifd}.{unit}" for t in (tree, system) for ifd, cfg in jc.node(t, "interfaces").items()
                for unit in jc.node(cfg, "unit")]

    def addresses(w: list[str]) -> list[str]:
        books = [*jc.node(system, "security", "address-book").values(),
                 *(jc.node(z, "address-book") for z in jc.node(system, "security", "zones", "security-zone").values())]
        kinds = [w[-1]] if "address-book" in w else ["address", "address-set"]
        return [n for b in books for k in kinds for n in jc.node(b, k)] + ([] if "address-book" in w else ["any"])

    apps = jc.node(system, "applications")
    return candidates(JUNOS_STATEMENTS, path, {
        "<name>": lambda w: jc.node(system, *w),
        "<ifd>": lambda w: [*fw.phys_interfaces, LT_IFNAME],
        "<unit>": units,
        "<zone>": lambda w: jc.node(system, "security", "zones", "security-zone"),
        "<book>": lambda w: ["global", *jc.node(system, "security", "address-book")],
        "<address>": addresses,
        "<application>": lambda w: ["any", *PREDEFINED_APPS, *jc.node(apps, "application"),
                                    *jc.node(apps, "application-set")],
        "<service>": lambda w: ["all", "ping", "ssh", "https", "netconf"],
        "<pool>": lambda w: jc.node(system, "security", "nat", w[2], "pool"),
        "<system>": lambda w: jc.node(tree, next(SYSTEM_KEYS[k] for k, v in SYSTEM_WORDS.items() if v == w[-1])),
    })


def junos_candidates(shell: Any, words: list[str]) -> set[str]:
    fw = shell.dev
    systems: Sources = {"<system>": lambda w: ["all"] * (w[0] == "show") + list(
        jc.node(fw.committed, next(SYSTEM_KEYS[k] for k, v in SYSTEM_WORDS.items() if v == w[-1])))}
    pipe = after_pipe(words)
    if pipe is not None:
        compare = [["compare"]] if shell.config_mode and words[0] == "show" else []
        return candidates(JUNOS_PIPES + compare, pipe, {})
    if not shell.config_mode:
        if words[:2] == ["show", "configuration"]:
            return set(jc.node(fw.committed, *shell._context_path(), *words[2:]))
        return candidates(JUNOS_OPERATIONAL + [["show", "configuration"]], words, systems)
    if not words:
        return candidates(JUNOS_CONFIGURE, words, {})
    verb, path = words[0], shell._full(words[1:])
    if verb == "run":
        return candidates(JUNOS_SHOW, words[1:], systems)
    if verb in ("delete", "show"):
        return set(jc.node(fw.candidate, *path))
    if verb in ("set", "edit"):
        return _statement_candidates(shell, path)
    return candidates(JUNOS_CONFIGURE, words, {})
