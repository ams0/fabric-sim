# Running in Docker

CI publishes a ready-to-run image to the GitHub Container Registry for `linux/amd64` and
`linux/arm64` (Apple Silicon runs it natively). It contains the UI, the control API, every device
simulator, the example topologies and these docs.

```bash
docker login ghcr.io        # while the repository is private: a PAT with read:packages
docker run --rm -p 8080:8080 -p 9001-9300:9001-9300 -p 8300-8399:8300-8399 \
  -p 50050-50199:50050-50199 -p 2200-2399:2200-2399 ghcr.io/ams0/fabric-sim:latest
```

Then open http://localhost:8080/ui/.

## Tags

| Tag | |
|---|---|
| `X.Y.Z`, `X.Y` | releases (see [Releasing](development.md#releasing)) |
| `latest` | the default branch |
| `sha-<short>` | a specific commit |

## Choosing a topology

Everything after the image name is passed to `fabric-sim`. In these commands `<ports>` stands
for the `-p` flags above and `$IMAGE` for `ghcr.io/ams0/fabric-sim:latest`:

```bash
docker run --rm <ports> $IMAGE                          # default topology
docker run --rm <ports> $IMAGE serve evpn-vxlan         # an example topology
docker run --rm <ports> -v $PWD/pod.yaml:/app/pod.yaml $IMAGE serve pod.yaml   # your own file
docker run --rm <ports> $IMAGE --log-level info         # a leading option implies "serve"
docker run --rm $IMAGE examples                         # list the examples
```

The image sets `FABRIC_SIM_HOST=0.0.0.0`, so the servers listen on all interfaces without
`--host`. You can also pick or switch topologies at runtime from the UI (*Examples*, *Import*,
*Generate*) without restarting the container.

## Ports

| Range | What |
|---|---|
| `8080` | UI, control API (`/sim`), docs, every device under `/devices/<name>` |
| `9001-9300` | each device's own HTTP API (SONiC RESTCONF, SRX REST, Redfish + agent) |
| `8300-8399` | SRX NETCONF over SSH |
| `50050-50199` | SONiC gNMI |
| `2200-2399` | device CLIs over SSH |

These are the ranges used by the examples and the generator. If your topology uses other ports,
publish those instead.

On Docker Desktop for Mac every published port adds startup time. You can publish only what a
topology uses. For the default topology:

```bash
docker run --rm -p 8080:8080 -p 9001-9003:9001-9003 -p 9100:9100 -p 9201-9204:9201-9204 \
  -p 8300:8300 -p 50051-50053:50051-50053 -p 2201-2230:2201-2230 ghcr.io/ams0/fabric-sim:latest
```

Only port 8080 is strictly required: all device APIs are also reachable under
`http://localhost:8080/devices/<name>/`, and the UI's terminal works through 8080 too.

> **zsh (the macOS default shell) does not split variables into words.** A `PORTS="-p ... -p ..."`
> variable expanded as `$PORTS` reaches Docker as a single argument and fails with
> `invalid IP address`. Write the flags inline, use `${=PORTS}`, or use a bash array.

## Connecting to devices

Device ports are published on the Docker host, so from your machine:

```bash
ssh -p 2202 admin@localhost                       # SONiC leaf1
curl -u admin:YourPaSsWoRd http://localhost:9002/restconf/data/sonic-vlan:sonic-vlan
curl http://localhost:8080/devices/gpu01/agent/v1/gpus
```

The management IPs in the topology (`mgmt_ip`) are simulated and not routable.

## Environment variables

| Variable | Default in the image | |
|---|---|---|
| `FABRIC_SIM_HOST` | `0.0.0.0` | default `--host` |
| `FABRIC_SIM_TOPOLOGIES` | `/app/topologies` | where example topologies are found |
| `FABRIC_SIM_DOCS` | `/app/docs` | where these docs are found |

## Health and lifecycle

- **Health check:** the image polls `GET /sim/status`.
- **Stopping:** `Ctrl-C` and `docker stop` shut down cleanly.
- **No persistence:** state lives in memory. Use `GET /sim/state` to snapshot it, `PUT /sim/state`
  to restore it, or export the topology from the UI.

## Building the image yourself

```bash
docker build -t fabric-sim .
```

The UI is built in a separate stage on the build platform, then copied into the Python image.
