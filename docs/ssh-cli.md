# SSH and the CLIs

Every device with an `ssh_port` runs an SSH server on the simulator host, one port per device
("same IP, different port"). The CLI imitates the real device and acts on the same state as the
APIs. A VLAN created with `config vlan add` appears in RESTCONF, gNMI, the UI and the fabric
engine at once, and the other way round.

```bash
ssh -p 2202 admin@localhost          # SONiC        password YourPaSsWoRd
ssh -p 2210 root@localhost           # Junos        password Juniper123
ssh -p 2221 ubuntu@localhost         # GPU node     password ubuntu
ssh -p 2221 ubuntu@localhost nvidia-smi    # one-shot command
```

- **The address:** connect to the machine running fabric-sim (or the Docker host). A device's
  `mgmt_ip` is part of its simulated configuration and is not reachable.
- **Logins:** they default to the device's API credentials. GPU nodes and hosts use their OS
  account (`ubuntu` / `ubuntu`). Override this per device with `ssh: {username, password}` in
  the topology. Only password authentication is supported.
- **Sessions:** interactive sessions have line editing and history (arrow keys), and `help` or
  `?` lists the commands.
- **Tab completion:** `Tab` completes commands, options and names from the device's current state: ports,
  VLANs, VRFs, bonds, hosts, zones. If several fit, it lists them. In Junos configuration mode it follows the
  edit path and includes uncommitted changes. It covers the commands on this page and the
  [supported Junos statements](srx.md#supported-configuration); for free values, such as a new VLAN ID, it only beeps.
- **Powered off:** a powered-off GPU node refuses connections, and open sessions drop when it
  powers off.

The [web terminal](ui.md#terminal) in the UI opens the same SSH sessions from the browser, over
port 8080.

## SONiC

```
show version | show interfaces status | show ip interfaces | show vlan brief
show interfaces portchannel | show mclag brief | show lldp table | show vrf
show vxlan tunnel | show vxlan vlanvnimap | show vxlan remotevtep
show ip route [vrf X] | show ip bgp summary [vrf X] | show bgp l2vpn evpn summary
show acl table | show acl rule | show qos interface <port> | show runningconfiguration all

config vlan add|del <vid>
config vlan member add [-u] <vid> <port|PortChannelN>     (-u = untagged)
config vlan member del <vid> <port>
config interface ip add|remove <ifname> <ip/len>
config interface vrf bind <ifname> <vrf>
config interface startup|shutdown <port>
config interface mtu <port> <mtu>
config vrf add|del <VrfName>
config portchannel add|del <PortChannelN> [--min-links N]
config portchannel member add|del <PortChannelN> <port>
config save -y
```

`config` commands are validated like RESTCONF writes, and errors are printed the way SONiC
prints them. For example, onboarding a tenant VLAN by hand:

```
admin@leaf1:~$ config vlan add 100
admin@leaf1:~$ config vlan member add -u 100 Ethernet0
admin@leaf1:~$ config vlan member add 100 Ethernet124
admin@leaf1:~$ show vlan brief
```

`show ip route` lists BGP routes as `B>*`, with ECMP next hops on continuation lines, and
`show ip bgp summary` shows each neighbour with its state and received prefixes.

## Junos

Operational mode:

```
show version | show interfaces terse | show security zones | show security policies
show security nat source|destination|static [rule all] | show route | show lldp neighbors
show system commit | show configuration [| display set]
... logical-system <name|all> | ... tenant <name|all>      (interfaces, zones, policies, route, nat)
set cli logical-system <name> | set cli tenant <name> | clear cli logical-system|tenant
```

Configuration mode (`configure`, or `configure exclusive` to lock):

```
set ... | delete ... | edit <path> | up | top
show [| compare] [| display set]
commit [check] [comment "..."] [and-quit]
rollback <n>
run show ...
exit
```

Pipes: `| match <re>`, `| except <re>`, `| count`.

```
root@fw1> configure
root@fw1# set security zones security-zone tenant-c interfaces xe-0/0/0.300
root@fw1# commit check
error: security-zone tenant-c: interface xe-0/0/0.300 is not configured
error: configuration check-out failed
root@fw1# set interfaces xe-0/0/0 unit 300 vlan-id 300
root@fw1# set interfaces xe-0/0/0 unit 300 family inet address 10.30.0.1/24
root@fw1# commit and-quit
commit complete
Exiting configuration mode
```

## Linux

On GPU nodes and hosts:

```
hostname | whoami | uname -a | uptime | cat /etc/os-release | lscpu | free -g | nproc
nvidia-smi [-L | topo -m | nvlink -s] | rocm-smi | lldpctl | ibv_devices
lsblk | nvme list
ip [-br] addr|link [show [dev X]] | ip route
ip addr add <cidr> dev <nic[.vlan]> | ip addr del <cidr> dev <nic> | ip addr flush dev <nic>
ip route add default via <gw> [dev <nic>] | ip route del default
ip link set dev <nic> mtu <n>
ip link add link <nic> name <nic>.<vid> type vlan id <vid>
ip link add <bond> type bond [mode 802.3ad|active-backup|balance-xor]
ip link set <nic> master <bond> | ip link set <nic> nomaster | ip link del <bond>
cat /proc/net/bonding/<bond>
mlnx_qos -i <nic> [--trust dscp|pcp] [--pfc 0,0,0,1,0,0,0,0]
echo 1 > /sys/class/net/<nic>/ecn/roce_np/enable/<prio>
ping [-c N] [-I nic] <ip|host> | traceroute <ip|host>
```

Pipes: `| grep [-i|-v] <re>`, `| head -n N`, `| tail -n N`, `| wc -l`.

- **`ping` and `traceroute`:** they ask the fabric engine, so they succeed or fail exactly as
  the reachability matrix says. `traceroute` lists the routing hops.
- **Bonds:** a bond's `/proc/net/bonding` file shows each member's LACP state, as computed by
  the [LAG model](lag-mclag.md).
