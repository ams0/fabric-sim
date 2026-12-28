# Control API

The control API runs on the main port (8080 by default) under `/sim`. It manages the simulator
itself: the topology, failure injection, power, reachability, routing state and snapshots. The UI
uses only this API. Interactive OpenAPI docs are at `http://<host>:8080/docs`.

It is not a vendor API: your GPUaaS software should program devices through their own APIs
([SONiC](sonic.md), [SRX](srx.md), [GPU nodes](gpu-nodes.md)). Use the control API from tests,
CI and tooling.

No authentication is required.

## Topology

| Method and path | |
|---|---|
| `GET /sim/topology` | name, devices (summary) and links with their state |
| `GET /sim/topology/spec` | the topology spec currently running |
| `PUT /sim/topology/spec?preserve_state=true` | hot-apply a new spec (JSON body); returns `{"status", "generation", "devices", "links"}` |
| `POST /sim/topology/validate` | check a spec without applying it: `{"valid": true, "devices": 9, "links": 8}` or `{"valid": false, "error": "..."}` |
| `GET /sim/catalog` | SKUs, models, versions, GPU catalog and NIC presets per device type |
| `GET /sim/version` | `{"version": "0.10.0", "unreleased": false}`; `unreleased` is true on a build with changes that are in no release yet (see the [changelog](changelog.md)) |
| `POST /sim/generate` | build a leaf/spine spec from parameters (see [Pod generator](generator.md)); does not apply it |
| `GET /sim/examples` | example topologies: `id`, `title`, `description`, device counts |
| `GET /sim/examples/{id}` | one example with its `spec` |

`preserve_state` keeps each device's live configuration unless its day-0 config changed (see
[Day-0 configuration and Apply](topologies.md#day-0-configuration-and-apply)). An invalid spec
returns 400 with the reason.

```bash
# apply an example, starting every device from its day-0 config
curl -s localhost:8080/sim/examples/evpn-vxlan | jq .spec \
  | curl -s -X PUT 'localhost:8080/sim/topology/spec?preserve_state=false' \
         -H 'content-type: application/json' --data-binary @-
```

## Devices and status

| Method and path | |
|---|---|
| `GET /sim/status` | everything the UI needs: name, generation, and per device its ports, logins, interfaces (admin/oper state, peer, link, LAG) and listener state |
| `GET /sim/devices` | device summaries |
| `GET /sim/devices/{name}` | one device: ports, credentials, interfaces, and per type the hardware, power and OS state, GPUs and NICs |
| `GET /sim/devices/{name}/config` | running configuration: `{"format": "config_db", "config_db": {...}}` for SONiC, `{"format": "junos-set", "committed": "...", "candidate": "..."}` for the SRX |
| `POST /sim/devices/{name}/power` | GPU nodes and storage servers: `{"action": "on" \| "off" \| "cycle"}` |
| `POST /sim/devices/{name}/roce-qos` | SONiC: load the lossless RoCE template on every cabled port, or `{"ports": [...]}` |
| `WS /sim/devices/{name}/terminal?cols=80&rows=24` | the browser terminal (see below) |

## Failure injection

| Method and path | |
|---|---|
| `POST /sim/links/{id}/down`, `POST /sim/links/{id}/up` | unplug or replug a cable; returns `{"id", "a", "b", "up"}` |
| `POST /sim/devices/{name}/power` | power a GPU node or storage server off or on |

Link ids are in `GET /sim/topology` (`link0`, `link1`, ... unless the topology names them). To
shut a port administratively instead, use the device's own API (`PORT|EthernetN admin_status
down`, `config interface shutdown`).

## Reachability

### `POST /sim/reachability`

```json
{"source": "gpu01", "destination": "10.200.0.11", "protocol": "tcp", "port": 22}
```

- **Source:** a device, `device:nic`, or an IP address.
- **Destination:** an IP address, or a device.
- **Protocol:** `icmp` (default), `tcp`, `udp`, `roce` or `nvlink` (between GPU nodes, by name); `port`
  applies to TCP/UDP.

It returns the trace described in
[How the fabric engine works](fabric-engine.md#a-trace): `reachable`, `reason`, `forward`,
`return`, `path`, `nat`, `delivered`, and `roce` for RoCE.

### `GET /sim/reachability/matrix`

| Parameter | |
|---|---|
| `protocol` | `icmp` (default), `tcp`, `udp`, `roce`, `nvlink` |
| `port` | for TCP/UDP |
| `devices` | comma-separated device names to restrict the endpoints |

```json
{"endpoints": [{"id": "gpu01:eth0", "ip": "10.100.0.11/24"}, {"id": "gpu02:eth0", "ip": "10.200.0.12/24"}],
 "matrix": {"gpu01:eth0": {"gpu02:eth0": false}, "gpu02:eth0": {"gpu01:eth0": false}}}
```

With `protocol=roce` there is also `"lossless": {src: {dst: bool}}`. With `protocol=nvlink` the endpoints are the GPU
nodes, with their `nvlink_domain` and an empty `ip`.

### `GET /sim/l3-interfaces`

Every L3 interface the engine computed, with its device, kind (`endpoint`, `svi`, `routed`,
`loopback`, `srx`), address, L2 domain and VRF. It is useful for debugging "ARP failed".

## Routing

| Method and path | |
|---|---|
| `GET /sim/routing` | `{"enabled": bool, "sessions": [...]}`: every BGP session with device, neighbor, peer, type, AS numbers, state, reason, address families and received prefixes |
| `GET /sim/devices/{name}/routing` | `{"enabled", "sessions", "rib": {vrf: [routes]}, "remote_vteps": {vni: [...]}}`; each route has prefix, protocol, next hops and AS path |

## State

| Method and path | |
|---|---|
| `GET /sim/state` | a snapshot of every device's live state (`{"devices": {...}, "links": {id: up}}`) |
| `PUT /sim/state` | restore a snapshot taken from the same topology |
| `POST /sim/reset` | return every device to its day-0 configuration and replug every cable |

Snapshots make tests fast and independent: build a baseline once, then restore it before each
test (see [Testing](testing.md)).

## Device APIs through the control port

Every device's own API is also mounted under `/devices/<name>/...`, for example
`http://127.0.0.1:8080/devices/leaf1/restconf/data/sonic-vlan:sonic-vlan` or
`http://127.0.0.1:8080/devices/gpu01/redfish/v1/Systems/1`. Each device has OpenAPI docs at
`/devices/<name>/docs`.

## Terminal WebSocket

`WS /sim/devices/{name}/terminal?cols=&rows=` connects a browser to the device's CLI.
- **Client to server:** JSON text frames, `{"type": "input", "data": "..."}` and
  `{"type": "resize", "cols": 120, "rows": 40}`.
- **Server to client:** raw terminal output.
- **Transport:** a real SSH session to the device's `ssh_port` when it has one, otherwise the
  in-process CLI.

## Documentation

| Method and path | |
|---|---|
| `GET /sim/docs` | the documentation table of contents: sections with page slugs and titles |
| `GET /sim/docs/{slug}` | one page as Markdown: `{"slug", "title", "markdown"}` |

These serve the pages you are reading; the UI renders them under *Docs*.
