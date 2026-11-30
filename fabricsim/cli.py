"""Command line entry point: ``fabric-sim serve topologies/default.yaml``."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

import uvicorn

from .app import build_control_app
from .simulator import Simulator


async def _serve(sim: Simulator, host: str, port: int, device_ports: bool, log_level: str) -> None:
    device_apps = {n: d.build_app() for n, d in sim.devices.items()}
    servers = [uvicorn.Server(uvicorn.Config(build_control_app(sim, device_apps), host=host, port=port,
                                             log_level=log_level))]
    if device_ports:
        for name, d in sim.devices.items():
            if d.port:
                servers.append(uvicorn.Server(uvicorn.Config(device_apps[name], host=host, port=d.port,
                                                             log_level=log_level)))
    print(f"fabric-sim '{sim.name}': control API on http://{host}:{port}", file=sys.stderr)
    for name, d in sim.devices.items():
        own = f"http://{host}:{d.port}" if (device_ports and d.port) else "-"
        print(f"  {name:12} {d.type:9} own port: {own:28} mounted: /devices/{name}", file=sys.stderr)
    await asyncio.gather(*(s.serve() for s in servers))


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="fabric-sim")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the simulator")
    s.add_argument("topology")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--no-device-ports", action="store_true", help="only expose devices under /devices/<name>")
    s.add_argument("--log-level", default="warning")
    v = sub.add_parser("validate", help="load a topology and print a summary")
    v.add_argument("topology")
    args = p.parse_args(argv)

    sim = Simulator.from_file(args.topology)
    if args.cmd == "validate":
        print(json.dumps(sim.describe(), indent=2))
        return
    try:
        asyncio.run(_serve(sim, args.host, args.port, not args.no_device_ports, args.log_level))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
