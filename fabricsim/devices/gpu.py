"""Simulated GPU servers (Redfish BMC + in-band host agent) and generic hosts.

GPU node APIs
-------------
Out-of-band, DMTF Redfish (what a GPUaaS control plane uses to power-cycle,
PXE/virtual-media boot and inventory a server)::

    GET   /redfish/v1
    GET   /redfish/v1/Systems/1                       (PATCH Boot override)
    POST  /redfish/v1/Systems/1/Actions/ComputerSystem.Reset  {"ResetType": "On"}
    GET   /redfish/v1/Systems/1/Processors[/GPU_0]     (GPUs as ProcessorType=GPU)
    GET   /redfish/v1/Systems/1/EthernetInterfaces[/eth0]
    POST  /redfish/v1/Managers/1/VirtualMedia/Cd/Actions/VirtualMedia.InsertMedia
    POST  /redfish/v1/SessionService/Sessions          (X-Auth-Token login)

In-band "host agent" (what the OS on the node would expose / what a tenant
would see), only reachable while the node is powered on with an OS::

    GET  /agent/v1/info | /agent/v1/gpus | /agent/v1/nics | /agent/v1/lldp
    PUT  /agent/v1/nics/{nic}   {"address": "10.0.0.11/24", "gateway": "10.0.0.1", "vlan": null}
    POST /agent/v1/ping         {"destination": "10.0.0.12", "protocol": "icmp"}
"""

from __future__ import annotations

import base64
import copy
import ipaddress
import secrets
import time
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from ..common import mac_for, uuid_for
from .base import Device

from ..catalog import GPU_CATALOG, NIC_MODELS, NIC_ROLES, nic_profile


class ConfigError(ValueError):
    pass


BOND_MODES = {"802.3ad", "active-backup", "balance-xor"}
# Host NIC QoS (what `mlnx_qos` / `nvidia-smi`-style tooling would set).
DEFAULT_NIC_QOS = {"trust": "pcp", "pfc": [], "ecn": False, "roce_dscp": 26}


def _speed_mbps(n: dict[str, Any], model: str | None) -> int:
    if n.get("speed_gbps") is not None:
        return int(float(n["speed_gbps"]) * 1000)
    if n.get("speed_mbps") is not None:
        return int(n["speed_mbps"])
    if model in NIC_MODELS:
        return NIC_MODELS[model][0] * 1000
    return 100000


