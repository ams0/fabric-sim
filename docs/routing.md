# BGP, EVPN and ECMP

Switches with a `BGP_GLOBALS` entry run an FRR-like BGP control plane (`fabricsim/routing.py`),
computed from their CONFIG_DB. Switches without one keep the simpler
[idealised model](fabric-engine.md#routing). The two can coexist.

The **Routing** page in the UI, `GET /sim/routing`, `GET /sim/devices/<name>/routing`, the
OpenConfig `network-instances` view (RESTCONF and gNMI) and the SONiC `show ip bgp summary` /
`show ip route` commands all show the result.

## Sessions

A session is configured with `BGP_NEIGHBOR|<vrf>|<neighbor>`:

| Neighbor key | Session type |
|---|---|
| an interface name (`Ethernet120`, `Ethernet120.10`) | **unnumbered**: it must be a routed interface (`INTERFACE\|Ethernet120` or `VLAN_SUB_INTERFACE\|Ethernet120.10`, with or without an address) |
| an IP address | **numbered**: directly connected for eBGP; with `ebgp_multihop`, or for iBGP, reachable through the routing table |

`asn` is a number, `external` (any AS other than mine) or `internal` (my AS). `admin_status: down`
shuts the session down. `local_asn` presents another AS to this neighbour, with
`local_as_no_prepend` and `local_as_replace_as` as in FRR; `local_addr` sets the source address the
other side must peer with.

A session is **Established** when both sides are configured for each other, the AS numbers
match, the transport works, and neither side is shut down. Otherwise it shows a state and a
reason:

| State | Example reasons |
|---|---|
| `Idle` | `no BGP instance (BGP_GLOBALS\|default)`; `Ethernet8 is not a routed interface (add INTERFACE\|Ethernet8)` |
| `Idle (Admin)` | `neighbor is shut down` |
| `Active` | `leaf2 has no neighbor on Ethernet120`; `Ethernet120 has no link to a switch (link down?)`; `no BGP speaker owns 10.0.12.1 in VRF default`; `10.0.0.12 is not directly connected (set ebgp_multihop)`; `no route to 10.0.0.12 (or back) in VRF default`; `leaf2 has the session shut down` |
| `OpenSent` | `remote-as mismatch: expected 65102 for 10.0.12.1, it is AS 65103` |

## Address families

`BGP_NEIGHBOR_AF|<vrf>|<neighbor>|<afi_safi>`:
- **`ipv4_unicast`** is on unless `admin_status: "false"`.
- **`l2vpn_evpn`** must be activated with `admin_status: "true"`.
- **`route_reflector_client: "true"`** makes the neighbour a route-reflector client.

## IPv4 unicast

- **Origination:** `BGP_GLOBALS_AF_NETWORK|<vrf>|ipv4_unicast|<prefix>` network statements, and
  `ROUTE_REDISTRIBUTE|<vrf>|connected|bgp|ipv4` or `...|static|bgp|ipv4`.
- **Propagation:** path vector with AS-path loop prevention, iBGP split horizon and route
  reflection.
- **Best path:** highest local preference, then shortest AS path, then lowest MED between paths from
  the same neighbouring AS. Equal paths are kept for **ECMP**, up to `max_ebgp_paths`
  / `max_ibgp_paths` in `BGP_GLOBALS_AF|<vrf>|ipv4_unicast` (default 64, like SONiC's FRR
  template).
- **Next hop:** always the advertising router ("next-hop-self"); recursive next hops are resolved
  in the data plane.

- **Network import check:** with `network_import_check: "true"` in `BGP_GLOBALS`, a network statement
  only originates a prefix that is in the routing table.

### Routing on BGP switches

Each BGP switch routes on its own table per VRF:
- **Connected:** a routed port that goes down withdraws its connected route.
- **Static:** `STATIC_ROUTE`; several `nexthop`s are ECMP.
- **Attached hosts:** optional /32s for the hosts behind an interface, see [below](#attached-hosts).
- **BGP:** as above.

Longest-prefix match wins; on equal length connected beats static, then attached
hosts, then BGP.

## EVPN

Enable EVPN with:
- a VTEP (`VXLAN_TUNNEL|vtep1` with `src_ip` set to the loopback) and `VXLAN_EVPN_NVO|nvo1`;
- `BGP_GLOBALS_AF|default|l2vpn_evpn` with `advertise-all-vni: "true"`;
- `l2vpn_evpn` activated on the sessions.

```yaml
VXLAN_TUNNEL:       {vtep1: {src_ip: 10.0.0.11}}
VXLAN_EVPN_NVO:     {nvo1: {source_vtep: vtep1}}
VXLAN_TUNNEL_MAP:   {"vtep1|map_10100_Vlan100": {vlan: Vlan100, vni: "10100"}}
BGP_GLOBALS_AF:
  "default|l2vpn_evpn": {advertise-all-vni: "true"}
BGP_NEIGHBOR_AF:
  "default|Ethernet120|l2vpn_evpn": {admin_status: "true"}
```

### Type-3 routes: stretching VNIs

Every VTEP originates a type-3 (IMET) route for each VNI it maps. A VLAN is stretched between two
switches only when **each** has learned the other's type-3 route for the VNI **and** the remote
VTEP address is reachable in the underlay. The Routing page lists the remote VTEPs per VNI, and
`show vxlan remotevtep` shows them on the switch.

Remove the EVPN address family, unplug the underlay, or forget to redistribute the loopback, and
the VNI stops stretching. A trace then fails with "ARP failed", as it would on a real fabric.

### Type-5 routes: tenant VRFs (symmetric IRB)

A tenant VRF with an L3VNI (`VRF|Vrf-a {vni: "50001"}`), a BGP instance
(`BGP_GLOBALS|Vrf-a`) and `BGP_GLOBALS_AF|Vrf-a|l2vpn_evpn {advertise-ipv4-unicast: "true"}`
advertises its connected, static and BGP routes as type-5 routes, except those it learned as type-5. VRFs that share the L3VNI on other
VTEPs install them with next hop `VXLAN <switch> (VTEP <ip>)`.

A packet routed to such a next hop is encapsulated to the remote VTEP, decapsulated into the VRF
with the same L3VNI there, and routed again. This is how
[`evpn-irb-vrf`](examples.md#evpn-irb-vrf) sends one leaf's tenant traffic to a firewall on the
other leaf, through a type-5 default route.

## Route leaking between VRFs

`import_vrf` copies the BGP routes of other VRFs on the same switch into a VRF, like FRR's `import vrf`:

```yaml
BGP_GLOBALS_AF:
  "Vrf-a|ipv4_unicast": {import_vrf: [Vrf-shared], import_vrf_route_map: FROM-SHARED}   # the map is optional
  "Vrf-shared|ipv4_unicast": {import_vrf: [Vrf-a]}
ROUTE_REDISTRIBUTE:
  "Vrf-a|connected|bgp|ipv4": {}
  "Vrf-shared|connected|bgp|ipv4": {}
```

- Both VRFs need a BGP instance, and only routes in the source VRF's **BGP** table are copied: redistribute
  its connected and static routes. Routes learned from neighbours or as type-5 are included.
- Traffic needs a route each way, so hosts talk only when both VRFs import from each other.
- A leaked route has next hop `VRF <source>`: the packet is forwarded with the source VRF's route.
- In the route map, `match_src_vrf` is the VRF the route comes from.
- A leaked route is advertised to neighbours and as type-5, but never leaked again to a third VRF.

## Attached hosts

`ATTACHED_HOST|<interface>|ipv4` adds a /32 route for every host behind that VLAN or routed interface. With
`ROUTE_REDISTRIBUTE|<vrf>|attached-host|bgp|ipv4` they go into BGP and type-5 routes, so other switches send
traffic straight to the leaf where the host is, even when several leaves have the same anycast subnet.
Hosts reached over EVPN are left to their own leaf. Route maps match them with `match_protocol: attached-host`.

## Routing policy

Route maps (`fabricsim/policy.py`) decide which routes are exchanged and change their attributes.

```yaml
PREFIX_SET:    {TENANTS: {mode: IPv4}}
PREFIX:        {"TENANTS|10.0.0.0/8|16..24": {}}          # or exact; or <set>|<sequence>|<prefix>|<range>
COMMUNITY_SET: {EDGE: {community_member: ["65000:1"], match_action: ANY}}
ROUTE_MAP_SET: {FROM-SPINE: {}}
ROUTE_MAP:
  "FROM-SPINE|10": {route_operation: deny, match_community: EDGE}
  "FROM-SPINE|20": {route_operation: permit, match_prefix_set: TENANTS, set_local_pref: "200"}
BGP_NEIGHBOR_AF:
  "default|Ethernet120|ipv4_unicast": {route_map_in: [FROM-SPINE]}
```

- **Where they apply:** `route_map_in` and `route_map_out` on a neighbour's address family (IPv4 unicast
  and EVPN), `route_map` on `ROUTE_REDISTRIBUTE`, `import_vrf_route_map`, and `advertise-ipv4-unicast-route-map` on a VRF's
  `l2vpn_evpn` for type-5 routes.
- **Order:** statements run by sequence number. The first one whose conditions all match decides. A
  route that matches none is **denied**, as in FRR.
- **Conditions:** `match_prefix_set`, `match_community`, `match_as_path` (regular expressions, `_` as in
  FRR), `match_protocol`, `match_src_vrf`, `match_local_pref`, `match_med`.
- **Actions:** `set_local_pref`, `set_med` (`50`, `+5`, `-5`), `set_asn` with `set_repeat_asn` (prepend),
  `set_community_inline` / `set_community_ref` with `set_community_option` (`ADD`, `REPLACE`, `REMOVE`),
  and `set_community_delete`.
- The `no-export` and `no-advertise` communities are honoured.

Regular expressions are limited (128 characters, 3 quantifiers, no repeated groups), because they run on
every query. A prepend repeats at most 10 times.

Any other field is refused. Filtered routes are listed on the Routing page and under `filtered` in
`GET /sim/devices/<name>/routing`, and a trace that finds no route names the policy:

```
leaf1: no route to 10.50.2.10 in VRF Vrf1 (routing table: connected, static, BGP); 10.50.2.0/24 was filtered on leaf2 (advertise type-5: route-map T5 deny 10)
```

The same policy can be written as [OpenConfig](openconfig.md#routing-policy).

## ECMP

When a route has several usable next hops (BGP multipath, a static route with several
`nexthop`s, an SRX static route with several `next-hop`s), each flow is hashed onto one of them.
The hash (CRC32) covers source, destination, protocol and port.

- **Spreading:** different flows take different paths, and the same flow always takes the same
  one.
- **Failover:** a next hop that no longer resolves (link down, port shut, neighbour gone) drops
  out of the set, so traffic moves to the remaining paths.
- **In traces:** the hop lists the whole ECMP set and the chosen next hop
  (`"ecmp": [...], "chosen": "..."`), shown as chips in the UI.

## Generated fabrics

`fabric-sim generate --bgp-evpn` builds a standard EVPN Clos: eBGP unnumbered on every leaf-spine
link (spines AS 65000, leaf N AS 65100+N), loopbacks redistributed, `l2vpn_evpn` everywhere, and
a VTEP per leaf. See [Pod generator](generator.md#--bgp-evpn).

## Simplifications

- Best path stops after MED: no weight, origin, IGP metric or router-ID steps. Equal paths are ECMP.
- Policies can't set the next hop.
- Next hop is always next-hop-self.
- No timers, BFD or graceful restart: state is computed, not negotiated over time.
- EVPN type-2 (MAC/IP) routes are not modelled; type-3 decides L2 reachability.
- The SRX does not run BGP: use static routes on it.
