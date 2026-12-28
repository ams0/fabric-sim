# 19. RoCE and lossless Ethernet

## The problem

When GPUs in different servers train a model together, they exchange data constantly, and all of them wait for the slowest transfer. To make that fast, network cards write straight into the other server's
memory (**RDMA**), without involving either CPU. **RoCEv2** is RDMA over ordinary Ethernet and IP.

RDMA was designed for networks that never lose packets. Ethernet drops packets whenever a queue is full, and for RDMA one lost packet can mean sending a large part of the transfer again. So the
network has to be made **lossless**.

What makes this hard to operate is that a mistake doesn't break anything. The path works, only slower, and you find out weeks later from disappointing training times.

## How it works

Several mechanisms work together, and all of them are needed on every device along the path:

| Mechanism | What it does |
|---|---|
| **DSCP marking** | the sender labels RoCE packets (value 26), so switches can recognise them |
| **Classification** | the switch maps the label to a traffic class with its own queue |
| **PFC** (priority flow control) | when that queue fills, the switch tells its neighbour to pause *this class only*, instead of dropping |
| **Lossless buffers** | reserved space for packets still on their way when the pause is sent |
| **ECN** | marks packets *before* the queue is full; the receiver tells the sender to slow down |
| **MTU** | large frames all the way, because one smaller port cuts throughput or drops packets |

ECN is there to keep queues short, and PFC is the emergency brake. A network that depends on PFC alone works, but pauses spread from switch to switch and can stop traffic that has nothing to do with the cause. The **PFC watchdog** limits the damage.

### Rails

A server has several backend cards. In a **rail-optimised** design, card 0 of every server connects to the same switch, "rail 1", card 1 to rail 2, and so on. GPUs with the same number are then one switch apart, which suits the way training
software communicates.

### In the simulator

fabric-sim doesn't simulate queues. It checks the *configuration* of every port along the path, and reports each check. A path is `lossless` if no check fails.

## Lab: check a rail

```sh
fabric-sim serve frontend-backend-roce
```

Define a short function that shows the verdict and the checks that aren't `ok`:

```bash
roce() {
  curl -s "$S/sim/reachability" -H "$J" -d "{\"source\":\"$1\",\"destination\":\"$2\",\"protocol\":\"roce\"}" |
    jq -r '"reachable \(.reachable), lossless \(.roce.lossless), \(.roce.checks | length) checks",
           (.roce.checks[]? | select(.severity != "ok") | "  \(.severity): \(.device) \(.where) \(.check): \(.detail)")'
}
roce gpu01:rdma0 gpu03:rdma0
```

```output
reachable true, lossless true, 15 checks
```

gpu01 and gpu03 are both tenant A. Every check passes. Now the same servers over their *frontend* cards:

```bash
roce gpu01:eth0 gpu03:eth0
```

```output
reachable true, lossless false, 22 checks
  fail: gpu01 eth0 trust: sender NIC trusts pcp - DSCP-based PFC needs `trust dscp`
  fail: gpu01 eth0 pfc: sender NIC PFC priorities none (RoCE uses 3)
  warn: gpu01 eth0 ecn: sender NIC ECN/DCQCN disabled
  warn: gpu01 eth0 mtu: sender NIC MTU 1500 (RoCE 4096-byte MTU needs >= 4200)
  fail: sw1 Ethernet0 dscp_to_tc: no dscp_to_tc_map: RoCE traffic lands in TC 0 (lossy)
  fail: sw1 Ethernet0 pfc_ingress: ingress PFC on no priorities (needs 0)
  fail: sw1 Ethernet0 lossless_buffer: PG 0 buffer profile missing - no xoff headroom, frames are dropped under congestion
  fail: sw1 Ethernet124 pfc_egress: egress PFC on no priorities (needs 0 to honour pause frames)
  warn: sw1 Ethernet124 ecn: queue 0 has no WRED/ECN profile - no congestion signalling (DCQCN)
  fail: sw2 Ethernet124 dscp_to_tc: no dscp_to_tc_map: RoCE traffic lands in TC 0 (lossy)
  fail: sw2 Ethernet124 pfc_ingress: ingress PFC on no priorities (needs 0)
  fail: sw2 Ethernet124 lossless_buffer: PG 0 buffer profile missing - no xoff headroom, frames are dropped under congestion
  fail: sw2 Ethernet0 pfc_egress: egress PFC on no priorities (needs 0 to honour pause frames)
  warn: sw2 Ethernet0 ecn: queue 0 has no WRED/ECN profile - no congestion signalling (DCQCN)
  fail: gpu03 eth0 trust: receiver NIC trusts pcp - DSCP-based PFC needs `trust dscp`
  fail: gpu03 eth0 pfc: receiver NIC PFC priorities none (RoCE uses 3)
  warn: gpu03 eth0 ecn: receiver NIC ECN/DCQCN disabled
  warn: gpu03 eth0 mtu: receiver NIC MTU 1500 (RoCE 4096-byte MTU needs >= 4200)
```