class EndpointDevice(Device):
    """A device with host NICs that hold IP configuration."""

    type = "host"
    default_ssh_username = "ubuntu"
    default_ssh_password = "ubuntu"

    def reset(self) -> None:
        nic_specs = self.spec.get("nics")
        if not nic_specs:
            nic_specs = nic_profile(self.spec["nic_profile"]) if self.spec.get("nic_profile") else ["eth0"]
        self.nics: dict[str, dict[str, Any]] = {}
        for i, n in enumerate(nic_specs):
            if isinstance(n, str):
                n = {"name": n}
            name = str(n.get("name") or "").strip()
            if not name:
                raise ConfigError(f"{self.name}: NIC #{i} has no name")
            if name in self.nics:
                raise ConfigError(f"{self.name}: duplicate NIC name {name}")
            role = n.get("role", "frontend")
            if role not in NIC_ROLES:
                raise ConfigError(f"{self.name}: NIC {name} has invalid role {role!r} (use {NIC_ROLES})")
            model = n.get("model")
            speed = _speed_mbps(n, model)
            if speed <= 0:
                raise ConfigError(f"{self.name}: NIC {name} speed must be positive")
            self.nics[name] = {
                "name": name,
                "mac": mac_for(self.name, name),
                "role": role,
                "model": model,
                "speed_mbps": speed,
                "mtu": int(n.get("mtu", 9000 if role in ("backend", "storage") else 1500)),
                "address": n.get("address"),
                "gateway": n.get("gateway"),
                "vlan": n.get("vlan"),
                "qos": dict(DEFAULT_NIC_QOS, **(n.get("qos") or {})),
            }
        self.bonds: dict[str, dict[str, Any]] = {}
        for b in self.spec.get("bonds") or []:
            self.set_bond(b["name"], b, http=False)

    def export_state(self) -> dict[str, Any]:
        return {"nics": copy.deepcopy(self.nics), "bonds": copy.deepcopy(self.bonds)}

    def import_state(self, state: dict[str, Any]) -> None:
        # Hardware (names, speed, model, role) comes from the topology; only the
        # host-side configuration is carried over, for NICs that still exist.
        for name, saved in (state.get("nics") or {}).items():
            if name in self.nics:
                for k in ("address", "gateway", "vlan", "qos", "mtu"):
                    if k in saved:
                        self.nics[name][k] = copy.deepcopy(saved[k])
        for name, b in (state.get("bonds") or {}).items():
            if all(m in self.nics for m in b.get("members", [])):
                self.bonds[name] = copy.deepcopy(b)

    # ---- bonds (LAG on the host side) -------------------------------------
    def bond_of(self, nic: str) -> str | None:
        for name, b in self.bonds.items():
            if nic in b["members"]:
                return name
        return None

    def set_bond(self, name: str, cfg: dict[str, Any], http: bool = True) -> dict[str, Any]:
        def fail(msg: str):
            if http:
                raise HTTPException(400, msg)
            raise ConfigError(f"{self.name}: bond {name}: {msg}")

        if not name or name in self.nics:
            fail("bond name must be non-empty and differ from NIC names")
        members = list(cfg.get("members") or [])
        mode = cfg.get("mode", "802.3ad")
        if mode not in BOND_MODES:
            fail(f"mode must be one of {sorted(BOND_MODES)}")
        if not members:
            fail("at least one member NIC is required")
        for m in members:
            if m not in self.nics:
                fail(f"no such NIC {m}")
            other = self.bond_of(m)
            if other and other != name:
                fail(f"NIC {m} already belongs to {other}")
        addr, gw, vlan = cfg.get("address"), cfg.get("gateway"), cfg.get("vlan")
        try:
            if addr:
                ipaddress.ip_interface(addr)
            if gw:
                ipaddress.ip_address(gw)
            if vlan not in (None, "") and not 1 <= int(vlan) <= 4094:
                raise ValueError("vlan must be 1-4094")
        except ValueError as e:
            fail(str(e))
        self.bonds[name] = {"name": name, "mode": mode, "members": members, "address": addr, "gateway": gw,
                            "vlan": vlan, "lacp_rate": cfg.get("lacp_rate", "fast")}
        return self.bonds[name]

    def bond_status(self, name: str) -> dict[str, Any]:
        b = dict(self.bonds[name])
        lag = self.sim.lag()
        b["member_state"] = {m: lag.port_state.get((self.name, m), {"state": "down"})["state"] for m in b["members"]}
        b["oper_up"] = any(st in ("bundled", "active") for st in b["member_state"].values())
        return b

    def set_nic_qos(self, nic: str, cfg: dict[str, Any]) -> dict[str, Any]:
        if nic not in self.nics:
            raise HTTPException(404, f"no such NIC {nic}")
        q = dict(self.nics[nic]["qos"])
        if "trust" in cfg:
            if cfg["trust"] not in ("pcp", "dscp"):
                raise HTTPException(400, "trust must be pcp or dscp")
            q["trust"] = cfg["trust"]
        if "pfc" in cfg:
            pfc = sorted({int(x) for x in cfg["pfc"]})
            if any(not 0 <= x <= 7 for x in pfc):
                raise HTTPException(400, "pfc priorities must be 0-7")
            q["pfc"] = pfc
        if "ecn" in cfg:
            q["ecn"] = bool(cfg["ecn"])
        if "roce_dscp" in cfg:
            if not 0 <= int(cfg["roce_dscp"]) <= 63:
                raise HTTPException(400, "roce_dscp must be 0-63")
            q["roce_dscp"] = int(cfg["roce_dscp"])
        self.nics[nic]["qos"] = q
        return q

    def interfaces(self) -> list[str]:
        return list(self.nics)

    def port_mac(self, port: str) -> str:
        return self.nics[port]["mac"] if port in self.nics else super().port_mac(port)

    def is_operational(self) -> bool:
        return True

    def port_admin_up(self, port: str) -> bool:
        return self.is_operational()

    def l3_interfaces(self) -> list[dict[str, Any]]:
        if not self.is_operational():
            return []
        out = []
        bonded = {m for b in self.bonds.values() for m in b["members"]}
        for n in list(self.nics.values()) + list(self.bonds.values()):
            if not n.get("address") or n["name"] in bonded:
                continue
            out.append({
                "nic": n["name"],
                "members": n.get("members"),
                "ip": ipaddress.ip_interface(n["address"]),
                "gateway": ipaddress.ip_address(n["gateway"]) if n.get("gateway") else None,
                "vlan": int(n["vlan"]) if n.get("vlan") not in (None, "") else None,
            })
        return out

    def set_nic(self, nic: str, cfg: dict[str, Any]) -> dict[str, Any]:
        if nic not in self.nics:
            raise HTTPException(404, f"no such NIC {nic}")
        addr, gw, vlan = cfg.get("address"), cfg.get("gateway"), cfg.get("vlan")
        try:
            if addr:
                iface = ipaddress.ip_interface(addr)
                if iface.network.prefixlen == iface.max_prefixlen and "/" not in addr:
                    raise ValueError("address must include a prefix length, e.g. 10.0.0.5/24")
            if gw:
                ipaddress.ip_address(gw)
            if vlan not in (None, "") and not 1 <= int(vlan) <= 4094:
                raise ValueError("vlan must be 1-4094")
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        self.nics[nic].update({"address": addr, "gateway": gw, "vlan": vlan})
        if cfg.get("mtu"):
            if not 576 <= int(cfg["mtu"]) <= 9216:
                raise HTTPException(400, "mtu must be 576-9216")
            self.nics[nic]["mtu"] = int(cfg["mtu"])
        return self.nics[nic]

    # ---- agent API -----------------------------------------------------
    def add_agent_routes(self, app: FastAPI) -> None:
        dev = self

        def require_up():
            if not dev.is_operational():
                raise HTTPException(503, f"{dev.name}: host is not running (power off or OS not installed)")

        @app.get("/agent/v1/info")
        async def info():
            require_up()
            return dev.agent_info()

        @app.get("/agent/v1/nics")
        async def nics():
            require_up()
            return list(dev.nics.values())

        @app.get("/agent/v1/nics/{nic}")
        async def get_nic(nic: str):
            require_up()
            if nic not in dev.nics:
                raise HTTPException(404, f"no such NIC {nic}")
            return dev.nics[nic]

        @app.put("/agent/v1/nics/{nic}")
        async def put_nic(nic: str, request: Request):
            require_up()
            return dev.set_nic(nic, await request.json())

        @app.delete("/agent/v1/nics/{nic}")
        async def del_nic(nic: str):
            require_up()
            dev.set_nic(nic, {})
            return Response(status_code=204)

        @app.get("/agent/v1/nics/{nic}/qos")
        async def get_qos(nic: str):
            require_up()
            if nic not in dev.nics:
                raise HTTPException(404, f"no such NIC {nic}")
            return dev.nics[nic]["qos"]

        @app.put("/agent/v1/nics/{nic}/qos")
        async def put_qos(nic: str, request: Request):
            require_up()
            return dev.set_nic_qos(nic, await request.json())

        @app.get("/agent/v1/bonds")
        async def bonds():
            require_up()
            return [dev.bond_status(b) for b in dev.bonds]

        @app.get("/agent/v1/bonds/{name}")
        async def get_bond(name: str):
            require_up()
            if name not in dev.bonds:
                raise HTTPException(404, f"no such bond {name}")
            return dev.bond_status(name)

        @app.put("/agent/v1/bonds/{name}")
        async def put_bond(name: str, request: Request):
            require_up()
            dev.set_bond(name, await request.json())
            return dev.bond_status(name)

        @app.delete("/agent/v1/bonds/{name}")
        async def del_bond(name: str):
            require_up()
            if dev.bonds.pop(name, None) is None:
                raise HTTPException(404, f"no such bond {name}")
            return Response(status_code=204)

        @app.get("/agent/v1/lldp")
        async def lldp():
            require_up()
            return {n: dev.lldp_neighbor(n) for n in dev.nics}

        @app.post("/agent/v1/ping")
        async def ping(request: Request):
            require_up()
            body = await request.json()
            src = body.get("source_nic")
            src_spec = f"{dev.name}:{src}" if src else dev.name
            return dev.sim.fabric.trace(src_spec, body["destination"], body.get("protocol", "icmp"),
                                        body.get("port"))

    def agent_info(self) -> dict[str, Any]:
        return {"hostname": self.name, "os": "linux"}

    def build_app(self) -> FastAPI:
        app = FastAPI(title=f"Host {self.name}")
        self.add_agent_routes(app)
        return app


