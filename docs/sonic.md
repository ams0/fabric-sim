# SONiC switches

A simulated SONiC switch keeps its configuration in a **CONFIG_DB**, as real SONiC does. It
exposes that configuration through three interfaces that all act on the same database:
- the management-framework **RESTCONF** API;
- **gNMI**;
- the SONiC **CLI** over SSH.

A change made through one shows up immediately in the others, in the UI and in the fabric
engine.

Default login: `admin` / `YourPaSsWoRd` (override with `auth` in the topology).

## RESTCONF

Base URL: `http://<host>:<port>/restconf/data/` (or `http://<host>:8080/devices/<name>/restconf/data/`).
Use HTTP basic auth and `Content-Type: application/yang-data+json`.

Paths follow the `sonic-*` YANG models: module, container, table, list, entry and leaf. All of
GET, POST, PUT, PATCH and DELETE work at every level:

```bash
B=http://127.0.0.1:9002/restconf/data
A="-u admin:YourPaSsWoRd -H Content-Type:application/yang-data+json"

curl $A $B/sonic-vlan:sonic-vlan                                          # whole module
curl $A -X PATCH $B/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST \
     -d '{"sonic-vlan:VLAN_LIST":[{"name":"Vlan100","vlanid":100}]}'      # create or merge
curl $A $B/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST=Vlan100                   # one entry
curl $A $B/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST=Vlan100/vlanid            # one leaf
curl $A -X PATCH $B/sonic-vlan:sonic-vlan/VLAN_MEMBER/VLAN_MEMBER_LIST \
     -d '{"sonic-vlan:VLAN_MEMBER_LIST":[{"name":"Vlan100","ifname":"Ethernet0","tagging_mode":"untagged"}]}'
curl $A -X DELETE $B/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST=Vlan100        # refused while it has members
```

Multi-key lists use comma-separated keys, e.g. `VLAN_MEMBER_LIST=Vlan100,Ethernet0`.

### Modules

