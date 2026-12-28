"""Catalog of device models / versions offered by the UI and generator."""

from __future__ import annotations

from typing import Any

SONIC_HWSKUS: dict[str, dict[str, Any]] = {
    "Accton-AS9726-32D": {"ports": 32, "speed": 400000, "platform": "x86_64-accton_as9726_32d-r0"},
    "Arista-7060DX5-64S": {"ports": 64, "speed": 400000, "platform": "x86_64-arista_7060dx5_64s"},
    "Dell-Z9664F-O64": {"ports": 64, "speed": 400000, "platform": "x86_64-dell_z9664f-r0"},
    "Mellanox-SN4600C-C64": {"ports": 64, "speed": 100000, "platform": "x86_64-mlnx_msn4600c-r0"},
    "Mellanox-SN5600-O64": {"ports": 64, "speed": 800000, "platform": "x86_64-nvidia_sn5600-r0"},
    "Celestica-DS5000-O64": {"ports": 64, "speed": 800000, "platform": "x86_64-cel_ds5000-r0"},
}
SONIC_VERSIONS = ["202305", "202311", "202405", "202411", "202505"]

SRX_MODELS: dict[str, list[str]] = {
    "SRX345": [f"ge-0/0/{i}" for i in range(16)],
    "SRX1500": [f"ge-0/0/{i}" for i in range(12)] + [f"xe-0/0/{i}" for i in range(16, 20)],
    "SRX4600": [f"xe-0/0/{i}" for i in range(8)] + ["et-0/0/8", "et-0/0/9"],
    "SRX4700": [f"et-0/0/{i}" for i in range(8)],
    "SRX5400": [f"xe-1/0/{i}" for i in range(10)] + [f"et-1/1/{i}" for i in range(2)],
}
JUNOS_VERSIONS = ["22.4R3-S2", "23.2R2-S1", "23.4R1.10", "23.4R2-S3", "24.2R1.17"]

# NVLink generation, links per GPU and GB/s per link (each direction), as `nvidia-smi nvlink -s` shows them.
_NVLINK3 = {"version": 3, "links": 12, "link_gbs": 25}
_NVLINK4 = {"version": 4, "links": 18, "link_gbs": 26.562}
_NVLINK5 = {"version": 5, "links": 18, "link_gbs": 50}
NVL_RACK_NODES, NVL_RACK_GPUS = 18, 72  # an NVL72 rack: one NVLink domain

