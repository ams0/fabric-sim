# 10. Routing policy

## The problem

By default BGP passes on everything it knows. That is fine between your own leaves. It is not fine at the edges: a customer's
router shouldn't be able to announce *your* storage network to you, and you may prefer one uplink to another. Routing
policy decides which routes are exchanged and how attractive they are.

## How it works

A **route map** is a numbered list of statements. For each route, the router goes down the list:

1. The first statement whose conditions *all* match decides.
2. `permit` lets the route through, after applying the statement's changes. `deny` drops it.
3. A route that matches **no** statement is denied.

The third rule surprises everyone once. A route map that contains only a `deny` for one prefix denies everything else as well. End it with
an empty `permit` statement if you want the rest to pass.

### Conditions and changes

| Match on | Typical use |
|---|---|
| prefix set | accept only the networks a neighbour should announce |
| community | act on a label that another router attached |
| AS path | routes from, or through, a certain network |
| protocol, source VRF | what to redistribute or leak |

| Change | Effect |
|---|---|
| local preference | higher wins: choose the way *out* of your network |
| MED | lower wins: hint to a neighbour about the way *in* |
| AS path prepend | make a path look longer, so that others avoid it |
| community | attach a label for other routers to act on |

A **community** is a label such as `65000:100` that means whatever your network says it means. Two are standard: `no-export` keeps a route
inside the receiving AS, and `no-advertise` keeps it on the receiving router.

### Where a route map can be attached

| Place | It filters |
|---|---|
| `route_map_in`, `route_map_out` on a neighbour | what we accept from it, or send to it |
| `route_map` on `ROUTE_REDISTRIBUTE` | what enters BGP from connected or static routes |
| `import_vrf_route_map` | what leaks in from another VRF ([chapter 13](book-route-leaking.md)) |
| `advertise-ipv4-unicast-route-map` | which tenant routes are sent as EVPN type-5 ([chapter 12](book-tenant-vrfs.md)) |

## Lab: filter, then prefer

```sh
fabric-sim serve l3-ecmp-firewalls
```

sw1 and sw2 share two links and one BGP session over each. sw1 learns rack 2's network over both:

```bash
routes sw1
```

```output
0.0.0.0/0  static  10.0.1.1, 10.0.2.1
10.0.0.11/32  connected  connected Loopback0
10.0.0.12/32  bgp  10.0.12.1 (sw2), 10.0.12.3 (sw2)
10.0.1.0/31  connected  connected Ethernet112
10.0.1.2/31  bgp  10.0.12.1 (sw2), 10.0.12.3 (sw2)
10.0.12.0/31  connected  connected Ethernet124
10.0.12.2/31  connected  connected Ethernet120
10.0.2.0/31  connected  connected Ethernet116
10.0.2.2/31  bgp  10.0.12.1 (sw2), 10.0.12.3 (sw2)
10.10.1.0/24  connected  connected Vlan10
10.10.2.0/24  bgp  10.0.12.1 (sw2), 10.0.12.3 (sw2)
```

### Refuse a route

Tell sw1 to refuse rack 2's prefix, on both sessions. First the obvious version, with the mistake described above:

```bash
db sw1 '.PREFIX_SET.RACK2 = {mode: "IPv4"} | .PREFIX["RACK2|10.10.2.0/24|exact"] = {}
      | .ROUTE_MAP_SET["FROM-SW2"] = {}
      | .ROUTE_MAP["FROM-SW2|10"] = {route_operation: "deny", match_prefix_set: "RACK2"}
      | .BGP_NEIGHBOR_AF["default|10.0.12.1|ipv4_unicast"] = {route_map_in: ["FROM-SW2"]}
      | .BGP_NEIGHBOR_AF["default|10.0.12.3|ipv4_unicast"] = {route_map_in: ["FROM-SW2"]}'
routes sw1 | grep bgp
```

Every BGP route is gone, not only rack 2's. Add the final `permit`:

```bash
db sw1 '.ROUTE_MAP["FROM-SW2|20"] = {route_operation: "permit"}'
routes sw1 | grep bgp
```

```output
10.0.0.12/32  bgp  10.0.12.1 (sw2), 10.0.12.3 (sw2)
10.0.1.2/31  bgp  10.0.12.1 (sw2), 10.0.12.3 (sw2)
10.0.2.2/31  bgp  10.0.12.1 (sw2), 10.0.12.3 (sw2)
```

Now only 10.10.2.0/24 is missing. A trace names the policy responsible:

```bash
trace gpu01 10.10.2.13
```

```output
sw1: L2 gpu01:eth0 -> sw1:Vlan10
sw1: route 10.10.2.13 via static 0.0.0.0/0 next-hop 10.0.2.1 (VRF default) [ECMP 2 paths, flow hashed to 10.0.2.1]
fw2: L2 sw1:Ethernet116 -> fw2:xe-0/0/0.0
=> BLOCKED: fw2: no policy matched trust -> trust (default deny)
```

Look closely: sw1 no longer knows rack 2, so the packet followed the default route to a firewall. A filtered route doesn't always
end in "no route". It can also mean "somewhere you didn't expect".

What was filtered, and by which statement, is in the routing view:

```bash
curl -s "$S/sim/devices/sw1/routing" | jq -c '.filtered[]'
```

```output
{"device":"sw1","vrf":"default","afi_safi":"ipv4_unicast","prefix":"10.10.2.0/24","direction":"in","peer":"sw2","reason":"route-map FROM-SW2 deny 10"}
```

### Prefer a link

Drop the filter. Instead, make sw1 prefer the first link by raising the local preference of what it learns there:

```bash
db sw1 'del(.ROUTE_MAP, .ROUTE_MAP_SET, .PREFIX, .PREFIX_SET)
      | .ROUTE_MAP_SET.PREFER = {}
      | .ROUTE_MAP["PREFER|10"] = {route_operation: "permit", set_local_pref: "200"}
      | .BGP_NEIGHBOR_AF["default|10.0.12.1|ipv4_unicast"] = {route_map_in: ["PREFER"]}
      | .BGP_NEIGHBOR_AF["default|10.0.12.3|ipv4_unicast"] = {}'
routes sw1 | grep "^10.10.2.0"
cable down sw1:Ethernet124
routes sw1 | grep "^10.10.2.0"
cable up sw1:Ethernet124
```

```output
10.10.2.0/24  bgp  10.0.12.1 (sw2)
sw1:Ethernet124 -- sw2:Ethernet124: down
10.10.2.0/24  bgp  10.0.12.3 (sw2)
sw1:Ethernet124 -- sw2:Ethernet124: up
```

One next hop instead of two, and the other link takes over when the first fails. This is how you drain a link before
maintenance without an outage.

## Breaking it

A route map can't be removed while something uses it:

```bash
db sw1 'del(.ROUTE_MAP_SET.PREFER, .ROUTE_MAP["PREFER|10"])'
```

```output
REFUSED: BGP_NEIGHBOR_AF default|10.0.12.1|ipv4_unicast: route_map_in: ROUTE_MAP_SET PREFER does not exist
```

The reference is checked by the switch, not by your memory. Real SONiC refuses this too.

## What to remember

- No match means **deny**. End with an empty `permit` unless you mean it.
- Local preference controls traffic leaving your network; MED and prepending only ask others nicely.
- After a policy change, check what was *filtered*, not only what is left.

Reference: [Routing policy](routing.md#routing-policy), and as [OpenConfig](openconfig.md#routing-policy).
