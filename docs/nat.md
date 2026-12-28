# NAT

The SRX supports **source NAT**, **destination NAT**, **static NAT** and **proxy-ARP**. All of
them are checked by commit check, shown by `show security nat ...` and the NAT RPCs, and applied
by the fabric engine with stateful reverse translation.

## Order of operations

As on Junos, for a packet arriving at the firewall:

1. **Static NAT** (destination side), then **destination NAT**.
2. **Route lookup** on the translated destination.
3. **Security policy**: it sees the *translated* destination and the *original* source.
4. **Reverse static NAT** or **source NAT**.

The firewall records a session. The reply is matched against it, translated back, and allowed
statefully. Flows without NAT get a session too. A reply that arrives at a firewall without the session is
dropped (`no session for the reply`).

## Source NAT

```
set security nat source rule-set outbound from zone tenant-a
set security nat source rule-set outbound to zone untrust
set security nat source rule-set outbound rule snat match source-address 10.100.0.0/24
set security nat source rule-set outbound rule snat then source-nat interface
```

| `then source-nat` | |
|---|---|
| `interface` | translate to the egress interface's address |
| `pool <name>` | translate to an address from `set security nat source pool <name> address <a>[ to <b>]` |
| `off` | explicitly don't translate (an exception before a broader rule) |

Rule-sets match `from zone|interface` and `to zone`. Rules match `source-address`,
`destination-address` and `destination-port`. Rules are evaluated in order.

## Destination NAT

```
set security nat destination pool gpu01-inference address 10.100.0.11/32 port 8443
set security nat destination rule-set inbound from zone untrust
set security nat destination rule-set inbound rule inference match destination-address 203.0.113.80/32
set security nat destination rule-set inbound rule inference match destination-port 443
set security nat destination rule-set inbound rule inference then destination-nat pool gpu01-inference
set security nat proxy-arp interface xe-0/0/1.0 address 203.0.113.80/32
```

The security policy that admits the traffic matches the **translated** destination (here,
`gpu01` on port 8443).

## Static NAT

```
set security nat static rule-set one-to-one from zone untrust
set security nat static rule-set one-to-one rule s1 match destination-address 203.0.113.60/32
set security nat static rule-set one-to-one rule s1 then static-nat prefix 10.200.0.11/32
set security nat proxy-arp interface xe-0/0/1.0 address 203.0.113.60/32
```

Static NAT works in both directions: inbound to `203.0.113.60` reaches `10.200.0.11`, and traffic
from `10.200.0.11` leaves with source `203.0.113.60`. The match and the prefix must have the
same length.

## Proxy-ARP

A translated address that doesn't belong to a firewall interface needs `security nat proxy-arp`
on the interface facing the senders, or nothing answers ARP for it. Without it a trace fails at
L2, and the reason says the address is a NAT address without a proxy-ARP entry.

## Seeing it

- **Traces** list every translation:
  `{"fw", "orig_src", "orig_dst", "orig_port", "nat_src", "nat_dst", "nat_port", "types"}`.
  `delivered` shows what actually reached the destination, and the return path shows the reverse
  translation.
- **UI:** the trace panel has an "Address translation" list.
- **Junos:** `show security nat source rule all` (and `destination`, `static`) in the CLI, and
  `retrieve-source-nat-rule-information` (and the destination and static variants) over REST
  and NETCONF.

## Example

[`vlans-l2`](examples.md#vlans-l2) has source NAT on both firewalls and a destination-NAT
published service. [`l3-ecmp-firewalls`](examples.md#l3-ecmp-firewalls) shows why source NAT
matters when flows are spread over two independent stateful firewalls: it keeps replies on the
firewall that holds the session.
