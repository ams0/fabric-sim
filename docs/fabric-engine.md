# How the fabric engine works

The fabric engine (`fabricsim/fabric.py`) turns the devices' **running configuration**, the
**cabling**, and **link and power state** into a model of the data plane. It then walks packets
through that model. It runs on every query, so a change made through any API is reflected in the
very next trace.

It does not forward real packets. It answers "would this packet get there, and how?" by
following the same decisions the devices would make: L2 domains, routing tables, ACLs, firewall
policy and NAT. It does this in both directions.

## The model

### L2 domains

A broadcast domain is the set of interfaces a frame can reach. It is built from:
- `VLAN_MEMBER` entries on switches, tagged or untagged, on ports or PortChannels;
- the cables between ports, and their link, admin and oper state;
- tagged SRX units (`vlan-tagging`, `unit N vlan-id N`) and host VLAN sub-interfaces, which
  join the VLAN with the same ID on the switch port they are cabled to;
- routed ports (`INTERFACE`), which are point-to-point domains with whatever is cabled to them;
- **VXLAN**:
  - On switches **without BGP**, VLANs mapped to the same VNI on any switch form one domain:
    an idealised EVPN underlay.
  - On switches **running BGP**, a VNI only joins two switches when EVPN has exchanged type-3
    routes between them and the remote VTEP is reachable in the underlay (see
    [BGP, EVPN and ECMP](routing.md)).
- **LAGs:** only members that LACP would bundle (or the active member of an active-backup bond)
  carry traffic (see [LAG and MCLAG](lag-mclag.md)).

### L3 interfaces

| Source | Interface |
|---|---|
| GPU node / host NICs and bonds with an `address` | endpoints, with their gateway and optional VLAN |
| SONiC `VLAN_INTERFACE`, `INTERFACE`, `PORTCHANNEL_INTERFACE`, `LOOPBACK_INTERFACE`, `VLAN_SUB_INTERFACE`, `SAG` | SVIs, routed ports, loopbacks, tagged sub-interfaces, anycast gateways, each in its VRF |
| SRX `interfaces ... unit N family inet address` | firewall interfaces, each in a zone and routing-instance of its system (root, logical or tenant system) |

Two L3 interfaces can talk directly when they share a domain and a subnet: the equivalent of a
successful ARP. When several interfaces in a domain own the same address (an anycast gateway),
the one on the nearest switch answers.

### Routing

- **Switches without BGP:** VRFs with the same name, or the same L3VNI, are one routing table
  across all such switches, and the default VRF is global. Routes come from connected subnets and
  `STATIC_ROUTE`. It is a simple, idealised "one big router" model.
- **Switches running BGP:** each switch routes on its own RIB per VRF: connected, then static,
  then BGP, with longest-prefix match and ECMP. See [BGP, EVPN and ECMP](routing.md).
- **SRX:** each routing-instance has its own connected and static routes. A static route with
  several next hops is ECMP. Logical and tenant systems route separately from the root and from
  each other; a pair of `lt-0/0/0` peer units is the only link between them.
- **Hosts:** they deliver to their own subnet directly and send everything else to their
  gateway.

### Policy

- **SONiC ACLs:** L3 tables on the port, PortChannel, VLAN or sub-interface where a packet enters
  (ingress) or leaves (egress) a switch, evaluated by priority. The first match wins and no match forwards. ACLs are stateless, so
  replies are checked too.
- **SRX zones and policies:** a packet arriving on a unit in zone X and leaving through a unit
  in zone Y needs a permitting policy from X to Y. The first matching policy wins, and otherwise
  the default deny applies. Return traffic of a permitted flow is allowed statefully.
  - Traffic addressed to the firewall itself needs `host-inbound-traffic` for that service.
  - In a logical or tenant system, its own zones and policies apply. A packet crossing from one
    system to another over `lt-0/0/0` is checked by both, and the trace names the system:
    `[logical-system LSYS-A] policy ...`.
- **SRX NAT:** see [NAT](nat.md).

## A trace

`POST /sim/reachability` (the UI's trace panel, the agent's `ping`, the shell's `ping` and
`traceroute`):

```json
{"source": "gpu01", "destination": "203.0.113.10", "protocol": "tcp", "port": 443}
```

