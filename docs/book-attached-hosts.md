# 14. Attached hosts and host routes

## The problem

An [anycast gateway](book-gateways.md) puts the same subnet on many leaves. Every leaf then announces the same prefix, for example 10.110.0.0/24, and says "it's here".
When traffic comes from outside the subnet, to which leaf should it go? The prefix alone can't tell.

If the VLAN is stretched between the leaves, a wrong guess costs a detour. If it isn't, the packet arrives at a leaf that doesn't have
the server, and is lost.

## How it works

The answer is to announce the server as well as the subnet. Each leaf knows which servers are attached to it, because they appear in its ARP table. It turns
each of them into a **host route**, a /32, and announces that. Routers always prefer the longest match, so 10.110.0.11/32 beats 10.110.0.0/24 and traffic
goes to the right leaf.

This is also how a server can keep its address when it moves to another rack: the old leaf withdraws the /32 and the new one announces it.

On real fabrics EVPN type-2 routes often do this job. An *attached-host* route does it with ordinary routes, which also works towards routers that don't speak EVPN.

In fabric-sim an attached host is any host behind the interface that is up and has an address in its subnet. The simulator knows them from the cabling, so
no traffic is needed first. A host that a leaf reaches only through the overlay is left to the leaf it is really connected to.

## Configuration

```yaml
ATTACHED_HOST:
  "Vlan110|ipv4": {}                               # create a /32 for every host behind Vlan110
ROUTE_REDISTRIBUTE:
  "Vrf-a|attached-host|bgp|ipv4": {}               # and announce them
```

> `ATTACHED_HOST` is the simulator's own table name, because the vendor's isn't public. In code that has to run on real switches, use the OpenConfig
> path: `protocols/protocol[identifier=ATTACHED_HOST]` in the network instance.

## Lab: a subnet on two leaves, not stretched

```sh
fabric-sim serve evpn-irb-vrf
```

VLAN 110 is on both leaves, with gpu01 on leaf1 and gpu05 on leaf2. Remove its VXLAN mapping, so that the two halves are no longer connected at layer 2:

```bash
for l in leaf1 leaf2; do
  db $l 'del(.VXLAN_TUNNEL_MAP["vtep1|map_10110_Vlan110"])'
done
verdict gpu06 gpu05
verdict gpu06 gpu01
```

```output
gpu06 to gpu05 => reachable
gpu06 to gpu01 => BLOCKED: leaf2:Vlan110: 10.110.0.11 not reachable at L2 (ARP failed)
```

gpu06 is on leaf2 in another subnet. It reaches gpu05 on its own leaf, but not gpu01: leaf2 has 10.110.0.0/24 itself, so it looks for gpu01 locally and finds nobody.

Create host routes on both leaves:

```bash
for l in leaf1 leaf2; do
  db $l '.ATTACHED_HOST["Vlan110|ipv4"] = {}
       | .ROUTE_REDISTRIBUTE["Vrf-a|attached-host|bgp|ipv4"] = {}'
done
routes leaf2 Vrf-a
```

```output
0.0.0.0/0  bgp  VXLAN leaf1 (VTEP 10.0.0.11)
10.110.0.0/24  connected  connected Vlan110
10.110.0.11/32  bgp  VXLAN leaf1 (VTEP 10.0.0.11)
10.110.0.12/32  bgp  VXLAN leaf1 (VTEP 10.0.0.11)
10.110.0.15/32  attached-host  connected Vlan110
10.111.0.0/24  connected  connected Vlan111
10.255.1.0/29  bgp  VXLAN leaf1 (VTEP 10.0.0.11)
```

leaf2 now has its own /32 for gpu05, and has learned /32s for gpu01 and gpu02 from leaf1, next to the /24 for the subnet.

```bash
trace gpu06 gpu01
```

```output
leaf2: L2 gpu06:eth0 -> leaf2:Vlan111
leaf2: route 10.110.0.11 via BGP 10.110.0.11/32 next-hop VXLAN leaf1 (VTEP 10.0.0.11) (VRF Vrf-a)
leaf1: VXLAN decap into VRF Vrf-a
leaf1: route 10.110.0.11 via connected leaf1:Vlan110 (VRF Vrf-a)
gpu01: L2 leaf1:Vlan110 -> gpu01:eth0
gpu01: delivered to gpu01:eth0
=> reachable
```

The /32 won over the connected /24.

## The limit

What about gpu05 and gpu01, which are in the *same* subnet on different leaves?

```bash
verdict gpu05 gpu01
```

```output
gpu05 to gpu01 => BLOCKED: gpu05:eth0: 10.110.0.11 not reachable at L2 (ARP failed)
```

Still blocked. gpu05 believes that gpu01 is on its own network, so it sends an ARP request instead of using the gateway. Nobody answers. Real fabrics solve this with **proxy ARP**: the leaf answers
for the absent server, then routes the packet. fabric-sim doesn't model proxy ARP, so in the simulator host routes help traffic *between* subnets only.

## The server moves

Move gpu01's cable to a leaf2 port in the same VLAN by editing the topology, and the /32 follows it. You can see half of it by unplugging:

```bash
routes leaf2 Vrf-a | grep "^10.110.0.11/32"
cable down gpu01:eth0
routes leaf2 Vrf-a | grep "^10.110.0.11/32" || echo "withdrawn"
cable up gpu01:eth0
```

```output
10.110.0.11/32  bgp  VXLAN leaf1 (VTEP 10.0.0.11)
gpu01:eth0 -- leaf1:Ethernet0: down
withdrawn
gpu01:eth0 -- leaf1:Ethernet0: up
```

## Cost

One route per server is a lot more than one per subnet, and switch route tables are finite. Host routes are usually kept inside the fabric, with only the subnets announced outside. A route map that matches
the protocol does it:

```bash
db leaf1 '.ROUTE_MAP_SET["NO-HOSTS"] = {}
        | .ROUTE_MAP["NO-HOSTS|10"] = {route_operation: "deny", match_protocol: "attached-host"}
        | .ROUTE_MAP["NO-HOSTS|20"] = {route_operation: "permit"}
        | .BGP_GLOBALS_AF["Vrf-a|l2vpn_evpn"]["advertise-ipv4-unicast-route-map"] = ["NO-HOSTS"]'
routes leaf2 Vrf-a | grep "/32"
```

```output
10.110.0.15/32  attached-host  connected Vlan110
```

leaf1's host routes are no longer announced. Only leaf2's own is left.

## What to remember

- The longest match wins, so a /32 leads traffic to the right leaf.
- Two steps: create them with `ATTACHED_HOST`, then redistribute them.
- Hosts in the *same* subnet still need a stretched VLAN, or proxy ARP on real switches.

Reference: [Attached hosts](routing.md#attached-hosts), [Limitations](limitations.md#apis).
