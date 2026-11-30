# fabric-sim

A simulator of **SONiC switches**, **Juniper SRX firewalls** and **GPU nodes** that exposes
each device's real management API. Use it to build and test a GPU-as-a-Service control plane
(tenant onboarding, network isolation, multi-tenancy) without any hardware.

Its key feature is the **fabric engine**. After your software programs the devices through their
APIs, the simulator works out the data plane from that configuration (VLANs, VXLAN VNIs, VRFs,
routes, ACLs, SRX zones and policies, cabling, link and power state). You can then ask it
*"can tenant A reach tenant B?"* and get a hop-by-hop trace that explains the answer.

```
                 spine1
                /      \
           leaf1        leaf2 ---- fw1 ---- internet        (topologies/default.yaml)
           /   \        /   \
       gpu01  gpu02  gpu03  gpu04
```

## Quick start

```bash
pip install -e '.[dev]'
(cd ui && npm ci && npm run build)              # build the web UI (once)
fabric-sim serve topologies/default.yaml        # UI: http://127.0.0.1:8080/ui/  · each device on its own port
python examples/tenant_isolation.py             # onboard 2 tenants, print reachability matrix
pytest
```

### Container image

CI publishes a ready-to-run image (UI, control API and all device simulators) to GitHub Container
Registry for `linux/amd64` and `linux/arm64`:

```bash
docker login ghcr.io            # the package is private while the repo is private (use a PAT with read:packages)
docker run --rm -p 8080:8080 -p 9001-9300:9001-9300 ghcr.io/ams0/fabric-sim:latest
# your own topology:
docker run --rm -p 8080:8080 -p 9001-9300:9001-9300 -v $PWD/pod.yaml:/app/pod.yaml \
  ghcr.io/ams0/fabric-sim:latest serve pod.yaml --host 0.0.0.0
```

Tags: `latest` (default branch), `sha-<short>`, and `X.Y.Z` / `X.Y` for `vX.Y.Z` git tags.
To build it locally, run `docker build -t fabric-sim .`.

### CI

`.github/workflows/ci.yml` runs on every push and PR:
* pytest on Python 3.11, 3.12 and 3.13
* a UI typecheck and build
* an end-to-end job that starts the simulator, onboards tenants through the vendor APIs, asserts
  isolation, checks each device's own port, and hot-applies a generated B300 pod

`.github/workflows/docker.yml` builds the image and smoke-tests the container (healthcheck, UI,
Redfish, tenant example inside the container). It pushes to GHCR only from the default branch
and from `v*` tags.

## Web UI

`http://127.0.0.1:8080/ui/` is a React control panel. Everything it does goes through the `/sim` API.

* **Topology designer:**
  * Add SONiC switches, SRX firewalls, GPU nodes and hosts, and set each one's hardware SKU or
    model, SONiC/Junos version, GPU model and count, OS image, BMC firmware, ASN, loopback, API
    port and credentials.
  * Drag between two devices to add a cable. It takes the next free interface on each side, and
    you can change the ports in the inspector.
  * Rename and delete devices, auto-layout, undo and redo, and import or export YAML.
* **Generate pod:** builds a leaf/spine Clos from counts (spines, leaves, GPU nodes per leaf,
  firewalls, border leaves) and SKUs. The same generator is on the CLI:
  `fabric-sim generate --leaves 8 --gpus-per-leaf 16 > pod.yaml`.
* **Apply** hot-swaps the running topology:
  * Per-device listeners start and stop as needed.
  * Device configuration (CONFIG_DB, SRX config, host IPs) is kept for devices that still exist,
    unless you untick *keep device config*. If a SKU change removes ports, configuration on those
    ports is dropped.
* **Live state:** status dots and port up counts, cables coloured by link state, and failure
  injection (unplug a cable, power-cycle a GPU node). It also shows the running config of each
  device.
* **Devices:** endpoints, logins and API docs for every device.
* **Reachability:** a colour-coded all-pairs matrix (ICMP, TCP or UDP with a port). Click a
  cell to see the hop-by-hop trace and why traffic was allowed or dropped.

For UI development, run `cd ui && npm run dev`. Vite serves the UI on :5173 and proxies `/sim`
and `/devices` to the simulator on :8080.

```
reachability (row -> column):
                     gpu01:eth0      gpu02:eth0      gpu03:eth0      gpu04:eth0   internet:eth0
     gpu01:eth0               -              no             yes              no             yes
     gpu02:eth0              no               -              no             yes             yes
     ...
gpu01 -> gpu02: fw1: no policy matched tenant-a -> tenant-b (default deny)
```

Each device is served **on its own port** (as set in the topology), so your code talks to it the
way it would talk to real hardware. Each device is also mounted under
`http://127.0.0.1:8080/devices/<name>/...`. Every app has OpenAPI docs at `/docs`.

## Device APIs

### SONiC: management-framework RESTCONF (`admin` / `YourPaSsWoRd`)
Uses the `sonic-*` YANG models over CONFIG_DB and supports GET/POST/PUT/PATCH/DELETE at module,
table, list, entry and leaf level.