# Accelerator catalog. Memory is what nvidia-smi / amd-smi would report (approximate).
# ``rails`` and ``rail_nic`` are the usual backend NICs of a node; ``nvl_rack`` marks NVL72 compute trays.
GPU_CATALOG: dict[str, dict[str, Any]] = {
    "A100": {"name": "NVIDIA A100-SXM4-80GB", "vendor": "NVIDIA", "arch": "Ampere", "memory_mib": 81920,
             "tdp_w": 400, "per_node": 8, "server": "DGX A100", "cpu": ("AMD EPYC 7742 64-Core Processor", 2, 64),
             "nvlink": _NVLINK3, "rails": 8, "rail_nic": ("ConnectX-7", 200)},
    "H100": {"name": "NVIDIA H100 80GB HBM3", "vendor": "NVIDIA", "arch": "Hopper", "memory_mib": 81559,
             "tdp_w": 700, "per_node": 8, "server": "SYS-821GE-TNHR",
             "cpu": ("Intel(R) Xeon(R) Platinum 8480+", 2, 56),
             "nvlink": _NVLINK4, "rails": 8, "rail_nic": ("ConnectX-7", 400)},
    "H200": {"name": "NVIDIA H200", "vendor": "NVIDIA", "arch": "Hopper", "memory_mib": 143771,
             "tdp_w": 700, "per_node": 8, "server": "PowerEdge XE9680",
             "cpu": ("Intel(R) Xeon(R) Platinum 8480+", 2, 56),
             "nvlink": _NVLINK4, "rails": 8, "rail_nic": ("ConnectX-7", 400)},
    "B200": {"name": "NVIDIA B200", "vendor": "NVIDIA", "arch": "Blackwell", "memory_mib": 183359,
             "tdp_w": 1000, "per_node": 8, "server": "HGX B200 (SYS-A21GE-NBRT)",
             "cpu": ("Intel(R) Xeon(R) Platinum 8570", 2, 56),
             "nvlink": _NVLINK5, "rails": 8, "rail_nic": ("ConnectX-7", 400)},
    "B300": {"name": "NVIDIA B300 SXM6", "vendor": "NVIDIA", "arch": "Blackwell Ultra", "memory_mib": 274658,
             "tdp_w": 1100, "per_node": 8, "server": "HGX B300",
             "cpu": ("Intel(R) Xeon(R) 6776P", 2, 64),
             "nvlink": _NVLINK5, "rails": 8, "rail_nic": ("ConnectX-8 SuperNIC", 800)},
    "GB200": {"name": "NVIDIA GB200", "vendor": "NVIDIA", "arch": "Blackwell", "memory_mib": 189471,
              "tdp_w": 1200, "per_node": 4, "server": "GB200 NVL72 compute tray", "cpu": ("NVIDIA Grace", 2, 72),
              "nvlink": _NVLINK5, "rails": 4, "rail_nic": ("ConnectX-7", 400), "nvl_rack": True},
    "GB300": {"name": "NVIDIA GB300", "vendor": "NVIDIA", "arch": "Blackwell Ultra", "memory_mib": 274658,
              "tdp_w": 1400, "per_node": 4, "server": "GB300 NVL72 compute tray", "cpu": ("NVIDIA Grace", 2, 72),
              "nvlink": _NVLINK5, "rails": 4, "rail_nic": ("ConnectX-8 SuperNIC", 800), "nvl_rack": True},
    "L40": {"name": "NVIDIA L40", "vendor": "NVIDIA", "arch": "Ada Lovelace", "memory_mib": 46068,
            "tdp_w": 300, "per_node": 4, "server": "PowerEdge R760xa",
            "cpu": ("Intel(R) Xeon(R) Gold 6548Y+", 2, 32),
            "nvlink": None, "rails": 2, "rail_nic": ("ConnectX-7", 200)},
    "L40S": {"name": "NVIDIA L40S", "vendor": "NVIDIA", "arch": "Ada Lovelace", "memory_mib": 46068,
             "tdp_w": 350, "per_node": 8, "server": "PowerEdge R760xa",
             "cpu": ("Intel(R) Xeon(R) Gold 6548Y+", 2, 32),
             "nvlink": None, "rails": 2, "rail_nic": ("ConnectX-7", 200)},
    "RTX-PRO-6000": {"name": "NVIDIA RTX PRO 6000 Blackwell Server Edition", "vendor": "NVIDIA",
                     "arch": "Blackwell", "memory_mib": 97887, "tdp_w": 600, "per_node": 8,
                     "server": "SYS-522GA-NRT", "cpu": ("Intel(R) Xeon(R) 6767P", 2, 64),
                     "nvlink": None, "rails": 4, "rail_nic": ("ConnectX-8 SuperNIC", 400)},
    "MI300X": {"name": "AMD Instinct MI300X", "vendor": "AMD", "arch": "CDNA 3", "memory_mib": 196592,
               "tdp_w": 750, "per_node": 8, "server": "PowerEdge XE9680",
               "cpu": ("AMD EPYC 9654 96-Core Processor", 2, 96),
               "nvlink": None, "rails": 8, "rail_nic": ("AMD Pensando Pollara 400", 400)},
    "MI325X": {"name": "AMD Instinct MI325X", "vendor": "AMD", "arch": "CDNA 3", "memory_mib": 262144,
               "tdp_w": 1000, "per_node": 8, "server": "AS-8126GS-TNMR",
               "cpu": ("AMD EPYC 9575F 64-Core Processor", 2, 64),
               "nvlink": None, "rails": 8, "rail_nic": ("AMD Pensando Pollara 400", 400)},
    "MI355X": {"name": "AMD Instinct MI355X", "vendor": "AMD", "arch": "CDNA 4", "memory_mib": 294912,
               "tdp_w": 1400, "per_node": 8, "server": "AS-4126GS-NMR-LCC",
               "cpu": ("AMD EPYC 9575F 64-Core Processor", 2, 64),
               "nvlink": None, "rails": 8, "rail_nic": ("AMD Pensando Pollara 400", 400)},
}
GPU_MODELS = list(GPU_CATALOG)
GPU_SERVER_MODELS = sorted({g["server"] for g in GPU_CATALOG.values()} | {"SYS-821GE-TNHR", "DGX H100", "DGX B200"})

# NIC catalog: model -> supported port speeds in Gb/s (first = default).
NIC_MODELS: dict[str, list[int]] = {
    "ConnectX-7": [400, 200, 100],
    "ConnectX-8 SuperNIC": [800, 400, 200],
    "BlueField-3 B3220": [200, 100],
    "BlueField-3 B3140H SuperNIC": [400, 200],
    "ConnectX-6 Dx": [100, 50, 25],
    "Broadcom Thor2 (BCM57608)": [400, 200, 100],
    "AMD Pensando Pollara 400": [400, 200],
    "Intel E810": [100, 25, 10],
}
NIC_ROLES = ["frontend", "backend", "storage", "management"]


