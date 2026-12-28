# RoCE and lossless QoS

GPU backend networks carry RDMA over Converged Ethernet (RoCEv2), which needs a **lossless**
path: PFC on the RoCE priority at every hop, lossless buffers, ECN for congestion control
(DCQCN), and consistent MTUs. One misconfigured port makes the path lossy, which on real
hardware means poor training performance rather than an error.

fabric-sim checks this chain. Use `protocol: roce` in a trace, or pick **RoCEv2** on the
Reachability page.

## What is checked

A RoCE trace is a UDP/4791 trace (that is what firewalls and ACLs match) that also records every
physical switch port it crosses. Each check is reported with a severity: `ok`, `warn`
(degrades performance) or `fail` (the path is lossy):

| Where | Check | Severity if wrong |
|---|---|---|
| sending and receiving NIC | trusts DSCP (`trust dscp`) | fail |
| | PFC enabled on the RoCE priority | fail |
| | ECN / DCQCN enabled | warn |
| | MTU ≥ 4200 (4096-byte RoCE MTU) | warn |
| every switch ingress port | `dscp_to_tc_map` maps the RoCE DSCP (26) to a traffic class | fail |
| | `pfc_enable` includes that class | fail |
| | a lossless (`xoff`) buffer profile on its priority group | fail |
| | port MTU ≥ host MTU | fail |
| every switch egress port | `pfc_enable` includes the class | fail |
| | a WRED profile with ECN on the queue | warn |
| | port MTU ≥ host MTU | fail |
| any firewall in the path | RoCE through a firewall | fail |

The result has `lossless` (no `fail`), `ecn` (ECN end to end), the DSCP and priority, and the
list of checks:

```json
"roce": {"lossless": true, "ecn": true, "dscp": 26, "priority": 3,
         "checks": [{"device": "rail1", "where": "Ethernet0", "check": "pfc_ingress", "ok": true,
                     "severity": "ok", "detail": "..."}, ...]}
```

In the matrix, ✓ means lossless and ! means reachable but lossy. Click a ! cell to see the failed
checks first.

## The lossless template

You rarely want to write the QoS tables by hand. fabric-sim ships a reference template:
- `DSCP_TO_TC_MAP`: DSCP 26 and 24 → TC 3, 48 → 6, 46 → 5, everything else → 1;
- `TC_TO_QUEUE_MAP`, `TC_TO_PRIORITY_GROUP_MAP`: TCs 3 and 4 → lossless priority groups;
- `PORT_QOS_MAP`: the maps plus `pfc_enable: "3,4"` on every listed port;
- `BUFFER_POOL`, `BUFFER_PROFILE`, `BUFFER_PG`: a lossless pool and profile (with `xoff`) on
  PG 3-4, lossy on PG 0;
- `WRED_PROFILE` `AZURE_LOSSLESS` with `ecn: ecn_all` on queues 3-4, DWRR schedulers;
- `PFC_WD`: the PFC watchdog on every port.

Load it with any of:
- **Topology:** `roce_qos: [Ethernet0, Ethernet4]` (or `all`) on a SONiC device;
- **Generator:** every [backend design](generator.md#backend-designs) has it, and so does
  `fabric-sim generate --backend-fabric --roce-qos`;
- **UI:** the inspector's Live tab, *Apply RoCE QoS template*;
- **API:** `POST /sim/devices/<switch>/roce-qos`: every cabled port, or `{"ports": [...]}`.

And on the NICs:

```bash
curl -X PUT http://127.0.0.1:9201/agent/v1/nics/rdma0/qos -H 'content-type: application/json' \
     -d '{"trust": "dscp", "pfc": [3], "ecn": true, "roce_dscp": 26}'
# or in the shell
mlnx_qos -i rdma0 --trust dscp --pfc 0,0,0,1,0,0,0,0
echo 1 > /sys/class/net/rdma0/ecn/roce_np/enable/3
```

or in the topology: `qos: {trust: dscp, pfc: [3], ecn: true, roce_dscp: 26}` on the NIC.

## Typical backend design

A rail-optimised backend: backend NIC *i* of every node connects to rail switch *i*. Tenants are
isolated by giving each tenant its own VLAN per rail. See
[`frontend-backend-roce`](examples.md#frontend-backend-roce), or generate one at scale:

```bash
fabric-sim generate --leaves 4 --gpus-per-leaf 8 --gpu-model B300 --nic-profile hgx-8rail-800g \
    --backend-fabric --roce-qos > pod.yaml
fabric-sim serve pod.yaml &
python examples/backend_rail_roce.py
```

## Not modelled

Congestion itself (queue depths, PFC storms, pause propagation, DCQCN rate control) is not
simulated. The checks verify that the *configuration* is correct for a lossless path.
