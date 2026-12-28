# 16. Firewall zones and policies

## The problem

Between tenants and the internet you need more than routes and stateless filters. You want to say "tenants may open connections to the internet, and nobody may open
connections to tenants", and have replies simply work. That takes a device that remembers connections: a stateful firewall. fabric-sim simulates the Juniper **SRX**.

## How it works

### Zones

An SRX thinks in **zones**, not in ports. Every interface belongs to a zone, such as `tenant-a` or `untrust`. An interface in no zone drops everything. Interfaces
come and go, and the rules stay the same.

### Policies

A policy belongs to a pair of zones, in one direction: *from* zone X *to* zone Y. It matches source, destination and application, and permits or denies. Policies are tried in
order, and the first match wins. Without a match, the packet is **denied**.

### Sessions

When a policy permits the first packet, the firewall creates a **session**. Later packets, replies included, match the session and need no policy. This is why "tenant-a to
untrust: permit" is enough for browsing the web, and doesn't allow anything in.

Sessions live in one firewall. If the reply goes through a different one, it is dropped, as you saw in [chapter 9](book-ecmp.md).

### Traffic to the firewall itself

A ping to the firewall's own address isn't controlled by policies but by `host-inbound-traffic` on the zone. A gateway that doesn't answer pings may be working perfectly.

### Candidate and commit

Changes go to a *candidate* configuration. Nothing happens until `commit`, which first checks the whole candidate and then activates it at once. Every commit is kept, and
`rollback` returns to an earlier one.

## Lab: a firewall on a stick

```sh
fabric-sim serve vlans-l2
```

fw1 is tenant A's gateway. A single tagged cable to sw1 carries both the tenant's VLAN 100 and the outside VLAN 999, on two units of the same port. That is what "on a stick" means.

```console
root@fw1> show security zones

Security zone: tenant-a
  Send reset for non-SYN session TCP packets: Off
  Interfaces bound: 1
  Interfaces:
    xe-0/0/0.100

Security zone: untrust
  Send reset for non-SYN session TCP packets: Off
  Interfaces bound: 1
  Interfaces:
    xe-0/0/0.999
root@fw1> show security policies
From zone: tenant-a, To zone: untrust
  Policy: internet, State: enabled, Index: 1, Scope Policy: 0, Sequence number: 1
    Source addresses: any
    Destination addresses: any
    Applications: any
    Action: permit
From zone: untrust, To zone: tenant-a
  Policy: inference-in, State: enabled, Index: 1, Scope Policy: 0, Sequence number: 1
    Source addresses: any
    Destination addresses: gpu01
    Applications: inference
    Action: permit
Default policy: deny-all
```

```bash
verdict gpu01 203.0.113.10
verdict internet 10.100.0.11
```

```output
gpu01 to 203.0.113.10 => reachable
internet to 10.100.0.11 => BLOCKED: fw1: no policy matched untrust -> tenant-a (default deny)
```

### Change it, the Junos way

Block tenant A's outgoing mail (TCP 25). The first attempt has a mistake in it:

```console
root@fw1> configure
Entering configuration mode
root@fw1# set applications application smtp protocol tcp
root@fw1# set applications application smtp destination-port 25
root@fw1# set security policies from-zone tenant-a to-zone untrust policy no-mail match source-address any
root@fw1# set security policies from-zone tenant-a to-zone untrust policy no-mail match destination-address any
root@fw1# set security policies from-zone tenant-a to-zone untrust policy no-mail match application smtpp
root@fw1# set security policies from-zone tenant-a to-zone untrust policy no-mail then deny
root@fw1# commit check
error: policy no-mail (from-zone tenant-a to-zone untrust): application smtpp is not defined
error: configuration check-out failed
```

The misspelled application was caught before it could do harm. Correct it and commit:

```console
root@fw1# delete security policies from-zone tenant-a to-zone untrust policy no-mail match application smtpp
root@fw1# set security policies from-zone tenant-a to-zone untrust policy no-mail match application smtp
root@fw1# show | compare
+ set applications application smtp destination-port 25
+ set applications application smtp protocol tcp
+ set security policies from-zone tenant-a to-zone untrust policy no-mail match application smtp
+ set security policies from-zone tenant-a to-zone untrust policy no-mail match destination-address any
+ set security policies from-zone tenant-a to-zone untrust policy no-mail match source-address any
+ set security policies from-zone tenant-a to-zone untrust policy no-mail then deny
root@fw1# commit and-quit
commit complete
Exiting configuration mode
```

```bash
verdict gpu01 203.0.113.10 tcp 25
```

```output
gpu01 to 203.0.113.10 => reachable
```

Mail is still allowed. New policies go to the **end** of the list, and the policy `internet` before it already permits everything. Move the general policy behind it by deleting and
adding it again:

```bash
srx fw1 <<'END'
delete security policies from-zone tenant-a to-zone untrust policy internet
set security policies from-zone tenant-a to-zone untrust policy internet match source-address any
set security policies from-zone tenant-a to-zone untrust policy internet match destination-address any
set security policies from-zone tenant-a to-zone untrust policy internet match application any
set security policies from-zone tenant-a to-zone untrust policy internet then permit
END
verdict gpu01 203.0.113.10 tcp 25
verdict gpu01 203.0.113.10 tcp 443
```

```output
commit complete
gpu01 to 203.0.113.10 => BLOCKED: fw1: policy no-mail (tenant-a -> untrust) deny
gpu01 to 203.0.113.10 => reachable
```

A real SRX also has `insert policy ... before policy ...` for this.

### Undo

```console
root@fw1> show system commit
0   2026-01-15 10:30:00 UTC by root via cli
1   2026-01-15 10:30:00 UTC by root via cli
2   2026-01-15 10:30:00 UTC by root via cli
    factory
root@fw1> configure
Entering configuration mode
root@fw1# rollback 2
load complete
root@fw1# commit and-quit
commit complete
Exiting configuration mode
```

```bash
verdict gpu01 203.0.113.10 tcp 25
```

```output
gpu01 to 203.0.113.10 => reachable
```

## Breaking it

**An interface without a zone.**

```bash
srx fw1 <<'END'
set security zones security-zone tenant-a description "Tenant A"
delete security zones security-zone tenant-a interfaces xe-0/0/0.100
END
verdict gpu01 203.0.113.10
```

```output
commit complete
gpu01 to 203.0.113.10 => BLOCKED: fw1: xe-0/0/0.100 is not in a security zone (dropped)
```

**No answer to ping.** Restore the zone, but without `host-inbound-traffic`:

```bash
srx fw1 <<< 'set security zones security-zone tenant-a interfaces xe-0/0/0.100'
verdict gpu01 10.100.0.1
verdict gpu01 203.0.113.10
```

```output
commit complete
gpu01 to 10.100.0.1 => BLOCKED: fw1: host-inbound ping not allowed in zone tenant-a
gpu01 to 203.0.113.10 => reachable
```

The gateway doesn't answer, and traffic through it is fine.

## What to remember

- Every interface needs a zone, and every pair of zones needs a policy.
- First match wins and new policies go last, so order matters.
- Replies need no policy, but they must return through the same firewall.

Reference: [SRX firewalls](srx.md).