| Module | Lists |
|---|---|
| `sonic-port` | `PORT_LIST` (admin_status, mtu, speed, description) |
| `sonic-vlan` | `VLAN_LIST`, `VLAN_MEMBER_LIST` (tagged / untagged) |
| `sonic-vrf` | `VRF_LIST` (with `vni` for an L3VNI) |
| `sonic-vlan-interface`, `sonic-interface`, `sonic-loopback-interface` | `*_LIST` and `*_IPADDR_LIST`: SVIs, routed ports, loopbacks |
| `sonic-vlan-sub-interface` | `VLAN_SUB_INTERFACE_LIST`, `VLAN_SUB_INTERFACE_IPADDR_LIST`: tagged routed sub-interfaces |
| `sonic-sag` | `SAG_LIST`, `SAG_GLOBAL_LIST`: static anycast gateways |
| `sonic-vxlan` | `VXLAN_TUNNEL_LIST`, `VXLAN_TUNNEL_MAP_LIST`, `VXLAN_EVPN_NVO_LIST` |
| `sonic-acl` | `ACL_TABLE_LIST`, `ACL_RULE_LIST` |
| `sonic-static-route` | `STATIC_ROUTE_LIST` |
| `sonic-portchannel`, `sonic-portchannel-interface` | `PORTCHANNEL_LIST`, `PORTCHANNEL_MEMBER_LIST`, `PORTCHANNEL_INTERFACE[_IPADDR]_LIST` |
| `sonic-mclag` | `MCLAG_DOMAIN_LIST` (source_ip, peer_ip, peer_link), `MCLAG_INTERFACE_LIST` |
| `sonic-evpn-mh` | `EVPN_ETHERNET_SEGMENT_LIST` (ifname, esi, esi_type, df_pref), `EVPN_MH_GLOBAL_LIST` |
| `sonic-attached-host` | `ATTACHED_HOST_LIST` (simulator's own name, see [Limitations](limitations.md#apis)) |
| `sonic-mgmt_port`, `sonic-mgmt_interface` | `MGMT_PORT_LIST`, `MGMT_INTERFACE_LIST` (`eth0`, out of band) |
| `sonic-bgp-global`, `sonic-bgp-neighbor`, `sonic-route-common` | `BGP_GLOBALS_LIST`, `BGP_GLOBALS_AF_LIST`, `BGP_GLOBALS_AF_NETWORK_LIST`, `BGP_NEIGHBOR_LIST`, `BGP_NEIGHBOR_AF_LIST`, `ROUTE_REDISTRIBUTE_LIST` |
| `sonic-routing-policy-sets`, `sonic-route-map` | `PREFIX_SET_LIST`, `PREFIX_LIST`, `EXTENDED_PREFIX_LIST`, `COMMUNITY_SET_LIST`, `AS_PATH_SET_LIST`, `ROUTE_MAP_SET_LIST`, `ROUTE_MAP_LIST` |
| `sonic-port-qos-map`, `sonic-dscp-tc-map`, `sonic-tc-queue-map`, `sonic-tc-priority-group-map` | `PORT_QOS_MAP_LIST` (pfc_enable, maps) and the map lists (CONFIG_DB shape, e.g. `{"name":"AZURE","26":"3"}`) |
| `sonic-queue`, `sonic-wred-profile`, `sonic-scheduler` | `QUEUE_LIST`, `WRED_PROFILE_LIST` (ecn), `SCHEDULER_LIST` |
| `sonic-buffer-pool`, `sonic-buffer-profile`, `sonic-buffer-pg`, `sonic-pfcwd` | buffer pools and profiles (`xoff` = lossless), `BUFFER_PG_LIST`, `PFC_WD_LIST` |

### Validation

Every write is validated against the whole resulting configuration, like SONiC's CVL, and
applied atomically. Invalid writes are rejected with HTTP 400 and a standard error body:

```json
{"ietf-restconf:errors": {"error": [{"error-type": "application", "error-tag": "invalid-value",
  "error-message": "VLAN_MEMBER Vlan300|Ethernet999: interface Ethernet999 does not exist"}]}}
```

What gets rejected, for example:
- **VLANs:** a member on a port that doesn't exist; deleting a VLAN that still has members; a
  port untagged in two VLANs.
- **VXLAN and VRFs:** a VNI mapped twice; a reference to a VRF that doesn't exist.
- **LAG and MCLAG:** a PortChannel member that also has its own VLAN membership; an MCLAG
  interface without a PortChannel; one ESI on two PortChannels of a switch.
- **QoS:** `pfc_enable` outside 0-7; deleting a buffer profile that is still in use.
- **BGP:** a neighbour in a VRF without a BGP instance; an `asn` that isn't a number, `external` or
  `internal`; an address family on a neighbour that doesn't exist.

### OpenConfig

Interfaces, network instances, ACLs and routing policy can be **configured** through OpenConfig as
well; see [OpenConfig](openconfig.md). The other models are read-only views.

| Path | State it shows |
|---|---|
| `openconfig-interfaces:interfaces` (writable) | oper status, speed, synthetic counters, PortChannels with members |
| `openconfig-lldp:lldp` | LLDP neighbours, derived from the cabling |
| `openconfig-lacp:lacp` | per-member LACP sync / collecting / distributing |
| `openconfig-mclag:mclag` | MCLAG domain oper status and peer |
| `openconfig-network-instance:network-instances` (writable) | BGP neighbours with session state per VRF, and the routing table (AFT) |
| `openconfig-acl:acl`, `openconfig-routing-policy:routing-policy` (writable) | the configuration only |
| `openconfig-system:system`, `openconfig-platform:components` | hostname, version, platform |

### Simulator helpers

- `GET /_sim/config_db` dumps the raw CONFIG_DB; `PUT /_sim/config_db` replaces it (validated).
- `POST /sim/devices/<name>/roce-qos` on the control API loads the lossless RoCE template.

## gNMI

Enable it with `gnmi_port` in the topology. The server speaks insecure gRPC, and takes
`username` / `password` in the request metadata.

| RPC | |
|---|---|
| `Capabilities` | models and encodings (`JSON`, `JSON_IETF`) |
| `Get` | any path from the RESTCONF models, OpenConfig included |
| `Set` | deletes, replaces and updates applied as **one validated transaction** (all or nothing) |
| `Subscribe` | `ONCE`, `POLL`, and `STREAM` with `SAMPLE` or `ON_CHANGE` |

Paths use the same YANG models, in gNMI syntax:

```python
from pygnmi.client import gNMIclient

with gNMIclient(target=("127.0.0.1", 50052), username="admin", password="YourPaSsWoRd", insecure=True) as gc:
    gc.set(update=[("/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST", [{"name": "Vlan100", "vlanid": 100}])])
    print(gc.get(path=["/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST[name=Vlan100]/vlanid"]))
    print(gc.get(path=["/openconfig-interfaces:interfaces/interface[name=Ethernet0]/state/counters"]))
```

`Set` works on the [writable OpenConfig models](openconfig.md) too, mixed with SONiC paths in one
transaction if you like. Interface counters increase while a port is up, so
`SAMPLE` subscriptions show movement. The server uses the official `openconfig/gnmi` protos in a
private descriptor pool, so it never clashes with a client library in the same process.

## CLI

`ssh -p <ssh_port> admin@<host>`. The commands are listed in [SSH and the CLIs](ssh-cli.md#sonic).
Configuration commands (`config vlan add`, `config interface ip add`, ...) go through the same
validation as RESTCONF.

## CONFIG_DB cheat sheet

The tables the simulator understands, in the CONFIG_DB key format you use in a topology's
`config_db` (keys containing `|` must be quoted in YAML). RESTCONF list entries map onto the same
keys and fields.

### Ports, VLANs and L3 interfaces

```yaml
PORT:
  Ethernet0: {admin_status: up, mtu: "9100", speed: "400000", description: gpu01}
VLAN:
  Vlan100: {vlanid: "100"}
VLAN_MEMBER:
  "Vlan100|Ethernet0":   {tagging_mode: untagged}
  "Vlan100|Ethernet124": {tagging_mode: tagged}
VLAN_INTERFACE:                       # SVI; the entry without an address carries the VRF
  Vlan100: {vrf_name: Vrf-a}
  "Vlan100|10.100.0.1/24": {}
INTERFACE:                            # routed port; without an address = BGP unnumbered
  Ethernet120: {}
  "Ethernet120|10.0.12.0/31": {}
LOOPBACK_INTERFACE:
  Loopback0: {}
  "Loopback0|10.0.0.11/32": {}
VLAN_SUB_INTERFACE:                   # 802.1Q tagged routed port
  Ethernet0.10: {vlan: "10", vrf_name: Vrf-a}
  "Ethernet0.10|10.8.0.0/31": {}
SAG:                                  # static anycast gateway: the same address on every leaf
  "Vlan100|IPv4": {gwip: [10.100.0.1/24]}      # needs a VLAN_INTERFACE|Vlan100 entry
SAG_GLOBAL:
  IP: {gwmac: "00:00:00:11:11:11"}
```

### VRFs, static routes, VXLAN

```yaml
VRF:
  Vrf-a: {vni: "50001"}               # vni = L3VNI (symmetric IRB)
STATIC_ROUTE:
  "default|0.0.0.0/0": {nexthop: "10.0.1.1,10.0.2.1"}     # several next hops = ECMP
  "Vrf-a|0.0.0.0/0":   {nexthop: 10.255.1.2}
VXLAN_TUNNEL:
  vtep1: {src_ip: 10.0.0.11}
VXLAN_EVPN_NVO:
  nvo1: {source_vtep: vtep1}
VXLAN_TUNNEL_MAP:
  "vtep1|map_10100_Vlan100": {vlan: Vlan100, vni: "10100"}
```

### ACLs

```yaml
ACL_TABLE:
  TENANT_A: {type: L3, stage: ingress, ports: [Ethernet0, Ethernet4]}
ACL_RULE:
  "TENANT_A|DENY_B": {PRIORITY: "100", DST_IP: 10.200.0.0/24, PACKET_ACTION: DROP}
  "TENANT_A|SSH":    {PRIORITY: "200", SRC_IP: 10.100.0.0/24, IP_PROTOCOL: "6", L4_DST_PORT: "22", PACKET_ACTION: FORWARD}
```

L3 tables apply to traffic entering (`stage: ingress`) or leaving (`stage: egress`) the ports,
PortChannels, VLANs or sub-interfaces they're bound to. Rules are evaluated by
priority, highest first; the first match decides, and no match forwards. Match fields are
`SRC_IP`, `DST_IP`, `IP_PROTOCOL`, `L4_DST_PORT` and `L4_DST_PORT_RANGE` (`8000-8080`).

### PortChannels and MCLAG

```yaml
PORTCHANNEL:
  PortChannel1:  {admin_status: up, min_links: "1", mtu: "9100"}    # add lacp_key/fallback as needed
  PortChannel99: {admin_status: up, min_links: "1", mtu: "9100"}
PORTCHANNEL_MEMBER:
  "PortChannel1|Ethernet0": {}
  "PortChannel99|Ethernet124": {}
MCLAG_DOMAIN:
  "1": {source_ip: 10.254.0.1, peer_ip: 10.254.0.2, peer_link: PortChannel99}
MCLAG_INTERFACE:
  "1|PortChannel1": {if_type: PortChannel}
```

To dual-home without a peer link, use an Ethernet segment instead of the `MCLAG_*` tables. See
[LAG, MCLAG and EVPN multihoming](lag-mclag.md).

### BGP

```yaml
BGP_GLOBALS:
  default: {local_asn: "65101", router_id: 10.0.0.11}
BGP_GLOBALS_AF:
  "default|ipv4_unicast": {max_ebgp_paths: "64"}
  "default|l2vpn_evpn":   {advertise-all-vni: "true"}
  "Vrf-a|l2vpn_evpn":     {advertise-ipv4-unicast: "true"}      # type-5 for the tenant VRF
BGP_GLOBALS_AF_NETWORK:
  "default|ipv4_unicast|10.0.0.11/32": {}
ROUTE_REDISTRIBUTE:
  "default|connected|bgp|ipv4": {}
BGP_NEIGHBOR:
  "default|Ethernet120": {asn: external, admin_status: up}       # unnumbered
  "default|10.0.12.1":   {asn: "65102", admin_status: up}        # numbered
BGP_NEIGHBOR_AF:
  "default|Ethernet120|l2vpn_evpn": {admin_status: "true"}
```

See [BGP, EVPN and ECMP](routing.md).

### QoS (RoCE)

The tables involved are `DSCP_TO_TC_MAP`, `TC_TO_QUEUE_MAP`, `TC_TO_PRIORITY_GROUP_MAP`,
`PORT_QOS_MAP`, `WRED_PROFILE`, `QUEUE`, `SCHEDULER`, `BUFFER_POOL`, `BUFFER_PROFILE`,
`BUFFER_PG` and `PFC_WD`. Rather than write them by hand, use `roce_qos` in the topology or the
roce-qos helper. [RoCE and lossless QoS](roce.md) explains what is checked.
