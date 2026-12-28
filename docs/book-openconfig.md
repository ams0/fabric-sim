# 21. Configuring with OpenConfig

## The problem

So far you have edited CONFIG_DB directly. It is clear, but it is SONiC's own format, and software written for it works with SONiC only. **OpenConfig** is a set of vendor-neutral
models for the same things: interfaces, VRFs, BGP, ACLs and policies. Software that speaks OpenConfig can manage switches from several vendors.

## How it works

Three terms are often mixed up:

- **A model** says what the configuration looks like: which settings exist, and how they are nested. OpenConfig is a model, and so is SONiC's own `sonic-vlan`.
- **A protocol** carries it. **RESTCONF** is HTTP with a URL per setting. **gNMI** is gRPC, and can also *stream* changes to you.
- **A datastore** holds it. On SONiC that is CONFIG_DB.

You can use either model over either protocol. All of it ends up in CONFIG_DB:

```
   OpenConfig  --+                +-- CLI
   sonic-* YANG -+-> CONFIG_DB <--+
```

So the models never disagree. Create a VLAN with OpenConfig, and it is there in the CLI.

### Transactions

A gNMI `Set` can hold many changes to different models. They succeed together or fail together. This is more useful than it sounds: with separate requests, a failure half way leaves a tenant half configured, and your software has to clean up.

### Merge and replace

| Operation | RESTCONF | gNMI | Effect |
|---|---|---|---|
| merge | `PATCH` | `update` | adds and changes, never removes |
| replace | `PUT` | `replace` | the target becomes exactly this |
| remove | `DELETE` | `delete` | |

Software that states the *desired* configuration should replace. With merge, a setting you no longer send stays forever.

## Lab: a tenant network in one request

```sh
fabric-sim serve default
```

Create a VLAN with a gateway, and connect two servers to it:

```bash
curl -s -u "$SONIC" -X PATCH "$S/devices/leaf1/restconf/data/openconfig-interfaces:interfaces" -H "$J" -w 'HTTP %{http_code}\n' -d '{
  "openconfig-interfaces:interfaces": {"interface": [
    {"name": "Vlan100", "config": {"name": "Vlan100"}, "openconfig-vlan:routed-vlan": {"openconfig-if-ip:ipv4": {
      "addresses": {"address": [{"ip": "10.9.0.1", "config": {"ip": "10.9.0.1", "prefix-length": 24}}]}}}},
    {"name": "Ethernet0", "openconfig-if-ethernet:ethernet": {"openconfig-vlan:switched-vlan": {
      "config": {"interface-mode": "ACCESS", "access-vlan": 100}}}},
    {"name": "Ethernet4", "openconfig-if-ethernet:ethernet": {"openconfig-vlan:switched-vlan": {
      "config": {"interface-mode": "ACCESS", "access-vlan": 100}}}}]}}'
host gpu01 10.9.0.11/24 10.9.0.1
host gpu02 10.9.0.12/24 10.9.0.1
verdict gpu01 gpu02
```

```output
HTTP 204
gpu01 to gpu02 => reachable
```

And in the CLI:

```console
admin@leaf1:~$ show vlan brief
VLAN ID  IP Address   Ports      Port Tagging
-------  -----------  ---------  ------------
100      10.9.0.1/24  Ethernet0  untagged
                      Ethernet4  untagged
```

Reading gives you configuration *and* state in one tree:

```bash
curl -s -u "$SONIC" "$S/devices/leaf1/restconf/data/openconfig-interfaces:interfaces/interface=Ethernet0/state" |
  jq -c '.[] | {name, "admin-status", "oper-status", mtu}'
```

```output
{"name":"Ethernet0","admin-status":"UP","oper-status":"UP","mtu":9100}
```

## Breaking it

**All or nothing.** Two changes in one request, the second of them impossible:

```bash
curl -s -u "$SONIC" -X PATCH "$S/devices/leaf1/restconf/data/openconfig-interfaces:interfaces" -H "$J" -d '{
  "openconfig-interfaces:interfaces": {"interface": [
    {"name": "Vlan200", "config": {"name": "Vlan200"}},
    {"name": "Ethernet0", "openconfig-if-ethernet:ethernet": {"openconfig-vlan:switched-vlan": {
      "config": {"interface-mode": "ACCESS", "access-vlan": 999}}}}]}}' | jq -r '.["ietf-restconf:errors"].error[0]["error-message"]'
curl -s -u "$SONIC" "$S/devices/leaf1/_sim/config_db" | jq -c '.VLAN | keys'
```

```output
VLAN_MEMBER Vlan999|Ethernet0: VLAN Vlan999 does not exist
["Vlan100"]
```

Vlan200 wasn't created either.

**Settings the simulator doesn't know.** They are refused with their name, rather than accepted and ignored:

```bash
curl -s -u "$SONIC" -X PATCH "$S/devices/leaf1/restconf/data/openconfig-interfaces:interfaces/interface=Ethernet0" -H "$J" -d '{
  "interface": [{"name": "Ethernet0", "config": {"name": "Ethernet0", "tpid": "TPID_0X9100"}}]}' |
  jq -r '.["ietf-restconf:errors"].error[0]["error-message"]'
```

```output
/interfaces/interface[Ethernet0]/config: tpid is not modelled by the simulator, so it cannot be configured
```

A simulator that says yes to everything would give you false confidence. Some settings are stored but have no effect, and [those are listed](openconfig.md#stored-but-without-effect).

## The management interface

Switches are managed through a separate port, `Management0`, on a network of its own. You can configure its address like any other:

```bash
curl -s -u "$SONIC" -X PATCH "$S/devices/leaf1/restconf/data/openconfig-interfaces:interfaces" -H "$J" -w 'HTTP %{http_code}\n' -d '{
  "openconfig-interfaces:interfaces": {"interface": [{"name": "Management0", "config": {"name": "Management0"},
    "subinterfaces": {"subinterface": [{"index": 0, "openconfig-if-ip:ipv4": {"addresses": {"address": [
      {"ip": "172.30.0.11", "config": {"ip": "172.30.0.11", "prefix-length": 24}}]}}}]}}]}}'
verdict gpu01 172.30.0.11
```

```output
HTTP 204
gpu01 to 172.30.0.11 => BLOCKED: leaf1: no route to 172.30.0.11 in VRF default
```

Tenants can't reach it, whatever they try: the management port takes no part in the fabric. Its neighbours do see the address over LLDP:

```bash
curl -s -u "$SONIC" "$S/devices/spine1/restconf/data/openconfig-lldp:lldp" |
  jq -c '[.. | objects | select(has("management-address")) | {"system-name", "management-address"}] | unique | .[]'
```

```output
{"system-name":"leaf1","management-address":"172.30.0.11"}
{"system-name":"leaf2","management-address":"192.168.0.12"}
```

You still connect to the simulated switch through the simulator's own ports. The management address is part of the simulated configuration.

## What to remember

- Model, protocol and datastore are three separate choices.
- Put the changes that belong together in one transaction.
- Prefer replace over merge when your software owns the configuration.

Reference: [OpenConfig](openconfig.md), [gNMI](sonic.md#gnmi).
