# 15. Switch ACLs

## The problem

Sometimes two networks must be able to route to each other, but not freely: tenants may use the storage service, but not log in to it. A switch
can check that itself, at full speed, with an **access control list**.

## How it works

An ACL is a table of rules, bound to ports, PortChannels or VLANs, in one direction:

- **ingress**: packets entering the switch there;
- **egress**: packets leaving it there.

The rule with the highest priority that matches decides: `FORWARD` or `DROP`. If nothing matches, the packet is **forwarded**. That is the opposite of a firewall's
default, and of a route map's.

### Stateless

The most important word about switch ACLs is **stateless**. A switch doesn't remember connections. It judges every packet on its own, and a reply is a packet like
any other. Two consequences:

- To allow a connection you must allow both directions.
- Blocking one direction is enough to break it.

A [firewall](book-srx.md) remembers the connection and lets replies through by itself.

## Configuration

```yaml
ACL_TABLE:
  TENANT_A: {type: L3, stage: ingress, ports: [Ethernet0, Ethernet4]}
ACL_RULE:
  "TENANT_A|DENY_B": {PRIORITY: "100", DST_IP: 10.200.0.0/24, PACKET_ACTION: DROP}
```

Rules can match source and destination address, protocol, and destination port or port range.

## Lab: isolation without a firewall

```sh
fabric-sim serve anycast-gw-acl
```

Both tenants are routed by the switches, in the *same* routing table. Only ACLs keep them apart:

```console
admin@sw1:~$ show acl rule
Table     Rule    Priority  Action  Match
--------  ------  --------  ------  ---------------------
TENANT_A  DENY_B  100       DROP    DST_IP: 10.200.0.0/24
TENANT_B  DENY_A  100       DROP    DST_IP: 10.100.0.0/24
```

```bash
verdict gpu01 gpu03
```

```output
gpu01 to gpu03 => BLOCKED: sw1 ACL TENANT_A|DENY_B DROP on Ethernet0
```

### Removing one side isn't enough

Delete tenant A's rule on sw1, where both servers are connected:

```bash
db sw1 'del(.ACL_RULE["TENANT_A|DENY_B"])'
verdict gpu01 gpu03
```

```output
gpu01 to gpu03 => BLOCKED: return path failed: sw1 ACL TENANT_B|DENY_A DROP on Ethernet8
```

The request now arrives, and tenant B's own ACL drops the **reply**. That is stateless filtering at work. Remove that as well and the tenants are connected:

```bash
db sw1 'del(.ACL_RULE["TENANT_B|DENY_A"])'
verdict gpu01 gpu03
```

```output
gpu01 to gpu03 => reachable
```

### Allow one service

Restore the lab, and let tenant A reach gpu03 on TCP port 8443 only. Rules with a higher priority come first:

```bash
reset_lab
db sw1 '.ACL_RULE["TENANT_A|ALLOW_API"] = {PRIORITY: "200", DST_IP: "10.200.0.13/32", IP_PROTOCOL: "6", L4_DST_PORT: "8443", PACKET_ACTION: "FORWARD"}
      | .ACL_RULE["TENANT_B|ALLOW_REPLY"] = {PRIORITY: "200", SRC_IP: "10.200.0.13/32", DST_IP: "10.100.0.0/24", IP_PROTOCOL: "6", PACKET_ACTION: "FORWARD"}'
verdict gpu01 gpu03 tcp 8443
verdict gpu01 gpu03 tcp 22
```

```output
gpu01 to gpu03 => reachable
gpu01 to gpu03 => BLOCKED: sw1 ACL TENANT_A|DENY_B DROP on Ethernet0
```

It works, but look at the second rule. To let the replies back, gpu03 may now send *any* TCP packet to tenant A:

```bash
verdict gpu03 gpu01 tcp 22
```

```output
gpu03 to gpu01 => BLOCKED: return path failed: sw1 ACL TENANT_A|DENY_B DROP on Ethernet0
```

gpu03 can't open a connection to gpu01 only because gpu01's *answer* is dropped by tenant A's ACL. The first packet does arrive. Real switches can narrow this with rules that match
TCP flags; the simulator doesn't model those.

## Breaking it: the forgotten port

ACLs protect the ports they are bound to. Connect one more tenant A server and forget the ACL:

```bash
reset_lab
db sw1 '.ACL_TABLE.TENANT_A.ports = ["Ethernet4"]'
verdict gpu01 gpu03
db sw1 '.ACL_TABLE.TENANT_B.ports = []'
verdict gpu01 gpu03
```

```output
gpu01 to gpu03 => BLOCKED: return path failed: sw1 ACL TENANT_B|DENY_A DROP on Ethernet8
gpu01 to gpu03 => reachable
```

After the first mistake nothing seems wrong, because tenant B's ACL still blocks the reply. The second mistake opens the tenants to each other. With separate
[VRFs](book-tenant-vrfs.md) a forgotten setting means *no* connection. With ACLs it means an open one.

## When to use what

| | VRF | ACL | Firewall |
|---|---|---|---|
| Default | closed | open | closed |
| Speed | line rate | line rate | firewall capacity |
| Remembers connections | - | no | yes |
| Use for | separating tenants | coarse limits inside a tenant or on shared services | anything between trust zones |

## What to remember

- No match means *forward*.
- ACLs are stateless, so think about the reply.
- Use VRFs to separate tenants and ACLs to refine what is left.

Reference: [SONiC ACLs](sonic.md#acls).
