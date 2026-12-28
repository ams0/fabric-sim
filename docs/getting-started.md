# Getting started

## Try it online

The [online demo](https://ams0.github.io/fabric-sim/demo/) is the latest `main`, running entirely in your
browser: the topology designer, device terminals, routing, reachability and traces all work, on any of the
example topologies. The first visit downloads about 10 MB.

There is no server behind it, so the vendor APIs (RESTCONF, gNMI, Junos REST, NETCONF, Redfish), real SSH and
the BMC console are not reachable. Changes stay in your tab and are gone when you reload. For everything else,
install it.

## Install

You need Python 3.11 or newer. Node.js 20+ is only needed to build the web UI from source.

```bash
git clone https://github.com/ams0/fabric-sim && cd fabric-sim
pip install -e '.[dev]'
(cd ui && npm ci && npm run build)     # builds the UI into fabricsim/ui_dist (once)
```

Prefer containers? The image has everything built in. See [Running in Docker](docker.md).

## Run it

```bash
fabric-sim serve                        # the default topology: 64 B300 GPUs in 8 servers
fabric-sim serve evpn-vxlan             # an example topology, by name
fabric-sim serve my-pod.yaml            # your own topology file
fabric-sim examples                     # list the example topologies
```

`serve` prints where everything listens:

```
fabric-sim 'b300-pod': UI http://127.0.0.1:8080/ui/   API docs http://127.0.0.1:8080/docs
  leaf1        sonic     http :9001  gnmi :50051  ssh :2201              /devices/leaf1
  leaf2        sonic     http :9002  gnmi :50052  ssh :2202              /devices/leaf2
  backend1     sonic     http :9011  gnmi :50061  ssh :2205              /devices/backend1
  gpu01        gpu_node  http :9201  ssh :2221                           /devices/gpu01
  ...
```

- **UI and control API:** http://127.0.0.1:8080/ui/ for the UI; `http://127.0.0.1:8080/sim/...`
  for the [control API](control-api.md).
- **Each device's own port:** its vendor API on its HTTP port, NETCONF and gNMI on theirs, and
  a CLI on its SSH port, all on the simulator host ("same IP, different port").
- **The same APIs through 8080:** every device is also mounted under
  `http://127.0.0.1:8080/devices/<name>/...`, convenient when only one port is reachable.
- **OpenAPI docs:** every app, the control API and each device, serves its own at `/docs`.

Useful `serve` options:

| Option | Default | |
|---|---|---|
| `--host` | `$FABRIC_SIM_HOST` or `127.0.0.1` | listen address for the UI and every device port; `0.0.0.0` to accept remote clients |
| `--port` | `8080` | UI and control API port |
| `--no-device-ports` | off | don't open per-device ports; devices are only reachable under `/devices/<name>` |
| `--log-level` | `warning` | uvicorn log level |

## Your first tenants

The [default topology](examples.md#default) is configured already. To onboard tenants yourself, start the
`starter` topology instead:

```bash
fabric-sim serve starter
```

It is a small pod: 1 spine, 2 leaves, an SRX at the border, 4 GPU nodes and an
"internet" host. Its devices start with factory configuration.

```
                 spine1
                /      \
           leaf1        leaf2 ---- fw1 ---- internet
           /   \        /   \
       gpu01  gpu02  gpu03  gpu04
```

`examples/tenant_isolation.py` plays the role of a GPUaaS control plane: using only the vendor
APIs it creates two tenants, each with a VLAN stretched over VXLAN and its own zone on the SRX,
and gives the nodes their addresses. It then asks the fabric engine for a reachability matrix:

```bash
python examples/tenant_isolation.py
```

```
reachability (row -> column):
                     gpu01:eth0      gpu02:eth0      gpu03:eth0      gpu04:eth0   internet:eth0
     gpu01:eth0               -              no             yes              no             yes
     gpu02:eth0              no               -              no             yes             yes
     gpu03:eth0             yes              no               -              no             yes
     gpu04:eth0              no             yes              no               -             yes
  internet:eth0              no              no              no              no               -

gpu01 -> gpu02: fw1: no policy matched tenant-a -> tenant-b (default deny)
```

Open the UI's **Reachability** page to see the same matrix, and click a cell for the trace.

## Poke at a device

Still with the `starter` topology:

```bash
# SONiC RESTCONF on leaf1's own port
curl -u admin:YourPaSsWoRd http://127.0.0.1:9002/restconf/data/sonic-vlan:sonic-vlan

# the SRX's committed configuration as set commands
curl -u root:Juniper123 'http://127.0.0.1:9100/rpc/get-configuration@format=set@database=committed'

# a GPU node's GPUs, from the host agent
curl http://127.0.0.1:9201/agent/v1/gpus

# a shell on leaf1 (password YourPaSsWoRd)
ssh -p 2202 admin@localhost
```

SSH ports are on the machine running fabric-sim. The `mgmt_ip` shown for a device is part of
its simulated configuration and is not reachable. See [SSH and the CLIs](ssh-cli.md).

## Next steps

- Load a fully configured design from [Example topologies](examples.md).
- Learn what the engine checks in [How the fabric engine works](fabric-engine.md).
- Wire up your own code: [Building a GPUaaS control plane](gpuaas-guide.md).
