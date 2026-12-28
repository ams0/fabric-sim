# 20. Bare-metal lifecycle

## The problem

A bare-metal cloud rents out whole servers. Between two tenants a server has to be wiped, reinstalled and moved to another network, without anyone walking up to it. Nor can you rely on its
operating system, because the previous tenant was its administrator.

## How it works

Every server contains a second, small computer: the **BMC** (baseboard management controller). It has its own network connection and works even while the server is off. **Redfish** is its standard API. With it you can turn
the power on and off, choose what to boot from, and attach an installation image over the network.

A server is therefore managed from two sides:

| | Out-of-band (BMC) | In-band (operating system) |
|---|---|---|
| Works when the server is off | yes | no |
| The tenant can change it | must not | yes |
| Used for | power, boot, reinstall, inventory | IP addresses, bonds, NIC settings |

### Handing over a server

The order protects both tenants:

1. **Isolate:** take its switch ports out of the old tenant's network.
2. **Wipe and reinstall** through the BMC.
3. **Configure** the new system's network.
4. **Connect:** put the ports in the new tenant's network.
5. **Verify:** it reaches the new tenant, and *not* the old one.

If you connect before you wipe, the old tenant's software is running inside the new tenant's network.

## Lab: from tenant A to tenant B

```sh
fabric-sim serve vlans-l2
```

gpu01 belongs to tenant A (VLAN 100). gpu02 and gpu04 are tenant B (VLAN 200).

```bash
bmc() { curl -s -u root:0penBmc -H "$J" "$S/devices/gpu01/redfish/v1/$1" "${@:2}"; }
bmc Systems/1 | jq -c '{Manufacturer, Model, PowerState}'
verdict gpu03 gpu01
```

```output
{"Manufacturer":"Supermicro","Model":"SYS-821GE-TNHR","PowerState":"On"}
gpu03 to gpu01 => reachable
```

**1. Isolate:**

```bash
db sw1 'del(.VLAN_MEMBER["Vlan100|Ethernet0"])'
verdict gpu03 10.100.0.11
```

```output
gpu03 to 10.100.0.11 => BLOCKED: gpu03:eth0: 10.100.0.11 not reachable at L2 (ARP failed)
```

**2. Reinstall.** Attach an image, boot from it once, and restart:

```bash
bmc Managers/1/VirtualMedia/Cd/Actions/VirtualMedia.InsertMedia -d '{"Image": "http://repo/ubuntu-24.04.iso"}'
bmc Systems/1 -X PATCH -d '{"Boot": {"BootSourceOverrideTarget": "Cd", "BootSourceOverrideEnabled": "Once"}}'
bmc Systems/1/Actions/ComputerSystem.Reset -d '{"ResetType": "ForceRestart"}'
curl -s "$S/devices/gpu01/agent/v1/info" | jq -c '{hostname, os}'
curl -s "$S/devices/gpu01/agent/v1/nics/eth0" | jq -c '{address, gateway}'
```

```output
{"hostname":"gpu01","os":"ubuntu-24.04.iso"}
{"address":null,"gateway":null}
```

The new system has no network configuration. Everything the old tenant set up is gone, including RoCE settings on the network cards.

**3 and 4. Configure and connect:**

```bash
host gpu01 10.200.0.11/24 10.200.0.1
db sw1 '.VLAN_MEMBER["Vlan200|Ethernet0"] = {tagging_mode: "untagged"}'
```

**5. Verify both sides:**

```bash
verdict gpu01 gpu02
verdict gpu01 10.100.0.13
```

```output
gpu01 to gpu02 => reachable
gpu01 to 10.100.0.13 => BLOCKED: fw2: no route to 10.100.0.13 in routing-instance default
```

## Breaking it

**The server is off.** Its BMC still answers, the operating system doesn't:

```bash
curl -s -X POST "$S/sim/devices/gpu01/power" -H "$J" -d '{"action": "off"}' >/dev/null
bmc Systems/1 | jq -r .PowerState
curl -s -o /dev/null -w 'agent: HTTP %{http_code}\n' "$S/devices/gpu01/agent/v1/info"
verdict gpu01 gpu02
```

```output
Off
agent: HTTP 503
gpu01 to gpu02 => BLOCKED: gpu01 is not running (powered off or OS not installed)
```

**Installing takes time.** By default a reinstall finishes at once. Real ones take minutes, and software that forgets to wait for them is a common bug. Set `provision_seconds: 60` on a node in the topology to test for it.

## Two kinds of BMC

Vendors differ in details. `bmc: idrac` in the topology gives a node a Dell iDRAC9 instead of OpenBMC: other resource names, another default login, and BIOS changes that only apply through a job at the next restart. Test
your automation with both.

## What to remember

- Isolate first, connect last, and verify that the old tenant can *not* reach it.
- Use the BMC for everything that has to work whatever the tenant did.
- A reinstall wipes the network and NIC settings.

Reference: [GPU nodes and hosts](gpu-nodes.md), [Building a GPUaaS control plane](gpuaas-guide.md).