def _nics(prefix: str, n: int, role: str, model: str, speed: int) -> list[dict[str, Any]]:
    return [{"name": f"{prefix}{i}", "role": role, "model": model, "speed_gbps": speed} for i in range(n)]


FRONTEND = {"name": "eth0", "role": "frontend", "model": "BlueField-3 B3220", "speed_gbps": 200}
NIC_PROFILES: dict[str, dict[str, Any]] = {
    "frontend-only": {"label": "1× frontend 200G", "nics": [FRONTEND]},
    "hgx-8rail-400g": {"label": "frontend 200G + 8× backend 400G (ConnectX-7)",
                       "nics": [FRONTEND] + _nics("rdma", 8, "backend", "ConnectX-7", 400)},
    "hgx-8rail-400g-storage": {"label": "frontend + 8× backend 400G + 2× storage 200G",
                               "nics": [FRONTEND] + _nics("rdma", 8, "backend", "ConnectX-7", 400)
                               + _nics("stor", 2, "storage", "BlueField-3 B3220", 200)},
    "hgx-8rail-800g": {"label": "frontend 200G + 8× backend 800G (ConnectX-8)",
                       "nics": [FRONTEND] + _nics("rdma", 8, "backend", "ConnectX-8 SuperNIC", 800)},
    "gb200-4rail": {"label": "frontend 400G + 4× backend 400G (GB200 tray)",
                    "nics": [dict(FRONTEND, model="BlueField-3 B3140H SuperNIC", speed_gbps=400)]
                    + _nics("rdma", 4, "backend", "ConnectX-7", 400)},
    "gb300-4rail-800g": {"label": "frontend 400G + 4× backend 800G (GB300 tray)",
                         "nics": [dict(FRONTEND, model="BlueField-3 B3140H SuperNIC", speed_gbps=400)]
                         + _nics("rdma", 4, "backend", "ConnectX-8 SuperNIC", 800)},
    "amd-8rail-400g": {"label": "frontend 200G + 8× backend 400G (Pollara)",
                       "nics": [FRONTEND] + _nics("rdma", 8, "backend", "AMD Pensando Pollara 400", 400)},
}


def nic_profile(name: str) -> list[dict[str, Any]]:
    import copy

    if name not in NIC_PROFILES:
        raise ValueError(f"unknown nic_profile {name!r} (have {sorted(NIC_PROFILES)})")
    return copy.deepcopy(NIC_PROFILES[name]["nics"])


# Disk catalog: ``sizes_tb`` are the sizes on sale, the first being the default.
DISK_MODELS: dict[str, dict[str, Any]] = {
    "Samsung PM1743": {"vendor": "Samsung", "type": "nvme", "sizes_tb": [15.36, 7.68, 3.84, 1.92]},
    "KIOXIA CM7-R": {"vendor": "KIOXIA", "type": "nvme", "sizes_tb": [15.36, 30.72, 7.68, 3.84, 1.92]},
    "Solidigm D5-P5336": {"vendor": "Solidigm", "type": "nvme", "sizes_tb": [61.44, 122.88, 30.72, 15.36, 7.68]},
    "Samsung PM893": {"vendor": "Samsung", "type": "ssd", "sizes_tb": [7.68, 3.84, 1.92, 0.96]},
    "Seagate Exos X24": {"vendor": "Seagate", "type": "hdd", "sizes_tb": [24, 20, 16, 12]},
}
# A storage server as it comes: two frontend cables, bonded with LACP, and 24 NVMe disks.
STORAGE_SERVER = {"server": "PowerEdge R760", "cpu": ("Intel(R) Xeon(R) Gold 6526Y", 2, 16)}
STORAGE_NICS = [dict(FRONTEND, name=f"eth{i}") for i in range(2)]
STORAGE_BOND = {"name": "bond0", "mode": "802.3ad", "members": ["eth0", "eth1"]}
STORAGE_DISKS = [{"count": 24, "model": "Samsung PM1743", "size_tb": 15.36}]

