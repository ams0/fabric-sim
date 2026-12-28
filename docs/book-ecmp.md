# 9. ECMP

## The problem

A leaf-spine fabric has many paths of the same length between any two leaves. Using only one of them
would waste most of the cables you paid for.

## How it works

**ECMP** (equal-cost multipath) keeps every best path in the routing table and spreads traffic over them. The router doesn't
alternate packet by packet, because packets of one connection would then arrive out of order. It computes a **hash** over the
packet's addresses, protocol and ports, and the hash picks the path. The same connection always takes the same path.

This has consequences you will meet in practice:

- **Many flows spread well, few flows don't.** Two large flows can land on the same link while another is idle. GPU training
  traffic is made of few, very large flows, which is why AI fabrics pay so much attention to load balancing.
- **When a path disappears**, its flows are hashed onto the ones that are left.
- **The two directions are hashed separately**, so the reply may take another path. Switches don't care. Stateful firewalls do.

Equal paths come from BGP, or from a static route with several next hops.

## Lab: two firewalls sharing the load

```sh
fabric-sim serve l3-ecmp-firewalls
```

sw1 has two BGP sessions to sw2 and a default route with two next hops, fw1 and fw2:

```console
admin@sw1:~$ show ip route
Codes: K - kernel route, C - connected, S - static, B - BGP, > - selected, * - FIB
VRF default:

S>* 0.0.0.0/0 [1/0] via 10.0.1.1
                   * via 10.0.2.1
C>* 10.0.0.11/32 is directly connected, Loopback0
B>* 10.0.0.12/32 [20/0] via 10.0.12.1
                       * via 10.0.12.3
C>* 10.0.1.0/31 is directly connected, Ethernet112
B>* 10.0.1.2/31 [20/0] via 10.0.12.1
                      * via 10.0.12.3
C>* 10.0.2.0/31 is directly connected, Ethernet116
B>* 10.0.2.2/31 [20/0] via 10.0.12.1
                      * via 10.0.12.3
C>* 10.0.12.0/31 is directly connected, Ethernet124
C>* 10.0.12.2/31 is directly connected, Ethernet120
C>* 10.10.1.0/24 is directly connected, Vlan10
B>* 10.10.2.0/24 [20/0] via 10.0.12.1
                       * via 10.0.12.3
```

Send eight connections from gpu01 to the internet, each to a different port, and see which firewall each one takes:

```bash
for port in 1001 1002 1003 1004 1005 1006 1007 1008; do
  trace gpu01 203.0.113.10 tcp $port | grep -o "^fw[12]" | sort -u
done | sort | uniq -c | awk '{print $2 ": " $1 " connections"}'
```

```output
fw1: 4 connections
fw2: 4 connections
```

Run the same connection twice and it takes the same path twice. The trace shows the set and the choice:

```bash
trace gpu01 203.0.113.10 tcp 1001 | grep ECMP
```

```output
sw1: route 203.0.113.10 via static 0.0.0.0/0 next-hop 10.0.1.1 (VRF default) [ECMP 2 paths, flow hashed to 10.0.1.1]
```

## Failover

Unplug fw1 from sw1 and repeat:

```bash
cable down sw1:Ethernet112
for port in 1001 1002 1003 1004 1005 1006 1007 1008; do
  trace gpu01 203.0.113.10 tcp $port | grep -o "^fw[12]" | sort -u
done | sort | uniq -c | awk '{print $2 ": " $1 " connections"}'
cable up sw1:Ethernet112
```

```output
sw1:Ethernet112 -- fw1:xe-0/0/0: down
fw2: 8 connections
sw1:Ethernet112 -- fw1:xe-0/0/0: up
```

sw1's port to fw1 went down, so that next hop no longer resolves and leaves the set. The simulator shows the state after the failover.
Connections that were open through fw1 would break in reality, because fw2 doesn't know their sessions.

## Breaking it: ECMP and stateful firewalls

The two firewalls don't share sessions, so a reply must come back through the firewall its request went through. Source NAT makes
sure of that: each firewall replaces the source with *its own* address, so replies return to it.

Remove it on both, and open the same eight connections:

```bash
for f in fw1 fw2; do srx $f <<< 'delete security nat source'; done
for port in 1001 1002 1003 1004 1005 1006 1007 1008; do verdict gpu01 203.0.113.10 tcp $port; done
```

```output
commit complete
commit complete
gpu01 to 203.0.113.10 => reachable
gpu01 to 203.0.113.10 => reachable
gpu01 to 203.0.113.10 => reachable
gpu01 to 203.0.113.10 => BLOCKED: return path failed: fw1: no session for the reply 203.0.113.10 -> 10.10.1.11 (the request took another path)
gpu01 to 203.0.113.10 => BLOCKED: return path failed: fw1: no session for the reply 203.0.113.10 -> 10.10.1.11 (the request took another path)
gpu01 to 203.0.113.10 => BLOCKED: return path failed: fw1: no session for the reply 203.0.113.10 -> 10.10.1.11 (the request took another path)
gpu01 to 203.0.113.10 => BLOCKED: return path failed: fw1: no session for the reply 203.0.113.10 -> 10.10.1.11 (the request took another path)
gpu01 to 203.0.113.10 => reachable
```

The internet host sends all its replies to one gateway, fw1. Connections that left through fw1 work. Those that left through fw2 don't,
because fw1 has no session for the reply and drops it. On a real network this shows up as "some connections hang", depending on the
port number, and it can take days to find.

## Limits on the number of paths

BGP uses up to 64 equal paths by default. `max_ebgp_paths` in `BGP_GLOBALS_AF` changes that:

```bash
db sw1 '.BGP_GLOBALS_AF["default|ipv4_unicast"].max_ebgp_paths = "1"'
routes sw1 | grep "^10.10.2.0"
```

```output
10.10.2.0/24  bgp  10.0.12.1 (sw2)
```

## What to remember

- The hash decides per connection, not per packet.
- One test connection exercises one path. Vary the port to test them all.
- ECMP across stateful firewalls needs NAT, session synchronisation, or a design that keeps both directions together.

Reference: [ECMP](routing.md#ecmp).
