# Glossary

| Term | Meaning | Chapter |
|---|---|---|
| **ACL** | access control list: stateless packet filter on a switch | [15](book-acls.md) |
| **Anycast gateway** | the same gateway address on several switches | [4](book-gateways.md) |
| **ARP** | how a machine finds the MAC address that belongs to an IP address in its subnet | [2](book-traces.md) |
| **AS, ASN** | autonomous system and its number: a network under one administration, in BGP | [8](book-bgp.md) |
| **Attached host** | a server directly behind a switch, announced as a /32 route | [14](book-attached-hosts.md) |
| **BGP** | the routing protocol between the switches | [8](book-bgp.md) |
| **BMC** | the small management computer inside a server | [20](book-bare-metal.md) |
| **Bond** | Linux's name for a link aggregation group | [5](book-lag.md) |
| **CONFIG_DB** | SONiC's configuration database | [1](book-labs.md) |
| **Community** | a label attached to a BGP route | [10](book-routing-policy.md) |
| **Commit** | the moment a Junos candidate configuration becomes active | [16](book-srx.md) |
| **Designated forwarder** | the one switch of an Ethernet segment that delivers broadcasts (not modelled) | [7](book-evpn-multihoming.md) |
| **DSCP** | a label in the IP header that says which class a packet belongs to | [19](book-roce.md) |
| **eBGP, iBGP** | BGP between different AS numbers, and within one | [8](book-bgp.md) |
| **ECMP** | equal-cost multipath: several best paths used at once | [9](book-ecmp.md) |
| **ECN** | marking packets to announce congestion before packets are lost | [19](book-roce.md) |
| **ESI** | Ethernet segment identifier: the name of a multihomed connection | [7](book-evpn-multihoming.md) |
| **EVPN** | BGP extension that distributes overlay networks and their routes | [11](book-vxlan-evpn.md) |
| **gNMI** | gRPC protocol for configuration and telemetry | [21](book-openconfig.md) |
| **Host route** | a route to one address, a /32 | [14](book-attached-hosts.md) |
| **IRB** | integrated routing and bridging: a leaf that both switches and routes | [12](book-tenant-vrfs.md) |
| **L2VNI, L3VNI** | the VNI of one subnet, and the VNI of a tenant's VRF | [12](book-tenant-vrfs.md) |
| **LACP** | the protocol with which two devices agree on a bundle of links | [5](book-lag.md) |
| **Leaf, spine** | the switches that servers connect to, and the ones that connect the leaves | [8](book-bgp.md) |
| **Local preference** | BGP attribute, higher wins: how to leave your network | [10](book-routing-policy.md) |
| **Logical system** | an independent firewall inside an SRX | [18](book-logical-systems.md) |
| **Loopback** | an address on no physical port | [4](book-gateways.md) |
| **MCLAG** | two switches acting as one LACP partner | [6](book-mclag.md) |
| **MED** | BGP attribute, lower wins: a hint about how to enter your network | [10](book-routing-policy.md) |
| **NAT** | replacing addresses on the way through a firewall | [17](book-nat.md) |
| **OpenConfig** | vendor-neutral configuration models | [21](book-openconfig.md) |
| **Overlay, underlay** | the tenant networks, and the routed network that carries them | [11](book-vxlan-evpn.md) |
| **Peer link** | the cable between the two switches of an MCLAG pair | [6](book-mclag.md) |
| **PFC** | priority flow control: pausing one traffic class instead of dropping | [19](book-roce.md) |
| **PortChannel** | SONiC's name for a link aggregation group | [5](book-lag.md) |
| **Proxy ARP** | answering ARP on behalf of another address | [17](book-nat.md) |
| **Rail** | the switch that connects the cards with the same number in every server | [19](book-roce.md) |
| **Redfish** | the standard API of a BMC | [20](book-bare-metal.md) |
| **RESTCONF** | HTTP protocol for configuration | [21](book-openconfig.md) |
| **RoCE** | RDMA over Ethernet | [19](book-roce.md) |
| **Route leaking** | copying routes from one VRF into another | [13](book-route-leaking.md) |
| **Route map** | an ordered list of rules that filter and change routes | [10](book-routing-policy.md) |
| **Session** | a connection that a stateful firewall remembers | [16](book-srx.md) |
| **SVI** | a switch's IP address in a VLAN | [4](book-gateways.md) |
| **Tagged, untagged** | with or without the VLAN number in the frame | [3](book-vlans.md) |
| **Type-3, type-5 route** | EVPN routes: "I take part in this VNI", and "I can route to this prefix" | [11](book-vxlan-evpn.md) |
| **Unnumbered** | a BGP session over an interface without configured addresses | [8](book-bgp.md) |
| **VLAN** | a separate layer-2 network on a switch | [3](book-vlans.md) |
| **VNI** | the network number inside a VXLAN packet | [11](book-vxlan-evpn.md) |
| **VRF** | a separate routing table inside a router | [12](book-tenant-vrfs.md) |
| **VTEP** | the address where a VXLAN tunnel ends | [11](book-vxlan-evpn.md) |
| **VXLAN** | Ethernet frames carried in UDP packets | [11](book-vxlan-evpn.md) |
| **Zone** | a group of firewall interfaces that are treated alike | [16](book-srx.md) |
