# Writing topologies

A topology is a YAML (or JSON) document listing devices and the cables between them. Optionally
it also gives each device its **day-0 configuration**: the configuration it boots with. You
can load one at startup (`fabric-sim serve file.yaml`), import it in the UI, or `PUT` it to
`/sim/topology/spec` at runtime.

The [example topologies](examples.md) are complete, commented files and the quickest way to
learn the format.

```yaml
name: my-pod

defaults:                 # optional: settings applied to every device of a type
  gpu_node: {gpu_model: H200, gpus: 8}

devices:
  - {name: leaf1, type: sonic, port: 9002, ssh_port: 2202, gnmi_port: 50052, asn: 65101, loopback: 10.0.0.11/32}
  - {name: fw1,   type: srx,   port: 9100, ssh_port: 2210, netconf_port: 8300, model: SRX4600}
  - {name: gpu01, type: gpu_node, port: 9201, ssh_port: 2221}
  - name: internet
    type: host
    nics: [{name: eth0, address: 203.0.113.10/24, gateway: 203.0.113.1}]

links:
  - [gpu01:eth0, leaf1:Ethernet0]
  - [leaf1:Ethernet120, fw1:xe-0/0/0]
  - {id: uplink, a: "fw1:xe-0/0/1", b: "internet:eth0"}   # long form, with a stable id
```

## Links

A link is either `[devA:port, devB:port]` or `{id, a, b}`. The simulator rejects:
- unknown devices or interfaces;
- an interface used by two links.

Links get ids `link0`, `link1`, ... in order unless you give one; the id is what
`POST /sim/links/{id}/down` takes.

## Common fields

| Field | |
|---|---|
| `name` | unique device name (also its hostname) |
| `type` | `sonic`, `srx`, `gpu_node`, `storage_server` or `host` |
| `port` | the device's own HTTP port (vendor API). Optional: the device is always reachable under `/devices/<name>` on the control port |
| `ssh_port` | port of the device's CLI over SSH |
| `mgmt_ip` | management address shown in the device's own data (LLDP, `show` output). Simulated and not reachable: connect to the simulator host instead |
| `auth` | API credentials: `{username, password, enabled}`. `enabled: false` turns authentication off |
| `ssh` | SSH login when it differs from the API login: `{username, password}` |
| `ui` | `{x, y}` canvas position, written by the UI and ignored by the simulator |

Ports must be unique across the whole topology and must not clash with the control port.

## `sonic`

| Field | Default | |
|---|---|---|
| `hwsku` | `Accton-AS9726-32D` | sets the port count, speed and platform; see the table below |
| `ports`, `port_speed` | from the SKU | override the port count or speed (Mb/s) |
| `version` | `202405` | SONiC version string |
| `role` | `LeafRouter` | `DEVICE_METADATA` type (`SpineRouter`, `LeafRouter`, `BorderLeaf`, ...) |
| `asn` | `65000` | `DEVICE_METADATA.bgp_asn`; BGP itself is configured in `BGP_GLOBALS` |
| `loopback` | - | address for `Loopback0`, e.g. `10.0.0.11/32` |
| `gnmi_port` | - | enables the gNMI server on this port |
| `config_db` | - | day-0 CONFIG_DB tables, merged over the factory config |
| `roce_qos` | - | list of ports, or `all`: loads the lossless RoCE template on them (see [RoCE](roce.md)) |
| `backend` | `false` | marks a backend (rail) switch; informational |

Ports are named `Ethernet0`, `Ethernet4`, ... (4 lanes each), as on most 400G/800G platforms.

| SKU | Ports | Speed |
|---|---|---|
| `Accton-AS9726-32D` | 32 | 400G |
| `Arista-7060DX5-64S` | 64 | 400G |
| `Dell-Z9664F-O64` | 64 | 400G |
| `Mellanox-SN4600C-C64` | 64 | 100G |
| `Mellanox-SN5600-O64` | 64 | 800G |
| `Celestica-DS5000-O64` | 64 | 800G |

`config_db` uses the CONFIG_DB layout: table, then key (with `|` separators, quoted in YAML),
then fields. For example:

```yaml
config_db:
  VLAN:
    Vlan100: {vlanid: "100"}
  VLAN_MEMBER:
    "Vlan100|Ethernet0": {tagging_mode: untagged}
    "Vlan100|Ethernet124": {tagging_mode: tagged}
  VLAN_INTERFACE:
    Vlan100: {vrf_name: Vrf-a}
    "Vlan100|10.100.0.1/24": {}
```