class Host(EndpointDevice):
    """Generic always-on endpoint (e.g. external network, storage, internet)."""

    type = "host"

    def summary(self) -> dict[str, Any]:
        s = super().summary()
        s["credentials"] = None
        s["nics"] = list(self.nics.values())
        return s


class GpuNode(EndpointDevice):
    type = "gpu_node"
    default_username = "root"
    default_password = "0penBmc"

    def reset(self) -> None:
        super().reset()
        model = str(self.spec.get("gpu_model", "H100"))
        info = GPU_CATALOG.get(model, {"name": model, "vendor": "NVIDIA", "arch": "custom", "memory_mib": 81920,
                                       "tdp_w": 700, "per_node": 8, "cpu": ("Intel(R) Xeon(R) Platinum 8480+", 2, 56)})
        count = int(self.spec.get("gpus", info["per_node"]))
        if not 0 <= count <= 72:
            raise ConfigError(f"{self.name}: gpus must be between 0 and 72")
        self.gpu_model = model
        self.gpu_info = info
        mem = int(self.spec.get("gpu_memory_mib", info["memory_mib"]))
        self.gpus = [{
            "index": i,
            "name": info["name"],
            "vendor": info["vendor"],
            "architecture": info["arch"],
            "uuid": "GPU-" + uuid_for(self.name, "gpu", str(i)),
            "serial": f"{self.serial}{i:02d}",
            "pci_bus_id": f"0000:{0x18 + i * 0x10:02X}:00.0",
            "memory_total_mib": mem,
            "memory_used_mib": 0,
            "utilization_pct": 0,
            "temperature_c": 34,
            "power_limit_w": info["tdp_w"],
            "power_draw_w": round(info["tdp_w"] * 0.1, 1),
        } for i in range(count)]
        cpu_model, cpu_sockets, cpu_cores = info["cpu"]
        self.cpu_model = self.spec.get("cpu_model", cpu_model)
        self.cpu_sockets = int(self.spec.get("cpu_sockets", cpu_sockets))
        self.cpu_cores = int(self.spec.get("cpu_cores", cpu_cores))
        self.memory_gib = int(self.spec.get("memory_gib", 2048))
        self.power_state = "On" if str(self.spec.get("power", "on")).lower() == "on" else "Off"
        self.boot = {"BootSourceOverrideEnabled": "Disabled", "BootSourceOverrideTarget": "None",
                     "BootSourceOverrideMode": "UEFI"}
        self.virtual_media = {"Image": None, "Inserted": False, "WriteProtected": True}
        self.os: dict[str, Any] = {"image": self.spec.get("os", "ubuntu-22.04"), "state": "installed",
                                   "ready_at": 0.0}
        self.provision_seconds = float(self.spec.get("provision_seconds", 0))
        self.tokens: set[str] = set()

    def export_state(self) -> dict[str, Any]:
        s = super().export_state()
        s.update(power_state=self.power_state, boot=copy.deepcopy(self.boot),
                 virtual_media=copy.deepcopy(self.virtual_media), os=copy.deepcopy(self.os))
        return s

    def import_state(self, state: dict[str, Any]) -> None:
        super().import_state(state)
        for k in ("power_state", "boot", "virtual_media", "os"):
            if k in state:
                setattr(self, k, copy.deepcopy(state[k]))

    def system_description(self) -> str:
        return f"{self.os.get('image')} ({len(self.gpus)}x {self.gpu_model})"

    def os_state(self) -> str:
        if self.os["state"] == "installing" and time.time() >= self.os["ready_at"]:
            self.os["state"] = "installed"
        return self.os["state"]

    def is_operational(self) -> bool:
        return self.power_state == "On" and self.os_state() == "installed"

    def agent_info(self) -> dict[str, Any]:
        return {"hostname": self.name, "os": self.os["image"], "gpus": len(self.gpus),
                "gpu_model": self.gpu_model, "gpu_name": self.gpu_info["name"],
                **({"driver_version": "6.10.5", "rocm_version": "6.3.1"} if self.gpu_info["vendor"] == "AMD"
                   else {"driver_version": "570.124.06", "cuda_version": "12.8"}),
                "cpu_model": self.cpu_model, "cpu_sockets": self.cpu_sockets, "cpu_cores": self.cpu_cores,
                "memory_gib": self.memory_gib}

    # ---- power / boot ----------------------------------------------------
    def reset_action(self, reset_type: str) -> None:
        valid = {"On", "ForceOff", "GracefulShutdown", "ForceRestart", "GracefulRestart", "PowerCycle",
                 "ForceOn", "Nmi"}
        if reset_type not in valid:
            raise HTTPException(400, f"invalid ResetType {reset_type}")
        if reset_type in ("ForceOff", "GracefulShutdown"):
            self.power_state = "Off"
            return
        if reset_type in ("On", "ForceOn") and self.power_state == "On":
            return
        if reset_type == "Nmi":
            return
        self.power_state = "On"
        self._boot()

    def _boot(self) -> None:
        target = self.boot["BootSourceOverrideTarget"]
        enabled = self.boot["BootSourceOverrideEnabled"]
        if enabled != "Disabled" and target in ("Cd", "UsbCd") and self.virtual_media["Inserted"]:
            self._install(self.virtual_media["Image"].rsplit("/", 1)[-1])
        elif enabled != "Disabled" and target == "Pxe":
            self._install(self.spec.get("pxe_image", "pxe-installed-os"))
        if enabled == "Once":
            self.boot["BootSourceOverrideEnabled"] = "Disabled"
            self.boot["BootSourceOverrideTarget"] = "None"

    def _install(self, image: str) -> None:
        # Reprovisioning wipes the host network config, like a real reinstall.
        for n in self.nics.values():
            n.update(address=None, gateway=None, vlan=None, qos=dict(DEFAULT_NIC_QOS))
        self.bonds = {}
        self.os = {"image": image, "state": "installing" if self.provision_seconds else "installed",
                   "ready_at": time.time() + self.provision_seconds}

    # ---- Redfish documents -------------------------------------------
    def rf_system(self) -> dict[str, Any]:
        return {
            "@odata.id": "/redfish/v1/Systems/1",
            "@odata.type": "#ComputerSystem.v1_20_0.ComputerSystem",
            "Id": "1",
            "Name": self.name,
            "HostName": self.name,
            "Manufacturer": self.spec.get("manufacturer", "Supermicro"),
            "Model": self.spec.get("model") or self.gpu_info.get("server", "SYS-821GE-TNHR"),
            "SerialNumber": self.serial,
            "UUID": uuid_for(self.name, "system"),
            "PowerState": self.power_state,
            "Status": {"State": "Enabled", "Health": "OK"},
            "Boot": dict(self.boot, **{
                "BootSourceOverrideTarget@Redfish.AllowableValues": ["None", "Pxe", "Cd", "Hdd", "UsbCd", "BiosSetup"],
            }),
            "ProcessorSummary": {"Count": self.cpu_sockets, "CoreCount": self.cpu_sockets * self.cpu_cores,
                                 "Model": self.cpu_model},
            "MemorySummary": {"TotalSystemMemoryGiB": self.memory_gib},
            "Processors": {"@odata.id": "/redfish/v1/Systems/1/Processors"},
            "EthernetInterfaces": {"@odata.id": "/redfish/v1/Systems/1/EthernetInterfaces"},
            "Actions": {"#ComputerSystem.Reset": {
                "target": "/redfish/v1/Systems/1/Actions/ComputerSystem.Reset",
                "ResetType@Redfish.AllowableValues": ["On", "ForceOff", "GracefulShutdown", "ForceRestart",
                                                      "GracefulRestart", "PowerCycle"],
            }},
            "Oem": {"FabricSim": {"OsImage": self.os["image"], "OsState": self.os_state()}},
        }

    def rf_processor(self, pid: str) -> dict[str, Any] | None:
        base = {"@odata.type": "#Processor.v1_18_0.Processor", "Status": {"State": "Enabled", "Health": "OK"}}
        if pid.startswith("CPU_"):
            i = int(pid[4:])
            if i >= self.cpu_sockets:
                return None
            return dict(base, **{"@odata.id": f"/redfish/v1/Systems/1/Processors/{pid}", "Id": pid, "Name": pid,
                                 "ProcessorType": "CPU", "Model": self.cpu_model, "TotalCores": self.cpu_cores})
        if pid.startswith("GPU_"):
            i = int(pid[4:])
            if i >= len(self.gpus):
                return None
            g = self.gpus[i]
            return dict(base, **{"@odata.id": f"/redfish/v1/Systems/1/Processors/{pid}", "Id": pid, "Name": pid,
                                 "ProcessorType": "GPU", "Model": g["name"], "SerialNumber": g["serial"],
                                 "UUID": g["uuid"].removeprefix("GPU-"),
                                 "Manufacturer": "Advanced Micro Devices, Inc." if g["vendor"] == "AMD" else "NVIDIA Corporation",
                                 "ProcessorArchitecture": "GPU", "MaxTDPWatts": g["power_limit_w"],
                                 "MemorySummary": {"TotalMemorySizeMiB": g["memory_total_mib"]}})
        return None

    def rf_ethernet(self, nic: str) -> dict[str, Any] | None:
        n = self.nics.get(nic)
        if not n:
            return None
        return {"@odata.id": f"/redfish/v1/Systems/1/EthernetInterfaces/{nic}",
                "@odata.type": "#EthernetInterface.v1_9_0.EthernetInterface", "Id": nic, "Name": nic,
                "MACAddress": n["mac"], "PermanentMACAddress": n["mac"], "SpeedMbps": n["speed_mbps"],
                "MTUSize": n["mtu"], "Description": f"{n.get('model') or 'NIC'} ({n['role']})",
                "Oem": {"FabricSim": {"Role": n["role"], "Model": n.get("model")}},
                "LinkStatus": "LinkUp" if self.port_oper_up(nic) else "LinkDown",
                "Status": {"State": "Enabled", "Health": "OK"}}

    # ---- app -------------------------------------------------------------
    def build_app(self) -> FastAPI:
        app = FastAPI(title=f"GPU node {self.name}", description="Simulated Redfish BMC + host agent")
        dev = self

        async def rf_auth(request: Request) -> str:
            if not dev.auth_enabled:
                return dev.username
            tok = request.headers.get("x-auth-token")
            if tok and tok in dev.tokens:
                return dev.username
            h = request.headers.get("authorization", "")
            if h.lower().startswith("basic "):
                try:
                    u, _, p = base64.b64decode(h[6:]).decode().partition(":")
                except Exception:  # noqa: BLE001
                    u, p = "", ""
                if u == dev.username and p == dev.password:
                    return u
            raise HTTPException(401, "authentication required", headers={"WWW-Authenticate": 'Basic realm="BMC"'})

        def coll(odata_id: str, members: list[str], name: str) -> dict[str, Any]:
            return {"@odata.id": odata_id, "Name": name, "Members@odata.count": len(members),
                    "Members": [{"@odata.id": f"{odata_id}/{m}"} for m in members]}

        @app.get("/redfish/v1")
        @app.get("/redfish/v1/")
        async def root():
            return {"@odata.id": "/redfish/v1", "@odata.type": "#ServiceRoot.v1_15_0.ServiceRoot", "Id": "RootService",
                    "Name": "Root Service", "RedfishVersion": "1.17.0", "UUID": uuid_for(dev.name, "bmc"),
                    "Systems": {"@odata.id": "/redfish/v1/Systems"},
                    "Managers": {"@odata.id": "/redfish/v1/Managers"},
                    "Chassis": {"@odata.id": "/redfish/v1/Chassis"},
                    "SessionService": {"@odata.id": "/redfish/v1/SessionService"},
                    "Links": {"Sessions": {"@odata.id": "/redfish/v1/SessionService/Sessions"}}}

        @app.post("/redfish/v1/SessionService/Sessions")
        async def login(request: Request):
            body = await request.json()
            if body.get("UserName") != dev.username or body.get("Password") != dev.password:
                raise HTTPException(401, "invalid credentials")
            tok = secrets.token_hex(16)
            dev.tokens.add(tok)
            return JSONResponse({"@odata.id": f"/redfish/v1/SessionService/Sessions/{tok[:8]}", "Id": tok[:8],
                                 "UserName": dev.username}, status_code=201,
                                headers={"X-Auth-Token": tok,
                                         "Location": f"/redfish/v1/SessionService/Sessions/{tok[:8]}"})

        a = [Depends(rf_auth)]

        @app.get("/redfish/v1/Systems", dependencies=a)
        async def systems():
            return coll("/redfish/v1/Systems", ["1"], "Computer System Collection")

        @app.get("/redfish/v1/Systems/1", dependencies=a)
        async def system():
            return dev.rf_system()

        @app.patch("/redfish/v1/Systems/1", dependencies=a)
        async def patch_system(request: Request):
            body = await request.json()
            boot = body.get("Boot", {})
            allowed_t = {"None", "Pxe", "Cd", "Hdd", "UsbCd", "BiosSetup"}
            allowed_e = {"Disabled", "Once", "Continuous"}
            if "BootSourceOverrideTarget" in boot and boot["BootSourceOverrideTarget"] not in allowed_t:
                raise HTTPException(400, "invalid BootSourceOverrideTarget")
            if "BootSourceOverrideEnabled" in boot and boot["BootSourceOverrideEnabled"] not in allowed_e:
                raise HTTPException(400, "invalid BootSourceOverrideEnabled")
            for k in ("BootSourceOverrideTarget", "BootSourceOverrideEnabled", "BootSourceOverrideMode"):
                if k in boot:
                    dev.boot[k] = boot[k]
            return Response(status_code=204)

        @app.post("/redfish/v1/Systems/1/Actions/ComputerSystem.Reset", dependencies=a)
        async def reset(request: Request):
            body = await request.json()
            dev.reset_action(body.get("ResetType", ""))
            return Response(status_code=204)

        @app.get("/redfish/v1/Systems/1/Processors", dependencies=a)
        async def processors():
            ids = [f"CPU_{i}" for i in range(dev.cpu_sockets)] + [f"GPU_{i}" for i in range(len(dev.gpus))]
            return coll("/redfish/v1/Systems/1/Processors", ids, "Processors Collection")

        @app.get("/redfish/v1/Systems/1/Processors/{pid}", dependencies=a)
        async def processor(pid: str):
            p = dev.rf_processor(pid)
            if p is None:
                raise HTTPException(404, "not found")
            return p

        @app.get("/redfish/v1/Systems/1/EthernetInterfaces", dependencies=a)
        async def eths():
            return coll("/redfish/v1/Systems/1/EthernetInterfaces", list(dev.nics), "Ethernet Interfaces")

        @app.get("/redfish/v1/Systems/1/EthernetInterfaces/{nic}", dependencies=a)
        async def eth(nic: str):
            e = dev.rf_ethernet(nic)
            if e is None:
                raise HTTPException(404, "not found")
            return e

        @app.get("/redfish/v1/Managers", dependencies=a)
        async def managers():
            return coll("/redfish/v1/Managers", ["1"], "Manager Collection")

        @app.get("/redfish/v1/Managers/1", dependencies=a)
        async def manager():
            return {"@odata.id": "/redfish/v1/Managers/1", "Id": "1", "Name": "BMC", "ManagerType": "BMC",
                    "FirmwareVersion": dev.spec.get("bmc_firmware", "1.02.10"), "Status": {"State": "Enabled", "Health": "OK"},
                    "VirtualMedia": {"@odata.id": "/redfish/v1/Managers/1/VirtualMedia"}}

        @app.get("/redfish/v1/Managers/1/VirtualMedia", dependencies=a)
        async def vms():
            return coll("/redfish/v1/Managers/1/VirtualMedia", ["Cd"], "Virtual Media")

        @app.get("/redfish/v1/Managers/1/VirtualMedia/Cd", dependencies=a)
        async def vm():
            return dict(dev.virtual_media, **{
                "@odata.id": "/redfish/v1/Managers/1/VirtualMedia/Cd", "Id": "Cd", "MediaTypes": ["CD", "DVD"],
                "Actions": {
                    "#VirtualMedia.InsertMedia": {"target": "/redfish/v1/Managers/1/VirtualMedia/Cd/Actions/VirtualMedia.InsertMedia"},
                    "#VirtualMedia.EjectMedia": {"target": "/redfish/v1/Managers/1/VirtualMedia/Cd/Actions/VirtualMedia.EjectMedia"},
                }})

        @app.post("/redfish/v1/Managers/1/VirtualMedia/Cd/Actions/VirtualMedia.InsertMedia", dependencies=a)
        async def insert(request: Request):
            body = await request.json()
            if not body.get("Image"):
                raise HTTPException(400, "Image is required")
            dev.virtual_media.update(Image=body["Image"], Inserted=True)
            return Response(status_code=204)

        @app.post("/redfish/v1/Managers/1/VirtualMedia/Cd/Actions/VirtualMedia.EjectMedia", dependencies=a)
        async def eject():
            dev.virtual_media.update(Image=None, Inserted=False)
            return Response(status_code=204)

        @app.get("/redfish/v1/Chassis", dependencies=a)
        async def chassis_coll():
            return coll("/redfish/v1/Chassis", ["1"], "Chassis Collection")

        @app.get("/redfish/v1/Chassis/1", dependencies=a)
        async def chassis():
            return {"@odata.id": "/redfish/v1/Chassis/1", "Id": "1", "Name": "Chassis", "ChassisType": "RackMount",
                    "SerialNumber": dev.serial, "PowerState": dev.power_state}

        # in-band agent
        @app.get("/agent/v1/gpus")
        async def gpus():
            if not dev.is_operational():
                raise HTTPException(503, f"{dev.name}: host is not running")
            return dev.gpus

        self.add_agent_routes(app)
        return app

    def summary(self) -> dict[str, Any]:
        s = super().summary()
        s.update(bmc_firmware=self.spec.get("bmc_firmware", "1.02.10"), power_state=self.power_state,
                 os=self.os["image"], os_state=self.os_state(),
                 gpus=len(self.gpus), gpu_model=self.gpu_model, gpu_name=self.gpu_info["name"],
                 gpu_memory_mib=self.gpus[0]["memory_total_mib"] if self.gpus else 0,
                 cpu_model=self.cpu_model, cpu_sockets=self.cpu_sockets, cpu_cores=self.cpu_cores,
                 memory_gib=self.memory_gib, nics=list(self.nics.values()))
        return s