OS_IMAGES = ["ubuntu-22.04", "ubuntu-24.04", "rocky-9.4", "dgx-os-6.2"]
BMC_FIRMWARE = ["1.02.10", "1.03.05", "2.01.00"]
# BMC types a GPU node can have: Redfish resource IDs, factory login and firmware versions.
BMC_TYPES: dict[str, dict[str, Any]] = {
    "openbmc": {"label": "OpenBMC", "username": "root", "password": "0penBmc", "firmware": BMC_FIRMWARE,
                "system": "1", "manager": "1", "chassis": "1", "media": "Cd", "sel": "SEL"},
    "idrac": {"label": "Dell iDRAC9", "username": "root", "password": "calvin",
              "firmware": ["7.10.70.00", "7.10.50.00", "6.10.80.00"],
              "system": "System.Embedded.1", "manager": "iDRAC.Embedded.1", "chassis": "System.Embedded.1",
              "media": "CD", "sel": "Sel"},
}


def catalog() -> dict[str, Any]:
    return {
        "types": {
            "sonic": {
                "label": "SONiC switch",
                "roles": ["SpineRouter", "LeafRouter", "BorderLeaf"],
                "hwskus": SONIC_HWSKUS,
                "versions": SONIC_VERSIONS,
                "defaults": {"hwsku": "Accton-AS9726-32D", "version": "202405", "role": "LeafRouter"},
            },
            "srx": {
                "label": "Juniper SRX firewall",
                "models": SRX_MODELS,
                "versions": JUNOS_VERSIONS,
                "defaults": {"model": "SRX4600", "version": "23.4R1.10"},
            },
            "gpu_node": {
                "label": "GPU node",
                "gpu_models": {k: {kk: vv for kk, vv in v.items() if kk != "cpu"} | {
                    "cpu_model": v["cpu"][0], "cpu_sockets": v["cpu"][1], "cpu_cores": v["cpu"][2]}
                    for k, v in GPU_CATALOG.items()},
                "server_models": GPU_SERVER_MODELS,
                "nic_models": NIC_MODELS,
                "nic_roles": NIC_ROLES,
                "nic_profiles": NIC_PROFILES,
                "os_images": OS_IMAGES,
                "bmc_firmware": BMC_FIRMWARE,
                "bmc_types": {k: {kk: v[kk] for kk in ("label", "username", "password", "firmware")}
                              for k, v in BMC_TYPES.items()},
                "defaults": {"gpus": 8, "gpu_model": "H100", "os": "ubuntu-22.04", "power": "on",
                             "nics": [dict(FRONTEND)], "bmc": "openbmc", "bmc_firmware": "1.02.10"},
            },
            "storage_server": {
                "label": "Storage server",
                "disk_models": DISK_MODELS,
                "server_models": ["PowerEdge R760", "PowerEdge R7625", "PowerEdge R760xd2", "SSG-121E-NES24R"],
                "cpu_model": STORAGE_SERVER["cpu"][0], "cpu_sockets": STORAGE_SERVER["cpu"][1],
                "cpu_cores": STORAGE_SERVER["cpu"][2],
                "defaults": {"model": STORAGE_SERVER["server"], "os": "ubuntu-24.04", "power": "on", "bmc": "idrac",
                             "nics": STORAGE_NICS, "bonds": [STORAGE_BOND], "disks": STORAGE_DISKS},
            },
            "host": {
                "label": "Host / external endpoint",
                "defaults": {"nics": [{"name": "eth0"}]},
            },
        }
    }


def node_nics(gpu_model: str, rails: int = 0, storage: int = 0) -> list[dict[str, Any]]:
    """NICs of a node: one frontend, ``rails`` backend NICs of the kind its GPU model uses, ``storage`` NICs."""
    model, speed = GPU_CATALOG[gpu_model]["rail_nic"]
    return ([dict(FRONTEND)] + _nics("rdma", rails, "backend", model, speed)
            + _nics("stor", storage, "storage", "BlueField-3 B3220", 200))


def interfaces_for(spec: dict[str, Any]) -> list[str]:
    """Physical interface names a spec will have (mirrors the device classes)."""
    t = spec.get("type")
    if t == "sonic":
        n = int(spec.get("ports") or SONIC_HWSKUS.get(spec.get("hwsku", ""), {}).get("ports", 32))
        return [f"Ethernet{i * 4}" for i in range(n)]
    if t == "srx":
        return list(spec.get("interfaces") or SRX_MODELS.get(spec.get("model", "SRX4600"), SRX_MODELS["SRX4600"]))
    nics = spec.get("nics") or (nic_profile(spec["nic_profile"]) if spec.get("nic_profile") else STORAGE_NICS if t == "storage_server" else ["eth0"])
    return [n if isinstance(n, str) else n["name"] for n in nics]
