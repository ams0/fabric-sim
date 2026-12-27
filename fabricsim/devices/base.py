"""Base class shared by all simulated devices."""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI

from ..common import mac_for, serial_for

if TYPE_CHECKING:
    from ..simulator import Simulator


class Device:
    """A simulated device.

    Subclasses own their configuration state and expose a vendor-faithful
    HTTP API through :meth:`build_app`. The fabric engine reads their state
    through the small, vendor-neutral accessors defined here and in the
    subclasses (see ``fabricsim.fabric``).
    """

    type: str = "device"
    default_username = "admin"
    default_password = "admin"
    # SSH login (defaults to the API credentials; servers use their OS account)
    default_ssh_username: str | None = None
    default_ssh_password: str | None = None

    def __init__(self, sim: "Simulator", spec: dict[str, Any]):
        self.sim = sim
        self.spec = copy.deepcopy(spec)
        self.name: str = spec["name"]
        self.port: int | None = spec.get("port")
        self.netconf_port: int | None = spec.get("netconf_port")
        self.gnmi_port: int | None = spec.get("gnmi_port")
        self.ssh_port: int | None = spec.get("ssh_port")
        auth = spec.get("auth", {}) or {}
        self.auth_enabled: bool = auth.get("enabled", True)
        self.username: str = auth.get("username", self.default_username)
        self.password: str = auth.get("password", self.default_password)
        self.mgmt_ip: str | None = spec.get("mgmt_ip")
        ssh = spec.get("ssh", {}) or {}
        self.ssh_username: str = ssh.get("username", self.default_ssh_username or self.username)
        self.ssh_password: str = ssh.get("password", self.default_ssh_password or self.password)
        self.serial = serial_for(self.name, prefix=self.type[:3].upper())
        self.chassis_mac = mac_for(self.name, "chassis")
        self.reset()

    # ---- lifecycle ---------------------------------------------------
    def reset(self) -> None:
        """Restore factory/topology-defined initial state."""

    def export_state(self) -> dict[str, Any]:
        return {}

    def import_state(self, state: dict[str, Any]) -> None:
        pass

    # ---- physical ----------------------------------------------------
    def interfaces(self) -> list[str]:
        """Names of physical ports that can be cabled in the topology."""
        return []

    def port_admin_up(self, port: str) -> bool:
        return True

    def port_mac(self, port: str) -> str:
        return mac_for(self.name, port)

    def port_oper_up(self, port: str) -> bool:
        if not self.port_admin_up(port):
            return False
        peer = self.sim.peer(self.name, port)
        if peer is None:
            return False
        pdev, pport = peer
        return self.sim.devices[pdev].port_admin_up(pport)

    def management_address(self) -> str | None:
        return self.mgmt_ip

    def lldp_neighbor(self, port: str) -> dict[str, Any] | None:
        peer = self.sim.peer(self.name, port)
        if peer is None or not self.port_oper_up(port):
            return None
        pdev, pport = peer
        d = self.sim.devices[pdev]
        return {
            "system_name": d.name,
            "chassis_id": d.chassis_mac,
            "port_id": pport,
            "port_mac": d.port_mac(pport),
            "management_address": d.management_address(),
            "system_description": d.system_description(),
        }

    def system_description(self) -> str:
        return self.type

    # ---- API ---------------------------------------------------------
    def build_app(self) -> FastAPI:
        raise NotImplementedError

    def summary(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.type,
            "port": self.port,
            "netconf_port": self.netconf_port,
            "gnmi_port": self.gnmi_port,
            "ssh_port": self.ssh_port,
            "ssh": {"username": self.ssh_username, "password": self.ssh_password} if self.ssh_port else None,
            "mgmt_ip": self.mgmt_ip,
            "serial": self.serial,
            "interfaces": self.interfaces(),
            "credentials": {"username": self.username, "password": self.password}
            if self.auth_enabled
            else None,
        }
