# Testing with fabric-sim

The fabric engine turns "is the network correct?" into assertions you can run in CI: build a
fabric, run your onboarding against it, then assert the reachability matrix. fabric-sim's own test
suite works this way (`tests/`).

## Two ways to run it

### In-process (Python, fastest)

If your control plane is in Python, load a topology and talk to the apps in-process with
FastAPI's `TestClient`. No ports and no subprocess are needed, and each test gets a fresh fabric:

```python
import pytest
from fastapi.testclient import TestClient
from fabricsim.app import build_control_app
from fabricsim.simulator import Simulator

@pytest.fixture
def fabric():
    sim = Simulator.from_file("topologies/vlans-l2.yaml")      # or an example's path
    app = build_control_app(sim)
    ctl = TestClient(app)                                       # /sim/...
    dev = lambda name: TestClient(app, base_url=f"http://testserver/devices/{name}")
    return sim, ctl, dev

def test_tenants_are_isolated(fabric):
    sim, ctl, dev = fabric
    my_onboarding(dev)                                          # your code, given a client factory
    m = ctl.get("/sim/reachability/matrix").json()["matrix"]
    assert not m["gpu01:eth0"]["gpu02:eth0"]
```

Design your device drivers to accept a client, or a base URL, so tests can inject these clients.
`examples/tenant_isolation.py` takes a client factory for exactly this reason.

You can also query the engine directly: `sim.fabric.trace(...)`, `sim.fabric.matrix(...)`,
`sim.control_plane()`, `sim.lag()`.

### As a service (any language)

Run the container, then point your code at it:

```bash
docker run -d --name fabric -p 8080:8080 -p 9001-9300:9001-9300 -p 8300-8399:8300-8399 \
  -p 50050-50199:50050-50199 -p 2200-2399:2200-2399 ghcr.io/ams0/fabric-sim:0.6 serve evpn-vxlan
until curl -sf localhost:8080/sim/status >/dev/null; do sleep 1; done
```

In GitHub Actions, use it as a job service:

```yaml
jobs:
  e2e:
    runs-on: ubuntu-latest
    services:
      fabric:
        image: ghcr.io/ams0/fabric-sim:0.6
        ports: ["8080:8080", "9001-9010:9001-9010", "9100-9101:9100-9101", "9201-9208:9201-9208",
                "8300-8301:8300-8301", "50051-50052:50051-50052"]
        credentials: {username: "${{ github.actor }}", password: "${{ secrets.GITHUB_TOKEN }}"}
    steps:
      - uses: actions/checkout@v4
      - run: make e2e        # your onboarding + assertions against localhost
```

A service container runs the image's default command, which serves the [default topology](examples.md#default). To use
another example, apply it first:

```bash
curl -s localhost:8080/sim/examples/vlans-l2 | jq .spec \
  | curl -sf -X PUT 'localhost:8080/sim/topology/spec?preserve_state=false' \
         -H 'content-type: application/json' --data-binary @-
```

## Useful assertions

**Isolation and reachability** from the matrix:

```python
def check_groups(matrix, tenant_of, internet="internet:eth0"):
    """Same tenant reachable, different tenants not, everyone reaches the internet, nothing comes in."""
    wrong = []
    for a, row in matrix.items():
        for b, ok in row.items():
            want = (False if a == internet else True if b == internet else tenant_of[a] == tenant_of[b])
            if ok != want:
                wrong.append((a, b, ok))
    assert not wrong, wrong
```

**Why something fails:** assert on the trace reason, so a test fails for the right cause:

```python
t = ctl.post("/sim/reachability", json={"source": "gpu01", "destination": "10.200.0.15"}).json()
assert not t["reachable"] and "default deny" in t["reason"]
```

**NAT:** assert on what was delivered:

```python
t = ctl.post("/sim/reachability", json={"source": "gpu01", "destination": "203.0.113.10"}).json()
assert t["delivered"]["src"] == "203.0.113.1"
```

**RoCE backends:** assert lossless as well as reachable:

```python
r = ctl.get("/sim/reachability/matrix", params={"protocol": "roce"}).json()
for a, row in r["matrix"].items():
    for b, ok in row.items():
        if ok and "rdma" in a:
            assert r["lossless"][a][b], (a, b)
```

**Control plane:** every BGP session up after onboarding:

```python
s = ctl.get("/sim/routing").json()["sessions"]
assert all(x["state"] == "Established" for x in s), [x for x in s if x["state"] != "Established"]
```

## Failure tests

```python
ctl.post("/sim/links/link3/down")                      # unplug a cable
assert ctl.post("/sim/reachability", json={"source": "gpu01", "destination": "10.100.0.13"}).json()["reachable"]
ctl.post("/sim/devices/gpu02/power", json={"action": "off"})
```

Find link ids with `GET /sim/topology`, or match on the ends:

```python
link = next(l for l in ctl.get("/sim/topology").json()["links"] if l["a"] == "gpu01:eth0" or l["b"] == "gpu01:eth0")
```

## Keeping tests fast and independent

- **In-process:** build a fresh `Simulator` per test (milliseconds).
- **Against a service:** take a baseline snapshot after setup with `GET /sim/state`, and restore
  it before each test with `PUT /sim/state`. Alternatively, `POST /sim/reset` returns everything
  to the topology's day-0 config.
- **Big fabrics:** the matrix is all-pairs, so restrict it with `?devices=gpu01,gpu02,...` when
  you only care about a few nodes.
