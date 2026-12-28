"""The example topologies in topologies/: each loads cleanly and behaves as its header says."""

import pytest
import yaml
from conftest import ROOT, SONIC

from fabricsim.devices.sonic import SonicSwitch
from fabricsim.devices.srx import SrxFirewall
from fabricsim.examples import list_examples
from fabricsim.simulator import Simulator

TOPOS = sorted(p.stem for p in (ROOT / "topologies").glob("*.yaml"))


def load(name: str) -> Simulator:
    return Simulator.from_file(ROOT / "topologies" / f"{name}.yaml")


def matrix(sim, protocol="icmp", only=None):
    m = sim.fabric.matrix(protocol=protocol)
    out = {(a, b): v for a, row in m["matrix"].items() for b, v in row.items()
           if not only or (only in a and only in b)}
    return out, m


def check_groups(sim, groups: dict[str, str], internet: str | None = "internet:eth0", protocol="icmp", only=None):
    """Same group reachable, different groups not; every group reaches the internet, never back."""
    res, _ = matrix(sim, protocol, only)
    wrong = []
    for (a, b), v in res.items():
        if a == internet:
            want = False
        elif b == internet:
            want = True
        else:
            want = groups[a] == groups[b]
        if v != want:
            wrong.append((a, b, v))
    assert not wrong, wrong


@pytest.mark.parametrize("name", TOPOS)
def test_example_loads_clean(name):
    sim = load(name)
    for d in sim.devices.values():
        if isinstance(d, SonicSwitch):
            assert d.validate(d.config_db, d.port_names) == [], d.name
        if isinstance(d, SrxFirewall):
            assert d.commit_check(d.committed) == [], d.name
    sessions = sim.control_plane().sessions if sim.control_plane() else []
    assert all(s.state == "Established" for s in sessions), [(s.device, s.peer, s.reason) for s in sessions]
    lag = sim.lag()
    assert all(v["state"] == "up" for v in lag.mclag.values())
    assert all(v["state"] in ("bundled", "active", "backup") for v in lag.port_state.values())
    gpus = [d for d in sim.devices.values() if d.type == "gpu_node"]
    if name not in ("default", "starter"):
        assert 4 <= len(gpus) <= 8
        assert sum(d.type == "srx" for d in sim.devices.values()) == 2
        assert sum(d.type == "sonic" and not d.spec.get("backend") for d in sim.devices.values()) == 2


def tenants(sim, nets: dict[str, str]) -> dict[str, str]:
    """endpoint id -> tenant, by address prefix."""
    out = {}
    for i in sim.fabric.model().ifs:
        if i.kind == "endpoint":
            out[i.id] = next((t for p, t in nets.items() if str(i.ip.ip).startswith(p)), i.id)
    return out


def test_default_b300_pod():
    """64 GPUs on a lossless 800G backend, 8 servers multihomed to both frontend leaves."""
    sim = load("default")
    gpus = [d for d in sim.devices.values() if d.type == "gpu_node"]
    assert len(gpus) == 8 and {(d.spec["gpu_model"], d.spec["gpus"]) for d in gpus} == {("B300", 8)}
    res, m = matrix(sim, "roce", only="rdma")
    assert len(res) == 64 * 56 and all(res.values())  # every GPU NIC to those of the 7 other servers
    assert all(v for a, row in m["lossless"].items() for b, v in row.items() if "rdma" in a and "rdma" in b)
    res, _ = matrix(sim)
    assert all(v == (("bond0" in a) == ("bond0" in b)) for (a, b), v in res.items())  # the networks are separate
    # non-blocking: as much bandwidth between the backend switches as to the NICs of each
    cables = [{e.partition(":")[0] for e in link} for link in sim.topology["links"]]
    assert cables.count({"backend1", "backend2"}) == sum("backend1" in c for c in cables) / 2 == 32


def test_default_b300_pod_survives_losing_a_leaf_link():
    sim = load("default")
    next(x for x in sim.links if x.a == ("gpu01", "eth0")).up = False
    for t in (sim.fabric.trace("gpu01", "gpu02"), sim.fabric.trace("gpu02", "gpu01")):
        assert t["reachable"], t["reason"]


def test_trace_from_a_device_uses_the_right_nic():
    sim = load("default")
    assert sim.fabric.trace("gpu01", "gpu02")["delivered"]["to"] == "gpu02:bond0"
    assert sim.fabric.trace("gpu01", "172.16.3.12")["delivered"]["src"] == "172.16.3.11"


