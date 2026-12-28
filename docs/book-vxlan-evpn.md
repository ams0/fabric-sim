# 11. VXLAN and EVPN

## The problem

[Chapter 3](book-vlans.md) showed why VLANs don't scale, and [chapter 8](book-bgp.md) built a routed underlay that does. But tenants still want a
layer-2 network: two servers in different racks, one subnet. An **overlay** gives them that on top of the routed fabric.

## How it works

### VXLAN: the envelope

The leaf takes the server's Ethernet frame, puts it in a UDP packet and sends it to the leaf where the destination is. That leaf unpacks
it and delivers the frame. The servers believe they share a switch. The spines see ordinary IP traffic between two leaves, and
know nothing about tenants.

Each leaf's tunnel endpoint is called a **VTEP**, and its address is the leaf's loopback. The envelope carries a 24-bit network
number, the **VNI**, so there is room for 16 million networks instead of 4094.

A VLAN is now only a local label between a server and its leaf. The VNI is what identifies the network across the fabric. Two leaves can
map *different* VLAN numbers to the same VNI, and the servers behind them share a network.

### EVPN: the address book

A leaf must know which other leaves take part in a VNI, and where each server is. **EVPN** distributes that over BGP, as route
types:

| Type | Says | Used for |
|---|---|---|
| 1, 4 | "I'm connected to this Ethernet segment" | multihoming ([chapter 7](book-evpn-multihoming.md)) |
| 2 | "This MAC and IP address is behind me" | finding single servers |
| 3 | "I take part in this VNI" | joining a network |
| 5 | "I can route to this prefix" | routing between networks ([chapter 12](book-tenant-vrfs.md)) |

fabric-sim models **types 3 and 5**. Type 3 is enough to decide whether two leaves share a network, because the simulator finds
the server itself. Types 1, 2 and 4 are not simulated as routes.

A VLAN stretches between two leaves only when *all* of this holds, on both sides:

1. the VLAN is mapped to the same VNI;
2. each leaf has received the other's type-3 route for it, so BGP must carry the EVPN address family;
3. each leaf can reach the other's VTEP address through the underlay.

## Configuration

```yaml
VXLAN_TUNNEL:     {vtep1: {src_ip: 10.0.0.11}}                    # my loopback
VXLAN_EVPN_NVO:   {nvo1: {source_vtep: vtep1}}
VXLAN_TUNNEL_MAP: {"vtep1|map_10100_Vlan100": {vlan: Vlan100, vni: "10100"}}
BGP_GLOBALS_AF:
  "default|l2vpn_evpn": {advertise-all-vni: "true"}
BGP_NEIGHBOR_AF:
  "default|Ethernet120|l2vpn_evpn": {admin_status: "true"}
```

## Lab: one subnet on two leaves

```sh
fabric-sim serve evpn-vxlan
```

gpu01 is on leaf1, gpu05 on leaf2, both in tenant A's 10.100.0.0/24. The links between the leaves are routed: no VLAN
crosses them.

```console
admin@leaf1:~$ show vxlan vlanvnimap
VLAN     VNI
-------  -----
Vlan100  10100
Vlan200  10200
Vlan999  10999
Total count : 3
admin@leaf1:~$ show vxlan remotevtep
SIP        DIP        Creation Source  OperStatus  VNIs
---------  ---------  ---------------  ----------  -----------------
10.0.0.11  10.0.0.12  EVPN             oper_up     10100,10200,10999
Total count : 1
```

```bash
trace gpu01 gpu05
curl -s "$S/sim/reachability" -H "$J" -d '{"source": "gpu01", "destination": "gpu05"}' |
  jq -r '.path[0].hops[] | "\(.switch): in \(.in // "tunnel"), \(.segment), out \(.out // "tunnel")"'
```

```output
gpu05: L2 gpu01:eth0 -> gpu05:eth0
gpu05: delivered to gpu05:eth0
=> reachable
leaf1: in Ethernet0, Vlan100, out tunnel
leaf2: in tunnel, Vlan100, out Ethernet0
```

To the servers it is one hop. Underneath, the frame crossed a tunnel.

### VLAN numbers are local

Renumber tenant A's VLAN on leaf2 to 150, and keep the VNI:

```bash
db leaf2 '.VLAN.Vlan150 = {vlanid: "150"}
        | .VXLAN_TUNNEL_MAP |= with_entries(if .value.vlan == "Vlan100" then .key = "vtep1|map_10100_Vlan150" | .value.vlan = "Vlan150" else . end)
        | .VLAN_MEMBER |= with_entries(.key |= sub("^Vlan100[|]"; "Vlan150|"))'
verdict gpu01 gpu05
```

```output
gpu01 to gpu05 => reachable
```

## Breaking it

Three different faults, one symptom. Each breaks one of the three conditions.

**The VNI doesn't match:**

```bash
reset_lab
db leaf2 '.VXLAN_TUNNEL_MAP |= with_entries(if .value.vlan == "Vlan100" then .value.vni = "10101" else . end)'
verdict gpu01 gpu05
verdict gpu03 gpu07
```

```output
gpu01 to gpu05 => BLOCKED: gpu01:eth0: 10.100.0.15 not reachable at L2 (ARP failed)
gpu03 to gpu07 => reachable
```

Only tenant A is affected.

**EVPN isn't activated on the sessions:**

```bash
reset_lab
db leaf1 '.BGP_NEIGHBOR_AF |= with_entries(select(.key | endswith("l2vpn_evpn") | not))'
sessions
verdict gpu01 gpu05
curl -s "$S/sim/devices/leaf1/routing" | jq -c '.remote_vteps'
```

```output
leaf1 default Ethernet120 -> leaf2: Established
leaf1 default Ethernet124 -> leaf2: Established
leaf2 default Ethernet120 -> leaf1: Established
leaf2 default Ethernet124 -> leaf1: Established
gpu01 to gpu05 => BLOCKED: gpu01:eth0: 10.100.0.15 not reachable at L2 (ARP failed)
{}
```

The BGP sessions are fine and every tenant is cut in half.

**The loopback isn't announced:**

```bash
reset_lab
db leaf2 'del(.ROUTE_REDISTRIBUTE)'
verdict gpu01 gpu05
routes leaf1 | grep "10.0.0.12" || echo "leaf1 has no route to leaf2's VTEP"
```

```output
gpu01 to gpu05 => BLOCKED: gpu01:eth0: 10.100.0.15 not reachable at L2 (ARP failed)
leaf1 has no route to leaf2's VTEP
```

The overlay depends on the underlay. When a VNI doesn't stretch, check from the bottom up: cable, BGP session, VTEP address,
EVPN routes, and only then the VLAN mapping.

## What to remember

- VXLAN carries tenant frames in IP; the VNI identifies the network, the VLAN is local.
- EVPN tells the leaves about each other. Without it, nothing stretches.
- Debug bottom up. The symptom is always "ARP failed".

Reference: [EVPN](routing.md#evpn), [`evpn-vxlan`](examples.md#evpn-vxlan).
