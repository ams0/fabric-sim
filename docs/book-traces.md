# 2. Reading a trace

When two machines can't talk, the question is always the same: which device decided that, and why?
On real hardware you answer it by logging in to one box after another. In fabric-sim you ask for a
trace. The rest of this handbook relies on traces, so it is worth reading one slowly.

## How it works

A trace follows one packet through the running configuration of every device it meets:

1. The source checks whether the destination is in its own subnet. If so it sends directly, otherwise to its
   gateway.
2. The next device must be reachable at layer 2. The simulator checks VLANs, trunks, cables and tunnels, the
   equivalent of a successful ARP.
3. A router looks up the destination and picks a next hop. A firewall also applies policy and NAT.
4. Steps 2 and 3 repeat until the packet is delivered or dropped.
5. The **reply** is then traced the same way, back to the source. A ping that arrives but can't be answered
   is still a failed ping.

Nothing is cached. Every trace is computed from the configuration as it is at that moment.

## Lab: one packet, eight decisions

```sh
fabric-sim serve evpn-irb-vrf
```

This fabric has two leaves joined by routed links. Tenant A lives in the VRF `Vrf-a` and tenant B in
`Vrf-b`. fw1 on leaf1 is A's way out, and fw2 on leaf2 is B's. gpu03 is a tenant B server on leaf1.

```bash
trace gpu03 203.0.113.10
```

```output
leaf1: L2 gpu03:eth0 -> leaf1:Vlan210
leaf1: route 203.0.113.10 via BGP 0.0.0.0/0 next-hop VXLAN leaf2 (VTEP 10.0.0.12) (VRF Vrf-b)
leaf2: VXLAN decap into VRF Vrf-b
leaf2: route 203.0.113.10 via static 0.0.0.0/0 next-hop 10.255.2.2 (VRF Vrf-b)
fw2: L2 leaf2:Vlan902 -> fw2:xe-0/0/0.902
fw2: policy internet (tenant-b -> untrust) permit, egress xe-0/0/0.999; source NAT snat: src 10.210.0.13 -> 203.0.113.2 (interface)
internet: L2 fw2:xe-0/0/0.999 -> internet:eth0
internet: delivered to internet:eth0
=> reachable
```

Line by line:

- **`L2 gpu03:eth0 -> leaf1:Vlan210`**: the destination is remote, so gpu03 sent the packet to its gateway,
  which is leaf1's address in VLAN 210.
- **`route ... via BGP 0.0.0.0/0 next-hop VXLAN leaf2`**: leaf1 matched the default route in Vrf-b. It learned
  that route over BGP, and it points into a tunnel to leaf2.
- **`VXLAN decap into VRF Vrf-b`**: leaf2 unpacked the packet and kept it in the same tenant.
- **`via static 0.0.0.0/0`**: on leaf2 the default route is a static one, to fw2.
- **`policy internet (tenant-b -> untrust) permit ... source NAT`**: the firewall allowed it, and rewrote
  the source address.

The answer hides a detail that matters: the reply was checked too. The full JSON has it under `return`:

```bash
curl -s "$S/sim/reachability" -H "$J" -d '{"source": "gpu03", "destination": "203.0.113.10"}' |
  jq -r '.return[] | "\(.device): \(.action)"'
```

```output
fw2: L2 internet:eth0 -> fw2:xe-0/0/0.999
fw2: untrust -> tenant-b: existing session (stateful return); reverse NAT 203.0.113.10->203.0.113.2 becomes 203.0.113.10->10.210.0.13
leaf2: L2 fw2:xe-0/0/0.902 -> leaf2:Vlan902
leaf2: route 10.210.0.13 via connected leaf2:Vlan210 (VRF Vrf-b)
gpu03: L2 leaf2:Vlan210 -> gpu03:eth0
gpu03: delivered to gpu03:eth0
```

The reply crosses fw2 through an *existing session*. No policy allows `untrust` to open connections to
tenant B, but answers to tenant B's own connections are let through.

## Three kinds of "no"

**A missing route.** Tenant A tries tenant B:

```bash
trace gpu01 gpu03
```

```output
leaf1: L2 gpu01:eth0 -> leaf1:Vlan110
leaf1: route 10.210.0.13 via static 0.0.0.0/0 next-hop 10.255.1.2 (VRF Vrf-a)
fw1: L2 leaf1:Vlan901 -> fw1:xe-0/0/0.901
=> BLOCKED: fw1: no route to 10.210.0.13 in routing-instance default
```

leaf1 has no route to tenant B inside Vrf-a, so the packet follows A's default route to fw1, which doesn't
know tenant B either. The tenants are separated because neither knows the other exists, not because something filters them.

**A policy.** The internet tries to open a connection to fw1's inside:

```bash
trace internet 10.110.0.11
```

```output
fw1: L2 internet:eth0 -> fw1:xe-0/0/0.999
=> BLOCKED: fw1: no policy matched untrust -> tenant-a (default deny)
```

**Layer 2.** Unplug gpu03 and try to reach it from its neighbour:

```bash
cable down gpu03:eth0
trace gpu04 10.210.0.13
cable up gpu03:eth0
```

```output
gpu03:eth0 -- leaf1:Ethernet8: down
=> BLOCKED: gpu04:eth0: 10.210.0.13 not reachable at L2 (ARP failed)
gpu03:eth0 -- leaf1:Ethernet8: up
```

"ARP failed" always means that nobody owning that address could be found in the VLAN. Look at cables, VLAN
membership and trunks before you look at routes.

## A method for debugging

Read the **last line first**: it names the device and the reason. Then read the line above it to see how the
packet got there. Three questions settle most cases:

| The reason says | Ask |
|---|---|
| `ARP failed` | Is the VLAN on every port in between? Is the cable up? Is the subnet right? |
| `no route to X in VRF Y` | Should this device know X? Who should have told it? |
| `default deny`, `ACL ... DROP` | Is the isolation intended? If so, this is a pass. |
| `return path failed` | Does the other side know the way back, and through the same firewall? |

## What to remember

- The verdict covers both directions.
- The last line names the device to look at.
- A "no" can be exactly what you wanted. Tests should assert on the reason, not only on the verdict.

Reference: [How the fabric engine works](fabric-engine.md), including the
[list of failure reasons](fabric-engine.md#typical-failure-reasons).
