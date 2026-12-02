# GPU nodes and hosts

A **GPU node** is a server with:
- a **Redfish BMC** (out-of-band: power, boot, virtual media, inventory);
- a **host agent** (in-band: what the installed OS exposes, such as NICs, bonds, NIC QoS and GPUs);
- a **Linux shell** over SSH.

A **host** is a simpler always-on endpoint (internet, storage, ...) with the agent and the shell,
but no GPUs or BMC.

## GPU catalog

`gpu_model` picks the GPUs and sets sensible defaults for the rest of the server. Every value can
be overridden per node (`gpus`, `gpu_memory_mib`, `model`, `cpu_model`, `cpu_sockets`,
`cpu_cores`, `memory_gib`).

| `gpu_model` | Reported name | Memory (MiB) | GPUs/node | TDP (W) | Default server |
|---|---|---|---|---|---|
| `A100` | NVIDIA A100-SXM4-80GB | 81920 | 8 | 400 | DGX A100 |
| `H100` | NVIDIA H100 80GB HBM3 | 81559 | 8 | 700 | SYS-821GE-TNHR |
| `H200` | NVIDIA H200 | 143771 | 8 | 700 | PowerEdge XE9680 |
| `B200` | NVIDIA B200 | 183359 | 8 | 1000 | HGX B200 (SYS-A21GE-NBRT) |
| `B300` | NVIDIA B300 SXM6 | 274658 | 8 | 1100 | HGX B300 |
| `GB200` | NVIDIA GB200 | 189471 | 4 | 1200 | GB200 NVL72 compute tray |
| `GB300` | NVIDIA GB300 | 274658 | 4 | 1400 | GB300 NVL72 compute tray |
| `L40S` | NVIDIA L40S | 46068 | 8 | 350 | PowerEdge R760xa |
| `RTX-PRO-6000` | NVIDIA RTX PRO 6000 Blackwell Server Edition | 97887 | 8 | 600 | SYS-522GA-NRT |
| `MI300X` | AMD Instinct MI300X | 196592 | 8 | 750 | PowerEdge XE9680 |
| `MI325X` | AMD Instinct MI325X | 262144 | 8 | 1000 | AS-8126GS-TNMR |
| `MI355X` | AMD Instinct MI355X | 294912 | 8 | 1400 | AS-4126GS-NMR-LCC |

The GPUs show up in Redfish (`Processors`, `ProcessorType: GPU`), in `/agent/v1/gpus`, and in
`nvidia-smi` (or `rocm-smi` for AMD) in the shell, with the names and memory those tools would
report.

## NICs

Each NIC has a name, a **role** (`frontend`, `backend`, `storage` or `management`), a model,
a speed and an MTU. The model sets the default speed:

| Model | Speeds (Gb/s, first is default) |
|---|---|
| `ConnectX-7` | 400, 200, 100 |
| `ConnectX-8 SuperNIC` | 800, 400, 200 |
| `BlueField-3 B3220` | 200, 100 |
| `BlueField-3 B3140H SuperNIC` | 400, 200 |
| `ConnectX-6 Dx` | 100, 50, 25 |
| `Broadcom Thor2 (BCM57608)` | 400, 200, 100 |
| `AMD Pensando Pollara 400` | 400, 200 |
| `Intel E810` | 100, 25, 10 |

### NIC presets

Instead of listing `nics`, set `nic_profile`:

| `nic_profile` | NICs |
|---|---|
| `frontend-only` | `eth0` 200G |
| `hgx-8rail-400g` | `eth0` 200G + `rdma0-7` 400G ConnectX-7 |
| `hgx-8rail-400g-storage` | as above + `stor0-1` 200G storage |
| `hgx-8rail-800g` | `eth0` 200G + `rdma0-7` 800G ConnectX-8 |
| `gb200-4rail` | `eth0` 400G + `rdma0-3` 400G |
| `gb300-4rail-800g` | `eth0` 400G + `rdma0-3` 800G |
| `amd-8rail-400g` | `eth0` 200G + `rdma0-7` 400G Pollara |