def test_vlans_l2():
    sim = load("vlans-l2")
    check_groups(sim, tenants(sim, {"10.100.": "a", "10.200.": "b"}))
    t = sim.fabric.trace("internet", "203.0.113.80", "tcp", 443)
    assert t["reachable"] and t["delivered"] == {"to": "gpu01:eth0", "src": "203.0.113.10", "dst": "10.100.0.11",
                                                 "port": 8443}
    t = sim.fabric.trace("gpu04", "203.0.113.10")
    assert t["reachable"] and t["delivered"]["src"] == "203.0.113.2"  # fw2's SNAT


def test_mclag_two_tier_fw():
    sim = load("mclag-two-tier-fw")
    res, _ = matrix(sim)
    a, b = [f"gpu0{i}:bond0" for i in (1, 2, 3)], [f"gpu0{i}:bond0" for i in (4, 5, 6)]
    for x in a + b:
        assert res[(x, "storage1:eth0")] and res[(x, "internet:eth0")]
        assert not res[("storage1:eth0", x)] and not res[("internet:eth0", x)]
        for y in a + b:
            if x != y:
                assert res[(x, y)] == ((x in a) == (y in a)), (x, y)
    t = sim.fabric.trace("gpu01", "203.0.113.10")
    assert [h["device"] for h in t["forward"] if "policy" in h["action"]] == ["fw1", "fw2"]
    assert t["delivered"]["src"] == "203.0.113.1"
    # one bond leg down: the node stays reachable through the other MCLAG peer
    next(l for l in sim.links if l.a == ("gpu01", "eth0") or l.b == ("gpu01", "eth0")).up = False
    assert sim.fabric.trace("gpu01", "10.100.0.12")["reachable"]
    assert sim.fabric.trace("gpu01", "10.30.0.10")["reachable"]


def test_evpn_vxlan():
    sim = load("evpn-vxlan")
    cp = sim.control_plane()
    assert len(cp.sessions) == 4 and set(cp.remote_vteps["leaf1"]) == {"10100", "10200", "10999"}
    check_groups(sim, tenants(sim, {"10.100.": "a", "10.200.": "b"}))
    # without the EVPN address family the VNIs no longer stretch
    for leaf in ("leaf1", "leaf2"):
        db = sim.devices[leaf].config_db["BGP_NEIGHBOR_AF"]
        for k in [k for k in db if k.endswith("l2vpn_evpn")]:
            del db[k]
    assert not sim.fabric.trace("gpu01", "10.100.0.15")["reachable"]


def test_evpn_irb_vrf():
    sim = load("evpn-irb-vrf")
    check_groups(sim, tenants(sim, {"10.110.": "a", "10.111.": "a", "10.210.": "b"}))
    rib = {r.prefix.with_prefixlen: r for r in sim.control_plane().rib[("leaf1", "Vrf-a")].values()}
    assert rib["10.111.0.0/24"].nexthops[0].kind == "vxlan"
    t = sim.fabric.trace("gpu03", "203.0.113.10")  # tenant B on leaf1, egress via fw2 on leaf2
    acts = " | ".join(h["action"] for h in t["forward"])
    assert t["reachable"] and "VXLAN decap into VRF Vrf-b" in acts and t["delivered"]["src"] == "203.0.113.2"


def test_l3_ecmp_firewalls():
    sim = load("l3-ecmp-firewalls")
    check_groups(sim, tenants(sim, {"10.10.": "cluster"}))
    used = set()
    for src in ("gpu01", "gpu02", "gpu03", "gpu04"):
        for port in range(1000, 1010):
            t = sim.fabric.trace(src, "203.0.113.10", "tcp", port)
            assert t["reachable"]
            used.add(t["delivered"]["src"])
    assert used == {"203.0.113.1", "203.0.113.2"}  # flows spread over both firewalls
    sw1_fw1 = next(l for l in sim.links if {l.a, l.b} == {("sw1", "Ethernet112"), ("fw1", "xe-0/0/0")})
    sw1_fw1.up = False
    for port in range(1000, 1010):
        t = sim.fabric.trace("gpu01", "203.0.113.10", "tcp", port)
        assert t["reachable"] and t["delivered"]["src"] == "203.0.113.2"


