# 5. Link aggregation and LACP

## The problem

One cable is one failure away from an outage, and one cable's worth of bandwidth. Adding a second cable
between the same two devices sounds like the fix, but to Ethernet it is a loop. **Link aggregation** makes
several cables behave as one: more bandwidth, and no outage when one of them fails.

The same thing has many names. SONiC says **PortChannel**, Linux says **bond**, the standard says **LAG**.

## How it works

Both ends must agree on which cables belong together. **LACP** is how they agree. Each end sends its
*system ID* and a key on every member link. Links that see the same partner system and key are *bundled*
and carry traffic. The others are held back.

That check catches cabling mistakes. If one of the cables goes to the wrong switch, LACP sees a different partner and
keeps that link out of the bundle, instead of silently losing half the traffic.

Each flow stays on one member link, chosen by a hash, so packets of one connection don't overtake each other. A single
connection is therefore never faster than one cable.

### Bond modes on the server

| Mode | Needs switch support | Behaviour |
|---|---|---|
| `802.3ad` | yes, LACP | all links carry traffic |
| `active-backup` | no | one link carries traffic, the others wait |
| `balance-xor` | a static PortChannel | all links, without any check of the partner |

fabric-sim works out what LACP would negotiate, and gives each member a state:

| State | Meaning |
|---|---|
| `bundled` | partner found and agreed, carrying traffic |
| `standby` | the partner is a different system from the active one |
| `suspended` | LACP is configured here, but the far end doesn't speak it |
| `active` / `backup` | members of an `active-backup` bond |
| `down` | no link |

## Configuration

```yaml
PORTCHANNEL:
  PortChannel1: {admin_status: up, min_links: "1"}
PORTCHANNEL_MEMBER:
  "PortChannel1|Ethernet0": {}
  "PortChannel1|Ethernet4": {}
VLAN_MEMBER:
  "Vlan100|PortChannel1": {tagging_mode: untagged}
```

VLANs, addresses and ACLs go on the PortChannel, never on its members.

`min_links` is the number of working members below which the whole PortChannel goes down. That is useful when another
path exists and half the bandwidth would be worse than using it.

## Lab: a bonded server

```yaml
# lab.yaml
name: lag-lab
devices:
  - name: sw1
    type: sonic
    port: 9001
    ssh_port: 2201
    config_db:
      VLAN: {Vlan100: {vlanid: "100"}}
      PORTCHANNEL: {PortChannel1: {admin_status: up, min_links: "1"}}
      PORTCHANNEL_MEMBER: {"PortChannel1|Ethernet0": {}, "PortChannel1|Ethernet4": {}}
      VLAN_MEMBER:
        "Vlan100|PortChannel1": {tagging_mode: untagged}
        "Vlan100|Ethernet8": {tagging_mode: untagged}
  - name: gpu01
    type: gpu_node
    port: 9201
    ssh_port: 2221
    nics: [eth0, eth1]
    bonds: [{name: bond0, mode: 802.3ad, members: [eth0, eth1], address: 10.1.0.11/24}]
  - name: gpu02
    type: gpu_node
    port: 9202
    ssh_port: 2222
    nics: [{name: eth0, address: 10.1.0.12/24}]
links:
  - [gpu01:eth0, sw1:Ethernet0]
  - [gpu01:eth1, sw1:Ethernet4]
  - [gpu02:eth0, sw1:Ethernet8]
```

```sh
fabric-sim serve lab.yaml
```

Look at the bundle from both ends:

```console
admin@sw1:~$ show interfaces portchannel
Flags: A - active, I - inactive, Up - up, Dw - Down, N/A - not available,
       S - selected, D - deselected, * - not synced
No.   Team Dev      Protocol     Ports
----  ------------  -----------  -------------------------
0001  PortChannel1  LACP(A)(Up)  Ethernet0(S) Ethernet4(S)
ubuntu@gpu01:~$ cat /proc/net/bonding/bond0
Ethernet Channel Bonding Driver: v6.8.0

Bonding Mode: IEEE 802.3ad Dynamic link aggregation
MII Status: up
LACP rate: fast

Slave Interface: eth0
MII Status: up
Permanent HW addr: 02:ad:5e:28:44:49
Aggregator state: bundled

Slave Interface: eth1
MII Status: up
Permanent HW addr: 02:52:41:87:6a:76
Aggregator state: bundled
```

Now pull a cable:

```bash
cable down gpu01:eth0
verdict gpu02 10.1.0.11
```

```output
gpu01:eth0 -- sw1:Ethernet0: down
gpu02 to 10.1.0.11 => reachable
```

```console
admin@sw1:~$ show interfaces portchannel
Flags: A - active, I - inactive, Up - up, Dw - Down, N/A - not available,
       S - selected, D - deselected, * - not synced
No.   Team Dev      Protocol     Ports
----  ------------  -----------  -------------------------
0001  PortChannel1  LACP(A)(Up)  Ethernet0(D) Ethernet4(S)
```

Nothing broke. The bond lost half its bandwidth and nothing else.

## Breaking it

**Too few links.** Require two, with one cable still out, and the whole PortChannel goes down:

```bash
db sw1 '.PORTCHANNEL.PortChannel1.min_links = "2"'
verdict gpu02 10.1.0.11
db sw1 '.PORTCHANNEL.PortChannel1.min_links = "1"'
cable up gpu01:eth0
```

```output
gpu02 to 10.1.0.11 => BLOCKED: gpu02:eth0: 10.1.0.11 not reachable at L2 (ARP failed)
gpu01:eth0 -- sw1:Ethernet0: up
```

**One side only.** Remove the PortChannel's configuration on the switch and leave the server bonding:

```bash
db sw1 'del(.PORTCHANNEL, .PORTCHANNEL_MEMBER, .VLAN_MEMBER["Vlan100|PortChannel1"])
      | .VLAN_MEMBER["Vlan100|Ethernet0"] = {tagging_mode: "untagged"}
      | .VLAN_MEMBER["Vlan100|Ethernet4"] = {tagging_mode: "untagged"}'
verdict gpu02 10.1.0.11
curl -s "$S/devices/gpu01/agent/v1/bonds/bond0" | jq -c '.member_state'
```

```output
gpu02 to 10.1.0.11 => BLOCKED: gpu02:eth0: 10.1.0.11 not reachable at L2 (ARP failed)
{"eth0":"suspended","eth1":"suspended"}
```

The server sends LACP and hears nothing back, so it suspends both links. Every cable shows a green light and the
server is unreachable. The mirror image is just as common: a freshly reinstalled server without its bond, on switch ports
that still expect LACP.

## What to remember

- A LAG joins cables between the *same two* devices. Two switches need [MCLAG](book-mclag.md) or
  [EVPN multihoming](book-evpn-multihoming.md).
- LACP on one side only means no traffic at all.
- Links that are up can still be out of the bundle. Check the member state, not the link light.

Reference: [LAG and MCLAG](lag-mclag.md).
