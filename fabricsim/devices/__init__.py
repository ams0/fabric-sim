from .base import Device
from .gpu import GpuNode, Host, Server
from .sonic import SonicSwitch
from .srx import SrxFirewall
from .storage import StorageServer

DEVICE_TYPES: dict[str, type[Device]] = {
    "sonic": SonicSwitch,
    "srx": SrxFirewall,
    "gpu_node": GpuNode,
    "storage_server": StorageServer,
    "host": Host,
}

__all__ = ["Device", "SonicSwitch", "SrxFirewall", "GpuNode", "Host", "Server", "StorageServer", "DEVICE_TYPES"]
