"""Storage servers: a server (BMC, power, OS, NICs) with disks instead of GPUs.

Out-of-band, the disks are in Redfish (``Storage`` and ``Drives`` of the system). In-band, the agent lists them at
``GET /agent/v1/disks``. What the server exports over the network (NFS, S3, NVMe-oF) is not modelled.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException

from ..catalog import DISK_MODELS, STORAGE_BOND, STORAGE_DISKS, STORAGE_NICS, STORAGE_SERVER
from ..common import uuid_for
from .gpu import ConfigError, Server

DISK_TYPES = {"nvme": ("SSD", "NVMe"), "ssd": ("SSD", "SATA"), "hdd": ("HDD", "SAS")}  # -> Redfish media, protocol
MAX_DISKS = 128


def _letters(i: int) -> str:
    """0 -> a, 25 -> z, 26 -> aa: the kernel's names for SCSI disks."""
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(97 + r) + s
    return s


class StorageServer(Server):
    type = "storage_server"
    label = "Storage server"
    default_memory_gib = 512
    default_server = STORAGE_SERVER["server"]
    default_dell_server = STORAGE_SERVER["server"]
    default_nics = STORAGE_NICS
    default_bonds = [STORAGE_BOND]

    def reset_hardware(self) -> tuple[str, int, int]:
        groups = self.spec.get("disks")
        if not isinstance(groups, (list, type(None))):
            raise ConfigError(f"{self.name}: disks must be a list of groups")
        for g in STORAGE_DISKS if groups is None else groups:
            self._add_disks(g)
        return STORAGE_SERVER["cpu"]

    def _add_disks(self, g: Any) -> None:
        if not isinstance(g, dict):
            raise ConfigError(f"{self.name}: a disk group needs fields such as count, model and size_tb, not {g!r}")
        model = str(g.get("model") or STORAGE_DISKS[0]["model"])
        info = DISK_MODELS.get(model, {})
        kind = str(g.get("type") or info.get("type", "nvme"))
        if kind not in DISK_TYPES:
            raise ConfigError(f"{self.name}: unknown disk type {kind!r} (use {', '.join(DISK_TYPES)})")
        try:
            count, size_tb = int(g.get("count", 1)), float(g.get("size_tb") or info.get("sizes_tb", [0])[0])
        except (TypeError, ValueError):
            raise ConfigError(f"{self.name}: disk count and size_tb must be numbers") from None
        if not size_tb > 0 or size_tb == float("inf"):
            raise ConfigError(f"{self.name}: disk {model!r} needs a size_tb above 0")
        if count < 0 or len(self.disks) + count > MAX_DISKS:
            raise ConfigError(f"{self.name}: a storage server has 0 to {MAX_DISKS} disks")
        for _ in range(count):
            slot = len(self.disks)
            n = sum((d["type"] == "nvme") == (kind == "nvme") for d in self.disks)
            self.disks.append({
                "name": f"nvme{n}n1" if kind == "nvme" else f"sd{_letters(n)}",
                "slot": slot,
                "model": model,
                "manufacturer": info.get("vendor", model.split(" ")[0]),
                "type": kind,
                "size_bytes": round(size_tb * 10**12),
                "serial": uuid_for(self.name, "disk", str(slot)).replace("-", "")[:14].upper(),
                "health": "OK",
            })

    @property
    def capacity_tb(self) -> float:
        return round(sum(d["size_bytes"] for d in self.disks) / 10**12, 2)

    def system_description(self) -> str:
        return f"{self.os.get('image')} ({len(self.disks)} disks, {self.capacity_tb:g} TB)"

    def agent_info(self) -> dict[str, Any]:
        return {"hostname": self.name, "os": self.os["image"], "disks": len(self.disks), "capacity_tb": self.capacity_tb,
                "cpu_model": self.cpu_model, "cpu_sockets": self.cpu_sockets, "cpu_cores": self.cpu_cores,
                "memory_gib": self.memory_gib}

    def summary(self) -> dict[str, Any]:
        return {**super().summary(), "disks": self.disks, "capacity_tb": self.capacity_tb}

    # ---- Redfish ------------------------------------------------------------
    def _controller(self) -> str:
        return "CPU.1" if self.bmc == "idrac" else "1"

    def _drive_id(self, disk: dict[str, Any]) -> str:
        if self.bmc == "idrac":
            return f"Disk.Bay.{disk['slot']}:Enclosure.Internal.0-1"
        return disk["name"]

    def rf_storage(self) -> dict[str, Any]:
        path = f"{self.rf_paths['system']}/Storage/{self._controller()}"
        return {"@odata.id": path, "@odata.type": "#Storage.v1_15_0.Storage", "Id": self._controller(),
                "Name": "Direct attached storage", "Status": {"State": "Enabled", "Health": "OK"},
                "Drives@odata.count": len(self.disks),
                "Drives": [{"@odata.id": f"{path}/Drives/{self._drive_id(d)}"} for d in self.disks]}

    def rf_drive(self, drive_id: str) -> dict[str, Any] | None:
        d = next((x for x in self.disks if self._drive_id(x) == drive_id), None)
        if d is None:
            return None
        media, protocol = DISK_TYPES[d["type"]]
        return {"@odata.id": f"{self.rf_paths['system']}/Storage/{self._controller()}/Drives/{drive_id}",
                "@odata.type": "#Drive.v1_17_0.Drive", "Id": drive_id, "Name": f"Disk {d['slot']}",
                "Model": d["model"], "Manufacturer": d["manufacturer"], "SerialNumber": d["serial"],
                "MediaType": media, "Protocol": protocol, "CapacityBytes": d["size_bytes"],
                **({"RotationSpeedRPM": 7200} if media == "HDD" else {"PredictedMediaLifeLeftPercent": 100}),
                "FailurePredicted": False, "Status": {"State": "Enabled", "Health": d["health"]}}

    def add_hardware_routes(self, app: FastAPI, auth: list[Any]) -> None:
        base = f"{self.rf_paths['system']}/Storage"

        @app.get(base, dependencies=auth)
        async def storages():
            return {"@odata.id": base, "Name": "Storage Collection", "Members@odata.count": 1,
                    "Members": [{"@odata.id": f"{base}/{self._controller()}"}]}

        @app.get(f"{base}/{self._controller()}", dependencies=auth)
        async def storage():
            return self.rf_storage()

        @app.get(f"{base}/{self._controller()}/Drives/{{drive_id}}", dependencies=auth)
        async def drive(drive_id: str):
            doc = self.rf_drive(drive_id)
            if doc is None:
                raise HTTPException(404, "not found")
            return doc

        @app.get("/agent/v1/disks")
        async def disks():
            self.require_os()
            return self.disks
