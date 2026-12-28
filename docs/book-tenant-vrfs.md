# 12. Tenant VRFs and symmetric IRB

## The problem

With [VXLAN](book-vxlan-evpn.md) each tenant has private layer-2 networks. A real tenant has several subnets and wants to route between them. If the
switches do that in one shared routing table, two things go wrong: every tenant can reach every other, and two tenants can't both use
10.0.0.0/8.

## How it works

A **VRF** is a separate routing table inside a router. Every interface belongs to one VRF, and a packet that arrives in a VRF is only looked
up there. Give each tenant a VRF and they can't reach each other. No filter keeps them apart: there is simply no route.

This differs from an ACL in an important way. An ACL forgotten on one port is a hole. A route that was never added can't leak.

### Across the fabric: type-5 routes and the L3VNI

A tenant has servers on many leaves, so each leaf has a copy of the tenant's VRF. They must tell each other which subnets they have:

- Each VRF gets its own VNI, the **L3VNI**. All leaves use the same one for the same tenant.
- Each leaf announces the VRF's prefixes as EVPN **type-5** routes, labelled with the L3VNI.
- The other leaves install them in the VRF with the same L3VNI. The next hop is a tunnel to the leaf that announced them.

### Symmetric IRB

"IRB" is *integrated routing and bridging*: a leaf that does both. When gpu01 on leaf1 sends to another subnet on leaf2:

1. leaf1 is the gateway. It routes the packet, in the tenant's VRF, into the tunnel with the **L3VNI**.
2. leaf2 unpacks it into the same VRF and routes it again, to the destination's VLAN.

Both leaves route, which is why it is called symmetric. A leaf needs only the VLANs of its own servers, not all of the tenant's.

## Configuration

```yaml
VRF:
  Vrf-a: {vni: "50001"}                                         # the L3VNI
VLAN_INTERFACE:
  Vlan110: {vrf_name: Vrf-a}
  "Vlan110|10.110.0.1/24": {}
BGP_GLOBALS:
  Vrf-a: {local_asn: "65101", router_id: 10.0.0.11}
BGP_GLOBALS_AF:
  "Vrf-a|ipv4_unicast": {}
  "Vrf-a|l2vpn_evpn": {advertise-ipv4-unicast: "true"}          # announce as type-5
```

The VTEP and the EVPN sessions from chapter 11 are needed as well.

## Lab: two tenants, two leaves

```sh
fabric-sim serve evpn-irb-vrf
```

Tenant A has VLAN 110 on both leaves and VLAN 111 only on leaf2. Compare the tenants' routing tables on leaf1:

```console
admin@leaf1:~$ show vrf
VRF    Interfaces
-----  ---------------
Vrf-a  Vlan110,Vlan901
Vrf-b  Vlan210
admin@leaf1:~$ show ip route vrf Vrf-a
Codes: K - kernel route, C - connected, S - static, B - BGP, > - selected, * - FIB
VRF Vrf-a:

S>* 0.0.0.0/0 [1/0] via 10.255.1.2
C>* 10.110.0.0/24 is directly connected, Vlan110
B>* 10.111.0.0/24 [20/0] via 10.0.0.12 (vxlan, leaf2)
C>* 10.255.1.0/29 is directly connected, Vlan901
admin@leaf1:~$ show ip route vrf Vrf-b
Codes: K - kernel route, C - connected, S - static, B - BGP, > - selected, * - FIB
VRF Vrf-b:

B>* 0.0.0.0/0 [20/0] via 10.0.0.12 (vxlan, leaf2)
C>* 10.210.0.0/24 is directly connected, Vlan210
B>* 10.255.2.0/29 [20/0] via 10.0.0.12 (vxlan, leaf2)
```

- `C` routes are leaf1's own subnets.
- 10.111.0.0/24 in Vrf-a is a type-5 route from leaf2, where VLAN 111 is.
- The default route of Vrf-b points to leaf2, where tenant B's firewall is.

