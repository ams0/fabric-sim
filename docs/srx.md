# SRX firewalls

A simulated Juniper SRX keeps a Junos-style configuration tree with a **candidate** and a
**committed** database, plus configuration locking, commit check, a commit log and rollback
history. Only the committed configuration affects traffic.

It is managed through:
- the **Junos REST API**;
- **NETCONF** over SSH;
- the **Junos CLI** over SSH.

All three act on the same configuration.

Default login: `root` / `Juniper123`.

## Junos REST API

`GET` or `POST` `http://<host>:<port>/rpc/<rpc-name>[@attr=value...][?param=value]`, with basic
auth. Attributes after `@` select options, as on a real SRX.

```bash
R=http://127.0.0.1:9100/rpc
A="-u root:Juniper123"

curl $A -X POST $R/lock-configuration
curl $A -X POST "$R/load-configuration@action=set@format=set" --data-binary $'
set interfaces xe-0/0/0 vlan-tagging
set interfaces xe-0/0/0 unit 100 vlan-id 100
set interfaces xe-0/0/0 unit 100 family inet address 10.100.0.1/24'
curl $A -X POST "$R/commit-configuration?check"              # commit check only
curl $A -X POST "$R/commit-configuration?log=tenant-a"       # commit with a log message
curl $A -X POST $R/unlock-configuration

curl $A "$R/get-configuration@format=set@database=committed"
curl $A "$R/get-configuration@compare=rollback@rollback=0"   # like "show | compare"
curl $A $R/get-firewall-policies
```

### RPCs

| RPC | |
|---|---|
| `get-software-information`, `get-chassis-inventory` | version, model, serial |
| `get-interface-information` | physical and logical interfaces with addresses and state |
| `get-zones-information`, `get-firewall-policies` | zones and policies |
| `get-route-information` | routing table per routing-instance |
| `retrieve-source-nat-rule-information`, `retrieve-destination-nat-rule-information`, `retrieve-static-nat-rule-information` | NAT rules |
| `get-lldp-neighbors-information` | neighbours from the cabling |
| `get-commit-information` | commit history |
| `get-configuration` | `@format=set\|text\|json`, `@database=candidate\|committed`, `@compare=rollback@rollback=N` |
| `load-configuration` | `@action=set\|merge\|replace\|override`, `@format=set\|text\|json`, or `?rollback=N`; the body is the configuration |
| `commit-configuration` | `?check` for commit check only, `?log=...` for a log message |
| `lock-configuration`, `unlock-configuration`, `discard-changes` | exclusive editing |

Operational output uses Junos JSON style (`[{"data": ...}]`). Errors return HTTP 400 with the
Junos error message.

## NETCONF

Enable it with `netconf_port` in the topology. It follows RFC 6241/6242 (base 1.0 and 1.1
framing) and works with **Juniper PyEZ** and **ncclient**. Supported operations:
- `get-config`, `edit-config` (with `config-text`), `lock`/`unlock`, `commit`, `validate`,
  `discard-changes` and `close-session`;
- every Junos RPC above, with replies as Junos XML;
- `<command>` for common `show` commands.

```python
from jnpr.junos import Device
from jnpr.junos.utils.config import Config

with Device(host="127.0.0.1", port=8300, user="root", passwd="Juniper123") as dev:
    print(dev.facts["hostname"], dev.facts["version"], dev.facts["model"])
    with Config(dev, mode="exclusive") as cu:
        cu.load("set security zones security-zone tenant-a", format="set")   # or format="text"
        print(cu.diff())
        cu.commit(comment="tenant-a")
    print(dev.rpc.get_config(options={"format": "set"}).text)
```

Configuration is exchanged as `set` commands, curly-brace text (with Junos `replace:`
semantics) or JSON. Junos **XML** configuration (`<configuration>` elements, PyEZ's default
for `get_config()`) is not supported. Pass `options={"format": "set"}` or `"text"`.

## CLI

`ssh -p <ssh_port> root@<host>`. Operational mode and `configure` mode with `set`, `delete`,
`edit`, `show | compare`, `commit check`, `rollback N` and pipes. See
[SSH and the CLIs](ssh-cli.md#junos).

## Supported configuration

The configuration tree accepts any statement. The statements below are the ones that affect
the simulation and are validated by commit check.

### Interfaces

```
set interfaces xe-0/0/1 unit 0 family inet address 203.0.113.1/24
set interfaces xe-0/0/0 vlan-tagging
set interfaces xe-0/0/0 unit 100 vlan-id 100
set interfaces xe-0/0/0 unit 100 family inet address 10.100.0.1/24
```

A tagged interface's units join the switch VLAN with the same ID, so one cable to a trunk port
carries many tenant gateways ("firewall on a stick").

### Zones and policies

```
set security zones security-zone tenant-a interfaces xe-0/0/0.100 host-inbound-traffic system-services ping
set security zones security-zone untrust interfaces xe-0/0/1.0
set security address-book global address gpu01 10.100.0.11/32
set security address-book global address-set inference address gpu01
set applications application inference protocol tcp
set applications application inference destination-port 8443
set applications application-set web application junos-http
set security policies from-zone tenant-a to-zone untrust policy internet match source-address any
set security policies from-zone tenant-a to-zone untrust policy internet match destination-address any
set security policies from-zone tenant-a to-zone untrust policy internet match application any
set security policies from-zone tenant-a to-zone untrust policy internet then permit
```

- **Policies:** evaluated in order per zone pair. The first match wins (`permit`, `deny` or
  `reject`); no match means **default deny**. Return traffic of a permitted flow is allowed
  statefully.
- **Address books:** the global book, plus books attached to a zone, with address-sets.
- **Applications:** custom applications (protocol and destination port), application-sets, and
  the predefined ones: `junos-ssh`, `junos-http`, `junos-https`, `junos-dns-udp`,
  `junos-dns-tcp`, `junos-ntp`, `junos-icmp-all`, `junos-icmp-ping`, `junos-ping`, `junos-nfs`,
  `junos-bgp`.
- **Traffic to the firewall itself:** needs `host-inbound-traffic system-services` (`ping`,
  `ssh`, ...) at zone or interface level.

### Routing

```
set routing-options static route 0.0.0.0/0 next-hop 203.0.113.254
set routing-options static route 10.0.0.0/8 next-hop 10.255.0.1
set routing-instances tenant-b instance-type virtual-router
set routing-instances tenant-b interface xe-0/0/0.200
set routing-instances tenant-b routing-options static route 0.0.0.0/0 next-hop 10.200.0.254
```

Each routing-instance has its own connected and static routes. A static route with several
`next-hop`s is ECMP.

### NAT

Source NAT (`interface`, `pool`, `off`), destination NAT with pools and ports, static NAT and
proxy-ARP. See [NAT](nat.md).

## Commit check

`commit` and `commit check` reject:
- **Interfaces:** an interface that doesn't exist on the model; a `vlan-id` without
  `vlan-tagging` on the physical interface; a tagged unit without a `vlan-id`.
- **Zones:** a zone or routing-instance interface that isn't configured; an interface in two
  zones.
- **Policies:** unknown zones, address-book entries or applications in a policy, or a policy
  without match conditions.
- **Routing instances:** a routing-instance without `instance-type`.
- **Routes:** invalid destinations or next hops.
- **NAT:** undefined pools or zones, a static-NAT prefix length that doesn't match, a proxy-ARP
  interface that isn't configured.

The error lists every problem, as Junos does.
