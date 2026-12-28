# 13. Route leaking between VRFs

## The problem

[VRFs](book-tenant-vrfs.md) separate tenants completely. But some services are for everyone: a storage cluster, a package mirror, the monitoring
system. Copying them into every tenant is wasteful, and sending all their traffic through a firewall makes the firewall the bottleneck for
storage.

**Route leaking** opens a controlled gap: chosen routes of one VRF are copied into another.

## How it works

`import_vrf` on a VRF says: also take the BGP routes of *that* VRF. The copied route keeps its prefix, and its next hop becomes "look it up in the VRF
it came from".

Four rules explain almost every surprise:

1. **It works between VRFs on the same switch.** Leaked routes can then travel on to other switches as type-5 routes.
2. **Only BGP routes are copied.** A connected subnet has to be redistributed into BGP first, or there is nothing to import.
3. **One import is one direction.** Traffic needs a route there *and* back, so both VRFs must import from each other.
4. **Leaking isn't transitive.** If A imports from Shared, and Shared imports from B, A doesn't get B's routes. This is what makes a shared
   services VRF safe.

```
        Vrf-a  <---->  Vrf-shared  <---->  Vrf-b
           \______________  X  ______________/
                 a and b stay separated
```

## Configuration

```yaml
BGP_GLOBALS_AF:
  "Vrf-a|ipv4_unicast":      {import_vrf: [Vrf-shared], import_vrf_route_map: FROM-SHARED}
  "Vrf-shared|ipv4_unicast": {import_vrf: [Vrf-a, Vrf-b]}
ROUTE_REDISTRIBUTE:
  "Vrf-a|connected|bgp|ipv4": {}
  "Vrf-shared|connected|bgp|ipv4": {}
```

The route map is optional, and nearly always a good idea.

## Lab: a shared service for two tenants

```sh
fabric-sim serve evpn-irb-vrf
```

gpu01 and gpu02 (tenant A) and gpu03 and gpu04 (tenant B) are all on leaf1. Turn gpu04 into a shared storage server, in a VRF of its own:

```bash
db leaf1 '.VRF["Vrf-shared"] = {}
        | .VLAN.Vlan300 = {vlanid: "300"}
        | .VLAN_INTERFACE.Vlan300 = {vrf_name: "Vrf-shared"} | .VLAN_INTERFACE["Vlan300|10.30.0.1/24"] = {}
        | del(.VLAN_MEMBER["Vlan210|Ethernet12"]) | .VLAN_MEMBER["Vlan300|Ethernet12"] = {tagging_mode: "untagged"}
        | .BGP_GLOBALS["Vrf-shared"] = {local_asn: "65101", router_id: "10.0.0.11"}
        | .BGP_GLOBALS_AF["Vrf-shared|ipv4_unicast"] = {}
        | .ROUTE_REDISTRIBUTE["Vrf-shared|connected|bgp|ipv4"] = {}
        | .ROUTE_REDISTRIBUTE["Vrf-a|connected|bgp|ipv4"] = {}
        | .ROUTE_REDISTRIBUTE["Vrf-b|connected|bgp|ipv4"] = {}'
host gpu04 10.30.0.14/24 10.30.0.1
verdict gpu01 10.30.0.14
```

```output
gpu01 to 10.30.0.14 => BLOCKED: fw1: no route to 10.30.0.14 in routing-instance default
```

As expected, nothing yet. Let tenant A import from the shared VRF:

```bash
db leaf1 '.BGP_GLOBALS_AF["Vrf-a|ipv4_unicast"].import_vrf = ["Vrf-shared"]'
routes leaf1 Vrf-a
verdict gpu01 10.30.0.14
```

```output
0.0.0.0/0  static  10.255.1.2
10.110.0.0/24  connected  connected Vlan110
10.111.0.0/24  bgp  VXLAN leaf2 (VTEP 10.0.0.12)
10.255.1.0/29  connected  connected Vlan901
10.30.0.0/24  bgp  VRF Vrf-shared
gpu01 to 10.30.0.14 => BLOCKED: return path failed: leaf1: no route to 10.110.0.11 in VRF Vrf-shared (routing table: connected, static, BGP)
```

The route is there, and it still doesn't work: storage can't answer. Rule 3. Complete it for both tenants:

```bash
db leaf1 '.BGP_GLOBALS_AF["Vrf-b|ipv4_unicast"].import_vrf = ["Vrf-shared"]
        | .BGP_GLOBALS_AF["Vrf-shared|ipv4_unicast"].import_vrf = ["Vrf-a", "Vrf-b"]'
trace gpu01 10.30.0.14
verdict gpu03 10.30.0.14
```

```output
leaf1: L2 gpu01:eth0 -> leaf1:Vlan110
leaf1: route 10.30.0.14 via BGP 10.30.0.0/24 next-hop VRF Vrf-shared (VRF Vrf-a)
leaf1: route 10.30.0.14 via connected leaf1:Vlan300 (VRF Vrf-shared)
gpu04: L2 leaf1:Vlan300 -> gpu04:eth0
gpu04: delivered to gpu04:eth0
=> reachable
gpu03 to 10.30.0.14 => reachable
```

Both tenants reach storage. Now the test that matters:

```bash
verdict gpu01 gpu03
routes leaf1 Vrf-shared
routes leaf1 Vrf-b
```