It is reachable, but lossy: nobody configured QoS there. That is right for a frontend, and wrong if a training job picks that interface by accident. It happens more often than you would think.

## Breaking it, silently

None of these stops a ping.

**One port forgot PFC.** gpu03 is on rail1's Ethernet8:

```bash
db rail1 '.PORT_QOS_MAP.Ethernet8 |= del(.pfc_enable)'
verdict gpu01:rdma0 gpu03:rdma0
roce gpu01:rdma0 gpu03:rdma0
```

```output
gpu01:rdma0 to gpu03:rdma0 => reachable
reachable true, lossless false, 15 checks
  fail: rail1 Ethernet8 pfc_egress: egress PFC on no priorities (needs 3 to honour pause frames)
```

**A smaller MTU on one port:**

```bash
reset_lab
db rail1 '.PORT.Ethernet8.mtu = "1500"'
roce gpu01:rdma0 gpu03:rdma0
```

```output
reachable true, lossless false, 15 checks
  fail: rail1 Ethernet8 mtu: port MTU 1500 vs host MTU 9000
```

**The server trusts the wrong label.** The switches are fine, but after a reinstall the card is back to its defaults:

```bash
reset_lab
curl -s -X PUT "$S/devices/gpu01/agent/v1/nics/rdma0/qos" -H "$J" -d '{"trust": "pcp", "pfc": [], "ecn": false}' >/dev/null
roce gpu01:rdma0 gpu03:rdma0
```

```output
reachable true, lossless false, 15 checks
  fail: gpu01 rdma0 trust: sender NIC trusts pcp - DSCP-based PFC needs `trust dscp`
  fail: gpu01 rdma0 pfc: sender NIC PFC priorities none (RoCE uses 3)
  warn: gpu01 rdma0 ecn: sender NIC ECN/DCQCN disabled
```

Fix it in the server's shell, with the tool you would really use:

```console
ubuntu@gpu01:~$ mlnx_qos -i rdma0 --trust dscp --pfc 0,0,0,1,0,0,0,0
DCBX mode: OS controlled
Priority trust state: dscp
Cable len: 7m
PFC configuration:
	priority    0   1   2   3   4   5   6   7
	enabled     0   0   0   1   0   0   0   0
ECN (roce_np/rp): disabled
RoCE DSCP: 26
ubuntu@gpu01:~$ echo 1 > /sys/class/net/rdma0/ecn/roce_np/enable/3
```

```bash
roce gpu01:rdma0 gpu03:rdma0
```

```output
reachable true, lossless true, 15 checks
```

## Loading the template

You don't have to write the QoS tables by hand. `POST /sim/devices/<switch>/roce-qos` loads a complete lossless template on every cabled port, and `roce_qos: all` in the topology does the same at boot. See
[The lossless template](roce.md#the-lossless-template).

## Checking the whole cluster

The matrix for RoCE says of every pair whether it is lossless:

```bash
curl -s "$S/sim/reachability/matrix?protocol=roce" |
  jq -r '[.lossless | to_entries[] | .key as $a | .value | to_entries[] | select(.value) | "\($a) -> \(.key)"] | .[]'
```

```output
gpu01:rdma0 -> gpu03:rdma0
gpu01:rdma1 -> gpu03:rdma1
gpu02:rdma0 -> gpu04:rdma0
gpu02:rdma1 -> gpu04:rdma1
gpu03:rdma0 -> gpu01:rdma0
gpu03:rdma1 -> gpu01:rdma1
gpu04:rdma0 -> gpu02:rdma0
gpu04:rdma1 -> gpu02:rdma1
```

Only pairs of the same tenant on the same rail. Run this after every change to the backend, and before you hand servers to a tenant.

## What to remember

- Lossless is a property of the *whole path*, NICs included.
- Mistakes show as poor performance, not as errors, so check the configuration.
- After reinstalling a server, check its NIC settings again.

Reference: [RoCE and lossless QoS](roce.md).