| Module | Lists |
|---|---|
| `sonic-port` | `PORT_LIST` (admin_status, mtu, speed, description) |
| `sonic-vlan` | `VLAN_LIST`, `VLAN_MEMBER_LIST` (tagged / untagged) |
| `sonic-vrf` | `VRF_LIST` (incl. `vni` for L3VNI) |
| `sonic-vlan-interface`, `sonic-interface`, `sonic-loopback-interface` | `*_LIST`, `*_IPADDR_LIST` (SVIs, routed ports, loopbacks) |
| `sonic-vxlan` | `VXLAN_TUNNEL_LIST`, `VXLAN_TUNNEL_MAP_LIST`, `VXLAN_EVPN_NVO_LIST` |
| `sonic-acl` | `ACL_TABLE_LIST`, `ACL_RULE_LIST` |
| `sonic-static-route` | `STATIC_ROUTE_LIST` |

```bash
curl -u admin:YourPaSsWoRd -X POST http://127.0.0.1:9002/restconf/data/sonic-vlan:sonic-vlan/VLAN \
     -H 'Content-Type: application/yang-data+json' \
     -d '{"sonic-vlan:VLAN_LIST":[{"name":"Vlan100","vlanid":100}]}'
curl -u admin:YourPaSsWoRd http://127.0.0.1:9002/restconf/data/openconfig-lldp:lldp
```

Writes are validated as a whole, like SONiC's CVL, and are atomic. Invalid changes are rejected
with a standard `ietf-restconf:errors` body. Examples: a member referencing an unknown port, a VLAN
deleted while it still has members, a port untagged in two VLANs, a duplicate VNI, a VRF that
doesn't exist. Read-only `openconfig-interfaces` (oper status) and `openconfig-lldp` (neighbors
from the cabling) are provided for discovery. `/_sim/config_db` dumps or replaces the raw
CONFIG_DB; this is a simulator-only helper.

### SRX: Junos REST API (`root` / `Juniper123`)
`GET|POST /rpc/<rpc>[@attr=value...][?param=value]`, with a candidate/committed split, lock,
commit check, commit log and rollback history.

```bash
curl -u root:Juniper123 -X POST http://127.0.0.1:9100/rpc/lock-configuration
curl -u root:Juniper123 -X POST 'http://127.0.0.1:9100/rpc/load-configuration@action=set@format=set' \
     --data-binary $'set interfaces xe-0/0/0 vlan-tagging\nset interfaces xe-0/0/0 unit 100 vlan-id 100'
curl -u root:Juniper123 -X POST 'http://127.0.0.1:9100/rpc/commit-configuration?check'
curl -u root:Juniper123 -X POST 'http://127.0.0.1:9100/rpc/commit-configuration?log=tenant-a'
curl -u root:Juniper123 'http://127.0.0.1:9100/rpc/get-configuration@format=set@database=committed'
curl -u root:Juniper123 'http://127.0.0.1:9100/rpc/get-configuration@compare=rollback@rollback=0'   # show | compare
```

The RPCs are `get-software-information`, `get-chassis-inventory`, `get-interface-information`,
`get-zones-information`, `get-firewall-policies`, `get-route-information`,
`get-lldp-neighbors-information`, `get-commit-information`, `get-configuration`,
`load-configuration` (set/json, merge/replace/override, `rollback=N`), `commit-configuration`,
`lock-`/`unlock-configuration` and `discard-changes`. Operational output uses Junos JSON style
(`[{"data": ...}]`).

Commit check rejects: interfaces that don't exist on the model, a `vlan-id` without
`vlan-tagging`, zone or routing-instance interfaces that aren't configured, an interface in two
zones, unknown zones, address-book entries or applications in policies, and invalid routes.

### GPU node: Redfish BMC + host agent (`root` / `0penBmc`)
* **Redfish:** ServiceRoot, Systems/1 (power, `Boot` override PATCH, `ComputerSystem.Reset`),
  Processors (CPUs and GPUs as `ProcessorType: GPU`), EthernetInterfaces (MAC, link state),
  Managers/1/VirtualMedia/Cd (Insert/EjectMedia), Chassis, and SessionService (`X-Auth-Token`).
  Booting from Cd or PXE "reinstalls" the OS, which wipes the host network config. Set
  `provision_seconds` to simulate install time.
