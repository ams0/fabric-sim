# 8. BGP in the underlay

## The problem

VLANs stretch layer 2 across switches, and with it every loop and broadcast storm. Modern fabrics do the opposite:
each link between switches is a small routed network, and a routing protocol works out the paths. If a cable breaks,
the routers find another way. No link is ever idle as a spare.

This routed base is called the **underlay**. Its one job is to let every switch reach every other switch.
Tenants come later, on top.

## How it works

**BGP** is the protocol that joins the networks of the internet, and it turned out to suit data centers too. Each
switch gets its own **AS number**, sets up a session with each neighbour, and tells it which prefixes it can reach. Each
router that passes a route on adds its AS number to the route's **AS path**. This does two things:

- a router that finds its own number in the path drops the route, so routes can't loop;
- when two routes lead to the same prefix, the shorter path wins.

Sessions between different AS numbers are **eBGP**, and sessions within one AS are **iBGP**. Leaf-spine fabrics
usually run eBGP everywhere, with one AS for the spines and one per leaf.

### Numbered and unnumbered

A session needs two addresses, so every link needs a small subnet: hundreds of /31s in a large fabric. **BGP unnumbered**
avoids that. The neighbour is an *interface name*, and the routers find each other over IPv6 link-local addresses that they
create themselves.

### Loopbacks

Each switch announces its loopback address. It belongs to no port, so it stays reachable for as long as *any* path to the
switch exists. The tunnels in later chapters end on loopbacks.

### Choosing the best route

For each prefix, fabric-sim compares in this order:

1. highest **local preference** (a value you set);
2. shortest **AS path**;
3. lowest **MED**, between routes from the same neighbouring AS.

Routes that are still equal are all used ([chapter 9](book-ecmp.md)). Real routers have further tie-breakers after these.

## Configuration

```yaml
INTERFACE:
  Ethernet124: {}                                     # routed, without an address
BGP_GLOBALS:
  default: {local_asn: "65101", router_id: 10.0.0.11}
BGP_GLOBALS_AF:
  "default|ipv4_unicast": {}
BGP_NEIGHBOR:
  "default|Ethernet124": {asn: external, admin_status: up}
ROUTE_REDISTRIBUTE:
  "default|connected|bgp|ipv4": {}                    # announce my connected networks, loopback included
```

The word `default` in the keys is the VRF. `asn: external` accepts any AS number except the switch's own.

## Lab: an underlay from nothing

```sh
fabric-sim serve starter
```

leaf1 and leaf2 each have one link to spine1. No switch runs BGP yet. Configure spine1 and leaf1:

```bash
db spine1 '.INTERFACE = {Ethernet0: {}, Ethernet4: {}}
         | .BGP_GLOBALS.default = {local_asn: "65000", router_id: "10.0.0.1"}
         | .BGP_GLOBALS_AF["default|ipv4_unicast"] = {}
         | .BGP_NEIGHBOR["default|Ethernet0"] = {asn: "external", admin_status: "up"}
         | .BGP_NEIGHBOR["default|Ethernet4"] = {asn: "external", admin_status: "up"}
         | .ROUTE_REDISTRIBUTE["default|connected|bgp|ipv4"] = {}'
db leaf1 '.INTERFACE = {Ethernet124: {}}
        | .BGP_GLOBALS.default = {local_asn: "65101", router_id: "10.0.0.11"}
        | .BGP_GLOBALS_AF["default|ipv4_unicast"] = {}
        | .BGP_NEIGHBOR["default|Ethernet124"] = {asn: "external", admin_status: "up"}
        | .ROUTE_REDISTRIBUTE["default|connected|bgp|ipv4"] = {}'
sessions
```

```output
spine1 default Ethernet0 -> leaf1: Established
spine1 default Ethernet4 -> leaf2: Active (leaf2 has no neighbor on Ethernet124)
leaf1 default Ethernet124 -> spine1: Established
```

A session needs both ends. The spine's second session is waiting for leaf2:

