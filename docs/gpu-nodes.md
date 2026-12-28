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
| `L40` | NVIDIA L40 | 46068 | 4 | 300 | PowerEdge R760xa |
| `L40S` | NVIDIA L40S | 46068 | 8 | 350 | PowerEdge R760xa |
| `RTX-PRO-6000` | NVIDIA RTX PRO 6000 Blackwell Server Edition | 97887 | 8 | 600 | SYS-522GA-NRT |
| `MI300X` | AMD Instinct MI300X | 196592 | 8 | 750 | PowerEdge XE9680 |
| `MI325X` | AMD Instinct MI325X | 262144 | 8 | 1000 | AS-8126GS-TNMR |
| `MI355X` | AMD Instinct MI355X | 294912 | 8 | 1400 | AS-4126GS-NMR-LCC |

The GPUs show up in Redfish (`Processors`, `ProcessorType: GPU`), in `/agent/v1/gpus`, and in
`nvidia-smi` (or `rocm-smi` for AMD) in the shell, with the names and memory those tools would
report.

## NVLink

NVLink connects GPUs directly, without the network. fabric-sim knows it at two scales:

| | Models | |
|---|---|---|
| **Inside a server** | A100, H100, H200, B200, B300, GB200, GB300 | always there |
| **Across servers** | GB200, GB300 | nodes with the same `nvlink_domain`: one NVL72 rack |
| none | L40, L40S, RTX PRO 6000, AMD | |

```yaml
- {name: gpu01, type: gpu_node, gpu_model: GB200, nvlink_domain: rack1}
- {name: gpu02, type: gpu_node, gpu_model: GB200, nvlink_domain: rack1}
```

A domain holds up to 18 nodes and 72 GPUs of one model. Set it in the topology, in the inspector (*NVLink domain*),
or let the [generator](generator.md#node-groups) build the racks. It needs no cables or addresses.

- **Who can reach whom:** `protocol: nvlink` in a [trace or matrix](control-api.md#reachability), or *NVLink* on the
  Reachability page. A "no" has a reason: another domain, a model without NVLink, a node that is off.
- **On the node:** `nvidia-smi nvlink -s` (links and speed per GPU) and `nvidia-smi topo -m` (GPUs and RDMA NICs).
- **In the agent:** `nvlink` in `GET /agent/v1/info` has the version, links, domain and the nodes in it.

To connect racks, or GPUs without a shared domain, use backend NICs and [RoCE](roce.md).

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

Each GPU node has a BMC of one of two types, chosen per node with `bmc` in the topology or
*BMC type* in the UI inspector:

| `bmc` | Redfish layout | Factory login | Firmware |
|---|---|---|---|
| `openbmc` (default) | `Systems/1`, `Managers/1`, `Chassis/1`, `VirtualMedia/Cd` | `root` / `0penBmc` | `1.02.10` |
| `idrac` | Dell iDRAC9: `Systems/System.Embedded.1`, `Managers/iDRAC.Embedded.1`, `VirtualMedia/CD`, plus Dell OEM data, BIOS settings and the job queue | `root` / `calvin` | `7.10.70.00` |

Nodes you add by hand default to `openbmc`; the [pod generator](generator.md) gives every node
`idrac` unless you pick otherwise. `auth: {username, password}` replaces the factory login. The login in use is shown in the UI:
in the inspector (*BMC login*, and on the *Live* tab) and in the *Login* column of the Devices page.
Log in with HTTP basic auth or a session token (`POST /redfish/v1/SessionService/Sessions`, then
send the `X-Auth-Token` header; `DELETE` the session to log out).

The resources below use the `openbmc` paths; on an `idrac` node, replace `Systems/1` with
`Systems/System.Embedded.1`, `Managers/1` with `Managers/iDRAC.Embedded.1` and `Cd` with `CD`.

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
| `POST /redfish/v1/Managers/1/Actions/Manager.Reset` | reboots the BMC (ends every session) |
| `GET /redfish/v1/Managers/1/LogServices/SEL/Entries` | system event log: power, boot override, media, logins, jobs (`Sel` on iDRAC); `.../Actions/LogService.ClearLog` clears it |

### Dell iDRAC extras

On an `idrac` node:
- `Systems/System.Embedded.1` reports `Manufacturer: Dell Inc.`, a PowerEdge model and a
  7-character service tag as `SerialNumber` and in `Oem.Dell.DellSystem.ChassisServiceTag`.
- **BIOS:** `GET .../Bios` has the current attributes (`BootMode`, `SysProfile`, `LogicalProc`,
  `ProcVirtualization`, `SriovGlobalEnable`, `PxeDev1EnDis`). `PATCH .../Bios/Settings` stages
  changes; unknown attributes or values fail with Dell's `SYS413` / `SYS426` messages.
- **Jobs:** staged BIOS changes apply through a configuration job, as on iDRAC. Either send
  `"@Redfish.SettingsApplyTime": {"ApplyTime": "OnReset"}` with the PATCH (the `Location` header
  names the job), or `POST /redfish/v1/Managers/iDRAC.Embedded.1/Jobs` with
  `{"TargetSettingsURI": "/redfish/v1/Systems/System.Embedded.1/Bios/Settings"}`. The job stays
  `Scheduled` until the next power-on or restart, then becomes `Completed` and the values move to
  the current BIOS. `ApplyTime: Immediate` restarts the node at once.
- `GET /redfish/v1/Managers/iDRAC.Embedded.1/Attributes` has a few iDRAC attributes (IP, DNS name,
  user).

```bash
BMC="-u root:calvin http://127.0.0.1:9202/redfish/v1"
curl -X PATCH $BMC/Systems/System.Embedded.1/Bios/Settings -H 'content-type: application/json' \
     -d '{"Attributes": {"SriovGlobalEnable": "Enabled"}, "@Redfish.SettingsApplyTime": {"ApplyTime": "OnReset"}}'
curl -X POST $BMC/Systems/System.Embedded.1/Actions/ComputerSystem.Reset -H 'content-type: application/json' \
     -d '{"ResetType": "ForceRestart"}'      # the job runs during this boot
```

### BMC web console

Every GPU node serves a BMC web console at its own port (`http://127.0.0.1:9201/`) and under the
control port (`http://127.0.0.1:8080/devices/gpu01/`). Log in with the BMC login. It shows the
system summary and inventory (CPUs, GPUs, NICs with link state), and has power control, boot
override, virtual media and the event log; on `idrac` nodes also the BIOS settings and the job
queue. Everything it does goes through the same Redfish API, so the console and your automation
always agree. The UI links to it from the inspector's *Live* tab and the Devices page.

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
