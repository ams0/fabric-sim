# 18. Logical and tenant systems

## The problem

A tenant wants to manage its own firewall rules. Buying a firewall for each tenant is expensive, and letting several tenants edit one shared configuration is dangerous. The SRX can be split into several
independent firewalls instead.

## How it works

| | **Logical system** | **Tenant system** |
|---|---|---|
| What it is | nearly a complete firewall | a lighter version |
| Interfaces | configured inside it | configured at the root, then assigned |
| Routing | its own routing instances | exactly one `virtual-router` instance |
| How many | a few dozen | hundreds |

Both have their own zones, policies, address books and NAT. Names don't clash: every system can have a zone called `trust`, and a policy in one never applies in another.

A **security profile** limits what each system may use, for example its number of policies, so that one tenant can't use up the box. Every system must be bound to one.

### Connecting the systems

Systems are separate even though they share hardware. Traffic passes from one to another only through a **logical tunnel**: two units of the virtual interface `lt-0/0/0` that name each other as peers, like a short
cable between two firewalls. Each end is in a zone of its own system, so *both* systems' policies apply.

The usual design gives each tenant a system, and lets the root system own the internet connection.

```
   gpu01 --- [ LSYS-A: trust | uplink ] --lt--+
                                              +-- [ root: tenants | untrust ] --- internet
   gpu02 --- [ LSYS-B: trust | uplink ] --lt--+
```

## Lab: two tenants on one firewall

```yaml
# lab.yaml
name: logical-systems-lab
devices:
  - name: fw1
    type: srx
    port: 9100
    ssh_port: 2210
    initial_config: |
      set system security-profile SP policy maximum 50
      set system security-profile SP zone maximum 10
      set system security-profile SP logical-system LSYS-A
      set system security-profile SP logical-system LSYS-B
      set interfaces xe-0/0/2 unit 0 family inet address 203.0.113.1/24
      set interfaces lt-0/0/0 unit 0 encapsulation ethernet
      set interfaces lt-0/0/0 unit 0 peer-unit 1
      set interfaces lt-0/0/0 unit 0 family inet address 10.255.0.1/30
      set interfaces lt-0/0/0 unit 2 encapsulation ethernet
      set interfaces lt-0/0/0 unit 2 peer-unit 3
      set interfaces lt-0/0/0 unit 2 family inet address 10.255.0.5/30
      set routing-options static route 10.100.0.0/24 next-hop 10.255.0.2
      set routing-options static route 10.200.0.0/24 next-hop 10.255.0.6
      set security zones security-zone untrust interfaces xe-0/0/2.0
      set security zones security-zone tenants interfaces lt-0/0/0.0
      set security zones security-zone tenants interfaces lt-0/0/0.2
      set security policies from-zone tenants to-zone untrust policy out match source-address any
      set security policies from-zone tenants to-zone untrust policy out match destination-address any
      set security policies from-zone tenants to-zone untrust policy out match application any
      set security policies from-zone tenants to-zone untrust policy out then permit
      set security nat source rule-set out from zone tenants
      set security nat source rule-set out to zone untrust
      set security nat source rule-set out rule all match source-address 0.0.0.0/0
      set security nat source rule-set out rule all then source-nat interface
      set logical-systems LSYS-A interfaces xe-0/0/0 unit 0 family inet address 10.100.0.1/24
      set logical-systems LSYS-A interfaces lt-0/0/0 unit 1 encapsulation ethernet
      set logical-systems LSYS-A interfaces lt-0/0/0 unit 1 peer-unit 0
      set logical-systems LSYS-A interfaces lt-0/0/0 unit 1 family inet address 10.255.0.2/30
      set logical-systems LSYS-A routing-options static route 0.0.0.0/0 next-hop 10.255.0.1
      set logical-systems LSYS-A security zones security-zone trust interfaces xe-0/0/0.0
      set logical-systems LSYS-A security zones security-zone uplink interfaces lt-0/0/0.1
      set logical-systems LSYS-A security policies from-zone trust to-zone uplink policy out match source-address any
      set logical-systems LSYS-A security policies from-zone trust to-zone uplink policy out match destination-address any
      set logical-systems LSYS-A security policies from-zone trust to-zone uplink policy out match application any
      set logical-systems LSYS-A security policies from-zone trust to-zone uplink policy out then permit
      set logical-systems LSYS-B interfaces xe-0/0/1 unit 0 family inet address 10.200.0.1/24
      set logical-systems LSYS-B interfaces lt-0/0/0 unit 3 encapsulation ethernet
      set logical-systems LSYS-B interfaces lt-0/0/0 unit 3 peer-unit 2
      set logical-systems LSYS-B interfaces lt-0/0/0 unit 3 family inet address 10.255.0.6/30
      set logical-systems LSYS-B routing-options static route 0.0.0.0/0 next-hop 10.255.0.5
      set logical-systems LSYS-B security zones security-zone trust interfaces xe-0/0/1.0
      set logical-systems LSYS-B security zones security-zone uplink interfaces lt-0/0/0.3
  - {name: gpu01, type: gpu_node, port: 9201, nics: [{name: eth0, address: 10.100.0.11/24, gateway: 10.100.0.1}]}
  - {name: gpu02, type: gpu_node, port: 9202, nics: [{name: eth0, address: 10.200.0.12/24, gateway: 10.200.0.1}]}
  - {name: internet, type: host, nics: [{name: eth0, address: 203.0.113.10/24, gateway: 203.0.113.1}]}
links:
  - [gpu01:eth0, "fw1:xe-0/0/0"]
  - [gpu02:eth0, "fw1:xe-0/0/1"]
  - [internet:eth0, "fw1:xe-0/0/2"]
```

