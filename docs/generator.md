# Pod generator

The generator builds leaf/spine (Clos) topologies from a few counts and SKUs. It is available as
the UI's **Generate** button, as `fabric-sim generate`, and as `POST /sim/generate`.

```bash
fabric-sim generate --spines 2 --leaves 4 --gpus-per-leaf 8 > pod.yaml
fabric-sim serve pod.yaml
```

## What it builds

- **Clos fabric:** every leaf connects to every spine, using the leaf's highest-numbered ports as
  uplinks.
- **GPU nodes:** they attach to the leaves from `Ethernet0` upwards.
- **Border:** the first `border_leaves` leaves connect to every firewall, and each firewall
  connects to an `internet` host (`internet`, or `internet1`, `internet2`, ... with several
  firewalls).
- **Ports and addresses:** every device gets its own HTTP port (from 9001), SSH port (from 2201),
  gNMI port (switches, from 50051) or NETCONF port (firewalls, from 8301), plus a management IP.
- **Switch identity:** spines get AS 65000 and leaf N gets AS 65100+N, with loopbacks
  `10.0.0.N/32` (spines) and `10.0.0.(10+N)/32` (leaves).

Without options the result is cabled but unconfigured, like the default topology. The options
below pre-load day-0 configuration.

## Options

| Option (CLI / API) | Default | |
|---|---|---|
| `--name` / `name` | `gpu-pod` | topology name |
| `--spines` / `spines` | 2 | spine count (0 for a single-tier fabric) |
| `--leaves` / `leaves` | 4 | leaf count |
| `--gpus-per-leaf` / `gpus_per_leaf` | 4 | GPU nodes per leaf (per leaf *pair* with `--dual-homed`) |
| `--firewalls` / `firewalls` | 1 | SRX firewalls |
| `--border-leaves` / `border_leaves` | 1 | leaves that connect to the firewalls |
| (API) `internet` | `true` | add an internet host behind each firewall |
| `--spine-hwsku`, `--leaf-hwsku` | `Accton-AS9726-32D` | switch SKUs ([list](topologies.md#sonic)) |
| `--sonic-version` | `202405` | |
| (API) `srx_model`, `junos_version` | `SRX4600`, `23.4R1.10` | |
| `--gpu-model` / `gpu_model` | `H100` | [GPU catalog](gpu-nodes.md#gpu-catalog) model |
| `--gpus-per-node` / `gpus_per_node` | per model | |
| `--bmc` / `bmc` | `idrac` | BMC type of every GPU node: `idrac` (Dell iDRAC9) or `openbmc` ([BMC types](gpu-nodes.md#redfish-bmc)) |
| `--nic-profile` / `nic_profile` | `frontend-only` | [NIC preset](gpu-nodes.md#nic-presets) |
| `--backend-fabric` / `backend_fabric` | off | add rail switches for the backend NICs |
| (API) `rail_hwsku` | `Mellanox-SN5600-O64` | rail switch SKU |
| `--roce-qos` / `roce_qos` | off | lossless RoCE QoS on rails and backend NICs |
| `--dual-homed` / `dual_homed` | off | MCLAG leaf pairs with bonded nodes |
| `--bgp-evpn` / `bgp_evpn` | off | eBGP unnumbered underlay and EVPN overlay |

The generator checks that everything fits: uplinks, firewall links, peer links and GPU nodes must
fit in the leaf's ports, and every leaf must fit in a spine.

### `--backend-fabric`

Adds a **rail-optimised backend**: backend NIC *i* of every node is cabled to rail switch *i*
(`rail1`, `rail2`, ...). When there are more nodes than rail ports, nodes are split into groups
with their own rails (`rail1-1`, `rail2-1`, ...). It needs a NIC profile with backend NICs, for
example `hgx-8rail-400g`.

### `--roce-qos`

- **Rail switches:** loads the lossless template: DSCP 26 → TC 3, PFC on priorities 3 and 4,
  lossless PG buffers, ECN/WRED on queues 3-4, and the PFC watchdog.
- **Backend NICs:** sets `trust dscp`, PFC on priority 3, ECN and MTU 9000.

See [RoCE and lossless QoS](roce.md).

### `--dual-homed`

- **Leaf pairs:** leaves are paired (leaf1+leaf2, leaf3+leaf4, ...) as MCLAG peers.
- **Pre-loaded config:** PortChannel99 over two ports as the peer link, one PortChannel per
  server port (`PortChannelN` for the node on `Ethernet(4N-4)`), and the MCLAG domain.
- **Nodes:** `eth0` and `eth1` of each node are cabled to both leaves of its pair and bonded as
  `bond0` (802.3ad).

Onboarding then only needs to add VLANs to `PortChannelN` on both leaves. See
[LAG and MCLAG](lag-mclag.md).

### `--bgp-evpn`

A standard EVPN fabric:
- eBGP unnumbered on every leaf-spine link, with ipv4-unicast and l2vpn-evpn;
- loopbacks redistributed;
- a VTEP on each leaf's loopback with `advertise-all-vni`.

Map VLANs to VNIs on the leaves and EVPN does the rest; leaves reach each other's loopbacks over
every spine (ECMP). See [BGP, EVPN and ECMP](routing.md).

## Example: a 32-node B300 pod

```bash
fabric-sim generate --leaves 4 --gpus-per-leaf 8 --gpu-model B300 --nic-profile hgx-8rail-800g \
    --backend-fabric --roce-qos --dual-homed --bgp-evpn --leaf-hwsku Mellanox-SN5600-O64 > pod.yaml
fabric-sim serve pod.yaml &
python examples/backend_rail_roce.py   # one VLAN per tenant per rail; checks isolation and lossless paths
```

This is what CI runs end to end. The script reports 896 lossless same-tenant RoCE paths and
zero cross-tenant ones.

## From the API

```bash
curl -s -X POST localhost:8080/sim/generate -H 'content-type: application/json' \
     -d '{"leaves": 2, "gpus_per_leaf": 4, "bgp_evpn": true}' > spec.json
curl -s -X PUT 'localhost:8080/sim/topology/spec?preserve_state=false' \
     -H 'content-type: application/json' --data-binary @spec.json
```

`POST /sim/generate` only returns the spec; `PUT /sim/topology/spec` applies it.
