# Example topologies

`topologies/` ships ready-made designs. Apart from `default` and `starter`, every one has **2 frontend
switches, 2 SRX firewalls and 4-8 GPU nodes**. All but `starter` are fully configured from day 0 (tenants,
gateways, firewall policy and NAT), so the reachability matrix tells the story as soon as it
loads.

Every file starts with a comment block: an ASCII diagram, the design notes, the reachability you
should expect and a **Try:** experiment. The test suite (`tests/test_topologies.py`) checks that
each example behaves as described.

## Loading an example

| From | How |
|---|---|
| UI | toolbar *Examples*: pick one (its diagram and notes are shown), *Load into draft*, *Apply* |
| CLI | `fabric-sim serve evpn-vxlan`; `fabric-sim examples` lists them |
| Docker | `docker run <ports> ghcr.io/ams0/fabric-sim:latest serve evpn-vxlan` |
| API | `GET /sim/examples`, `GET /sim/examples/{id}`, then `PUT` its `spec` to `/sim/topology/spec` |

Loading an example over a running topology replaces the configuration of devices that the
example configures, even with *Keep device config* on (see
[Day-0 configuration and Apply](topologies.md#day-0-configuration-and-apply)).

## Overview

| Example | Nodes | Design | Highlights |
|---|---|---|---|
| [`default`](#default) | 8 | 2 leaves, 2 × 800G backend switches | 64 B300 GPUs, lossless RoCE, EVPN multihoming |
| [`starter`](#starter) | 4 | 1 spine, 2 leaves, border SRX | factory config: build tenants yourself |
| [`vlans-l2`](#vlans-l2) | 4 | 2 L2 switches, a firewall per tenant | firewall-on-a-stick, SNAT, DNAT |
| [`mclag-two-tier-fw`](#mclag-two-tier-fw) | 6 | MCLAG pair, LACP bonds | internal + edge firewall, shared storage, bond failover |
| [`evpn-vxlan`](#evpn-vxlan) | 8 | 2 leaves, BGP unnumbered, EVPN | VNI stretch, ECMP underlay |
| [`evpn-irb-vrf`](#evpn-irb-vrf) | 8 | tenant VRFs with L3VNIs | symmetric IRB, anycast gateway, type-5 routes |
| [`l3-ecmp-firewalls`](#l3-ecmp-firewalls) | 4 | routed access, numbered eBGP | ECMP across firewalls, failover |
| [`anycast-gw-acl`](#anycast-gw-acl) | 6 | anycast gateway on the switches | tenant isolation with SONiC ACLs |
| [`frontend-backend-roce`](#frontend-backend-roce) | 4 | frontend + 2 RoCE rails | lossless backend, isolation on both networks |

The examples use the same port plan: switches on `9001+` (gNMI `50051+`, SSH `2201+`),
firewalls on `9100+` (NETCONF `8300+`, SSH `2210+`), GPU nodes on `9201+` (SSH `2221+`), and
the internet host on SSH `2230`. The internet host is always `203.0.113.10`.

## default

What `fabric-sim serve` starts with: 8 servers with 8× B300 each, and a [storage server](storage-servers.md).

```
   BACKEND     backend1 ======== 32 x 800G LAG ======== backend2
               rails 1-4 (rdma0-3)                      rails 5-8 (rdma4-7)

               gpu01  gpu02  gpu03  ...  gpu08          8 x B300 each
               storage1                                 24 x 15.36 TB, frontend only

   FRONTEND    eth0, 200G                               eth1, 200G
               leaf1 ======= 2x eBGP unnumbered ======= leaf2
```

- **Backend:** each of the 64 GPUs has its own 800G NIC. Each SN5600 takes 32 of them, and its other 32 ports
  go to the other switch, so the fabric is non-blocking. Every rail is a VLAN and subnet with its gateway on the
  switch, and BGP connects the two: any GPU reaches any GPU, [lossless](roce.md).
- **Frontend:** `bond0` of every server, `storage1` included, has one 200G cable to each leaf. The leaves share an Ethernet segment per
  bond ([EVPN multihoming](lag-mclag.md#evpn-multihoming)), without a peer link. Both have the gateway
  `10.100.0.1`, and VLAN 100 is stretched between them over VXLAN.
- **Not in it:** tenants, firewalls and internet. The frontend and backend are not connected to each other.

**Expect:** in RoCE mode with the filter `rdma`, everything reachable and 100% lossless; in ICMP mode, all servers
and `storage1` reach each other on `bond0`. **Try:** unplug `gpu01`'s cable to `leaf1` and trace `gpu01` → `gpu02`: the bond
carries on over `leaf2`.

## starter

```
                 spine1
                /      \
           leaf1        leaf2 ---- fw1 ---- internet
           /   \        /   \
       gpu01  gpu02  gpu03  gpu04
```

Factory configuration everywhere: nothing is reachable until something programs the devices.
Run `examples/tenant_isolation.py` to onboard two tenants through the vendor APIs, or use it as
the target of your own control plane.

## vlans-l2

```
               internet (203.0.113.10)
                   |  VLAN 999 (outside)
  fw1 ---------- sw1 ============ sw2 ---------- fw2
  gateway A      |  \  802.1Q   /  |            gateway B
  (VLAN 100)  gpu01 gpu02  trunk gpu03 gpu04     (VLAN 200)
```

- **Switches:** they only switch at layer 2. Tenant VLANs 100 (A) and 200 (B) and the outside VLAN 999
  are carried between them on an 802.1Q trunk.
- **Firewalls:** fw1 is tenant A's gateway and fw2 tenant B's, each on a single trunk
  ("firewall on a stick"). Both source-NAT to the internet.
- **Published service:** fw1 publishes gpu01's inference service as `203.0.113.80:443` →
  `10.100.0.11:8443` (destination NAT with proxy-ARP).

**Expect:** A↔A and B↔B reachable, A↔B blocked, every node reaches the internet, and the internet
reaches no node. **Try:** trace `internet` → `203.0.113.80`, TCP 443.

## mclag-two-tier-fw

```
                              internet
                                  |
                                 fw2      edge firewall: source NAT
                                  |       VLAN 900 transit
  fw1 ---- sw1 ==== peer-link ==== sw2 ---- storage1 (VLAN 300)
  internal    \    PortChannel99   /
  firewall     bond0 (802.3ad) of gpu01..gpu06, one leg on each switch
```

- **Switches:** sw1 and sw2 form MCLAG domain 1. Every node bonds `eth0` (to sw1) and `eth1`
  (to sw2) as `bond0`, so each bond bundles on both switches.
- **fw1 (internal):** the gateway for tenant A (VLAN 100), tenant B (VLAN 200) and shared
  storage (VLAN 300). Tenants may reach storage (ICMP and NFS), never each other.
- **fw2 (edge):** between fw1 and the internet on transit VLAN 900; it does all the NAT.

**Expect:** tenant-internal yes, A↔B no, every node reaches storage and the internet, nothing
reaches in. **Try:** trace `gpu01` → `203.0.113.10` (two firewalls, one NAT), then unplug one
bond leg: the node stays reachable through the other switch.

## evpn-vxlan

```
     fw1 (gateway A)                         fw2 (gateway B)
       |  VLAN 100 + 999                       |  VLAN 200 + 999
     leaf1 ======= 2x eBGP unnumbered ======= leaf2 ---- internet
     AS 65101      (ECMP underlay)           AS 65102
    /   |   |   \                           /   |   |   \
 gpu01 gpu02 gpu03 gpu04                 gpu05 gpu06 gpu07 gpu08
   A     A     B     B                     A     A     B     B
```

- **Underlay:** two routed links between the leaves with BGP unnumbered, and loopbacks
  redistributed, so each VTEP reaches the other over two equal-cost paths.
- **Overlay:** l2vpn evpn with `advertise-all-vni` maps VLAN 100 → VNI 10100, 200 → 10200 and
  999 → 10999. A VNI only stretches once both leaves have exchanged EVPN type-3 routes for it.
- **Firewalls:** fw1 (on leaf1) is tenant A's gateway, fw2 (on leaf2) tenant B's.

**Expect:** 4 BGP sessions Established, remote VTEPs for all three VNIs, tenant-internal
reachability across leaves, A↔B blocked. **Try:** shut one leaf-leaf link (ECMP falls back to
the other), or remove the `l2vpn_evpn` address family and watch the VNIs stop stretching.

## evpn-irb-vrf

```
       fw1 (Vrf-a egress)                       fw2 (Vrf-b egress)
         |  VLAN 901 transit + 999                |  VLAN 902 transit + 999
       leaf1 ====== 2x eBGP unnumbered ====== leaf2 ---- internet
     /    |    |    \                       /    |    |    \
  gpu01 gpu02 gpu03 gpu04                gpu05 gpu06 gpu07 gpu08
  A/110 A/110 B/210 B/210                A/110 A/111 B/210 B/210
```

- **Tenant VRFs:** tenant A is VRF `Vrf-a` (L3VNI 50001) and tenant B is `Vrf-b` (L3VNI 50002).
  Each VRF runs BGP with `advertise-ipv4-unicast`, so its routes become EVPN type-5 routes.
- **Gateways on the leaves:** VLANs 110 and 210 are stretched with the same anycast gateway
  address on both leaves. VLAN 111 exists only on leaf2 and reaches leaf1 as a type-5 route.
- **North-south:** each VRF's default route points to its firewall (Vrf-a → fw1 on leaf1,
  Vrf-b → fw2 on leaf2). It is redistributed as type-5, so the other leaf sends tenant traffic
  to the right firewall over VXLAN.

**Expect:** type-5 routes with next hop "VXLAN leafN" on the Routing page, everything inside a
tenant reachable, A↔B blocked (separate VRFs). **Try:** trace `gpu03` → `203.0.113.10`:
leaf1 → VXLAN → leaf2 → fw2.

## l3-ecmp-firewalls

```
            fw1                                  fw2
             |  \                              /  |
             |      \  every firewall has   /      |
             |          \  a routed /31  /          |
             |            /  to each   \            |
             |        /     switch         \        |
            sw1 ========= 2x numbered eBGP ========= sw2
           /   \                                    /   \
       gpu01  gpu02                              gpu03  gpu04
       rack 1: 10.10.1.0/24                      rack 2: 10.10.2.0/24
```

- **Routing:** each switch is the gateway for its own rack subnet. The inter-switch links are
  routed /31s with **numbered** eBGP (explicit neighbour IP and AS), so rack-to-rack traffic is
  ECMP.
- **North-south:** each switch has a static default route with two next hops, fw1 and fw2, so
  flows are spread over both firewalls. Both firewalls source-NAT, so replies return through the
  firewall that holds the session.

**Expect:** everything reachable inside the cluster and to the internet; flows to the internet
use both firewalls. **Try:** trace several sources to `203.0.113.10` and compare which firewall
they use, then unplug sw1's link to fw1: every flow moves to fw2.

## anycast-gw-acl

```
                       internet (outside VLAN 999)
                    /                              \
                 fw1                                  fw2
                  |  transit VLAN 900 10.255.0.0/29    |
                 sw1 ========= 802.1Q trunk ========= sw2
        anycast gw 10.100.0.1 / 10.200.0.1    same addresses on sw2
             /    |    \                         /    |    \
         gpu01  gpu02  gpu03                 gpu04  gpu05  gpu06
           A      A      B                     A      B      B
```

- **Routing on the switches:** tenant VLANs are carried at layer 2 between the switches, and both carry
  the same gateway addresses, so east-west traffic is routed on the first switch.
- **Isolation without a firewall:** ingress ACL `TENANT_A` on tenant A's ports drops traffic to
  tenant B's subnet, and `TENANT_B` does the reverse.
- **North-south:** a default route with two next hops (fw1 and fw2) on transit VLAN 900.

**Expect:** tenant-internal yes; A↔B blocked by "ACL TENANT_A|DENY_B DROP". **Try:** delete
`TENANT_A|DENY_B` on sw1: the pair is still blocked, now on the reply by `TENANT_B|DENY_A`,
because switch ACLs are stateless. Delete that one too and the pair connects.

## frontend-backend-roce

```
  FRONTEND
                    internet (VLAN 999)
    fw1 (gw A) ---- sw1 ======= trunk ======= sw2 ---- fw2 (gw B)
                   /   \                    /   \
               gpu01   gpu02            gpu03   gpu04      eth0, 200G
  BACKEND
    rail1  <- rdma0 of every node        rail2  <- rdma1 of every node    400G
```

- **Frontend:** same pattern as `vlans-l2`.
- **Backend:** two Mellanox SN5600 rail switches. NIC `rdmaN` of every node goes to rail N+1.
  Each rail carries one VLAN per tenant (1100 for A, 1200 for B) and one subnet per rail and
  tenant. There are no gateways, so traffic stays on its rail.
- **RoCE:** the rails load the lossless template on their server ports (`roce_qos`), and the
  backend NICs trust DSCP with PFC 3, ECN and MTU 9000.

**Expect:** Reachability with protocol RoCEv2 and filter `rdma`: same-tenant, same-rail pairs
are 100% lossless; tenants and rails are isolated. The frontend shows as "reachable but lossy"
for RoCE, correctly, because it has no PFC. **Try:** remove `roce_qos` from rail2 and recompute.

## Writing your own

Copy the example closest to what you need. The format is described in
[Writing topologies](topologies.md). Files you put in `topologies/` (or in
`$FABRIC_SIM_TOPOLOGIES`) appear in the UI's Examples list. Make the first comment line a
one-line title.
