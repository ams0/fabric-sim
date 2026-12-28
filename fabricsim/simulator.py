"""Simulator: owns devices and cabling, built from a topology file."""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from . import nvlink
from .devices import DEVICE_TYPES, Device
from .fabric import Fabric


class TopologyError(ValueError):
    pass


@dataclass
class Link:
    id: str
    a: tuple[str, str]
    b: tuple[str, str]
    up: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "a": f"{self.a[0]}:{self.a[1]}", "b": f"{self.b[0]}:{self.b[1]}", "up": self.up}


def load_topology(path: str | Path) -> dict[str, Any]:
    with open(path) as f:
        return yaml.safe_load(f)


class Simulator:
    def __init__(self, topology: dict[str, Any]):
        self.topology = copy.deepcopy(topology)
        self.name = topology.get("name", "fabric")
        self.started = time.time()
        self.fabric = Fabric(self)
        self._build()

    @classmethod
    def from_file(cls, path: str | Path) -> "Simulator":
        return cls(load_topology(path))

    def _build(self) -> None:
        self.devices: dict[str, Device] = {}
        defaults = self.topology.get("defaults", {}) or {}
        for spec in self.topology.get("devices", []):
            spec = {**defaults.get(spec.get("type"), {}), **spec}
            t = spec.get("type")
            if t not in DEVICE_TYPES:
                raise TopologyError(f"device {spec.get('name')}: unknown type {t!r} (have {sorted(DEVICE_TYPES)})")
            if spec["name"] in self.devices:
                raise TopologyError(f"duplicate device name {spec['name']}")
            self.devices[spec["name"]] = DEVICE_TYPES[t](self, spec)
        self.links: list[Link] = []
        used: dict[tuple[str, str], str] = {}
        for i, l in enumerate(self.topology.get("links", [])):
            ends = l if isinstance(l, list) else [l["a"], l["b"]]
            pair = []
            for end in ends:
                dev, _, port = str(end).partition(":")
                if dev not in self.devices:
                    raise TopologyError(f"link {ends}: unknown device {dev}")
                if port not in self.devices[dev].interfaces():
                    raise TopologyError(f"link {ends}: {dev} has no interface {port!r}")
                if (dev, port) in used:
                    raise TopologyError(f"link {ends}: {dev}:{port} already used by {used[(dev, port)]}")
                pair.append((dev, port))
            lid = l.get("id", f"link{i}") if isinstance(l, dict) else f"link{i}"
            for p in pair:
                used[p] = lid
            self.links.append(Link(lid, pair[0], pair[1]))
        self._peers: dict[tuple[str, str], Link] = {}
        for link in self.links:
            self._peers[link.a] = link
            self._peers[link.b] = link
        if (problem := nvlink.check(self)) is not None:
            raise TopologyError(problem)

    def peer(self, dev: str, port: str) -> tuple[str, str] | None:
        link = self._peers.get((dev, port))
        if link is None or not link.up:
            return None
        return link.b if link.a == (dev, port) else link.a

    def control_plane(self):
        """BGP/EVPN control-plane state (sessions, RIBs, remote VTEPs), or None if no switch runs BGP."""
        return self.fabric.model().cp

    def lag(self):
        """Current LACP/MCLAG state (computed from config + cabling)."""
        from .lag import compute

        return compute(self)

    def link(self, lid: str) -> Link:
        for l in self.links:
            if l.id == lid:
                return l
        raise KeyError(lid)

    def reset(self) -> None:
        for d in self.devices.values():
            d.reset()
        for l in self.links:
            l.up = True

    def export_state(self) -> dict[str, Any]:
        return {
            "devices": {n: d.export_state() for n, d in self.devices.items()},
            "links": {l.id: l.up for l in self.links},
        }

    def import_state(self, state: dict[str, Any]) -> None:
        for n, s in state.get("devices", {}).items():
            if n in self.devices:
                self.devices[n].import_state(s)
        for lid, up in state.get("links", {}).items():
            try:
                self.link(lid).up = bool(up)
            except KeyError:
                pass

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "devices": [d.summary() for d in self.devices.values()],
            "links": [l.as_dict() for l in self.links],
        }
