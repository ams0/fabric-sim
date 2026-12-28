# 4. Gateways: SVIs, routed ports and anycast

## The problem

A VLAN keeps a tenant in. Sooner or later its servers need to get out: to another subnet, to storage, to the
internet. For that they need a **gateway**, a router with an address in their subnet. The question this chapter
answers is where that address should live.

## How it works

On a switch, an IP address can sit in four places:

| Interface | What it is | Used for |
|---|---|---|
| **SVI** (`Vlan100`) | the switch's own address in a VLAN | server gateways |
| **Routed port** (`Ethernet120`) | a port that is not in any VLAN and has its own subnet | links between switches |
| **Sub-interface** (`Ethernet0.10`) | one tagged slice of a routed port | several VRFs over one cable |
| **Loopback** (`Loopback0`) | an address on no port at all | an identity that survives any port failing |

### Anycast gateways

If tenant servers sit on several switches, whose address is the gateway? Put it on one switch and every
other rack detours through that switch, and loses its gateway when it fails.

An **anycast gateway** is the same address on *every* switch that has the VLAN. Each server uses the nearest one.
The servers notice nothing: they have one gateway address, and it always answers. On SONiC you either repeat the same SVI
address on each switch, or use the static anycast gateway (`SAG`) table, which also gives all switches the same
gateway MAC address.

## Configuration

```yaml
VLAN_INTERFACE:
  Vlan100: {}                        # the entry without an address enables routing (and can name a VRF)
  "Vlan100|10.100.0.1/24": {}
INTERFACE:
  Ethernet120: {}
  "Ethernet120|10.0.12.0/31": {}     # a /31 is enough for a point-to-point link
SAG:
  "Vlan100|IPv4": {gwip: [10.100.0.1/24]}
SAG_GLOBAL:
  IP: {gwmac: "00:00:00:11:11:11"}
```

## Lab: a gateway on each switch

```sh
fabric-sim serve anycast-gw-acl
```

VLAN 100 (tenant A) and VLAN 200 (tenant B) span sw1 and sw2. Both switches own 10.100.0.1 and 10.200.0.1.

```console
admin@sw1:~$ show ip interfaces
Interface  Master  IPv4 address/mask  Admin/Oper  BGP Neighbor  Neighbor IP
---------  ------  -----------------  ----------  ------------  -----------
Vlan100            10.100.0.1/24      up/up       N/A           N/A
Vlan200            10.200.0.1/24      up/up       N/A           N/A
Vlan900            10.255.0.1/29      up/up       N/A           N/A
admin@sw2:~$ show ip interfaces
Interface  Master  IPv4 address/mask  Admin/Oper  BGP Neighbor  Neighbor IP
---------  ------  -----------------  ----------  ------------  -----------
Vlan100            10.100.0.1/24      up/up       N/A           N/A
Vlan200            10.200.0.1/24      up/up       N/A           N/A
Vlan900            10.255.0.1/29      up/up       N/A           N/A
```

gpu01 is on sw1 and gpu04 on sw2, both in tenant A. Follow each one to its gateway:

```bash
trace gpu01 203.0.113.10 | head -n 2
trace gpu04 203.0.113.10 | head -n 2
```

```output
sw1: L2 gpu01:eth0 -> sw1:Vlan100
sw1: route 203.0.113.10 via static 0.0.0.0/0 next-hop 10.255.0.6 (VRF default) [ECMP 2 paths, flow hashed to 10.255.0.6]
sw2: L2 gpu04:eth0 -> sw2:Vlan100
sw2: route 203.0.113.10 via static 0.0.0.0/0 next-hop 10.255.0.6 (VRF default) [ECMP 2 paths, flow hashed to 10.255.0.6]
```

Same gateway address, different switch: each packet is routed on the first switch it reaches.

## Breaking it

Take the gateway away from sw1 only:

```bash
db sw1 'del(.VLAN_INTERFACE["Vlan100|10.100.0.1/24"])'
trace gpu01 203.0.113.10 | head -n 2
```

```output
sw2: L2 gpu01:eth0 -> sw2:Vlan100
sw2: route 203.0.113.10 via static 0.0.0.0/0 next-hop 10.255.0.6 (VRF default) [ECMP 2 paths, flow hashed to 10.255.0.6]
```

gpu01 still works. The VLAN is trunked between the switches, so its ARP request reached sw2, which owns the same
address. The path is longer, and nobody would notice until sw2 failed as well. Put it back:

```bash
db sw1 '.VLAN_INTERFACE["Vlan100|10.100.0.1/24"] = {}'
trace gpu01 203.0.113.10 | head -n 2
```

```output
sw1: L2 gpu01:eth0 -> sw1:Vlan100
sw1: route 203.0.113.10 via static 0.0.0.0/0 next-hop 10.255.0.6 (VRF default) [ECMP 2 paths, flow hashed to 10.255.0.6]
```

A missing gateway on one of several switches is a quiet fault. Test for the *path*, not only for reachability.

A second mistake is the wrong gateway on the server:

```bash
host gpu02 10.100.0.12/24 10.100.0.254
verdict gpu02 gpu01
verdict gpu02 203.0.113.10
```

```output
gpu02 to gpu01 => reachable
gpu02 to 203.0.113.10 => BLOCKED: gpu02:eth0: 10.100.0.254 not reachable at L2 (ARP failed)
```

Neighbours in the same subnet still work, because they don't need a gateway. "I can ping my neighbour but not the
internet" is the signature of a gateway problem.

## What to remember

- An SVI is the gateway for a VLAN; a routed port joins two routers.
- An anycast gateway puts the same address on every switch, so traffic is routed at the first hop.
- When a subnet works internally but not externally, look at the gateway.

The gateway can also live on a firewall instead of a switch. [Chapter 16](book-srx.md) shows that design.

Reference: [L3 interfaces](fabric-engine.md#l3-interfaces),
[SONiC CONFIG_DB](sonic.md#ports-vlans-and-l3-interfaces).
