# The Fabric Handbook

This handbook explains the networking behind a multi-tenant GPU cloud, one feature at a time, and
lets you try each feature in the simulator. The other sections of this documentation are reference:
they tell you which field to set. The handbook tells you why the feature exists, what happens inside
the fabric when you turn it on, and what it looks like when it is wrong.

You need basic IP networking: what a subnet, a gateway and a route are. You don't need to have run a
data-center fabric before.

## How a chapter is built

Most chapters follow the same order:

1. **The problem** the feature solves.
2. **How it works** on real equipment, and how fabric-sim models it.
3. **Configuration** in CONFIG_DB (SONiC) or `set` commands (SRX).
4. **A lab** on a running simulator, with the output you should see.
5. **Breaking it**, because the failure is what you will meet in practice.
6. **What to remember**, with links to the reference pages.

The labs are real. The project's test suite runs every command in this handbook and compares the
result with the output printed here, so what you see on your screen should match the page.

## The chapters

**Foundations**

- [1. Setting up the labs](book-labs.md)
- [2. Reading a trace](book-traces.md)
- [3. VLANs and trunks](book-vlans.md)
- [4. Gateways: SVIs, routed ports and anycast](book-gateways.md)

**Redundant links**

- [5. Link aggregation and LACP](book-lag.md)
- [6. MCLAG](book-mclag.md)
- [7. EVPN multihoming](book-evpn-multihoming.md)

**Routing**

- [8. BGP in the underlay](book-bgp.md)
- [9. ECMP](book-ecmp.md)
- [10. Routing policy](book-routing-policy.md)

**Overlays and tenancy**

- [11. VXLAN and EVPN](book-vxlan-evpn.md)
- [12. Tenant VRFs and symmetric IRB](book-tenant-vrfs.md)
- [13. Route leaking between VRFs](book-route-leaking.md)
- [14. Attached hosts and host routes](book-attached-hosts.md)

**Security**

- [15. Switch ACLs](book-acls.md)
- [16. Firewall zones and policies](book-srx.md)
- [17. NAT](book-nat.md)
- [18. Logical and tenant systems](book-logical-systems.md)

**GPU clusters**

- [19. RoCE and lossless Ethernet](book-roce.md)
- [20. Bare-metal lifecycle](book-bare-metal.md)

**Operating the fabric**

- [21. Configuring with OpenConfig](book-openconfig.md)
- [22. Failure testing and automation](book-failure-testing.md)
- [Glossary](book-glossary.md)

## Three ways to read it

- **New to fabrics:** read it in order. Each chapter uses only what came before.
- **Building a GPU cloud control plane:** chapters 2, 3, 11, 12, 16, 20 and 22, then the
  [GPUaaS guide](gpuaas-guide.md).
- **Looking something up:** go to the chapter for the feature, or to the [glossary](book-glossary.md).

## What the simulator does not teach

fabric-sim computes the result of a configuration. It doesn't forward packets or run protocol timers, so
it can't show convergence time, congestion or packet loss. Each chapter says where the model is simpler
than a real switch, and [Limitations](limitations.md) has the full list.
