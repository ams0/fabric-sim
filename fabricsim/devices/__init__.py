from .base import Device
from .gpu import GpuNode, Host
from .sonic import SonicSwitch
from .srx import SrxFirewall

DEVICE_TYPES: dict[str, type[Device]] = {
    "sonic": SonicSwitch,
    "srx": SrxFirewall,
    "gpu_node": GpuNode,
    "host": Host,
}

__all__ = ["Device", "SonicSwitch", "SrxFirewall", "GpuNode", "Host", "DEVICE_TYPES"]
