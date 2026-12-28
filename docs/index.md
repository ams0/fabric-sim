# fabric-sim

fabric-sim simulates a GPU data-center fabric: **SONiC switches**, **Juniper SRX firewalls** and
**GPU nodes**. Each simulated device exposes its real management APIs. It is built for developing and testing
GPU-as-a-Service software (tenant onboarding, network isolation, multi-tenancy) without any
hardware.

Your software talks to the simulated devices exactly as it would talk to real ones:

| Device | Management interfaces |
|---|---|
| SONiC switch | management-framework RESTCONF (`sonic-*` YANG), gNMI, SONiC CLI over SSH |
| Juniper SRX | Junos REST API (`/rpc/...`), NETCONF over SSH (works with PyEZ / ncclient), Junos CLI over SSH |
| GPU node | Redfish BMC, a host agent API, a Linux shell over SSH (`nvidia-smi`, `ip`, bonds, `mlnx_qos`) |
| [Storage server](storage-servers.md) | the same as a GPU node, with drives in Redfish, `lsblk` and `nvme list` |
| host | a Linux shell and the agent API (stands in for the internet, storage, ...) |

## The fabric engine

What makes fabric-sim more than a set of API mocks is the **fabric engine**. After your software
has programmed the devices, the engine computes the data plane from their running configuration:
- VLANs and VXLAN VNIs;
- VRFs, connected and static routes, and BGP/EVPN;
- ECMP, ACLs, LAG/MCLAG;
- SRX zones, policies and NAT;
- cabling, link state and power.

You can then ask questions such as:

- *Can tenant A reach tenant B?* Ideally not, and the trace says which policy, ACL or missing
  route stops it.
- *Does every tenant node reach its gateway and the internet?* With the NAT translations it
  went through.
- *Is the RoCE path between two GPUs lossless end to end?* Checked per port: DSCP map, PFC,
  buffers, ECN, MTU.
- *What happens when this link, switch port or bond member goes down?*

Every answer comes with a hop-by-hop trace that explains it.

```
            your GPUaaS control plane
      (onboarding, isolation, failure handling)
          |              |               |
     RESTCONF/gNMI   REST/NETCONF    Redfish/agent        <- real vendor APIs
          |              |               |
   +------v------+ +-----v-----+ +-------v-------+
   | SONiC       | | SRX       | | GPU nodes,    |
   | switches    | | firewalls | | hosts         |
   +------+------+ +-----+-----+ +-------+-------+
          +--------------+---------------+
                         |
                 fabric engine  ->  reachability matrix, traces, RoCE checks,
                                    BGP sessions, routing tables
```

## Where to go next

- [Online demo](https://ams0.github.io/fabric-sim/demo/): try it now, with nothing to install. See
  [what the demo leaves out](getting-started.md#try-it-online).
- [Getting started](getting-started.md): install, run, and onboard your first two tenants.
- [The Fabric Handbook](book-index.md): what every feature is for and how it works, from VLANs to EVPN
  multihoming, route leaking and RoCE, with a lab for each.
- [Running in Docker](docker.md): the container image.
- [Web UI](ui.md): the topology designer, live state, terminal, routing and reachability.
- [Example topologies](examples.md): seven ready-made designs, from plain VLANs to EVPN with
  tenant VRFs.
- [Building a GPUaaS control plane](gpuaas-guide.md): how to use fabric-sim as the target of
  your own software, and [testing](testing.md) it in CI.

## Default credentials

| Device | API | SSH |
|---|---|---|
| SONiC | `admin` / `YourPaSsWoRd` | same |
| SRX | `root` / `Juniper123` | same |
| GPU node BMC (Redfish) | `root` / `0penBmc` | - |
| GPU node / host OS | agent API needs no login | `ubuntu` / `ubuntu` |

Each device can override these in the topology (`auth`, `ssh`); see
[Writing topologies](topologies.md#common-fields).
