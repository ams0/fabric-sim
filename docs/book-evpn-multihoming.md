# 7. EVPN multihoming

## The problem

[MCLAG](book-mclag.md) connects a server to two switches, at a price: a peer link that uses expensive ports,
a limit of two switches, and a protocol that differs per vendor. Fabrics that already run EVPN can do without all of that.

> This chapter uses the words VTEP and EVPN. If they are new, read [chapter 11](book-vxlan-evpn.md) first and come
> back.

## How it works

EVPN multihoming, also called **ESI-LAG**, gives the *server's connection* a name instead of pairing the
switches. The name is the **Ethernet Segment Identifier** (ESI), 10 bytes long. Every switch with a cable to that server puts the same
ESI on its PortChannel.

Two things follow:

- **Towards the server:** the switches use the same LACP system MAC for that PortChannel, so the server's bond sees
  one partner and bundles all links. There can be more than two switches.
- **Towards the fabric:** the switches announce the ESI in BGP. The others learn that the server is reachable through any of
  them, and spread traffic over all of them.

On real switches three EVPN mechanisms keep this safe:

| Mechanism | Prevents |
|---|---|
| **Designated forwarder** election | a broadcast being delivered twice, once by each switch |
| **Split horizon** | a server's own broadcast coming back over its other link |
| **Mass withdrawal** | slow failover: one message withdraws every address behind a failed segment |

### In the simulator

fabric-sim models the result, not the messages. Switches whose PortChannels have the same ESI *and* the same system MAC
form one LACP system. A switch reaches a multihomed server over its own cable when it has one. There is no designated
forwarder or split horizon, because the simulator has no broadcasts to duplicate.

## Configuration

Identical on every switch the server is cabled to:

```yaml
PORTCHANNEL:
  PortChannel1: {admin_status: up, system_mac: "f2:00:00:00:00:01"}
PORTCHANNEL_MEMBER:
  "PortChannel1|Ethernet0": {}
EVPN_ETHERNET_SEGMENT:
  PortChannel1: {ifname: PortChannel1, esi: "00f20000f20000000001", esi_type: TYPE_0_OPERATOR_CONFIGURED}
```

You choose a type 0 ESI yourself. Types 1 and 3 can be derived (`esi: AUTO`) from the system MAC and the PortChannel
number, which then have to match on every switch.

## Lab: one server, three leaves

Three leaves, because MCLAG couldn't do this:

```yaml
# lab.yaml
name: multihoming-lab
defaults:
  sonic:
    config_db:
      VLAN: {Vlan100: {vlanid: "100"}}
      PORTCHANNEL: {PortChannel1: {admin_status: up, system_mac: "f2:00:00:00:00:01"}}
      PORTCHANNEL_MEMBER: {"PortChannel1|Ethernet0": {}}
      EVPN_ETHERNET_SEGMENT:
        PortChannel1: {ifname: PortChannel1, esi: "00f20000f20000000001", esi_type: TYPE_0_OPERATOR_CONFIGURED}
      VLAN_MEMBER:
        "Vlan100|PortChannel1": {tagging_mode: untagged}
        "Vlan100|Ethernet4": {tagging_mode: untagged}
devices:
  - {name: leaf1, type: sonic, port: 9001, ssh_port: 2201}
  - {name: leaf2, type: sonic, port: 9002, ssh_port: 2202}
  - {name: leaf3, type: sonic, port: 9003, ssh_port: 2203}
  - name: gpu01
    type: gpu_node
    port: 9201
    ssh_port: 2221
    nics: [eth0, eth1, eth2]
    bonds: [{name: bond0, mode: 802.3ad, members: [eth0, eth1, eth2], address: 10.1.0.11/24}]
  - {name: gpu02, type: gpu_node, port: 9202, ssh_port: 2222, nics: [{name: eth0, address: 10.1.0.12/24}]}
  - {name: gpu03, type: gpu_node, port: 9203, ssh_port: 2223, nics: [{name: eth0, address: 10.1.0.13/24}]}
links:
  - [gpu01:eth0, leaf1:Ethernet0]
  - [gpu01:eth1, leaf2:Ethernet0]
  - [gpu01:eth2, leaf3:Ethernet0]
  - [gpu02:eth0, leaf2:Ethernet4]
  - [gpu03:eth0, leaf3:Ethernet4]
```

