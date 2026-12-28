# 22. Failure testing and automation

## The problem

Every chapter had a section called "Breaking it", and the pattern was always the same: redundancy that isn't tested doesn't exist. The VLAN missing on a peer link, the wrong ESI, the gateway on only one switch. All of them look healthy until the day something
fails.

On real hardware you can't unplug every cable to find out. In a simulator you can, in seconds, on every commit.

## How it works

A fabric test has three parts:

1. **State what must be true**, including what must *not* be reachable.
2. **Break one thing at a time.**
3. **Compare, and restore.**

fabric-sim gives you a control API for this. Cables are unplugged with `/sim/links/<id>/down`, and snapshots saved and restored with `/sim/state`.

## Lab: unplug every cable

```sh
fabric-sim serve mclag-two-tier-fw
```

This fabric has bonded servers and an MCLAG pair, but how redundant is it really? Take each cable out in turn, count which connections are lost, and put it back:

```bash
matrix | sort > before.txt
curl -s "$S/sim/topology" | jq -r '.links[] | "\(.id) \(.a) \(.b)"' | while read -r id a b; do
  curl -s -X POST "$S/sim/links/$id/down" >/dev/null
  lost=$(matrix | sort | diff before.txt - | grep -c '^<')
  curl -s -X POST "$S/sim/links/$id/up" >/dev/null
  [ "$lost" = 0 ] || echo "$a -- $b: $lost endpoints lose something"
done
```

```output
sw1:Ethernet120 -- fw1:xe-0/0/0: 6 endpoints lose something
sw2:Ethernet120 -- fw2:xe-0/0/0: 6 endpoints lose something
fw2:xe-0/0/1 -- internet:eth0: 6 endpoints lose something
sw2:Ethernet112 -- storage1:eth0: 6 endpoints lose something
```

No server cable is on the list, and neither is one half of the peer link. What is left are the real single points of failure: the two firewalls, storage and the internet host each hang on one cable. Now you know what to
fix, or what risk you are accepting.

## Isolation under failure

Losing a connection is bad. *Gaining* one is worse: a failure must never connect two tenants. Look for new connections instead of lost ones:

```bash
pairs() { curl -s "$S/sim/reachability/matrix" | jq -r '.matrix | to_entries[] | .key as $a | .value | to_entries[] | select(.value) | "\($a) \(.key)"' | sort; }
pairs > before.txt
curl -s "$S/sim/topology" | jq -r '.links[].id' | while read -r id; do
  curl -s -X POST "$S/sim/links/$id/down" >/dev/null
  pairs | comm -13 before.txt - | sed "s/^/$id opened: /"
  curl -s -X POST "$S/sim/links/$id/up" >/dev/null
done
echo "done"
```

```output
done
```

Nothing opened.

## Snapshots

Setting up tenants takes time, and tests shouldn't depend on each other's leftovers. Save the state once and restore it before each test:

```bash
curl -s "$S/sim/state" > baseline.json
db sw1 'del(.VLAN_MEMBER)'
verdict gpu01 203.0.113.10
curl -s -X PUT "$S/sim/state" -H "$J" --data-binary @baseline.json >/dev/null
verdict gpu01 203.0.113.10
```

```output
gpu01 to 203.0.113.10 => BLOCKED: gpu01:bond0: 10.100.0.1 not reachable at L2 (ARP failed)
gpu01 to 203.0.113.10 => reachable
```

## In your own tests

The same thing in Python, for your CI pipeline:

```python
import httpx, pytest

SIM = httpx.Client(base_url="http://127.0.0.1:8080")

@pytest.fixture(autouse=True)
def restore():
    state = SIM.get("/sim/state").json()
    yield
    SIM.put("/sim/state", json=state)

def trace(src, dst, **kw):
    return SIM.post("/sim/reachability", json={"source": src, "destination": dst, **kw}).json()

def test_tenants_are_isolated_for_the_right_reason():
    t = trace("gpu01", "gpu02")
    assert not t["reachable"]
    assert "default deny" in t["reason"]          # not just "a cable is out"

@pytest.mark.parametrize("link", [x["id"] for x in SIM.get("/sim/topology").json()["links"] if "gpu01" in x["a"]])
def test_gpu01_survives_losing_a_cable(link):
    SIM.post(f"/sim/links/{link}/down")
    assert trace("gpu01", "203.0.113.10")["reachable"]
```

The first test asserts the **reason**. "Not reachable" is also what you get when the server is off, and then the test would pass for the wrong reason, and prove nothing.

## What the simulator can't tell you

It shows the state *before* and *after* a failure, not the seconds in between. It can't measure convergence, lost packets or performance under load. Use it to find configuration that is wrong, and use real hardware to measure how quickly
correct configuration reacts.

## What to remember

- Test every single failure, and look for connections gained as well as lost.
- Assert on reasons, not only on verdicts.
- Restore a snapshot between tests.

Reference: [Control API](control-api.md), [Testing](testing.md).
