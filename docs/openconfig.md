# OpenConfig

SONiC switches accept configuration through four OpenConfig models, over
[RESTCONF](sonic.md#restconf) and [gNMI](sonic.md#gnmi). Each node is translated to CONFIG_DB, which
stays the only source of truth: what you write as OpenConfig shows up in the `sonic-*` models, the
CLI and the UI, and the other way round. Writes get the same validation, and are atomic.

| Root | Configures |
|---|---|
| `openconfig-interfaces:interfaces` | ports, PortChannels, VLANs, loopbacks, sub-interfaces, addresses, the management port |
| `openconfig-network-instance:network-instances` | VRFs, static routes, BGP, redistribution, route leaking, attached hosts, Ethernet segments |
| `openconfig-acl:acl` | IPv4 / IPv6 ACLs and their bindings |
| `openconfig-routing-policy:routing-policy` | prefix, community and AS-path sets, and policies (route maps) |

`openconfig-lldp`, `openconfig-lacp`, `openconfig-mclag`, `openconfig-system` and
`openconfig-platform` are read-only views.

**What isn't modelled is refused.** A leaf the simulator doesn't know gets an error that names it
(`... tpid is not modelled by the simulator, so it cannot be configured`), so an accepted write is
never silently ignored. A few leaves are stored and read back but have no effect; they are listed
[below](#stored-but-without-effect).

## Requests

```bash
R=http://127.0.0.1:9002/restconf/data; A="-u admin:YourPaSsWoRd"

# a VLAN with a gateway, and an access port
curl $A -X PATCH $R/openconfig-interfaces:interfaces -d '{"openconfig-interfaces:interfaces": {"interface": [
  {"name": "Vlan100", "config": {"name": "Vlan100"}, "openconfig-vlan:routed-vlan": {"openconfig-if-ip:ipv4": {
     "addresses": {"address": [{"ip": "10.9.0.1", "config": {"ip": "10.9.0.1", "prefix-length": 24}}]}}}},
  {"name": "Ethernet0", "openconfig-if-ethernet:ethernet": {"openconfig-vlan:switched-vlan": {
     "config": {"interface-mode": "ACCESS", "access-vlan": 100}}}}]}}'

# put it in a VRF
curl $A -X PATCH "$R/openconfig-network-instance:network-instances/network-instance=VrfA" -d '{
  "network-instance": [{"name": "VrfA", "interfaces": {"interface": [{"id": "Vlan100"}]}}]}'

curl $A $R/openconfig-interfaces:interfaces/interface=Ethernet0/ethernet/switched-vlan
```

```python
gc.set(update=[("/openconfig-interfaces:interfaces/interface[name=Ethernet0]/config", {"mtu": 9000})])
```

- **Update** (`PATCH`, gNMI `update`) merges, and adds to leaf-lists. **Replace** (`PUT`, gNMI
  `replace`) clears the target first. `POST` creates, and answers 409 if the entry exists.
- **Delete** resets a physical port to its defaults and removes anything else. In gNMI, deleting
  something that isn't there succeeds; in RESTCONF it is a 404.
- Module prefixes are optional on names below the root and on identities. A body may hold the
  node's content or wrap it in the node's own name.
- `GET` returns configuration together with operational state, such as counters or BGP sessions.

## Interfaces

| OpenConfig | CONFIG_DB |
|---|---|
| `config`: `mtu`, `description`, `enabled` | `PORT`, `PORTCHANNEL`, `VLAN`, `LOOPBACK_INTERFACE` |
| `ethernet/config`: `port-speed`, `port-fec`, `auto-negotiate`, `aggregate-id` | `PORT`, `PORTCHANNEL_MEMBER` |
| `switched-vlan/config` (ports and PortChannels) | `VLAN_MEMBER` |
| `aggregation/config`: `lag-type`, `min-links` | `PORTCHANNEL` |
| `subinterfaces/subinterface[index=0]` addresses | `INTERFACE`, `PORTCHANNEL_INTERFACE`, `LOOPBACK_INTERFACE` |
| `subinterface[index=N]` with `vlan/config/vlan-id` | `VLAN_SUB_INTERFACE\|Ethernet0.N` |
| `routed-vlan` addresses | `VLAN_INTERFACE` |
| `routed-vlan/ipv4/sag-ipv4/config/static-anycast-gateway` | `SAG\|Vlan100\|IPv4` |
| `ipv6/config/enabled` | `ipv6_use_link_local_only`, for BGP unnumbered |
| `interface[name=Management0]`: `config`, and addresses on subinterface 0 | `MGMT_PORT\|eth0`, `MGMT_INTERFACE\|eth0\|<address>` |

`access-vlan` and `native-vlan` are both the untagged VLAN; the port reads back as `TRUNK` once it
has tagged VLANs. The VLAN must exist.

`Management0` is out of band: it never joins the fabric, and its address replaces the topology's
`mgmt_ip` in what LLDP neighbours see. It is still simulated and not reachable.

## Network instances

`default`, or a VRF (`Vrf...`). Binding an interface to a VRF keeps its addresses.

- **Static routes:** `protocols/protocol[STATIC][static]`. A next-hop address is required.
- **BGP** (`protocols/protocol[BGP][bgp]`):
  - global `as`, `router-id`, `network-import-check`, maximum paths, networks, `advertise-all-vni`,
    and `route-advertise-list` for type-5 routes with an optional route map;
  - neighbours by address, port or sub-interface: `peer-as` or `peer-type`, `enabled`, `local-as` with
    `local-as-no-prepend` / `local-as-replace-as`, `ebgp-multihop`, `transport/config/local-address`, route-reflector
    client, and per address family `enabled`, `as-override`, `import-policy` and `export-policy`.
- **Redistribution:** `table-connections`, from `DIRECTLY_CONNECTED`, `STATIC` or `ATTACHED_HOST` to `BGP`, with an
  optional `import-policy`.
- **[Route leaking](routing.md#route-leaking-between-vrfs):** `import-network-instance/config` under the BGP
  `IPV4_UNICAST` address family, with `name` (the source VRFs) and `policy-name`.
- **[Attached hosts](routing.md#attached-hosts):** `protocols/protocol[ATTACHED_HOST][attached-host]`, with the
  interfaces to generate host routes for.
- **[Ethernet segments](lag-mclag.md#evpn-multihoming):** `evpn/ethernet-segments` in `default`: `esi`, `esi-type`,
  `interface` and the DF `preference`.
- **Anycast gateway MAC:** `global-sag/config/anycast-mac`.

## ACLs

`acl-sets/acl-set` becomes an `ACL_TABLE`, and each `acl-entry` an `ACL_RULE` named `RULE_<sequence-id>`
with priority `65535 - sequence-id`, so the lowest sequence is matched first. Entries match source and
destination prefix, protocol (`IP_TCP`, `IP_UDP`, `IP_ICMP` or a number) and destination port, single or
a range (`8000..8080`). Actions are `ACCEPT`, and `DROP`, `DISCARD` or `REJECT`, which all drop.

Bind sets under `interfaces/interface[id]` to ports, PortChannels, VLANs or sub-interfaces. A SONiC ACL
table has one stage, so the same set can't be bound both ingress and egress.

## Routing policy

See [Routing policy](routing.md#routing-policy) for how it is evaluated. Statement names must be
numbers: they become route map sequence numbers.

| OpenConfig | CONFIG_DB |
|---|---|
| `prefix-set` with `prefixes` or `extended-prefixes` | `PREFIX_SET`, `PREFIX` |
| `community-set`, `as-path-set` | `COMMUNITY_SET`, `AS_PATH_SET` |
| `policy-definition` / `statement` | `ROUTE_MAP_SET`, `ROUTE_MAP` |

## Stored but without effect

- **BGP:** `timers`, `enable-bfd`, `capability-extended-nexthop`, `as-notation`, `multihop-ttl` and
  `prefix-limit`.
- **Anycast gateway:** the MAC address. Reachability doesn't depend on it.
- **EVPN multihoming:** `evpn-mh` timers (`startup-delay`, `mac-holdtime`, `neigh-holdtime`) and the DF
  election `preference`.
- **Management0:** `enabled`, `mtu` and `description`.