* **Agent** (only while powered on with an OS): `/agent/v1/info|gpus|nics|lldp`,
  `PUT /agent/v1/nics/eth0 {"address","gateway","vlan"}` (VLAN sub-interface optional), and
  `POST /agent/v1/ping` (traces from the node's point of view).

### `host` devices
These are always-on endpoints with a static IP from the topology, standing in for the internet,
storage and similar services.

## Control API (`:8080`)

| | |
|---|---|
| `GET /sim/topology`, `/sim/devices`, `/sim/status` | inventory, ports and oper state, credentials, links, listener state |
| `GET/PUT /sim/topology/spec?preserve_state=true`, `POST /sim/topology/validate` | read, hot-apply or validate the topology spec |
| `GET /sim/catalog`, `POST /sim/generate` | available SKUs, models and versions; Clos generator |
| `POST /sim/devices/{name}/power` `{"action":"on\|off\|cycle"}`, `GET /sim/devices/{name}/config` | GPU power, running config |
| `POST /sim/reachability` `{"source":"gpu01","destination":"10.200.0.11","protocol":"tcp","port":22}` | forward and return trace with a reason |
| `GET /sim/reachability/matrix?devices=gpu01,gpu02` | all-pairs matrix, ideal for isolation assertions in CI |
| `GET /sim/l3-interfaces` | computed L3 interfaces, L2 domains and VRFs (for debugging) |
| `POST /sim/links/{id}/down\|up` | failure injection |
| `GET/PUT /sim/state`, `POST /sim/reset` | snapshot, restore and factory reset |

Sources and destinations can be `device`, `device:nic` or an IP address.

## How the fabric engine decides (see `fabricsim/fabric.py`)
* **L2 domains** are built from VLAN membership, tagged and untagged ports, cabling and port
  state. VLANs mapped to the same **VNI** on any switch form one domain (an ideal EVPN underlay is
  assumed).
* **Switch routing** is done per VRF. VRFs with the same `vni` (L3VNI) form one table across
  switches, and the default VRF is global. Routes come from connected subnets and `STATIC_ROUTE`.
* **SRX:** each routing-instance has its own connected and static routes. Zones and ordered
  policies are supported (address-books, address-sets, predefined and custom applications) with
  default deny, plus host-inbound-traffic at zone or interface level. Return traffic is stateful.
* **SONiC ACLs:** ingress L3 tables on the port where traffic enters, evaluated by priority.
* **Not modelled (yet):** NAT, LAG, BGP/EVPN control plane, ECMP, IPv6 forwarding, MAC/ARP
  tables.

## Writing topologies
See `topologies/default.yaml`. Device fields are `name`, `type` (`sonic|srx|gpu_node|host`),
`port`, `mgmt_ip` and `auth: {username, password, enabled}`. Each type also has its own options:
* **sonic:** `hwsku` (sets the port count and speed), `version`, `role`, `ports`, `asn`,
  `loopback`, `config_db` (initial overlay)
* **srx:** `model` (sets the interface list), `version`, `interfaces`, `initial_config` (set commands)
* **gpu_node:**
  * GPUs: `gpu_model` and `gpus` (count), with `gpu_memory_mib` as an override
  * compute: `model` (server), `cpu_model`, `cpu_sockets`, `cpu_cores`, `memory_gib`
  * NICs: `nics`, or a `nic_profile` preset
  * other: `power`, `os`, `bmc_firmware`, `provision_seconds`

Extra keys such as `ui: {x, y}` (canvas position) are ignored by the simulator.

### GPU node hardware
`gpu_model` selects from a catalog: A100, H100, H200, B200, B300, GB200, GB300, L40S,
RTX-PRO-6000, MI300X, MI325X and MI355X. The catalog sets the GPU name and memory as
`nvidia-smi`/`amd-smi` would report them, plus TDP and the default GPU count per node. It also
sets a typical server model and CPU, and any of these can be overridden per node. All of this
shows up in Redfish (`Processors`, `ProcessorType: GPU`), `/agent/v1/gpus` and `/agent/v1/info`.

Each NIC has a `name`, a `role` (`frontend|backend|storage|management`), a `model`
(ConnectX-7/8, BlueField-3, Thor2, Pollara, E810…), `speed_gbps` and `mtu`. The model sets a
default speed, and these appear in Redfish `EthernetInterfaces`. Presets are available via
`nic_profile`: `frontend-only`, `hgx-8rail-400g`, `hgx-8rail-400g-storage`, `hgx-8rail-800g`,
`gb200-4rail`, `gb300-4rail-800g` and `amd-8rail-400g`.

```yaml
- name: gpu01
  type: gpu_node
  gpu_model: B300
  gpus: 8
  nics:
    - {name: eth0,  role: frontend, model: BlueField-3 B3220, speed_gbps: 200}
    - {name: rdma0, role: backend,  model: ConnectX-8 SuperNIC, speed_gbps: 800}
    # ...
```

The generator can add a **rail-optimised backend fabric**: backend NIC *i* of every node is
cabled to rail switch *i*. Nodes are split into groups when a rail switch runs out of ports.

```bash
fabric-sim generate --leaves 4 --gpus-per-leaf 8 --gpu-model B300 --nic-profile hgx-8rail-800g --backend-fabric
```

Links are written as `[devA:port, devB:port]`. `defaults: {<type>: {...}}` applies settings to
every device of a type.

## Roadmap ideas
* gNMI for SONiC and NETCONF over SSH for SRX (PyEZ / ncclient compatibility)
* PortChannel/LAG and MCLAG, a BGP EVPN route view, source NAT on SRX
* RoCE QoS/PFC/ECN config on rail switches, backend reachability checks, and InfiniBand (UFM API)
* Persistent state file, and a UI view for SONiC/SRX configuration diffs
