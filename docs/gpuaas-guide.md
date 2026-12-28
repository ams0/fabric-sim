# Building a GPUaaS control plane

fabric-sim is meant to be the target of your own software: the service that discovers the
fabric, onboards tenants, provisions nodes, and keeps tenants isolated. This page walks through
how such software uses each device API, and how to check its work with the fabric engine.

The complete reference implementation of the basics is `examples/tenant_isolation.py`, about 150
lines with `httpx`.

## 1. Talk to devices like real hardware

Point your device drivers at the simulated devices' own ports, as you would point them at
management IPs in production:

| Device | Driver | Address in the `starter` topology |
|---|---|---|
| SONiC | RESTCONF (`requests`/`httpx`) or gNMI (`pygnmi`) | `http://127.0.0.1:9002`, gNMI `127.0.0.1:50052` |
| SRX | Junos REST, or NETCONF with PyEZ / ncclient | `http://127.0.0.1:9100`, NETCONF `127.0.0.1:8300` |
| GPU node | Redfish, plus the agent (or your own node agent's API) | `http://127.0.0.1:9201` |

In production these addresses come from your inventory. Against fabric-sim, read them from
`GET /sim/devices` once, or keep a small inventory file per topology.

Keep the simulator-only control API (`/sim`) out of your production code paths. Use it only in
tests and tooling.

## 2. Discover the fabric

Real fabrics are discovered, not declared. Everything you need is available through the vendor
APIs:

- **Cabling:** LLDP neighbours from `openconfig-lldp` on every switch, `get-lldp-neighbors-
  information` on firewalls, and `/agent/v1/lldp` on nodes. They show which node NIC sits on
  which switch port.
- **Hardware:**
  - switch platform and SKU: `openconfig-platform`;
  - firewall model: `get-chassis-inventory`;
  - node GPUs, CPUs and NICs: Redfish `Processors` and `EthernetInterfaces`.
- **State:** port oper status (`openconfig-interfaces`), LACP and MCLAG state, BGP neighbours
  (`openconfig-network-instance`).

```python
lldp = httpx.get(f"{leaf}/restconf/data/openconfig-lldp:lldp", auth=SONIC).json()
for itf in lldp["openconfig-lldp:lldp"]["interfaces"]["interface"]:
    for n in itf.get("neighbors", {}).get("neighbor", []):
        print(itf["name"], "->", n["state"]["system-name"], n["state"]["port-id"])
```

## 3. Model a tenant

A typical tenant needs:

| Resource | Where |
|---|---|
| a frontend segment (VLAN, and a VNI if it spans switches) | switches |
| a gateway: on a firewall (zone per tenant) or on the switches (SVI in a tenant VRF) | firewall or switches |
| policy: tenant → internet, tenant → shared services, never tenant → tenant | firewall zones/policies, or switch ACLs |
| NAT to the outside, and published services | firewall |
| node addresses on the tenant segment | nodes |
| optionally a backend segment per rail, with RoCE QoS | rail switches and backend NICs |

The [example topologies](examples.md) are worked designs for each of these choices: firewall
gateways on L2 (`vlans-l2`), a two-tier firewall (`mclag-two-tier-fw`), EVPN stretch
(`evpn-vxlan`), tenant VRFs with symmetric IRB (`evpn-irb-vrf`), and switch ACL isolation
(`anycast-gw-acl`).

## 4. Onboard a tenant

Here are the steps for a tenant whose gateway is on the SRX, on a VLAN stretched over VXLAN,
taken from `examples/tenant_isolation.py`.

**Switches:** create the VLAN, add the node ports and the firewall trunk, map the VLAN to a VNI:

```python
c.patch("/restconf/data/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST", auth=SONIC,
        json={"sonic-vlan:VLAN_LIST": [{"name": "Vlan100", "vlanid": 100}]})
c.patch("/restconf/data/sonic-vlan:sonic-vlan/VLAN_MEMBER/VLAN_MEMBER_LIST", auth=SONIC,
        json={"sonic-vlan:VLAN_MEMBER_LIST": [
            {"name": "Vlan100", "ifname": "Ethernet0", "tagging_mode": "untagged"},
            {"name": "Vlan100", "ifname": "Ethernet120", "tagging_mode": "tagged"}]})
c.patch("/restconf/data/sonic-vxlan:sonic-vxlan/VXLAN_TUNNEL_MAP/VXLAN_TUNNEL_MAP_LIST", auth=SONIC,
        json={"sonic-vxlan:VXLAN_TUNNEL_MAP_LIST": [
            {"name": "vtep1", "mapname": "map_10100_Vlan100", "vlan": "Vlan100", "vni": 10100}]})
```

**Firewall:** in one locked, checked commit, add a tagged unit as the tenant's gateway, a zone,
and a policy to the internet:

```python
cmds = """
set interfaces xe-0/0/0 vlan-tagging
set interfaces xe-0/0/0 unit 100 vlan-id 100
set interfaces xe-0/0/0 unit 100 family inet address 10.100.0.1/24
set security zones security-zone tenant-a interfaces xe-0/0/0.100 host-inbound-traffic system-services ping
set security policies from-zone tenant-a to-zone untrust policy internet match source-address any
set security policies from-zone tenant-a to-zone untrust policy internet match destination-address any
set security policies from-zone tenant-a to-zone untrust policy internet match application any
set security policies from-zone tenant-a to-zone untrust policy internet then permit
"""
fw.post("/rpc/lock-configuration", auth=SRX)
try:
    fw.post("/rpc/load-configuration@action=set@format=set", auth=SRX, content=cmds)
    r = fw.post("/rpc/commit-configuration", params={"log": "onboard tenant-a"}, auth=SRX)
    r.raise_for_status()                      # commit check failures come back as 400
finally:
    fw.post("/rpc/unlock-configuration", auth=SRX)
```

**Nodes:** give each node its tenant address. In production a cloud-init or node agent does
this; here the host agent stands in:

```python
node.put("/agent/v1/nics/eth0", json={"address": "10.100.0.11/24", "gateway": "10.100.0.1"})
```

Write onboarding to be **idempotent**: PATCH merges, and loading the same set commands twice
commits nothing new. Re-running a half-failed onboarding should then converge.

## 5. Provision nodes

Bare-metal provisioning goes through Redfish:

1. Insert the OS image as virtual media, or set the boot override to PXE.
2. Set the boot override to `Cd` (or `Pxe`) with `Once`, then reset the system.
3. Wait for the install. With `provision_seconds` set, the agent is unreachable until it's done.
4. Configure the host network (agent, or your own agent).

A reinstall wipes the node's network configuration, as it would on real hardware. Your
software must re-apply it, and fabric-sim will catch it if it doesn't.

## 6. Verify isolation

After every change, ask the fabric engine whether the result is what you intended:

```python
m = httpx.get(f"{SIM}/sim/reachability/matrix").json()["matrix"]
assert m["gpu01:eth0"]["gpu03:eth0"]          # same tenant
assert not m["gpu01:eth0"]["gpu02:eth0"]      # different tenants
assert m["gpu01:eth0"]["internet:eth0"]       # internet access
```

When an assertion fails, the trace tells you why:

```python
t = httpx.post(f"{SIM}/sim/reachability", json={"source": "gpu01", "destination": "10.200.0.12"}).json()
print(t["reason"])    # e.g. "fw1: no policy matched tenant-a -> tenant-b (default deny)"
```

See [Testing](testing.md) for turning this into a CI suite.

## 7. Handle failures

Drive failures through the control API and check that your software and the fabric react:

- **Unplug a cable:** `POST /sim/links/{id}/down`. LACP members go down, BGP sessions drop,
  ECMP fails over, and a single-homed node loses connectivity.
- **Power off a node:** `POST /sim/devices/{name}/power {"action": "off"}`. The agent and SSH stop
  answering, and Redfish shows it off.
- **Break configuration on purpose:** remove a VLAN from a trunk, or an `l2vpn_evpn` address
  family, and check that your drift detection notices.

Your software should notice these through the vendor APIs: oper status, LACP and BGP state,
Redfish power state. It shouldn't rely on the simulator telling it.

## 8. Offboard

Remove in reverse order: node addresses, firewall policy, zone and unit, then the switch VLAN
members, VNI map and VLAN. SONiC refuses to delete a VLAN that still has members, and the SRX
refuses to commit a zone that references a deleted unit. Your software's ordering is therefore
checked for you.