```bash
db leaf2 '.INTERFACE = {Ethernet124: {}}
        | .BGP_GLOBALS.default = {local_asn: "65102", router_id: "10.0.0.12"}
        | .BGP_GLOBALS_AF["default|ipv4_unicast"] = {}
        | .BGP_NEIGHBOR["default|Ethernet124"] = {asn: "external", admin_status: "up"}
        | .ROUTE_REDISTRIBUTE["default|connected|bgp|ipv4"] = {}'
sessions
```

```output
spine1 default Ethernet0 -> leaf1: Established
spine1 default Ethernet4 -> leaf2: Established
leaf1 default Ethernet124 -> spine1: Established
leaf2 default Ethernet124 -> spine1: Established
```

```console
admin@leaf1:~$ show ip bgp summary
IPv4 Unicast Summary:
BGP router identifier 10.0.0.11, local AS number 65101 vrf-id 0
Peers 1
Neighbor     V  AS     Peer    Up/Down  State/PfxRcd  Reason
-----------  -  -----  ------  -------  ------------  ------
Ethernet124  4  65000  spine1  up       2
admin@leaf1:~$ show ip route
Codes: K - kernel route, C - connected, S - static, B - BGP, > - selected, * - FIB
VRF default:

B>* 10.0.0.1/32 [20/0] via Ethernet124
C>* 10.0.0.11/32 is directly connected, Loopback0
B>* 10.0.0.12/32 [20/0] via Ethernet124
```

leaf1 has learned leaf2's loopback, 10.0.0.12, without ever talking to leaf2. The AS path shows how the route travelled:

```bash
curl -s "$S/sim/devices/leaf1/routing" |
  jq -c '.rib.default[] | select(.protocol == "bgp") | {prefix, as_path}'
```

```output
{"prefix":"10.0.0.1/32","as_path":[65000]}
{"prefix":"10.0.0.12/32","as_path":[65000,65102]}
```

## Breaking it

**The wrong AS number.** The most common mistake in a new fabric:

```bash
db leaf1 '.BGP_NEIGHBOR["default|Ethernet124"].asn = "65001"'
sessions
db leaf1 '.BGP_NEIGHBOR["default|Ethernet124"].asn = "external"'
```

```output
spine1 default Ethernet0 -> leaf1: OpenSent (remote-as mismatch: expected 65001 for spine1, it is AS 65000)
spine1 default Ethernet4 -> leaf2: Established
leaf1 default Ethernet124 -> spine1: OpenSent (remote-as mismatch: expected 65001 for spine1, it is AS 65000)
leaf2 default Ethernet124 -> spine1: Established
```

**A session that is up but useless.** Stop leaf2 from redistributing its connected routes:

```bash
db leaf2 'del(.ROUTE_REDISTRIBUTE)'
sessions
routes leaf1
```

```output
spine1 default Ethernet0 -> leaf1: Established
spine1 default Ethernet4 -> leaf2: Established
leaf1 default Ethernet124 -> spine1: Established
leaf2 default Ethernet124 -> spine1: Established
10.0.0.1/32  bgp  Ethernet124 (spine1)
10.0.0.11/32  connected  connected Loopback0
```

Every session is `Established`, and leaf2's loopback is gone. A monitoring check that only looks at session state would report a
healthy fabric. Check the prefixes received too.

**A cable.**

```bash
cable down leaf1:Ethernet124
sessions
```

```output
leaf1:Ethernet124 -- spine1:Ethernet0: down
spine1 default Ethernet0 -> ?: Active (Ethernet0 has no link to a switch (link down?))
spine1 default Ethernet4 -> leaf2: Established
leaf1 default Ethernet124 -> ?: Active (Ethernet124 has no link to a switch (link down?))
leaf2 default Ethernet124 -> spine1: Established
```

The reason names the cause at once. On a real switch you would wait for a timer, or for BFD, to notice.

## What to remember

- The underlay only connects switches with each other. It carries no tenant routes.
- One AS per leaf, unnumbered sessions and redistributed loopbacks are the common recipe.
- `Established` means the routers talk, not that they told each other anything.

Reference: [BGP, EVPN and ECMP](routing.md), [Pod generator](generator.md#--bgp-evpn), which writes this
configuration for you.