```sh
fabric-sim serve lab.yaml
```

There is no cable between the leaves. The bond still bundles all three links:

```bash
curl -s "$S/devices/gpu01/agent/v1/bonds/bond0" | jq -c '.member_state'
```

```output
{"eth0":"bundled","eth1":"bundled","eth2":"bundled"}
```

gpu02 is on leaf2 and gpu03 on leaf3. Each is served by its own leaf's cable to gpu01:

```bash
for n in gpu02 gpu03; do
  curl -s "$S/sim/reachability" -H "$J" -d "{\"source\": \"$n\", \"destination\": \"10.1.0.11\"}" |
    jq -r '"\(.source): " + (.path[0].hops | map("\(.switch) \(.in) -> \(.out)") | join(", "))'
done
```

```output
gpu02:eth0 (10.1.0.12/24): leaf2 Ethernet4 -> Ethernet0
gpu03:eth0 (10.1.0.13/24): leaf3 Ethernet4 -> Ethernet0
```

## Breaking it

**One leaf has the wrong ESI.** A typo in one digit on leaf3:

```bash
db leaf3 '.EVPN_ETHERNET_SEGMENT.PortChannel1.esi = "00f20000f20000000002"'
curl -s "$S/devices/gpu01/agent/v1/bonds/bond0" | jq -c '.member_state'
verdict gpu03 10.1.0.11
```

```output
{"eth0":"bundled","eth1":"bundled","eth2":"standby"}
gpu03 to 10.1.0.11 => BLOCKED: gpu03:eth0: 10.1.0.11 not reachable at L2 (ARP failed)
```

leaf3 is now a different LACP system and its link is in standby. gpu01 looks healthy, with two links bundled, yet it is
unreachable from leaf3. Restore it:

```bash
db leaf3 '.EVPN_ETHERNET_SEGMENT.PortChannel1.esi = "00f20000f20000000001"'
```

**A leaf loses its cable.**

```bash
cable down gpu01:eth1
verdict gpu03 10.1.0.11
verdict gpu02 10.1.0.11
```

```output
gpu01:eth1 -- leaf2:Ethernet0: down
gpu03 to 10.1.0.11 => reachable
gpu02 to 10.1.0.11 => BLOCKED: gpu02:eth0: 10.1.0.11 not reachable at L2 (ARP failed)
```

gpu03 is fine. gpu02 is cut off: leaf2 has lost its own link, and in this lab there is no other way from leaf2 to gpu01.
MCLAG would have used the peer link. EVPN multihoming relies on the **fabric** for this, through a stretched VLAN
([chapter 11](book-vxlan-evpn.md)) or a host route ([chapter 14](book-attached-hosts.md)). Without a peer link, a working
overlay is not optional.

## MCLAG or multihoming?

| | MCLAG | EVPN multihoming |
|---|---|---|
| Switches per server | 2 | 2 or more |
| Peer link | required | none |
| Needs EVPN in the fabric | no | yes |
| Standard | vendor specific | RFC 7432, across vendors |
| Traffic after a link failure | crosses the peer link | crosses the fabric |

A PortChannel uses one or the other, and the simulator refuses a configuration with both.

## What to remember

- Same ESI and same system MAC on every switch, or that link goes to standby.
- There is no peer link, so failover depends on the overlay.
- The simulator models the outcome, without designated forwarder election or split horizon.

Reference: [EVPN multihoming](lag-mclag.md#evpn-multihoming), [Limitations](limitations.md#control-plane).
