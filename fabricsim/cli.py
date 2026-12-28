"""Command line entry point.

    fabric-sim serve                       # topologies/default.yaml
    fabric-sim serve topologies/default.yaml
    fabric-sim serve evpn-vxlan            # an example topology by name (fabric-sim examples)
    fabric-sim generate --spines 2 --leaves 4 --gpus-per-leaf 8 > pod.yaml
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import uvicorn
import yaml

from . import __version__
from .app import build_control_app
from .examples import example_path, list_examples
from .backend import DESIGNS
from .generator import GROUP_FIELDS, generate
from .runtime import Runtime
from .simulator import Simulator


async def _serve(sim: Simulator, host: str, port: int, device_ports: bool, log_level: str) -> None:
    rt = Runtime(sim, host=host, control_port=port, log_level=log_level)
    rt.serve_device_ports = device_ports
    if device_ports:
        await rt.sync_servers()
    control = uvicorn.Server(uvicorn.Config(build_control_app(rt), host=host, port=port, log_level=log_level))
    print(f"fabric-sim '{sim.name}': UI http://{host}:{port}/ui/   API docs http://{host}:{port}/docs",
          file=sys.stderr)
    listening = rt.listening_all()
    for name, d in sim.devices.items():
        ls = listening.get(name, {})
        parts = [f"http :{ls['http']}" if "http" in ls else "", f"netconf/ssh :{ls['netconf']}" if "netconf" in ls else "",
                 f"gnmi :{ls['gnmi']}" if "gnmi" in ls else "", f"ssh :{ls['ssh']}" if "ssh" in ls else ""]
        own = "  ".join(p for p in parts if p) or "-"
        err = f"  ! {rt.port_errors[name]}" if name in rt.port_errors else ""
        print(f"  {name:12} {d.type:9} {own:54} /devices/{name}{err}", file=sys.stderr)
    try:
        await control.serve()
    finally:
        await rt.stop_servers()


def _node_group(text: str) -> dict[str, str]:
    pairs = [part.partition("=") for part in text.split(",")]
    if any(key not in GROUP_FIELDS or not value for key, _, value in pairs):
        raise argparse.ArgumentTypeError(f"expected KEY=VALUE,... with keys {', '.join(GROUP_FIELDS)}; got {text!r}")
    return {key: value for key, _, value in pairs}


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="fabric-sim")
    p.add_argument("--version", action="version", version=f"fabric-sim {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the simulator")
    s.add_argument("topology", nargs="?", default="default",
                   help="a topology file, or an example name (see: fabric-sim examples); default: %(default)s")
    s.add_argument("--host", default=os.environ.get("FABRIC_SIM_HOST", "127.0.0.1"),
                   help="listen address (default: $FABRIC_SIM_HOST or 127.0.0.1)")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--no-device-ports", action="store_true", help="only expose devices under /devices/<name>")
    s.add_argument("--log-level", default="warning")
    v = sub.add_parser("validate", help="load a topology and print a summary")
    v.add_argument("topology")
    sub.add_parser("examples", help="list the example topologies")
    g = sub.add_parser("generate", help="print a generated leaf/spine topology as YAML")
    g.add_argument("--name", default="gpu-pod")
    g.add_argument("--spines", type=int, default=2)
    g.add_argument("--leaves", type=int, default=4)
    g.add_argument("--gpus-per-leaf", type=int, default=4)
    g.add_argument("--firewalls", type=int, default=1)
    g.add_argument("--border-leaves", type=int, default=1)
    g.add_argument("--leaf-hwsku", default="Accton-AS9726-32D")
    g.add_argument("--spine-hwsku", default="Accton-AS9726-32D")
    g.add_argument("--sonic-version", default="202405")
    g.add_argument("--gpu-model", default="H100")
    g.add_argument("--gpus-per-node", type=int, default=None, help="default: catalog value for the GPU model")
    g.add_argument("--bmc", choices=["idrac", "openbmc"], default="idrac", help="BMC type of every GPU node")
    g.add_argument("--nic-profile", default="frontend-only")
    g.add_argument("--backend-fabric", action="store_true", help="add rail-optimised backend switches")
    g.add_argument("--roce-qos", action="store_true", help="pre-load lossless RoCE QoS on rail switches + NICs")
    g.add_argument("--dual-homed", action="store_true", help="MCLAG leaf pairs with bonded dual-homed nodes")
    g.add_argument("--bgp-evpn", action="store_true", help="eBGP unnumbered underlay + EVPN overlay on the leaves")
    g.add_argument("--node-group", action="append", type=_node_group, metavar="KEY=VALUE,...",
                   help="a group of equal nodes, e.g. count=4,gpu_model=B300,interconnect=roce (repeat for a mixed "
                        "pod; keys: " + ", ".join(GROUP_FIELDS) + ")")
    g.add_argument("--backend", choices=DESIGNS, help="network for the RoCE NICs, configured and lossless")
    g.add_argument("--backend-spines", type=int, default=2, help="for --backend rails-spines")
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0].startswith("-") and argv[0] not in ("-h", "--help", "--version"):
        argv.insert(0, "serve")  # `fabric-sim --host 0.0.0.0` (e.g. docker run IMAGE --host ...) means serve
    args = p.parse_args(argv)

    if args.cmd == "generate":
        spec = generate(name=args.name, spines=args.spines, leaves=args.leaves, gpus_per_leaf=args.gpus_per_leaf,
                        firewalls=args.firewalls, border_leaves=args.border_leaves, leaf_hwsku=args.leaf_hwsku,
                        spine_hwsku=args.spine_hwsku, sonic_version=args.sonic_version, gpu_model=args.gpu_model,
                        gpus_per_node=args.gpus_per_node, bmc=args.bmc, nic_profile_name=args.nic_profile,
                        backend_fabric=args.backend_fabric, roce_qos=args.roce_qos, dual_homed=args.dual_homed,
                        bgp_evpn=args.bgp_evpn, node_groups=args.node_group, backend=args.backend,
                        backend_spines=args.backend_spines)
        Simulator(spec)  # validate
        yaml.safe_dump(spec, sys.stdout, sort_keys=False, default_flow_style=None)
        return
    if args.cmd == "examples":
        for e in list_examples():
            c = e["counts"]
            print(f"{e['id']:<22} {c['sonic']:>2} sw {c['srx']:>2} fw {c['gpu_node']:>2} gpu {c['storage_server']:>2} stor  {e['title']}")
        return
    path = args.topology
    if not Path(path).exists() and (ex := example_path(path)) is not None:
        path = str(ex)
    sim = Simulator.from_file(path)
    if args.cmd == "validate":
        print(json.dumps(sim.describe(), indent=2))
        return
    try:
        asyncio.run(_serve(sim, args.host, args.port, not args.no_device_ports, args.log_level))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
