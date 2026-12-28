"""Generate leaf/spine GPU pod topologies."""

from __future__ import annotations

from typing import Any

from .backend import ROCE_NIC_QOS, backend_nics, bgp_speaker, bgp_unnumbered, build_backend, eth
from .catalog import (BMC_TYPES, GPU_CATALOG, NVL_RACK_GPUS, NVL_RACK_NODES, SONIC_HWSKUS, SRX_MODELS, nic_profile,
                      node_nics)
from .qos import roce_qos_template

INTERCONNECTS = ("none", "roce", "nvlink", "nvlink+roce")
GROUP_FIELDS = ("count", "gpu_model", "gpus", "interconnect", "rails", "storage_nics", "bmc", "name")


def _count(group: dict[str, Any], field: str, default: int, low: int, high: int) -> int:
    value = group.get(field)
    try:
        n = default if value is None else int(value)
    except (TypeError, ValueError):
        raise ValueError(f"node group {field} must be a number, not {value!r}") from None
    if not low <= n <= high:
        raise ValueError(f"node group {field} must be between {low} and {high}")
    return n


def expand_groups(groups: list[dict[str, Any]], bmc: str) -> list[dict[str, Any]]:
    """One node spec (without ports) per node of ``node_groups``."""
    nodes: list[dict[str, Any]] = []
    numbers: dict[str, int] = {}
    racks = 0
    for g in groups:
        if not isinstance(g, dict) or set(g) - set(GROUP_FIELDS):
            raise ValueError(f"a node group is a mapping with {', '.join(GROUP_FIELDS)}; got {g!r}")
        model, link = str(g.get("gpu_model", "H100")), str(g.get("interconnect") or "none")
        info = GPU_CATALOG.get(model)
        if info is None:
            raise ValueError(f"unknown gpu_model {model!r} (have {', '.join(GPU_CATALOG)})")
        if link not in INTERCONNECTS:
            raise ValueError(f"unknown interconnect {link!r} (use {', '.join(INTERCONNECTS)})")
        roce, nvl = "roce" in link, "nvlink" in link
        if nvl and not info.get("nvl_rack"):
            raise ValueError(f"interconnect {link!r} needs GB200 or GB300: {model} "
                             + ("has NVLink only inside the server" if info["nvlink"] else "has no NVLink"))
        if g.get("rails") and not roce:
            raise ValueError(f"rails need the roce interconnect, not {link!r}")
        count = _count(g, "count", 1, 0, 4096)
        gpus = _count(g, "gpus", info["per_node"], 1 if nvl else 0, 72)
        rails = _count(g, "rails", info["rails"], 1, 16) if roce else 0
        storage = _count(g, "storage_nics", 0, 0, 8)
        per_rack = min(NVL_RACK_NODES, NVL_RACK_GPUS // gpus) if nvl else 0
        prefix = str(g.get("name") or "gpu")
        for i in range(count):
            numbers[prefix] = numbers.get(prefix, 0) + 1
            node = {"name": f"{prefix}{numbers[prefix]:02d}", "gpus": gpus, "gpu_model": model,
                    "bmc": g.get("bmc") or bmc, "nics": node_nics(model, rails, storage)}
            if nvl:
                racks += i % per_rack == 0
                node["nvlink_domain"] = f"nvl72-{racks}"
            nodes.append(node)
    return nodes


def _frontends(nics: list[dict[str, Any]]) -> list[str]:
    return [n["name"] for n in nics if n["role"] == "frontend"] or [nics[0]["name"]]


def _second_frontend(nics: list[dict[str, Any]]) -> None:
    """Dual-homed nodes need two frontend NICs: copy the first one if there is no second."""
    names = {n["name"] for n in nics}
    frontends = _frontends(nics)
    if len(frontends) < 2:
        i = next(i for i, n in enumerate(nics) if n["name"] == frontends[0])
        nics.insert(i + 1, dict(nics[i], name=next(f"eth{k}" for k in range(1, 99) if f"eth{k}" not in names)))


def generate(
    name: str = "gpu-pod",
    spines: int = 2,
    leaves: int = 4,
    gpus_per_leaf: int = 4,
    firewalls: int = 1,
    border_leaves: int = 1,
    internet: bool = True,
    spine_hwsku: str = "Accton-AS9726-32D",
    leaf_hwsku: str = "Accton-AS9726-32D",
    sonic_version: str = "202405",
    srx_model: str = "SRX4600",
    junos_version: str = "23.4R1.10",
    gpu_model: str = "H100",
    gpus_per_node: int | None = None,
    bmc: str = "idrac",
    nic_profile_name: str = "frontend-only",
    backend_fabric: bool = False,
    rail_hwsku: str = "Mellanox-SN5600-O64",
    roce_qos: bool = False,
    dual_homed: bool = False,
    bgp_evpn: bool = False,
    node_groups: list[dict[str, Any]] | None = None,
    backend: str | None = None,
    backend_spines: int = 2,
    base_port: int = 9000,
    base_gnmi_port: int = 50050,
    base_netconf_port: int = 8300,
    base_ssh_port: int = 2200,
    **aliases: Any,
) -> dict[str, Any]:
    """Build a Clos topology.

    * Every leaf connects to every spine (leaf uplinks use its highest ports).
    * GPU nodes attach to leaves from Ethernet0 upwards. With ``dual_homed``
      leaves are paired (leaf1+leaf2, ...) as MCLAG peers: each node's two
      frontend NICs go to both leaves of a pair and are bonded (802.3ad), and
      the day-0 MCLAG config (peer-link PortChannel99, one PortChannel per
      server port, MCLAG domain) is pre-loaded. ``gpus_per_leaf`` then means
      nodes per leaf pair.
    * The first ``border_leaves`` leaves connect to the firewalls; each
      firewall connects to an ``internet`` host.
    * ``node_groups`` mixes node types: each group has a ``count``, ``gpu_model``, ``gpus`` per node
      and an ``interconnect`` (``none``, ``roce``, ``nvlink`` or ``nvlink+roce``), and optionally
      ``rails``, ``storage_nics``, ``bmc`` and a ``name`` prefix. The nodes fill the leaves in order;
      ``gpus_per_leaf``, ``gpu_model``, ``gpus_per_node`` and the NIC profile are not used.
    * ``backend`` is the network of the RoCE NICs, addressed and lossless from day 0: ``single``,
      ``rails`` or ``rails-spines`` (see ``backend.py``). ``rail_hwsku`` is the SKU of its switches.
    * ``backend_fabric`` is the unconfigured variant of ``backend="rails"``: it adds rail-optimised backend switches: backend NIC i of
      every node goes to rail switch i. ``roce_qos`` pre-loads the lossless
      RoCE QoS template on rail switches and enables PFC/ECN on backend NICs.
    * ``bgp_evpn`` pre-loads an EVPN fabric: eBGP unnumbered on every leaf-spine link
      (spines AS 65000, leaf N AS 65100+N), loopbacks redistributed, l2vpn evpn on all
      sessions, and a VTEP on each leaf loopback advertising all VNIs. Without it the
      simulator uses its idealised VXLAN model (VNIs join without a control plane).
    * SONiC switches get a ``gnmi_port``, SRX firewalls a ``netconf_port``, and
      every device an ``ssh_port`` for its CLI.
    * Every GPU node gets the same ``bmc`` type: ``idrac`` (Dell iDRAC9, the default) or ``openbmc``.
    """
    if "nic_profile" in aliases:
        nic_profile_name = aliases.pop("nic_profile")
    if aliases:
        raise TypeError(f"unexpected parameters: {sorted(aliases)}")
    if gpus_per_node is None:
        gpus_per_node = GPU_CATALOG.get(gpu_model, {}).get("per_node", 8)
    if spines < 0 or leaves < 1 or gpus_per_leaf < 0 or firewalls < 0:
        raise ValueError("invalid counts")
    if dual_homed and leaves % 2:
        raise ValueError("dual_homed needs an even number of leaves (MCLAG pairs)")
    if backend is not None and backend_fabric:
        raise ValueError("use either backend or backend_fabric")
    homes = leaves // 2 if dual_homed else leaves  # where nodes attach: a leaf, or a pair of leaves
    if node_groups is not None:
        if backend_fabric:
            raise ValueError("node_groups need backend, not backend_fabric")
        nodes = expand_groups(node_groups, bmc)
        gpus_per_leaf = -(-len(nodes) // homes)
        if backend is None:
            backend = "rails" if any(backend_nics(n) for n in nodes) else "none"
    else:
        template = nic_profile(nic_profile_name)
        nodes = [{"name": f"gpu{i + 1:02d}", "gpus": gpus_per_node, "gpu_model": gpu_model, "bmc": bmc,
                  "nics": [dict(n) for n in template]} for i in range(homes * gpus_per_leaf)]
    for node in nodes:
        if node["bmc"] not in BMC_TYPES:
            raise ValueError(f"unknown bmc {node['bmc']!r} (use {', '.join(BMC_TYPES)})")
        if dual_homed:
            _second_frontend(node["nics"])
        if roce_qos:
            for n in backend_nics(node):
                n["qos"] = dict(ROCE_NIC_QOS)
                n["mtu"] = 9000
    border_leaves = min(border_leaves, leaves) if firewalls else 0
    leaf_ports = SONIC_HWSKUS.get(leaf_hwsku, {"ports": 32})["ports"]
    spine_ports = SONIC_HWSKUS.get(spine_hwsku, {"ports": 32})["ports"]
    peer_link_ports = 2 if dual_homed else 0
    if spines + firewalls + peer_link_ports + gpus_per_leaf > leaf_ports:
        raise ValueError(f"leaf {leaf_hwsku} has {leaf_ports} ports: not enough for {spines} uplinks + "
                         f"{firewalls} firewall links + {peer_link_ports} peer-link ports + {gpus_per_leaf} GPU nodes")
    if leaves > spine_ports:
        raise ValueError(f"spine {spine_hwsku} has {spine_ports} ports: not enough for {leaves} leaves")
    fw_ifaces = SRX_MODELS.get(srx_model, SRX_MODELS["SRX4600"])
    if border_leaves + (1 if internet else 0) > len(fw_ifaces):
        raise ValueError(f"{srx_model} has only {len(fw_ifaces)} interfaces")

    devices: list[dict[str, Any]] = []
    links: list[list[str]] = []
    counters = {"http": base_port, "gnmi": base_gnmi_port, "netconf": base_netconf_port, "ssh": base_ssh_port}

    def nxt(kind: str) -> int:
        counters[kind] += 1
        return counters[kind]

    for s in range(spines):
        devices.append({"name": f"spine{s + 1}", "type": "sonic", "role": "SpineRouter", "hwsku": spine_hwsku,
                        "version": sonic_version, "asn": 65000, "port": nxt("http"), "gnmi_port": nxt("gnmi"),
                        "mgmt_ip": f"192.168.0.{s + 1}", "loopback": f"10.0.0.{s + 1}/32"})
    leaf_names = [f"leaf{i + 1}" for i in range(leaves)]
    for li, lname in enumerate(leaf_names):
        leaf: dict[str, Any] = {
            "name": lname, "type": "sonic", "role": "BorderLeaf" if li < border_leaves else "LeafRouter",
            "hwsku": leaf_hwsku, "version": sonic_version, "asn": 65101 + li, "port": nxt("http"),
            "gnmi_port": nxt("gnmi"), "mgmt_ip": f"192.168.0.{11 + li}", "loopback": f"10.0.0.{11 + li}/32"}
        devices.append(leaf)
        for s in range(spines):
            links.append([f"{lname}:{eth(leaf_ports - 1 - s)}", f"spine{s + 1}:{eth(li)}"])

    peer_base = leaf_ports - 1 - spines - firewalls  # first of the two peer-link ports (counting down)
    node_idx = 0
    groups = [leaf_names[i:i + 2] for i in range(0, leaves, 2)] if dual_homed else [[n] for n in leaf_names]
    for gi, group in enumerate(groups):
        placed = nodes[gi * gpus_per_leaf:(gi + 1) * gpus_per_leaf]
        for g, nspec in enumerate(placed):
            node_idx += 1
            frontends = _frontends(nspec["nics"])
            node: dict[str, Any] = {
                "name": nspec.pop("name"), "type": "gpu_node", **nspec, "port": nxt("http"),
                "mgmt_ip": f"192.168.{1 + node_idx // 250}.{node_idx % 250 or 250}"}
            devices.append(node)
            for k, lname in enumerate(group):
                links.append([f"{node['name']}:{frontends[k]}", f"{lname}:{eth(g)}"])
            if dual_homed:
                node["bonds"] = [{"name": "bond0", "mode": "802.3ad", "members": frontends[:2]}]
        if dual_homed:
            a, b = group
            links.append([f"{a}:{eth(peer_base)}", f"{b}:{eth(peer_base)}"])
            links.append([f"{a}:{eth(peer_base - 1)}", f"{b}:{eth(peer_base - 1)}"])
            ips = (f"10.255.{gi}.1", f"10.255.{gi}.2")
            for k, lname in enumerate(group):
                db = next(d for d in devices if d["name"] == lname).setdefault("config_db", {})
                db["PORTCHANNEL"] = {"PortChannel99": {"admin_status": "up", "min_links": "1", "mtu": "9100"}}
                db["PORTCHANNEL_MEMBER"] = {f"PortChannel99|{eth(peer_base)}": {},
                                            f"PortChannel99|{eth(peer_base - 1)}": {}}
                db["MCLAG_DOMAIN"] = {"1": {"source_ip": ips[k], "peer_ip": ips[1 - k],
                                            "peer_link": "PortChannel99"}}
                db["MCLAG_INTERFACE"] = {}
                for g in range(len(placed)):
                    pc = f"PortChannel{g + 1}"
                    db["PORTCHANNEL"][pc] = {"admin_status": "up", "min_links": "1", "mtu": "9100"}
                    db["PORTCHANNEL_MEMBER"][f"{pc}|{eth(g)}"] = {}
                    db["MCLAG_INTERFACE"][f"1|{pc}"] = {"if_type": "PortChannel"}

    for f in range(firewalls):
        fname = f"fw{f + 1}"
        devices.append({"name": fname, "type": "srx", "model": srx_model, "version": junos_version,
                        "interfaces": list(fw_ifaces), "port": nxt("http"), "netconf_port": nxt("netconf"),
                        "mgmt_ip": f"192.168.0.{20 + f}"})
        for b in range(border_leaves):
            links.append([f"leaf{b + 1}:{eth(leaf_ports - 1 - spines - f)}", f"{fname}:{fw_ifaces[b]}"])
        if internet:
            iname = "internet" if firewalls == 1 else f"internet{f + 1}"
            devices.append({"name": iname, "type": "host",
                            "nics": [{"name": "eth0", "address": f"203.0.{113 + f}.10/24",
                                      "gateway": f"203.0.{113 + f}.1"}]})
            links.append([f"{fname}:{fw_ifaces[border_leaves]}", f"{iname}:eth0"])

    if backend is not None:
        def backend_switch(sname: str, role: str, asn: int) -> dict[str, Any]:
            n = sum(1 for d in devices if d.get("backend"))
            sw = {"name": sname, "type": "sonic", "role": role, "hwsku": rail_hwsku, "version": sonic_version,
                  "asn": asn, "port": nxt("http"), "gnmi_port": nxt("gnmi"), "backend": True,
                  "loopback": f"10.0.{1 + n // 250}.{1 + n % 250}/32"}
            devices.append(sw)
            return sw

        build_backend(backend, [d for d in devices if d["type"] == "gpu_node"], rail_hwsku, backend_spines,
                      backend_switch, links)
    rails = backend_nics(nodes[0]) if nodes else []
    if backend_fabric and rails:
        # Rail-optimised backend: NIC i of every node goes to rail switch i.
        # Nodes are split into groups no larger than the rail switch port count.
        rail_ports = SONIC_HWSKUS.get(rail_hwsku, {"ports": 64})["ports"]
        gpu_nodes = [d["name"] for d in devices if d["type"] == "gpu_node"]
        rgroups = [gpu_nodes[i:i + rail_ports] for i in range(0, len(gpu_nodes), rail_ports)]
        for gi, rgroup in enumerate(rgroups):
            for r, nic in enumerate(rails):
                rname = f"rail{r + 1}" if len(rgroups) == 1 else f"rail{gi + 1}-{r + 1}"
                rail: dict[str, Any] = {
                    "name": rname, "type": "sonic", "role": "LeafRouter", "hwsku": rail_hwsku,
                    "version": sonic_version, "asn": 65500 + gi * 16 + r, "port": nxt("http"),
                    "gnmi_port": nxt("gnmi"), "backend": True}
                used = [eth(pi) for pi in range(len(rgroup))]
                if roce_qos:
                    speed = int(float(nic.get("speed_gbps", 400)) * 1000)
                    rail["config_db"] = roce_qos_template(used, speed)
                devices.append(rail)
                for pi, gname in enumerate(rgroup):
                    links.append([f"{gname}:{nic['name']}", f"{rname}:{used[pi]}"])
    if bgp_evpn and spines:
        def cfg(name: str) -> dict[str, Any]:
            return next(d for d in devices if d["name"] == name).setdefault("config_db", {})

        for si in range(spines):
            db = cfg(f"spine{si + 1}")
            bgp_speaker(db, 65000, f"10.0.0.{si + 1}", evpn=True)
            for li in range(leaves):
                bgp_unnumbered(db, eth(li), evpn=True)
        for li, lname in enumerate(leaf_names):
            db = cfg(lname)
            lo = f"10.0.0.{11 + li}"
            bgp_speaker(db, 65101 + li, lo, evpn=True)
            db["BGP_GLOBALS_AF"]["default|l2vpn_evpn"] = {"advertise-all-vni": "true"}
            db.setdefault("VXLAN_TUNNEL", {})["vtep1"] = {"src_ip": lo}
            db.setdefault("VXLAN_EVPN_NVO", {})["nvo1"] = {"source_vtep": "vtep1"}
            for si in range(spines):
                bgp_unnumbered(db, eth(leaf_ports - 1 - si), evpn=True)

    for d in devices:  # every device gets a CLI over SSH, same host, one port each
        d["ssh_port"] = nxt("ssh")
    return {"name": name, "devices": devices, "links": links}
