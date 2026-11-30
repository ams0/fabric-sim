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

GPU_MODELS = ["H100", "H200", "B200", "A100", "MI300X"]
GPU_SERVER_MODELS = ["SYS-821GE-TNHR", "PowerEdge XE9680", "DGX H100", "HGX B200 (Supermicro SYS-A21GE)"]
OS_IMAGES = ["ubuntu-22.04", "ubuntu-24.04", "rocky-9.4", "dgx-os-6.2"]
BMC_FIRMWARE = ["1.02.10", "1.03.05", "2.01.00"]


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
                "gpu_models": GPU_MODELS,
                "server_models": GPU_SERVER_MODELS,
                "os_images": OS_IMAGES,
                "bmc_firmware": BMC_FIRMWARE,
                "defaults": {"gpus": 8, "gpu_model": "H100", "os": "ubuntu-22.04", "power": "on",
                             "nics": ["eth0"], "bmc_firmware": "1.02.10"},
            },
            "host": {
                "label": "Host / external endpoint",
                "defaults": {"nics": [{"name": "eth0"}]},
            },
        }
    }


def interfaces_for(spec: dict[str, Any]) -> list[str]:
    """Physical interface names a spec will have (mirrors the device classes)."""
    t = spec.get("type")
    if t == "sonic":
        n = int(spec.get("ports") or SONIC_HWSKUS.get(spec.get("hwsku", ""), {}).get("ports", 32))
        return [f"Ethernet{i * 4}" for i in range(n)]
    if t == "srx":
        return list(spec.get("interfaces") or SRX_MODELS.get(spec.get("model", "SRX4600"), SRX_MODELS["SRX4600"]))
    nics = spec.get("nics") or ["eth0"]
    return [n if isinstance(n, str) else n["name"] for n in nics]