A NIC can come up already configured, with `address`, `gateway`, `vlan` and `qos` in the
topology (see [Writing topologies](topologies.md#gpu_node)).

## Redfish (BMC)

Default login `root` / `0penBmc`, with HTTP basic auth or a session token
(`POST /redfish/v1/SessionService/Sessions`, then send the `X-Auth-Token` header).

| Resource | |
|---|---|
| `GET /redfish/v1` | service root |
| `GET/PATCH /redfish/v1/Systems/1` | power state, boot override (`Boot.BootSourceOverrideTarget`: `None`, `Pxe`, `Cd`, `Hdd`, `UsbCd`, `BiosSetup`; `BootSourceOverrideEnabled`: `Once`, `Continuous`, `Disabled`) |
| `POST /redfish/v1/Systems/1/Actions/ComputerSystem.Reset` | `{"ResetType": "On" \| "ForceOff" \| "GracefulShutdown" \| "ForceRestart" \| "GracefulRestart" \| "PowerCycle" ...}` |
| `GET /redfish/v1/Systems/1/Processors[/{id}]` | CPUs and GPUs |
| `GET /redfish/v1/Systems/1/EthernetInterfaces[/{nic}]` | MAC, speed, link state |
| `GET /redfish/v1/Managers/1`, `.../VirtualMedia/Cd` | BMC and virtual media |
| `POST .../VirtualMedia/Cd/Actions/VirtualMedia.InsertMedia` / `EjectMedia` | `{"Image": "http://.../ubuntu-24.04.iso"}` |
| `GET /redfish/v1/Chassis/1` | chassis |

### Provisioning

Booting with an override to `Cd` (with media inserted) or `Pxe` **reinstalls the OS**:
- the OS image changes to the ISO name (or `pxe-installed-os`);
- the host network configuration (addresses, VLANs, bonds, NIC QoS) is wiped, as a real
  reinstall would;
- the node is unreachable in-band until the install finishes. Set `provision_seconds` in the
  topology to simulate install time.

```bash
BMC="-u root:0penBmc http://127.0.0.1:9201/redfish/v1"
curl -X POST $BMC/Managers/1/VirtualMedia/Cd/Actions/VirtualMedia.InsertMedia -H 'content-type: application/json' \
     -d '{"Image": "http://repo/ubuntu-24.04.iso"}'
curl -X PATCH $BMC/Systems/1 -H 'content-type: application/json' \
     -d '{"Boot": {"BootSourceOverrideTarget": "Cd", "BootSourceOverrideEnabled": "Once"}}'
curl -X POST $BMC/Systems/1/Actions/ComputerSystem.Reset -H 'content-type: application/json' \
     -d '{"ResetType": "ForceRestart"}'
```

A powered-off node drops out of the data plane, fails reachability, and refuses SSH. The UI's
power switch and `POST /sim/devices/<name>/power` do the same.

## Host agent

The agent stands in for what the node's OS (or your own node agent) would do. It answers only
while the node is powered on with an installed OS, and needs no login.

| Endpoint | |
|---|---|
| `GET /agent/v1/info` | hostname, OS, GPU count, ... |
| `GET /agent/v1/gpus` | GPUs |
| `GET /agent/v1/nics`, `GET /agent/v1/nics/{nic}` | NICs with addresses, link, peer |
| `PUT /agent/v1/nics/{nic}` | `{"address": "10.100.0.11/24", "gateway": "10.100.0.1", "vlan": 100, "mtu": 9000}` (`vlan` creates a VLAN sub-interface) |
| `DELETE /agent/v1/nics/{nic}` | remove the IP configuration |
| `GET/PUT /agent/v1/nics/{nic}/qos` | `{"trust": "dscp", "pfc": [3], "ecn": true, "roce_dscp": 26}`, like `mlnx_qos` |
| `GET /agent/v1/bonds`, `GET/PUT/DELETE /agent/v1/bonds/{name}` | `{"mode": "802.3ad", "members": ["eth0","eth1"], "address": ..., "gateway": ...}`; the status shows each member's LACP state |
| `GET /agent/v1/lldp` | LLDP neighbours per NIC |
| `POST /agent/v1/ping` | `{"destination": "10.100.0.13", "source_nic": "eth0", "protocol": "icmp"}`: a reachability trace from this node |

```bash
curl -X PUT http://127.0.0.1:9201/agent/v1/nics/eth0 -H 'content-type: application/json' \
     -d '{"address": "10.100.0.11/24", "gateway": "10.100.0.1"}'
curl -X POST http://127.0.0.1:9201/agent/v1/ping -H 'content-type: application/json' \
     -d '{"destination": "10.100.0.13"}'
```

## Shell

`ssh -p <ssh_port> ubuntu@<host>` (password `ubuntu`). It has `nvidia-smi`, `ip`, bonding,
`mlnx_qos`, `ping`, `traceroute`, `lldpctl` and more, all acting on the same state as the agent.
See [SSH and the CLIs](ssh-cli.md#linux).

## Hosts

`type: host` devices are always on and have no BMC or GPUs. Give them static `nics` in the
topology. They answer the agent API and the shell like a GPU node, so a "storage" or "internet"
host can be pinged, traced to and reconfigured.