def test_anycast_gw_acl():
    sim = load("anycast-gw-acl")
    check_groups(sim, tenants(sim, {"10.100.": "a", "10.200.": "b"}))
    t = sim.fabric.trace("gpu01", "10.200.0.15")
    assert not t["reachable"] and "ACL TENANT_A|DENY_B DROP" in t["reason"]
    # switch ACLs are stateless: removing one direction is not enough, the reply is dropped
    del sim.devices["sw1"].config_db["ACL_RULE"]["TENANT_A|DENY_B"]
    t = sim.fabric.trace("gpu01", "10.200.0.15")
    assert not t["reachable"] and "TENANT_B|DENY_A DROP" in t["reason"]
    del sim.devices["sw2"].config_db["ACL_RULE"]["TENANT_B|DENY_A"]
    assert sim.fabric.trace("gpu01", "10.200.0.15")["reachable"]


def test_frontend_backend_roce():
    sim = load("frontend-backend-roce")
    check_groups(sim, tenants(sim, {"10.100.": "a", "10.200.": "b"}), only="eth0")
    res, m = matrix(sim, "roce", only="rdma")
    for (a, b), v in res.items():
        same_rail = a.split(":")[1] == b.split(":")[1]
        same_tenant = int(a[3:5]) % 2 == int(b[3:5]) % 2   # A: gpu01/03, B: gpu02/04
        assert v == (same_rail and same_tenant), (a, b)
        if v:
            assert m["lossless"][a][b], (a, b)
    # take the RoCE template off rail2: its pairs stay reachable but become lossy
    spec = yaml.safe_load((ROOT / "topologies" / "frontend-backend-roce.yaml").read_text())
    next(d for d in spec["devices"] if d["name"] == "rail2").pop("roce_qos")
    t = Simulator(spec).fabric.trace("gpu01:rdma1", "172.16.2.13", "roce")
    assert t["reachable"] and not t["roce"]["lossless"]


def test_roce_qos_shorthand_rejects_unknown_ports():
    with pytest.raises(ValueError, match="roce_qos lists unknown ports"):
        Simulator({"name": "x", "devices": [{"name": "s", "type": "sonic", "roce_qos": ["Ethernet999"]}], "links": []})


def test_examples_api(ctl):
    lst = ctl.get("/sim/examples").json()
    assert lst[0]["id"] == "default" and {e["id"] for e in lst} == set(TOPOS)
    assert all(e["title"] and "\n" not in e["title"] for e in lst)
    ex = ctl.get("/sim/examples/evpn-vxlan").json()
    assert ex["spec"]["name"] == "evpn-vxlan" and "leaf1" in ex["description"]
    assert ctl.get("/sim/examples/..%2Fpyproject").status_code == 404
    assert ctl.get("/sim/examples/nope").status_code == 404
    assert list_examples()  # also usable without the API


def test_applying_an_example_replaces_day0_config(ctl, client):
    """Keep-device-config only carries state for devices whose day-0 config did not change."""
    # leaf1 exists in both topologies but has no day-0 config here: runtime change survives
    client("leaf1").patch("/restconf/data/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST", auth=SONIC,
                          json={"sonic-vlan:VLAN_LIST": [{"name": "Vlan42", "vlanid": 42}]})
    spec = ctl.get("/sim/topology/spec").json()
    spec["devices"].append({"name": "extra", "type": "host"})
    assert ctl.put("/sim/topology/spec", json=spec).status_code == 200
    assert "Vlan42" in client("leaf1").get("/restconf/data/sonic-vlan:sonic-vlan/VLAN", auth=SONIC).text
    # an example whose gpu01 carries a day-0 address: it starts from the example's config,
    # even with preserve_state (the default)
    gpu01_addr = "10.100.0.11/24"
    client("gpu01").put("/agent/v1/nics/eth0", json={"address": "10.9.9.9/24"})
    ex = ctl.get("/sim/examples/vlans-l2").json()["spec"]
    assert ctl.put("/sim/topology/spec", json=ex).status_code == 200
    nic = client("gpu01").get("/agent/v1/nics/eth0").json()
    assert nic["address"] == gpu01_addr
    r = ctl.get("/sim/reachability/matrix").json()["matrix"]
    assert r["gpu01:eth0"]["gpu03:eth0"] and not r["gpu01:eth0"]["gpu02:eth0"]
