# fabric-sim

A simulator of **SONiC switches**, **Juniper SRX firewalls** and **GPU nodes** that exposes
each device's real management API. Use it to build and test a GPU-as-a-Service control plane
(tenant onboarding, network isolation, multi-tenancy) without any hardware.

**[Try the online demo](https://ams0.github.io/fabric-sim/demo/)**: the whole simulator running in your
browser, nothing to install.

Its key feature is the **fabric engine**. After your software programs the devices through their
APIs, the simulator works out the data plane from that configuration (VLANs, VXLAN VNIs, VRFs,
routes, ACLs, SRX zones and policies, cabling, link and power state). You can then ask it
*"can tenant A reach tenant B?"* and get a hop-by-hop trace that explains the answer.

```
                 spine1
                /      \
           leaf1        leaf2 ---- fw1 ---- internet        (topologies/starter.yaml)
           /   \        /   \
       gpu01  gpu02  gpu03  gpu04
```

## Documentation

The full documentation lives in [`docs/`](docs/index.md) and is also served by the simulator:
open the **Docs** page in the UI (`http://127.0.0.1:8080/ui/#/docs`), including from the container
image, and published at <https://ams0.github.io/fabric-sim/>. **[The Fabric Handbook](docs/book-index.md)**
explains every networking feature in turn, from VLANs to EVPN multihoming, route leaking and RoCE, with a
lab for each. The reference pages cover getting started, Docker, the UI, writing topologies, the example designs, every
device API, how the fabric engine decides, BGP/EVPN/ECMP, NAT, LAG/MCLAG, RoCE, the control API,
building and testing a GPUaaS control plane, troubleshooting and limitations.

## Quick start

```bash
pip install -e '.[dev]'
(cd ui && npm ci && npm run build)              # build the web UI (once)
fabric-sim serve                                # 64-GPU B300 pod; UI: http://127.0.0.1:8080/ui/  · each device on its own port

fabric-sim serve starter                        # or a small unconfigured pod, to program yourself:
python examples/tenant_isolation.py             # onboard 2 tenants, print reachability matrix
pytest
```

## Example topologies

`topologies/` holds ready-made designs. Every one except `default` and `starter` has
2 frontend switches, 2 SRX firewalls and 4–8 GPU nodes. All but `starter` ship fully configured from day 0: tenants, gateways,
firewall policy and NAT are already in place, so the reachability matrix tells the story as
soon as it loads. Each file starts with a diagram, the design notes and the reachability you
should expect, plus a "Try:" experiment.

| Example | Design | What it shows |
|---|---|---|
| `default` | 8 servers with 8× B300, 2 × 800G backend switches, 2 frontend leaves | 64 GPUs on a non-blocking lossless RoCE backend, servers and a storage server dual-homed with EVPN multihoming |
| `starter` | 1 spine, 2 leaves, border firewall, 4 nodes | factory config: program it yourself (`examples/tenant_isolation.py`) |
| `vlans-l2` | 2 L2 switches with an 802.1Q trunk, one firewall per tenant | firewall-on-a-stick gateways, SNAT, a DNAT-published inference endpoint |
| `mclag-two-tier-fw` | MCLAG pair, 6 dual-homed nodes (LACP bonds) | internal firewall (tenant zones + shared storage) behind an edge NAT firewall; bond failover |
| `evpn-vxlan` | 2 leaves, eBGP unnumbered over 2 links, 8 nodes | EVPN type-3 VNI stretch, ECMP underlay, per-tenant firewalls on different leaves |
| `evpn-irb-vrf` | same underlay, tenant VRFs with L3VNIs | symmetric IRB: anycast gateways, type-5 routes, VRF default route to each tenant's firewall |
| `l3-ecmp-firewalls` | routed access, per-rack subnets, numbered eBGP | ECMP rack to rack and across two firewalls, with failover when a firewall link drops |
| `anycast-gw-acl` | anycast gateway on both switches, 6 nodes | tenant isolation with stateless SONiC ACLs, firewalls only north-south (ECMP) |
| `frontend-backend-roce` | frontend + 2 rail switches, 4 nodes | per-tenant isolation on the frontend and a lossless RoCE backend (`roce_qos`) |

Load one in any of these ways:
* **UI:** *Examples* in the topology toolbar shows each design's diagram and notes. *Load into
  draft*, then *Apply*.
* **CLI:** pass the name instead of a path: `fabric-sim serve evpn-vxlan`. `fabric-sim examples`
  lists them.
* **Container:** `docker run ... ghcr.io/ams0/fabric-sim:latest serve evpn-vxlan --host 0.0.0.0`
* **API:** `GET /sim/examples` lists them, `GET /sim/examples/{id}` returns one; `PUT` its
  `spec` to `/sim/topology/spec`.

Applying a topology keeps each device's live configuration only while its day-0 config in the
spec (`config_db`, `initial_config`, `roce_qos`, `bonds`, NIC addresses) is unchanged. A device
that comes with new day-0 config, such as `sw1` in a different example, starts from it.

### Container image

CI publishes a ready-to-run image (UI, control API and all device simulators) to GitHub Container
Registry for `linux/amd64` and `linux/arm64`:

```bash
docker login ghcr.io            # the package is private while the repo is private (use a PAT with read:packages)
docker run --rm -p 8080:8080 -p 9001-9300:9001-9300 -p 8300-8399:8300-8399 \
  -p 50050-50199:50050-50199 -p 2200-2399:2200-2399 ghcr.io/ams0/fabric-sim:latest
# an example topology:
docker run --rm -p 8080:8080 -p 9001-9300:9001-9300 -p 8300-8399:8300-8399 \
  -p 50050-50199:50050-50199 -p 2200-2399:2200-2399 ghcr.io/ams0/fabric-sim:latest serve evpn-vxlan
# your own topology:
docker run --rm -p 8080:8080 -p 9001-9300:9001-9300 -p 8300-8399:8300-8399 \
  -p 50050-50199:50050-50199 -p 2200-2399:2200-2399 \
  -v $PWD/pod.yaml:/app/pod.yaml ghcr.io/ams0/fabric-sim:latest serve pod.yaml
```

Arguments after the image name are `fabric-sim` arguments. With none, it serves the default
topology. A leading option implies `serve` (`... fabric-sim:latest --log-level info`), and the
image sets `FABRIC_SIM_HOST=0.0.0.0`, so `--host` is not needed.

Device SSH ports are served on the host running the container (`ssh -p 2202 admin@localhost`),
not on the simulated management IPs, which are not reachable.

Tags: `latest` (default branch), `sha-<short>`, and `X.Y.Z` / `X.Y` for `vX.Y.Z` git tags.
On Docker Desktop for Mac, publish only the ports your topology uses, as each published port
costs startup time. For the default topology:
`-p 8080:8080 -p 9001-9012:9001-9012 -p 9201-9209:9201-9209 -p 50051-50062:50051-50062 -p 2201-2229:2201-2229`.
To build it locally, run `docker build -t fabric-sim .`.

### CI

`.github/workflows/ci.yml` runs on every push and PR:
* pytest on Python 3.11, 3.12 and 3.13, including NETCONF tests with real Juniper PyEZ/ncclient
  clients and gNMI tests with pygnmi
* a UI typecheck and build
* an end-to-end job that:
  * starts the simulator and onboards tenants through the vendor APIs, then asserts isolation
  * checks each device's own port, NETCONF (PyEZ facts) and gNMI
  * hot-applies a generated dual-homed B300 pod with RoCE rails and verifies backend tenant
    isolation and lossless paths

`.github/workflows/docker.yml` builds the image and smoke-tests the container (healthcheck, UI,
Redfish, tenant example inside the container). It pushes to GHCR only from the default branch
and from `v*` tags.

### Releasing

Releases are driven by [`docs/changelog.md`](docs/changelog.md):
1. Rename its `## Unreleased` section, where changes collect, to `## vX.Y.Z - date`, and bump `version` in
   `pyproject.toml` to match.
2. Merge to `main`.

`.github/workflows/release.yml` then:
* checks the entry (version format, `pyproject.toml` match, tag not already taken)
* runs the full CI suite on that commit
* builds and smoke-tests the image, and pushes `ghcr.io/ams0/fabric-sim:X.Y.Z` and `:X.Y`
* creates the `vX.Y.Z` tag and GitHub Release, using the entry as the release notes

Editing `docs/changelog.md` without adding a new version does nothing. Pre-release versions such as
`v1.0.0-rc.1` are published as pre-releases. You can also start the workflow by hand from
Actions → Release → Run workflow.

## Web UI

`http://127.0.0.1:8080/ui/` is a React control panel, laid out as:
* a sidebar for navigation
* a header showing sync state and the Apply button
* a canvas with a floating toolbar
* an inspector with Settings, Live and Cables tabs

Everything it does goes through the `/sim` API. The toolbar's *Generate* builds a leaf/spine
pod, and *Examples* loads one of the [example topologies](#example-topologies).

The UI has **light and dark themes**, switched from the sidebar (Light / Dark / Auto). Auto
follows the OS setting. The choice is remembered per browser and applied before first paint.
The light theme uses white surfaces with a blue accent, the dark theme slate with blue; both use the
system UI font (Inter where installed), so the UI needs no web fonts and works offline.

* **Topology designer:**
  * Add SONiC switches, SRX firewalls, GPU nodes and hosts, and set each one's hardware SKU or
    model, SONiC/Junos version, GPU model and count, OS image, BMC firmware, ASN, loopback, API
    port and credentials.
  * Drag between two devices to add a cable. It takes the next free interface on each side, and
    you can change the ports in the inspector.
  * Rename and delete devices, auto-layout, undo and redo, and import or export YAML.
* **Generate pod:** builds a leaf/spine Clos from counts and SKUs, with groups of different GPU nodes (say B300 and
  A100 on RoCE, GB200 in NVL72 racks, L40 without a backend) and a choice of backend networks. Every generated device gets an `ssh_port`, starting at 2201. Options add dual-homed nodes on MCLAG leaf pairs, a
  BGP/EVPN control plane, and an internet host. The same generator is on the
  CLI: `fabric-sim generate --leaves 8 --gpus-per-leaf 16 --dual-homed > pod.yaml`.
* **Apply** hot-swaps the running topology:
  * Per-device listeners start and stop as needed.
  * Device configuration (CONFIG_DB, SRX config, host IPs) is kept for devices that still exist,
    unless you untick *keep device config*. If a SKU change removes ports, configuration on those
    ports is dropped.
* **Live state:**
  * status dots and port up counts
  * cables coloured by link state; LAG members drawn thicker when bundled and amber when standby
  * PortChannel/bond member states and MCLAG domain state
  * NETCONF/gNMI endpoints
  * failure injection (unplug a cable, power-cycle a GPU node)
  * an "apply RoCE QoS template" button and each device's running config
* **Devices:** searchable and filterable, with copy-ready `ssh` commands, HTTP/NETCONF/gNMI
  endpoints, logins and API docs for every device.
* **Web terminal:** open a shell on any switch, firewall or GPU node right in the browser, from
  the inspector's *Terminal* button, by double-clicking a node, or from the Devices page.
  * Sessions open in a dock at the bottom with tabs, so several devices can stay open at once,
    and they keep running while you switch pages.
  * The dock can be maximized, minimized or reconnected.
  * Each session is a real SSH session to the device's `ssh_port` (with a pty and resize),
    relayed over a WebSocket and rendered with xterm.js. Devices without an SSH listener fall
    back to the same CLI running in-process.
* **Routing:** BGP sessions across the fabric with their state and failure reason, plus each
  switch's routing table per VRF with ECMP next hops, AS paths and EVPN remote VTEPs.
* **Reachability:** a colour-coded all-pairs matrix for ICMP, TCP/UDP with a port, or **RoCEv2**.
  In RoCE mode, ✓ means lossless end to end and ! means reachable but lossy. Click a cell to see
  the hop-by-hop trace, the switch ports it crosses, and any RoCE QoS problems found.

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
| `sonic-portchannel`, `sonic-portchannel-interface` | `PORTCHANNEL_LIST`, `PORTCHANNEL_MEMBER_LIST`, `PORTCHANNEL_INTERFACE[_IPADDR]_LIST` |
| `sonic-mclag` | `MCLAG_DOMAIN_LIST` (source_ip, peer_ip, peer_link), `MCLAG_INTERFACE_LIST` |
| `sonic-port-qos-map`, `sonic-dscp-tc-map`, `sonic-tc-queue-map`, `sonic-tc-priority-group-map` | `PORT_QOS_MAP_LIST` (pfc_enable, maps), map lists (CONFIG_DB shape, e.g. `{"name":"AZURE","26":"3"}`) |
| `sonic-queue`, `sonic-wred-profile`, `sonic-scheduler` | `QUEUE_LIST` (ifname, qindex range), `WRED_PROFILE_LIST` (ecn), `SCHEDULER_LIST` |
| `sonic-buffer-pool`, `sonic-buffer-profile`, `sonic-buffer-pg`, `sonic-pfcwd` | buffer pools/profiles (`xoff` = lossless), `BUFFER_PG_LIST`, `PFC_WD_LIST` |
| `sonic-bgp-global`, `sonic-bgp-neighbor`, `sonic-route-common` | `BGP_GLOBALS_LIST`, `BGP_GLOBALS_AF_LIST` (incl. `advertise-all-vni`, `advertise-ipv4-unicast`), `BGP_GLOBALS_AF_NETWORK_LIST`, `BGP_NEIGHBOR_LIST` (IP or interface = unnumbered), `BGP_NEIGHBOR_AF_LIST`, `ROUTE_REDISTRIBUTE_LIST` |

```bash
curl -u admin:YourPaSsWoRd -X POST http://127.0.0.1:9002/restconf/data/sonic-vlan:sonic-vlan/VLAN \
     -H 'Content-Type: application/yang-data+json' \
     -d '{"sonic-vlan:VLAN_LIST":[{"name":"Vlan100","vlanid":100}]}'
curl -u admin:YourPaSsWoRd http://127.0.0.1:9002/restconf/data/openconfig-lldp:lldp
```

Writes are validated as a whole, like SONiC's CVL, and are atomic. Invalid changes are rejected
with a standard `ietf-restconf:errors` body. Examples: a member referencing an unknown port, a VLAN
deleted while it still has members, a port untagged in two VLANs, a duplicate VNI, a VRF that
doesn't exist, a LAG member that also has its own VLAN membership, an MCLAG interface without a
PortChannel, `pfc_enable` outside 0-7, or a buffer profile still in use.

Interfaces, VRFs, BGP, ACLs and routing policy can also be configured with OpenConfig
(`openconfig-interfaces`, `openconfig-network-instance`, `openconfig-acl`,
`openconfig-routing-policy`), over RESTCONF and gNMI; see [OpenConfig](docs/openconfig.md). For
discovery and state:
* `openconfig-interfaces`: oper status, counters, and PortChannels with their members
* `openconfig-lldp`: neighbours from the cabling
* `openconfig-lacp`: per-member sync/collecting state
* `openconfig-mclag`: domain oper status and peer
* `openconfig-network-instance`: BGP neighbour state per VRF and the routing table (AFT); also
  available over gNMI

`/_sim/config_db` dumps or replaces the raw CONFIG_DB; this is a simulator-only helper.

### SONiC: gNMI (`gnmi_port`, insecure gRPC, `username`/`password` metadata)
`Capabilities`, `Get`, `Set` and `Subscribe` are supported. `Subscribe` handles `ONCE`, `POLL`,
and `STREAM` in `SAMPLE` or `ON_CHANGE` mode. Encodings are `JSON` and `JSON_IETF`.

Paths use the same SONiC YANG models as RESTCONF, for example
`/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST[name=Vlan100]/vlanid`. OpenConfig `interfaces` (with
synthetic counters that increase while a port is up), `network-instances`, `acl` and
`routing-policy` are writable; `lldp`, `lacp`, `mclag` and `system` are read-only. A `Set` request applies all its deletes, replaces and updates as one validated
transaction, so they all succeed or none do.

```python
from pygnmi.client import gNMIclient
with gNMIclient(target=("127.0.0.1", 50052), username="admin", password="YourPaSsWoRd", insecure=True) as gc:
    gc.set(update=[("/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST", [{"name": "Vlan100", "vlanid": 100}])])
    gc.get(path=["/openconfig-interfaces:interfaces/interface[name=Ethernet0]/state/counters"])
```

The gNMI schema is the official `openconfig/gnmi` proto, loaded into a private protobuf
descriptor pool so it never clashes with client libraries in the same process.

### SSH: a CLI on every device (`ssh_port`)
Every device runs an SSH server on the simulator host, each on its own port ("same IP,
different port"). The CLI imitates the real device and acts on the same state as the APIs, so
changes made over SSH show up in RESTCONF, gNMI, the UI and the fabric engine, and the other
way round.

```bash
ssh -p 2202 admin@localhost     # SONiC leaf1     password YourPaSsWoRd
ssh -p 2210 root@localhost      # SRX fw1         password Juniper123
ssh -p 2221 ubuntu@localhost    # GPU node gpu01  password ubuntu
ssh -p 2221 ubuntu@localhost nvidia-smi          # one-shot command
```

| Device | Shell |
|---|---|
| SONiC | `show version`, `show interfaces status`, `show vlan brief`, `show ip interfaces`, `show interfaces portchannel`, `show mclag brief`, `show lldp table`, `show ip route [vrf X]`, `show ip bgp summary`, `show bgp l2vpn evpn summary`, `show vxlan remotevtep`, `show qos interface`, `show runningconfiguration all`; `config vlan add/del`, `config vlan member add -u`, `config interface ip add/remove`, `config interface startup/shutdown/mtu/vrf bind`, `config vrf`, `config portchannel [member] add/del` (validated like the APIs) |
| Junos | operational `show version/interfaces terse/security zones/security policies/security nat source|destination|static/route/lldp neighbors/system commit/configuration`; `configure [exclusive]`, `set`/`delete`, `edit`/`up`/`top`, `show [| compare | display set]`, `commit [check] [comment ".."] [and-quit]`, `rollback n`, `run ...`; pipes `| match`, `| except`, `| count` |
| Linux (GPU node, host) | `nvidia-smi [-L]` / `rocm-smi`, `ip [-br] addr/link/route`, `ip addr add/del/flush`, `ip route add default via`, VLAN sub-interfaces, bonds (`ip link add bond0 type bond mode 802.3ad`, `ip link set eth0 master bond0`, `/proc/net/bonding/bond0`), `mlnx_qos --trust dscp --pfc 0,0,0,1,0,0,0,0`, ECN via `/sys/class/net/*/ecn`, `ping`, `traceroute`, `lldpctl`, `ibv_devices`, `lscpu`, `free` |

Logins default to the device's API credentials. GPU nodes and hosts use their OS account
(`ubuntu`/`ubuntu`). Override this per device with `ssh: {username, password}`. Interactive
sessions have line editing, history and tab completion. A powered-off GPU node refuses the connection with a
reason, the way a real host would stop answering. Only password authentication is supported.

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

The RPCs are `retrieve-source|destination|static-nat-rule-information`, `get-software-information`, `get-chassis-inventory`, `get-interface-information`,
`get-zones-information`, `get-firewall-policies`, `get-route-information`,
`get-lldp-neighbors-information`, `get-commit-information`, `get-configuration`,
`load-configuration` (set/text/json, merge/replace/override, `rollback=N`), `commit-configuration`,
`lock-`/`unlock-configuration` and `discard-changes`. Operational output uses Junos JSON style
(`[{"data": ...}]`).

Commit check rejects: interfaces that don't exist on the model, a `vlan-id` without
`vlan-tagging`, zone or routing-instance interfaces that aren't configured, an interface in two
zones, unknown zones, address-book entries or applications in policies, and invalid routes.

**Logical systems and tenant systems** (`logical-systems <name>`, `tenants <name>`) each get their
own zones, policies, routing instances and NAT, bound to a `system security-profile`, and are
linked through `lt-0/0/0` peer units. Operational RPCs and CLI show commands take
`logical-system=<name|all>` / `tenant=<name|all>`, and `set cli logical-system <name>` scopes a CLI
session. See [docs/srx.md](docs/srx.md#logical-systems-and-tenant-systems).

### SRX: NETCONF over SSH (`netconf_port`)
This follows RFC 6241/6242 with base 1.0 and 1.1 framing, and works with **Juniper PyEZ** and
**ncclient**. Supported operations:
* the standard ones: `get-config`, `edit-config` (`config-text`), `lock`/`unlock`, `commit`,
  `validate`, `discard-changes` and `close-session`
* every Junos RPC listed above, with replies rendered as Junos XML
* `<command>` for common `show` commands

```python
from jnpr.junos import Device
from jnpr.junos.utils.config import Config
with Device(host="127.0.0.1", port=8300, user="root", passwd="Juniper123") as dev:
    print(dev.facts["hostname"], dev.facts["version"])
    with Config(dev, mode="exclusive") as cu:
        cu.load("set security zones security-zone tenant-a", format="set")   # or format="text"
        print(cu.diff()); cu.commit(comment="tenant-a")
```

Configuration is exchanged as set commands, curly-brace text (with Junos `replace:` semantics) or
JSON. Junos *XML* configuration (`<configuration>` elements, the PyEZ default for
`get_config()`) is not supported. Use `options={"format": "set"}` or `"text"` instead.

### GPU node: Redfish BMC + host agent (`root` / `0penBmc`, or `root` / `calvin` with `bmc: idrac`)
* **BMC type per node:** `bmc: openbmc` (default) or `bmc: idrac` for the Dell iDRAC9 layout
  (`Systems/System.Embedded.1`, `Managers/iDRAC.Embedded.1`, Dell OEM data, BIOS settings applied
  through iDRAC-style jobs). Every node also serves a **BMC web console** at `/` on its port.
* **Redfish:** ServiceRoot, Systems/1 (power, `Boot` override PATCH, `ComputerSystem.Reset`),
  Processors (CPUs and GPUs as `ProcessorType: GPU`), EthernetInterfaces (MAC, link state),
  Managers/1/VirtualMedia/Cd (Insert/EjectMedia), Chassis, and SessionService (`X-Auth-Token`).
  Booting from Cd or PXE "reinstalls" the OS, which wipes the host network config. Set
  `provision_seconds` to simulate install time.
* **Agent** (only while powered on with an OS):
  * `/agent/v1/info|gpus|nics|lldp`
  * `PUT /agent/v1/nics/eth0 {"address","gateway","vlan","mtu"}` (the VLAN sub-interface is
    optional)
  * `PUT /agent/v1/nics/rdma0/qos {"trust":"dscp","pfc":[3],"ecn":true,"roce_dscp":26}`: NIC QoS
    for RoCE, like `mlnx_qos`
  * `PUT /agent/v1/bonds/bond0 {"mode":"802.3ad|active-backup|balance-xor","members":[...],"address",...}`,
    whose status includes the LACP state of each member
  * `POST /agent/v1/ping` (traces from the node's point of view)

### `host` devices
These are always-on endpoints with a static IP from the topology, standing in for the internet,
storage and similar services.

## Control API (`:8080`)

| | |
|---|---|
| `GET /sim/topology`, `/sim/devices`, `/sim/status` | inventory, ports and oper state, credentials, links, listener state |
| `GET/PUT /sim/topology/spec?preserve_state=true`, `POST /sim/topology/validate` | read, hot-apply or validate the topology spec; `preserve_state` keeps live device config unless a device's day-0 config changed |
| `GET /sim/examples`, `GET /sim/examples/{id}` | example topologies: titles, diagrams and notes, and the spec to apply |
| `GET /sim/catalog`, `POST /sim/generate` | available SKUs, models and versions; Clos generator |
| `POST /sim/devices/{name}/power` `{"action":"on\|off\|cycle"}`, `GET /sim/devices/{name}/config` | GPU power, running config |
| `WS /sim/devices/{name}/terminal?cols=&rows=` | browser terminal: JSON `{"type":"input","data":..}` / `{"type":"resize","cols":..,"rows":..}` in, terminal bytes out |
| `POST /sim/devices/{name}/roce-qos` | load the reference lossless RoCE QoS template on a SONiC switch (simulator helper) |
| `POST /sim/reachability` `{"source":"gpu01","destination":"10.200.0.11","protocol":"tcp\|udp\|icmp\|roce","port":22}` | forward and return trace with a reason, the switch ports it crosses, and RoCE checks |
| `GET /sim/reachability/matrix?devices=gpu01,gpu02&protocol=roce` | all-pairs matrix (plus a `lossless` matrix for RoCE), ideal for isolation assertions in CI |
| `GET /sim/routing`, `GET /sim/devices/{name}/routing` | BGP sessions (state + reason); per-device routing table by VRF (ECMP sets, AS paths) and EVPN remote VTEPs |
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
* **SONiC ACLs:** L3 tables on the port, PortChannel, VLAN or sub-interface where traffic enters
  (ingress) or leaves (egress), evaluated by priority.
* **LAG / MCLAG** (`fabricsim/lag.py`) works out what LACP would negotiate. A PortChannel or
  host-bond member is **bundled** when its far end is an LACP aggregator; it is **standby** when
  LACP picked another partner system (for example a bond spanning two switches without MCLAG),
  and **suspended** when the far end doesn't run LACP. Static PortChannels and active-backup or
  balance-xor bonds are supported. An MCLAG domain is up when two switches have mirrored
  `MCLAG_DOMAIN` entries and the peer link works. Same-named PortChannels in `MCLAG_INTERFACE`
  then act as a single LACP system, so a bond dual-homed to the pair bundles both links. So do
  PortChannels on the same EVPN Ethernet segment (ESI multihoming), without a peer link. Only
  bundled or active members carry traffic.
* **RoCE** (`protocol: roce`, `fabricsim/qos.py`): the packet walk records the physical switch
  ports it crosses and checks the lossless chain.
  * **Sending NIC:** trust DSCP, PFC on the RoCE priority, ECN, MTU.
  * **Each ingress port:** the DSCP→TC map, `pfc_enable`, and a lossless (`xoff`) buffer for the
    priority group.
  * **Each egress port:** `pfc_enable`, and a WRED/ECN profile on the queue.
  * **Every port:** MTU.
  * **Receiving NIC:** the same checks as the sender.
  * **Firewall in the path:** fails the check.

  The result reports `lossless` and `ecn` with a per-hop list of checks. RoCE traffic uses
  UDP/4791 for firewall and ACL matching.
* **NAT** (SRX): the order follows Junos: static NAT, then destination NAT, then the route
  lookup, then the security policy (which sees the *translated* destination and the original
  source), then reverse static NAT or source NAT.
  * Supported: `source-nat interface | pool | off`, destination pools with a port, and
    `static-nat prefix`, which works in both directions.
  * `security nat proxy-arp` is required for translated addresses that don't belong to an
    interface; a trace says so when it's missing.
  * Replies are translated back through a session table. Traces list every translation and
    report the packet as delivered (post-NAT source, destination and port).
* **ECMP**: when a static or BGP route has several usable next hops, each flow is hashed onto one
  (source, destination, protocol, port), so different flows take different paths. Next hops whose
  neighbour no longer answers (link down) drop out, so traffic fails over. Traces show the ECMP set
  and the chosen path.
* **BGP / EVPN control plane** (`fabricsim/routing.py`): switches with `BGP_GLOBALS` run BGP;
  topologies without BGP keep the idealised model.
  * **Sessions:** numbered, unnumbered (`BGP_NEIGHBOR|default|EthernetN`) and iBGP/multihop.
    Each is either Established or shows why not: peer not configured, remote-as mismatch, no
    route to the neighbour, admin down, link down.
  * **IPv4 unicast:** path vector with AS-path loop prevention, iBGP split horizon and route
    reflectors, ECMP up to `max_ebgp_paths` / `max_ibgp_paths` (default 64), plus network
    statements and connected/static/attached-host redistribution.
  * **Route leaking:** `import_vrf` copies BGP routes between the VRFs of a switch, with an optional
    route map.
  * **Routing on BGP switches:** each switch routes on its own table (connected, then static,
    then BGP).
  * **EVPN:** type-3 routes stretch a VNI between two VTEPs only when each learned the other's
    route and the remote VTEP is reachable in the underlay. Type-5 routes carry tenant-VRF
    prefixes between VRFs that share an L3VNI.
  * **Routing policy:** route maps with prefix, community and AS-path sets, on neighbours,
    redistribution and type-5 routes. Traces name the policy that filtered a route.
  * **Simplification:** the advertised next hop is always the advertising router (next-hop-self).
* **Not modelled (yet):** BGP on the SRX, IPv6 forwarding, MAC/ARP
  tables, VXLAN underlay QoS.

## Writing topologies
See `topologies/` for complete examples. Device fields are `name`, `type` (`sonic|srx|gpu_node|storage_server|host`),
`port`, `ssh_port`, `mgmt_ip`, `auth: {username, password, enabled}` and
`ssh: {username, password}`. Each type also has its own options:
* **sonic:** `hwsku` (sets the port count and speed), `version`, `role`, `ports`, `asn`,
  `loopback`, `gnmi_port`, `config_db` (initial CONFIG_DB overlay), `roce_qos` (a list of
  ports, or `all`: pre-loads the lossless RoCE template, i.e. DSCP 26 to TC 3, PFC on priority 3
  and ECN/WRED, on those ports)
* **srx:** `model` (sets the interface list), `version`, `interfaces`, `netconf_port`,
  `initial_config` (set commands)
* **storage_server:** `disks` (`{count, model, size_tb}`), and the server fields of `gpu_node`; see
  [Storage servers](docs/storage-servers.md).
* **gpu_node:**
  * GPUs: `gpu_model` and `gpus` (count), with `gpu_memory_mib` as an override
  * compute: `model` (server), `cpu_model`, `cpu_sockets`, `cpu_cores`, `memory_gib`
  * NICs: `nics` (each optionally with `qos`, plus `address`, `gateway` and `vlan` to come up
    configured), or a `nic_profile` preset
  * `bonds`: bonds present at boot (`name`, `mode`, `members`, optional `address`/`gateway`)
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
fabric-sim generate --leaves 4 --gpus-per-leaf 8 --gpu-model B300 --nic-profile hgx-8rail-800g \
    --backend-fabric --roce-qos --dual-homed > pod.yaml
fabric-sim serve pod.yaml &
python examples/backend_rail_roce.py   # one VLAN per tenant per rail; checks isolation + lossless paths
```

* `--roce-qos` loads the lossless template (DSCP 26 → TC3, PFC on 3 and 4, lossless PG
  buffers, ECN on queues 3-4, PFC watchdog) on the rail switches. It also sets `trust dscp`,
  PFC 3, ECN and MTU 9000 on the backend NICs.
* `--bgp-evpn` builds a standard EVPN fabric: eBGP unnumbered on every leaf-spine link (spines
  AS 65000, leaf N AS 65100+N), loopbacks redistributed, l2vpn evpn on all sessions, and a VTEP on
  each leaf's loopback with `advertise-all-vni`. Map VLANs to VNIs on the leaves and EVPN does the
  rest. Leaves reach each other's loopbacks over both spines (ECMP).
* `--dual-homed` pairs the leaves as MCLAG peers and pre-loads PortChannel99 as the peer link,
  one PortChannel per server port and the MCLAG domain. It cables `eth0` and `eth1` of each node
  to both leaves of its pair as an LACP bond, so onboarding only needs to add VLANs to
  `PortChannelN`.

Links are written as `[devA:port, devB:port]`. `defaults: {<type>: {...}}` applies settings to
every device of a type.

## Roadmap ideas
* Junos XML configuration over NETCONF, and TLS for gNMI
* BGP on the SRX (tenant VRF peering), BFD
* InfiniBand (UFM API) for IB backend fabrics, and congestion and PFC-storm simulation
* A persistent state file, and a UI view for SONiC/SRX configuration diffs