- **Source:** a device name (its first addressed interface), `device:nic`, or an IP address.
- **Destination:** an IP address, or a device name.
- **Protocol:** `icmp` (default), `tcp`, `udp` or `roce` (UDP 4791 plus the lossless checks).

The walk:
1. From the source interface, deliver directly if the destination is in its subnet; otherwise
   send to its gateway.
2. Resolve the next hop in the current L2 domain ("ARP"). Check the egress ACLs of a
   switch it leaves and the ingress ACLs of a switch it enters.
3. At a router, look up the route. A switch uses connected, static or BGP routes (VXLAN-
   encapsulating to a remote VTEP when the next hop is a VXLAN tunnel). An SRX applies, in order:
   1. destination NAT;
   2. the route lookup;
   3. the zone policy;
   4. source NAT.
4. Repeat until the packet is delivered, or stopped with a reason.
5. If delivered, walk the **reply** from the destination back to the source it saw (after NAT).
   A firewall lets the reply through only if it holds the session of the request. The reply must arrive
   at the original source.

The result:

```json
{
  "reachable": true,
  "reason": null,
  "forward": [
    {"device": "sw1", "action": "L2 gpu01:eth0 -> sw1:Vlan10"},
    {"device": "sw1", "action": "route 203.0.113.10 via static 0.0.0.0/0 next-hop 10.0.1.1 (VRF default) [ECMP 2 paths, flow hashed to 10.0.1.1]",
     "ecmp": ["10.0.1.1", "10.0.2.1"], "chosen": "10.0.1.1"},
    {"device": "fw1", "action": "policy internet (trust -> untrust) permit, egress xe-0/0/2.0; source NAT snat: src 10.10.1.11 -> 203.0.113.1 (interface)"},
    {"device": "internet", "action": "delivered to internet:eth0"}
  ],
  "return": [ ... ],
  "path": [ {"from": "...", "to": "...", "hops": [{"switch": "sw1", "segment": "Vlan10", "in": "Ethernet0", "out": "Ethernet112"}]} ],
  "nat": [ {"fw": "fw1", "orig_src": "10.10.1.11", "nat_src": "203.0.113.1", ...} ],
  "delivered": {"to": "internet:eth0", "src": "203.0.113.1", "dst": "203.0.113.10", "port": 443}
}
```

| Field | |
|---|---|
| `reachable`, `reason` | the verdict; `reason` explains a failure |
| `forward`, `return` | the decisions made on the way there and back |
| `ecmp`, `chosen` | on a hop with several equal-cost next hops: all of them, and the one this flow hashed to |
| `path` | per L2 segment, the switch ports crossed (ingress, egress, VLAN or VXLAN) |
| `nat` | every address translation |
| `delivered` | what actually arrived at the destination (post-NAT source, destination and port) |
| `roce` | for `protocol: roce`, the lossless checks (see [RoCE](roce.md)) |

## Typical failure reasons

| Reason | Meaning |
|---|---|
| `... not reachable at L2 (ARP failed)` | no interface owns the next-hop address in that domain: VLAN missing on a port or trunk, cable unplugged, VNI not stretched, wrong subnet |
| `no route to X in VRF Y` | the router has no matching route |
| `no policy matched A -> B (default deny)` | SRX zone policy missing |
| `policy P (A -> B) deny` | an explicit deny |
| `X is not in a security zone (dropped)` | an SRX interface without a zone |
| `ACL T\|R DROP on EthernetN` | a switch ACL dropped it |
| `return path failed: ...` | the request arrives but the reply can't come back: missing return route, asymmetric path through a firewall without the session, stateless ACL on the reply |
| `X is a host, not a router` | a host was used as a gateway |
| `X is not running (powered off or OS not installed)` | the source node is down; a powered-off destination simply stops answering (ARP failed) |

## The matrix

`GET /sim/reachability/matrix?protocol=icmp|tcp|udp|roce|nvlink&port=N&devices=a,b` runs a trace for
every ordered pair of endpoints. It returns `{"endpoints": [...], "matrix": {src: {dst: bool}}}`,
plus `lossless` for RoCE. It is the quickest way to assert tenant isolation in a test (see
[Testing](testing.md)).

## What isn't modelled

See [Limitations](limitations.md): no MAC learning or flooding, no IPv6 forwarding, and no BGP
on the SRX.