```output
gpu01 to gpu03 => BLOCKED: fw1: no route to 10.210.0.13 in routing-instance default
0.0.0.0/0  bgp  VRF Vrf-b
10.110.0.0/24  bgp  VRF Vrf-a
10.111.0.0/24  bgp  VRF Vrf-a
10.210.0.0/24  bgp  VRF Vrf-b
10.255.1.0/29  bgp  VRF Vrf-a
10.255.2.0/29  bgp  VRF Vrf-b
10.30.0.0/24  connected  connected Vlan300
0.0.0.0/0  bgp  VXLAN leaf2 (VTEP 10.0.0.12)
10.210.0.0/24  connected  connected Vlan210
10.255.2.0/29  bgp  VXLAN leaf2 (VTEP 10.0.0.12)
10.30.0.0/24  bgp  VRF Vrf-shared
```

Vrf-shared knows both tenants, but Vrf-b has nothing from tenant A. Rule 4 keeps them apart.

### On the other leaf

gpu05 is a tenant A server on leaf2, where Vrf-shared doesn't exist. Leaf1 announces the leaked route as type-5, like any other route of Vrf-a:

```bash
routes leaf2 Vrf-a | grep "^10.30"
trace gpu05 10.30.0.14
```

```output
10.30.0.0/24  bgp  VXLAN leaf1 (VTEP 10.0.0.11)
leaf2: L2 gpu05:eth0 -> leaf2:Vlan110
leaf2: route 10.30.0.14 via BGP 10.30.0.0/24 next-hop VXLAN leaf1 (VTEP 10.0.0.11) (VRF Vrf-a)
leaf1: VXLAN decap into VRF Vrf-a
leaf1: route 10.30.0.14 via BGP 10.30.0.0/24 next-hop VRF Vrf-shared (VRF Vrf-a)
leaf1: route 10.30.0.14 via connected leaf1:Vlan300 (VRF Vrf-shared)
gpu04: L2 leaf1:Vlan300 -> gpu04:eth0
gpu04: delivered to gpu04:eth0
=> reachable
```

One switch does the leaking and the whole fabric can use it. It also means all that traffic passes through leaf1. In production you would configure the
leak on every leaf, or on a pair of border leaves.

## Limiting what leaks

Look at the routes of Vrf-shared again. The first line is a **default route, taken from tenant B**. The storage server's own traffic to unknown
destinations now leaves through tenant B's firewall. Nobody asked for that.

Importing a VRF takes *all* its BGP routes, including ones added next year by someone who has never read your configuration. State what you
want with a route map, on every import. For tenant A:

```bash
db leaf1 '.PREFIX_SET.STORAGE = {mode: "IPv4"} | .PREFIX["STORAGE|10.30.0.0/24|exact"] = {}
        | .ROUTE_MAP_SET["FROM-SHARED"] = {}
        | .ROUTE_MAP["FROM-SHARED|10"] = {route_operation: "permit", match_src_vrf: "Vrf-shared", match_prefix_set: "STORAGE"}
        | .BGP_GLOBALS_AF["Vrf-a|ipv4_unicast"].import_vrf_route_map = "FROM-SHARED"
        | .VLAN.Vlan301 = {vlanid: "301"}
        | .VLAN_INTERFACE.Vlan301 = {vrf_name: "Vrf-shared"} | .VLAN_INTERFACE["Vlan301|10.31.0.1/24"] = {}
        | .VLAN_MEMBER["Vlan301|Ethernet12"] = {tagging_mode: "tagged"}'
routes leaf1 Vrf-shared | grep "^10.31"
routes leaf1 Vrf-a | grep "^10.31" || echo "Vrf-a: not imported"
routes leaf1 Vrf-b | grep "^10.31"
```

```output
10.31.0.0/24  connected  connected Vlan301
Vrf-a: not imported
10.31.0.0/24  bgp  VRF Vrf-shared
```

The new subnet 10.31.0.0/24 leaks into Vrf-b, which has no route map, and stays out of Vrf-a, which has one. Now stop the default route on
its way into Vrf-shared:

```bash
db leaf1 '.PREFIX_SET.TENANTS = {mode: "IPv4"} | .PREFIX["TENANTS|10.0.0.0/8|8..32"] = {}
        | .ROUTE_MAP_SET["FROM-TENANTS"] = {}
        | .ROUTE_MAP["FROM-TENANTS|10"] = {route_operation: "permit", match_prefix_set: "TENANTS"}
        | .BGP_GLOBALS_AF["Vrf-shared|ipv4_unicast"].import_vrf_route_map = "FROM-TENANTS"'
routes leaf1 Vrf-shared
```

```output
10.110.0.0/24  bgp  VRF Vrf-a
10.111.0.0/24  bgp  VRF Vrf-a
10.210.0.0/24  bgp  VRF Vrf-b
10.255.1.0/29  bgp  VRF Vrf-a
10.255.2.0/29  bgp  VRF Vrf-b
10.30.0.0/24  connected  connected Vlan300
10.31.0.0/24  connected  connected Vlan301
```

## Security

Leaking works on routes, not connections. Once two VRFs exchange routes, *every* port on those hosts is reachable, in both directions. If tenants should only
reach storage on the NFS port, add an [ACL](book-acls.md) on the shared VLAN, or send that traffic through a [firewall](book-srx.md) instead.

| | Route leaking | Through a firewall |
|---|---|---|
| Throughput | switch line rate | firewall capacity |
| Control | per prefix | per connection, port and application |
| Logs, sessions | none | yes |
| Good for | storage, mirrors | anything untrusted |

## What to remember

- Redistribute first, then import, in both directions.
- Not transitive: a shared VRF doesn't join the tenants to each other.
- Always add a route map, and an ACL if ports matter.

Reference: [Route leaking between VRFs](routing.md#route-leaking-between-vrfs).
