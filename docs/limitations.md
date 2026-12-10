# Limitations

fabric-sim models what a GPUaaS control plane needs to get right: configuration, validation,
and the reachability that results from it. It is not a packet-level emulator. These are the
known gaps.

## Data plane

- **No real packets.** Reachability is computed from configuration; nothing is forwarded, so
  you cannot run iperf or real RDMA through it.
- **No MAC learning, flooding or ARP tables.** L2 reachability is "same domain and same
  subnet". There is no spanning tree, so a looped L2 topology is not detected.
- **IPv4 only.** IPv6 addresses are accepted in configuration but not forwarded.
- **No congestion model.** RoCE checks verify the lossless *configuration* (PFC, buffers, ECN,
  MTU), not queue behaviour, PFC storms or DCQCN rates.
- **Switches without BGP use an idealised model:** VLANs mapped to the same VNI form one
  domain, and the default VRF is one global routing table. Add `BGP_GLOBALS` for per-switch
  routing.

## Control plane

- **BGP:** best path is the shortest AS path only. There are no local-preference, MED,
  communities, route maps or prefix lists, and the next hop is always next-hop-self. There are no
  timers, BFD or graceful restart.
- **EVPN:** type-3 and type-5 routes only. There are no type-2 (MAC/IP) routes, no ESI
  multihoming (use MCLAG), and no ARP suppression.
- **SRX:** no BGP or OSPF (static routes only), no chassis clustering or reth interfaces, no
  aggregated Ethernet (`ae`), no IPsec, and no screens or IDP. Policies match zones, addresses
  and applications; no users, schedulers or global policies. Logical and tenant systems: every
  user can configure every system (login classes don't scope users to one), there are no
  interconnect logical systems (only `lt-0/0/0` peer units link systems), and security profiles
  only enforce the policy, zone and NAT-rule maximums.
- **SONiC:** no SAG / VRRP configuration objects. An anycast gateway is modelled by giving
  the same SVI address on several switches.

## APIs

- **NETCONF:** no Junos XML configuration (`<configuration>`); use set, text or JSON.
- **gNMI:** insecure gRPC only (no TLS).
- **SONiC OpenConfig:** read-only; configuration goes through the `sonic-*` models.
- **Redfish:** the subset GPUaaS provisioning uses (power, boot override, virtual media,
  inventory, sessions); no firmware update, event service or telemetry.
- **SSH:** password authentication only.

## Operations

- **State lives in memory.** Use `GET /sim/state` and `PUT /sim/state` to persist it yourself.
- **No authentication on the control API** (`/sim`). Don't expose it on an untrusted network.
- **Single process.** Very large topologies (thousands of devices) work, but all-pairs matrices
  grow quadratically. Restrict them with `?devices=`.

## Roadmap ideas

- Junos XML configuration over NETCONF, and TLS for gNMI
- BGP on the SRX (tenant VRF peering), route maps and communities, BFD
- InfiniBand (UFM API) for IB backend fabrics, and congestion and PFC-storm simulation
- A persistent state file, and a configuration diff view in the UI
- Editing switch VLANs and SRX policies directly from the UI