The [SONiC reference](sonic.md#config_db-cheat-sheet) lists the tables the simulator
understands.

## `srx`

| Field | Default | |
|---|---|---|
| `model` | `SRX4600` | sets the interface list; see below |
| `interfaces` | from the model | override the interface list |
| `version` | `23.4R1.10` | Junos version |
| `netconf_port` | - | enables NETCONF over SSH on this port |
| `initial_config` | - | day-0 configuration as Junos `set` commands (a YAML block string), committed at boot |

| Model | Interfaces |
|---|---|
| `SRX345`, `SRX1500` | 16 × `ge-0/0/N` |
| `SRX4600` | 10 × `xe-0/0/N` |
| `SRX4700` | 8 × `et-0/0/N` |
| `SRX5400` | 12 × `xe-1/0/N` |

```yaml
initial_config: |
  set interfaces xe-0/0/0 vlan-tagging
  set interfaces xe-0/0/0 unit 100 vlan-id 100
  set interfaces xe-0/0/0 unit 100 family inet address 10.100.0.1/24
  set security zones security-zone tenant-a interfaces xe-0/0/0.100
```

What the SRX configuration supports is described in the [SRX reference](srx.md).

## `gpu_node`

| Field | Default | |
|---|---|---|
| `gpu_model` | `H100` | one of the [GPU catalog](gpu-nodes.md#gpu-catalog) models |
| `gpus` | per model (usually 8) | GPU count |
| `gpu_memory_mib` | per model | override GPU memory |
| `model`, `cpu_model`, `cpu_sockets`, `cpu_cores`, `memory_gib` | per GPU model | server hardware |
| `nics` | `[eth0]` | NIC list, see below |
| `nic_profile` | - | a NIC preset instead of `nics` |
| `nvlink_domain` | - | NVL72 rack the node belongs to (GB200 and GB300, up to 18 nodes); see [NVLink](gpu-nodes.md#nvlink) |
| `bonds` | - | bonds present at boot |
| `power` | `on` | initial power state |
| `os` | `ubuntu-22.04` | installed OS image |
| `bmc` | `openbmc` | BMC type: `openbmc` or `idrac` (Dell iDRAC9). Sets the Redfish layout and the factory login; see [GPU nodes](gpu-nodes.md#redfish-bmc) |
| `bmc_firmware` | per `bmc` | BMC firmware version string (shown in Redfish) |
| `provision_seconds` | `0` | simulated OS install time after a PXE/virtual-media boot |

Each NIC is a name or a mapping:

```yaml
nics:
  - eth0                                                   # frontend, defaults
  - {name: eth1, role: frontend, model: BlueField-3 B3220, speed_gbps: 200,
     address: 10.100.0.11/24, gateway: 10.100.0.1}         # comes up configured
  - {name: rdma0, role: backend, model: ConnectX-7, speed_gbps: 400, mtu: 9000,
     address: 172.16.1.11/24, qos: {trust: dscp, pfc: [3], ecn: true, roce_dscp: 26}}
```

| NIC field | |
|---|---|
| `name` | interface name |
| `role` | `frontend`, `backend`, `storage` or `management` |
| `model`, `speed_gbps` | the model sets a default speed |
| `mtu` | default 9000 for backend/storage, 1500 otherwise |
| `address`, `gateway`, `vlan` | host IP configuration at boot (`vlan` makes it a VLAN sub-interface) |
| `qos` | NIC QoS for RoCE: `trust` (`pcp` or `dscp`), `pfc` (priorities), `ecn`, `roce_dscp` |

Bonds:

```yaml
nics: [eth0, eth1]
bonds:
  - {name: bond0, mode: 802.3ad, members: [eth0, eth1], address: 10.100.0.11/24, gateway: 10.100.0.1}
```

Modes are `802.3ad` (LACP), `active-backup` and `balance-xor`. See [LAG and MCLAG](lag-mclag.md).

## `storage_server`

The server fields of a `gpu_node` (NICs, bonds, BMC, CPU, memory, OS, power), and:

| Field | Default | |
|---|---|---|
| `disks` | 24 × 15.36 TB NVMe | groups of disks: `{count, model, size_tb, type}`; see [Storage servers](storage-servers.md#disks) |
| `nics`, `bonds` | 2 × 200G frontend in `bond0` | the bond is only there when `nics` isn't set |
| `memory_gib` | 512 | |

## `host`

A host is an always-on endpoint with a static configuration, standing in for the internet, a
storage array, a jump host and so on. It takes `nics` (with `address` and `gateway`) and an
`ssh_port`, and has the same agent API and Linux shell as a GPU node, without GPUs or a BMC.

## Day-0 configuration and Apply

When a topology is applied to a running simulator (UI *Apply*, or `PUT /sim/topology/spec`),
each device either keeps its live configuration or starts fresh:

- **`preserve_state=true` (default):** a device keeps its live configuration when a device of
  the same name and type existed before *and* its day-0 config is unchanged. Day-0 config means
  `config_db`, `initial_config`, `roce_qos`, `bonds`, and NIC `address`/`gateway`/`vlan`. A
  device whose day-0 config changed starts from the new config.
- **`preserve_state=false`:** every device starts from its day-0 config.

Link up/down state is carried over for links that still exist. SONiC configuration on ports that
no longer exist (after a SKU change) is dropped.

## Validating

```bash
fabric-sim validate my-pod.yaml           # load it and print the inventory
curl -X POST localhost:8080/sim/topology/validate -H 'content-type: application/json' -d @my-pod.json
```

Validation catches unknown types, duplicate names or ports, bad links, unknown interfaces and
invalid NIC definitions. Device configuration problems (an invalid `config_db` or
`initial_config`) are reported when you use the device: CVL errors on SONiC, commit check on the
SRX.