gpu01 (VLAN 110, leaf1) to gpu06 (VLAN 111, leaf2):

```bash
trace gpu01 gpu06
```

```output
leaf1: L2 gpu01:eth0 -> leaf1:Vlan110
leaf1: route 10.111.0.16 via BGP 10.111.0.0/24 next-hop VXLAN leaf2 (VTEP 10.0.0.12) (VRF Vrf-a)
leaf2: VXLAN decap into VRF Vrf-a
leaf2: route 10.111.0.16 via connected leaf2:Vlan111 (VRF Vrf-a)
gpu06: L2 leaf2:Vlan111 -> gpu06:eth0
gpu06: delivered to gpu06:eth0
=> reachable
```

Two routing decisions and one tunnel: symmetric IRB. VLAN 111 doesn't exist on leaf1.

And between tenants:

```bash
verdict gpu01 gpu03
```

```output
gpu01 to gpu03 => BLOCKED: fw1: no route to 10.210.0.13 in routing-instance default
```

Both servers are on leaf1, and the packet would never have to leave the switch. It is still impossible.

## Overlapping addresses

Because the tables are separate, tenants can use the same addresses. Give tenant B a VLAN 310 with tenant A's exact subnet, and move
gpu03 into it:

```bash
db leaf1 '.VLAN.Vlan310 = {vlanid: "310"}
        | .VLAN_INTERFACE.Vlan310 = {vrf_name: "Vrf-b"} | .VLAN_INTERFACE["Vlan310|10.110.0.1/24"] = {}
        | del(.VLAN_MEMBER["Vlan210|Ethernet8"]) | .VLAN_MEMBER["Vlan310|Ethernet8"] = {tagging_mode: "untagged"}'
host gpu03 10.110.0.99/24 10.110.0.1
trace gpu03 gpu04
```

```output
leaf1: L2 gpu03:eth0 -> leaf1:Vlan310
leaf1: route 10.210.0.14 via connected leaf1:Vlan210 (VRF Vrf-b)
gpu04: L2 leaf1:Vlan210 -> gpu04:eth0
gpu04: delivered to gpu04:eth0
=> reachable
```

gpu03 has an address in tenant A's subnet, uses the same gateway address as tenant A, and still reaches only tenant B.

## Breaking it

**The L3VNI doesn't match.** Change it on leaf2 only:

```bash
reset_lab
db leaf2 '.VRF["Vrf-a"].vni = "50009"'
routes leaf1 Vrf-a
verdict gpu01 gpu06
verdict gpu01 gpu05
```

```output
0.0.0.0/0  static  10.255.1.2
10.110.0.0/24  connected  connected Vlan110
10.255.1.0/29  connected  connected Vlan901
gpu01 to gpu06 => BLOCKED: fw1: no policy matched tenant-a -> tenant-a (default deny)
gpu01 to gpu05 => reachable
```

gpu06 is lost, but gpu05 still works, because VLAN 110 is stretched at layer 2 with its own VNI. When a tenant's servers reach each other
*within* a subnet but not *between* subnets, suspect the L3VNI.

**The VRF isn't advertised:**

```bash
reset_lab
db leaf2 'del(.BGP_GLOBALS_AF["Vrf-a|l2vpn_evpn"])'
verdict gpu01 gpu06
```

```output
gpu01 to gpu06 => BLOCKED: fw1: no policy matched tenant-a -> tenant-a (default deny)
```

## What to remember

- A VRF isolates by absence of routes, which is stronger than filtering.
- L2VNI: one per subnet. L3VNI: one per tenant, the same on every leaf.
- Works inside the subnet but not between subnets: look at the L3VNI and type-5 routes.

Sometimes tenants must share something after all. That is the subject of the [next chapter](book-route-leaking.md).

Reference: [Type-5 routes](routing.md#type-5-routes-tenant-vrfs-symmetric-irb), [`evpn-irb-vrf`](examples.md#evpn-irb-vrf).