```sh
fabric-sim serve lab.yaml
```

```bash
trace gpu01 203.0.113.10
```

```output
fw1: L2 gpu01:eth0 -> fw1:xe-0/0/0.0
fw1: [logical-system LSYS-A] policy out (trust -> uplink) permit, egress lt-0/0/0.1
fw1: L2 fw1:lt-0/0/0.1 -> fw1:lt-0/0/0.0
fw1: policy out (tenants -> untrust) permit, egress xe-0/0/2.0; source NAT all: src 10.100.0.11 -> 203.0.113.1 (interface)
internet: L2 fw1:xe-0/0/2.0 -> internet:eth0
internet: delivered to internet:eth0
=> reachable
```

One box, two firewalls in the trace. LSYS-A's own policy is checked first, then the root's.

Tenant B hasn't written a policy yet:

```bash
verdict gpu02 203.0.113.10
```

```output
gpu02 to 203.0.113.10 => BLOCKED: fw1 logical-system LSYS-B: no policy matched trust -> uplink (default deny)
```

Do it as tenant B's administrator would, from inside their own system:

```console
root@fw1> set cli logical-system LSYS-B
Logical system: LSYS-B
root@fw1:LSYS-B> show security zones

Logical system: LSYS-B

Security zone: trust
  Send reset for non-SYN session TCP packets: Off
  Interfaces bound: 1
  Interfaces:
    xe-0/0/1.0

Security zone: uplink
  Send reset for non-SYN session TCP packets: Off
  Interfaces bound: 1
  Interfaces:
    lt-0/0/0.3
root@fw1:LSYS-B> configure
Entering configuration mode
root@fw1:LSYS-B# set security policies from-zone trust to-zone uplink policy out match source-address any
root@fw1:LSYS-B# set security policies from-zone trust to-zone uplink policy out match destination-address any
root@fw1:LSYS-B# set security policies from-zone trust to-zone uplink policy out match application junos-https
root@fw1:LSYS-B# set security policies from-zone trust to-zone uplink policy out then permit
root@fw1:LSYS-B# commit and-quit
commit complete
Exiting configuration mode
```

```bash
verdict gpu02 203.0.113.10 tcp 443
verdict gpu02 203.0.113.10 tcp 80
verdict gpu01 203.0.113.10 tcp 80
```

```output
gpu02 to 203.0.113.10 => reachable
gpu02 to 203.0.113.10 => BLOCKED: fw1 logical-system LSYS-B: no policy matched trust -> uplink (default deny)
gpu01 to 203.0.113.10 => reachable
```

Tenant B allowed only HTTPS for itself. Tenant A isn't affected.

## Tenants stay apart

```bash
trace gpu01 10.200.0.12
```

```output
fw1: L2 gpu01:eth0 -> fw1:xe-0/0/0.0
fw1: [logical-system LSYS-A] policy out (trust -> uplink) permit, egress lt-0/0/0.1
fw1: L2 fw1:lt-0/0/0.1 -> fw1:lt-0/0/0.0
=> BLOCKED: fw1: no policy matched tenants -> tenants (default deny)
```

The packet leaves LSYS-A and reaches the root, which even has a route to tenant B. But both tunnels are in the root's zone `tenants`, and there is no policy from `tenants` to `tenants`. Traffic
within one zone needs a policy too.

## Breaking it

Without a security profile, a new system can't be committed:

```console
root@fw1:LSYS-B> clear cli logical-system
Cleared default logical system
root@fw1> configure
Entering configuration mode
root@fw1# set logical-systems LSYS-C security zones security-zone trust
root@fw1# commit check
error: logical-systems LSYS-C: not bound to a security profile (set system security-profile <name> logical-system LSYS-C)
error: configuration check-out failed
root@fw1# rollback 0
load complete
```

## Limits of the simulation

Every login can configure every system: logins that are limited to one system aren't modelled. Security profiles only enforce their policy, zone and NAT rule maximums.

## What to remember

- One SRX can be many firewalls, each with its own zones, policies and routes.
- Systems are joined only by `lt-0/0/0` pairs, and both sides' policies apply.
- Every system needs a security profile.

Reference: [Logical systems and tenant systems](srx.md#logical-systems-and-tenant-systems).
