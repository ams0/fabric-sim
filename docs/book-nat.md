# 17. NAT

## The problem

Tenant servers use private addresses such as 10.100.0.11, and the internet can't send anything back to those. **Network address translation** replaces them with public ones on the way
through the firewall. In a GPU cloud you need it twice: for tenants going out, and for the services they publish.

## How it works

| Kind | Changes | Direction | Typical use |
|---|---|---|---|
| **Source NAT** | who it is from | inside to outside | internet access for a whole tenant behind one address |
| **Destination NAT** | where it goes, and the port | outside to inside | publish one service |
| **Static NAT** | one address for one address | both | give a server its own public address |

The firewall stores each translation in the [session](book-srx.md#sessions) and undoes it for the replies, so neither side notices.

### The order matters

For a new connection the firewall does this:

1. **destination** (or static) NAT;
2. route lookup, on the *translated* destination;
3. security policy;
4. **source** NAT.

The policy is in the middle. It sees the **real inside address** of the server, never the public one, and it sees the **original source**. Policies written for
the public address don't match. That is the most common mistake with published services.

### Proxy ARP

If you publish 203.0.113.80 and no interface owns it, the outside router asks "who has 203.0.113.80?" and gets no answer. `proxy-arp` tells the firewall to answer for it.

## Lab: out and in

```sh
fabric-sim serve vlans-l2
```

**Out.** gpu01 goes to the internet, and fw1 replaces its address:

```bash
trace gpu01 203.0.113.10 | grep NAT
curl -s "$S/sim/reachability" -H "$J" -d '{"source": "gpu01", "destination": "203.0.113.10"}' | jq -c '.delivered'
```

```output
fw1: policy internet (tenant-a -> untrust) permit, egress xe-0/0/0.999; source NAT snat: src 10.100.0.11 -> 203.0.113.1 (interface)
{"to":"internet:eth0","src":"203.0.113.1","dst":"203.0.113.10","port":null}
```

`delivered` is what the other side saw: a connection from fw1.

**In.** fw1 publishes gpu01's inference service, port 8443, as 203.0.113.80 port 443:

```bash
trace internet 203.0.113.80 tcp 443
```

```output
fw1: L2 internet:eth0 -> fw1:xe-0/0/0.999
fw1: policy inference-in (untrust -> tenant-a) permit, egress xe-0/0/0.100; destination NAT inference: dst 203.0.113.80 -> 10.100.0.11:443->8443
gpu01: L2 fw1:xe-0/0/0.100 -> gpu01:eth0
gpu01: delivered to gpu01:eth0
=> reachable
```

First the translation, then the policy `inference-in`, which matches gpu01's real address and port 8443.

Only that port is published:

```bash
verdict internet 203.0.113.80 tcp 22
```

```output
internet to 203.0.113.80 => BLOCKED: fw1: no policy matched untrust -> untrust (default deny)
```

## Publish another service

Give tenant A's gpu03 (10.100.0.13) SSH access from outside, on 203.0.113.81 port 2222:

```bash
srx fw1 <<'END'
set security nat destination pool gpu03-ssh address 10.100.0.13/32 port 22
set security nat destination rule-set inbound rule ssh match destination-address 203.0.113.81/32
set security nat destination rule-set inbound rule ssh match destination-port 2222
set security nat destination rule-set inbound rule ssh then destination-nat pool gpu03-ssh
END
verdict internet 203.0.113.81 tcp 2222
```

```output
commit complete
internet to 203.0.113.81 => BLOCKED: internet:eth0: 203.0.113.81 not reachable at L2 (ARP failed) - fw1 NATs 203.0.113.81 (destination rule ssh) but has no proxy-arp entry for it (set security nat proxy-arp interface <unit> address 203.0.113.81/32)
```

Nobody answers ARP for the new address. Add it:

```bash
srx fw1 <<< 'set security nat proxy-arp interface xe-0/0/0.999 address 203.0.113.81/32'
verdict internet 203.0.113.81 tcp 2222
```

```output
commit complete
internet to 203.0.113.81 => BLOCKED: fw1: no policy matched untrust -> tenant-a (default deny) [after destination NAT ssh: dst 203.0.113.81 -> 10.100.0.13:2222->22]
```

Now the translation works, and the policy says no. Allow it, for the *inside* address and port:

```bash
srx fw1 <<'END'
set security address-book global address gpu03 10.100.0.13/32
set security policies from-zone untrust to-zone tenant-a policy ssh-in match source-address any
set security policies from-zone untrust to-zone tenant-a policy ssh-in match destination-address gpu03
set security policies from-zone untrust to-zone tenant-a policy ssh-in match application junos-ssh
set security policies from-zone untrust to-zone tenant-a policy ssh-in then permit
END
verdict internet 203.0.113.81 tcp 2222
```

```output
commit complete
internet to 203.0.113.81 => reachable
```

A published service always needs these three: the NAT rule, proxy ARP and a policy. The reason in the trace tells you which one is missing.

## Breaking it

**No source NAT.** The internet can't answer a private address:

```bash
srx fw1 <<< 'delete security nat source rule-set outbound'
trace gpu01 203.0.113.10 | tail -n 2
curl -s "$S/sim/reachability" -H "$J" -d '{"source": "gpu01", "destination": "203.0.113.10"}' | jq -c '.delivered'
```

```output
commit complete
internet: delivered to internet:eth0
=> reachable
{"to":"internet:eth0","src":"10.100.0.11","dst":"203.0.113.10","port":null}
```

It is reachable here, and that deserves an explanation. The simulated internet host uses fw1 as its gateway, so its reply comes back to fw1 even for a private address. The real internet would drop it.
Look at `delivered`: a private source address there is a fault, whatever the verdict says. Tests for internet access should check it.

## What to remember

- Policies match the inside address and the inside port.
- Publishing a service takes a NAT rule, proxy ARP and a policy.
- Assert on `delivered.src` when you test source NAT.

Reference: [NAT](nat.md).
