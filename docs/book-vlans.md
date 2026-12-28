# 3. VLANs and trunks

## The problem

Plug two servers into a switch and they can talk. In a cloud, those servers belong to different customers, so
they must not. A **VLAN** splits one switch into several that know nothing of each other. It is the oldest
isolation tool in networking, and everything later in this book is built on it.

## How it works

A VLAN is a number from 1 to 4094. Every port is a member of one or more VLANs, in one of two ways:

- **Untagged** (an *access* port): frames travel without a VLAN number, and the switch assigns them to the
  port's VLAN. Servers normally connect this way and never learn their VLAN's number. A port can be untagged
  in only one VLAN.
- **Tagged** (a *trunk*): each frame carries its VLAN number in an 802.1Q header, so one cable can serve many
  VLANs. Links between switches, and to firewalls, normally work this way.

A VLAN reaches from one switch to the next only if **both** ends of the link carry it.

fabric-sim computes *broadcast domains*: the set of interfaces a frame can reach. Two interfaces can talk directly
when they share a domain and a subnet. It doesn't learn MAC addresses or flood frames, and it has no spanning
tree, so it won't warn you about a loop.

## Configuration

```yaml
VLAN:
  Vlan100: {vlanid: "100"}
VLAN_MEMBER:
  "Vlan100|Ethernet0":   {tagging_mode: untagged}   # a server
  "Vlan100|Ethernet124": {tagging_mode: tagged}     # towards the next switch
```

## Lab: one VLAN across three switches

```sh
fabric-sim serve starter
```

The `default` topology is a blank pod: gpu01 and gpu02 are on leaf1, gpu03 and gpu04 on leaf2, and both leaves
connect to spine1. Nothing is configured. Give three servers an address in one subnet:

```bash
host gpu01 10.1.0.11/24
host gpu02 10.1.0.12/24
host gpu03 10.1.0.13/24
verdict gpu01 gpu02
```

```output
gpu01 to gpu02 => BLOCKED: gpu01:eth0: 10.1.0.12 not reachable at L2 (ARP failed)
```

Right addresses aren't enough: their ports are in no VLAN. Create VLAN 100 on leaf1, this time in the CLI:

```console
admin@leaf1:~$ config vlan add 100
admin@leaf1:~$ config vlan member add -u 100 Ethernet0
admin@leaf1:~$ config vlan member add -u 100 Ethernet4
admin@leaf1:~$ show vlan brief
VLAN ID  IP Address  Ports      Port Tagging
-------  ----------  ---------  ------------
100                  Ethernet0  untagged
                     Ethernet4  untagged
```

```bash
verdict gpu01 gpu02
verdict gpu01 gpu03
```

```output
gpu01 to gpu02 => reachable
gpu01 to gpu03 => BLOCKED: gpu01:eth0: 10.1.0.13 not reachable at L2 (ARP failed)
```

gpu03 is on leaf2, so the VLAN has to be carried there. Tag it on leaf1's uplink, and set up leaf2:

```bash
db leaf1 '.VLAN_MEMBER["Vlan100|Ethernet124"] = {tagging_mode: "tagged"}'
db leaf2 '.VLAN.Vlan100 = {vlanid: "100"}
        | .VLAN_MEMBER["Vlan100|Ethernet0"] = {tagging_mode: "untagged"}
        | .VLAN_MEMBER["Vlan100|Ethernet124"] = {tagging_mode: "tagged"}'
verdict gpu01 gpu03
```

```output
gpu01 to gpu03 => BLOCKED: gpu01:eth0: 10.1.0.13 not reachable at L2 (ARP failed)
```

Still blocked. This is the most common VLAN mistake: the switch in the *middle* must carry the VLAN too, even though
no server on it uses it.

```bash
db spine1 '.VLAN.Vlan100 = {vlanid: "100"}
         | .VLAN_MEMBER["Vlan100|Ethernet0"] = {tagging_mode: "tagged"}
         | .VLAN_MEMBER["Vlan100|Ethernet4"] = {tagging_mode: "tagged"}'
trace gpu01 10.1.0.13
```

```output
gpu03: L2 gpu01:eth0 -> gpu03:eth0
gpu03: delivered to gpu03:eth0
=> reachable
```

## Breaking it

**Two tenants on one port.** A port can't be untagged in two VLANs, because the switch couldn't tell which one
an arriving frame belongs to:

```bash
db leaf1 '.VLAN.Vlan200 = {vlanid: "200"} | .VLAN_MEMBER["Vlan200|Ethernet0"] = {tagging_mode: "untagged"}'
```

```output
REFUSED: VLAN_MEMBER Vlan200|Ethernet0: Ethernet0 already untagged member of Vlan100
```

**Isolation.** Move gpu02 into VLAN 200. It keeps its address in the same subnet, but gpu01 can't reach it:

```bash
db leaf1 '.VLAN.Vlan200 = {vlanid: "200"} | del(.VLAN_MEMBER["Vlan100|Ethernet4"])
        | .VLAN_MEMBER["Vlan200|Ethernet4"] = {tagging_mode: "untagged"}'
verdict gpu01 10.1.0.12
```

```output
gpu01 to 10.1.0.12 => BLOCKED: gpu01:eth0: 10.1.0.12 not reachable at L2 (ARP failed)
```

The VLAN decides, not the address. A tenant can't escape by choosing another IP.

## Where VLANs stop scaling

- **4094 numbers** for the whole fabric.
- **Every switch on the way** must be configured for every VLAN, as you just saw.
- **Loops:** redundant links between switches need a protocol that turns some of them off.

[VXLAN](book-vxlan-evpn.md) removes all three limits. It keeps the VLAN at the server's port and replaces the
trunks with tunnels.

## What to remember

- Untagged towards servers, tagged between switches.
- A VLAN must be on every link along the path, at both ends.
- `ARP failed` between two machines in one subnet nearly always means a missing VLAN member.

Reference: [SONiC CONFIG_DB](sonic.md#ports-vlans-and-l3-interfaces).
