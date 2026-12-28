# 6. MCLAG

## The problem

A bond protects a server from a broken cable, but both cables end in the same switch. When that switch is
rebooted for an upgrade, every server under it goes dark. Servers should connect to **two** switches.

The catch is in LACP. A bond only bundles links that lead to the *same* partner system. Two switches are two systems, so
the bond uses one and leaves the other in `standby`.

## How it works

**MCLAG** (multi-chassis link aggregation) makes two switches pretend to be one towards the server. The pair:

- shares a **domain** and exchanges state over a session between two addresses;
- has a **peer link** between the switches, for traffic that arrives at one and must leave through the other;
- presents the **same LACP system ID** on PortChannels that both have, matched by name.

The server sees one partner on all its links and bundles them. It needs no special configuration.

```
          sw1 ===== peer link ===== sw2
            \                       /
             \____ bond0 (LACP) ___/
                     gpu01
```

The peer link matters most when something fails. A device connected to only one switch, or one that has lost a link,
is reached across it. A VLAN that isn't allowed on the peer link works until the first failure.

## Configuration

On sw1. On sw2, swap `source_ip` and `peer_ip`:

```yaml
MCLAG_DOMAIN:
  "1": {source_ip: 10.254.0.1, peer_ip: 10.254.0.2, peer_link: PortChannel99}
MCLAG_INTERFACE:
  "1|PortChannel1": {if_type: PortChannel}
VLAN_MEMBER:
  "Vlan100|PortChannel1":  {tagging_mode: untagged}
  "Vlan100|PortChannel99": {tagging_mode: tagged}
```

## Lab: losing half of everything

```sh
fabric-sim serve mclag-two-tier-fw
```

Six servers each have a bond with one leg on sw1 and one on sw2.

```console
admin@sw1:~$ show mclag brief
Domain ID            : 1
Role                 : active
Session Status       : up
Peer Link Status     : up
Source Address       : 10.254.0.1
Peer Address         : 10.254.0.2
Peer Link            : PortChannel99
Peer Switch          : sw2
Number of MLAG Interfaces: 6
  PortChannel1     local:up
  PortChannel2     local:up
  PortChannel3     local:up
  PortChannel4     local:up
  PortChannel5     local:up
  PortChannel6     local:up
```

```bash
curl -s "$S/devices/gpu01/agent/v1/bonds/bond0" | jq -c '.member_state'
```

```output
{"eth0":"bundled","eth1":"bundled"}
```

Both legs are bundled. Cut gpu01's leg to sw1:

```bash
cable down gpu01:eth0
verdict gpu01 gpu02
verdict gpu01 203.0.113.10
```

```output
gpu01:eth0 -- sw1:Ethernet0: down
gpu01 to gpu02 => reachable
gpu01 to 203.0.113.10 => reachable
```

Nothing broke, but the path changed. gpu01's gateway is fw1, which is connected to sw1 only, so its packets now enter at sw2
and cross the peer link (Ethernet124). The full trace lists the ports:

```bash
curl -s "$S/sim/reachability" -H "$J" -d '{"source": "gpu01", "destination": "203.0.113.10"}' |
  jq -r '.path[0].hops[] | "\(.switch) in \(.in) out \(.out)"'
cable up gpu01:eth0
```

```output
sw2 in Ethernet0 out Ethernet124
sw1 in Ethernet124 out Ethernet120
gpu01:eth0 -- sw1:Ethernet0: up
```

## Breaking it

**A VLAN missing on the peer link.** Remove tenant A's VLAN from it on sw1. Nothing seems to happen, until a leg fails:

```bash
db sw1 'del(.VLAN_MEMBER["Vlan100|PortChannel99"])'
verdict gpu01 203.0.113.10
cable down gpu01:eth0
verdict gpu01 203.0.113.10
cable up gpu01:eth0
db sw1 '.VLAN_MEMBER["Vlan100|PortChannel99"] = {tagging_mode: "tagged"}'
```

```output
gpu01 to 203.0.113.10 => reachable
gpu01:eth0 -- sw1:Ethernet0: down
gpu01 to 203.0.113.10 => BLOCKED: gpu01:bond0: 10.100.0.1 not reachable at L2 (ARP failed)
gpu01:eth0 -- sw1:Ethernet0: up
```

This is why redundancy has to be tested by failing it, as [chapter 22](book-failure-testing.md) does systematically.

**The pair disagrees.** Point sw2 at the wrong peer address:

```bash
db sw2 '.MCLAG_DOMAIN["1"].peer_ip = "10.254.0.99"'
curl -s "$S/devices/gpu01/agent/v1/bonds/bond0" | jq -c '.member_state'
```

```output
{"eth0":"bundled","eth1":"standby"}
```

```console
admin@sw1:~$ show mclag brief
Domain ID            : 1
Role                 : standby
Session Status       : down
Peer Link Status     : down
Source Address       : 10.254.0.1
Peer Address         : 10.254.0.2
Peer Link            : PortChannel99
Peer Switch          : -
Number of MLAG Interfaces: 6
  PortChannel1     local:up
  PortChannel2     local:up
  PortChannel3     local:up
  PortChannel4     local:up
  PortChannel5     local:up
  PortChannel6     local:up
Reason               : no switch with MCLAG domain 1 and source_ip 10.254.0.2
```

Without a working domain the switches are two LACP systems again, and one leg of every bond in the rack goes to standby.

## Limits

MCLAG works for exactly **two** switches, needs ports and cables for the peer link, and is configured differently
by each vendor. [EVPN multihoming](book-evpn-multihoming.md) solves the same problem with standard BGP
and no peer link.

## What to remember

- MCLAG makes two switches look like one LACP partner.
- Every VLAN on an MCLAG PortChannel must also be on the peer link.
- `standby` on one leg of a dual-homed bond means the pair doesn't agree.

Reference: [MCLAG](lag-mclag.md#mclag).
