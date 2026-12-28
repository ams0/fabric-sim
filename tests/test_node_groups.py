"""Mixed pods: node groups, backend network designs and NVLink domains."""

import json

import pytest

from fabricsim.catalog import GPU_CATALOG
from fabricsim.cli import main
from fabricsim.generator import generate
from fabricsim.shells import shell_for
from fabricsim.simulator import Simulator, TopologyError

GROUPS = [
    {"count": 4, "gpu_model": "B300", "interconnect": "roce"},
    {"count": 2, "gpu_model": "A100", "interconnect": "roce", "rails": 4},
    {"count": 2, "gpu_model": "L40"},
]
SN5600 = "Mellanox-SN5600-O64"


def pod(groups=GROUPS, **kw):
    return generate(**{"spines": 1, "leaves": 2, "firewalls": 0, "node_groups": groups, **kw})


def nodes(spec):
    return {d["name"]: d for d in spec["devices"] if d["type"] == "gpu_node"}


def switches(spec):
    return [d["name"] for d in spec["devices"] if d.get("backend")]


def matrix(spec, protocol="roce"):
    return Simulator(spec).fabric.matrix(None, protocol)


def run(sim, node, cmd):
    return shell_for(lambda: sim, sim.devices[node], "ubuntu").run(cmd)[0]


def test_groups_become_nodes():
    n = nodes(pod())
    assert [(d["gpu_model"], d["gpus"]) for d in n.values()] == \
        [("B300", 8)] * 4 + [("A100", 8)] * 2 + [("L40", 4)] * 2
    assert [len(d["nics"]) for d in n.values()] == [9] * 4 + [5] * 2 + [1] * 2
    n = nodes(pod([{"count": 2, "gpu_model": "H200", "gpus": 4, "storage_nics": 2, "name": "train", "bmc": "openbmc"}]))
    assert list(n) == ["train01", "train02"]
    assert n["train01"]["gpus"] == 4 and n["train01"]["bmc"] == "openbmc"
    assert [x["role"] for x in n["train01"]["nics"]] == ["frontend", "storage", "storage"]


def test_l40_in_catalog():
    sim = Simulator(pod())
    assert "NVIDIA L40 (" in run(sim, "gpu07", "nvidia-smi -L")


@pytest.mark.parametrize("model", GPU_CATALOG)
def test_every_model_gets_a_lossless_backend(model):
    m = matrix(pod([{"count": 2, "gpu_model": model, "interconnect": "roce"}], backend="rails"))
    pairs = [v for row in m["lossless"].values() for v in row.values()]
    assert pairs and all(pairs)


def test_rails():
    spec = pod(backend="rails")
    assert switches(spec) == [f"rail{i}" for i in range(1, 9)]
    m = matrix(spec)
    # same rail: lossless, also between GPU models; other rails: no route, on purpose
    assert m["lossless"]["gpu01:rdma0"]["gpu05:rdma0"] is True
    assert m["matrix"]["gpu01:rdma0"]["gpu02:rdma1"] is False
    assert not any(e["id"].startswith(("gpu07", "gpu08")) for e in m["endpoints"])  # L40: no backend


def test_single_switch_routes_between_rails():
    spec = pod(backend="single")
    assert switches(spec) == ["backend1"]
    m = matrix(spec)
    assert m["lossless"]["gpu01:rdma0"]["gpu02:rdma7"] is True
    assert all(v for row in m["lossless"].values() for v in row.values())


def test_rails_and_spines():
    spec = pod(backend="rails-spines", backend_spines=2)
    assert switches(spec)[-2:] == ["backend-spine1", "backend-spine2"]
    sim = Simulator(spec)
    assert {s.as_dict()["state"] for s in sim.control_plane().sessions} == {"Established"}
    t = sim.fabric.trace("gpu01:rdma0", "gpu06:rdma3", "roce")
    assert t["reachable"] and t["roce"]["lossless"], t["reason"]
    assert any(len(h.get("ecmp") or []) == 2 for h in t["forward"])
    m = sim.fabric.matrix(None, "roce")
    assert all(v for row in m["lossless"].values() for v in row.values())


def test_rails_and_spines_join_groups_of_rail_switches():
    many = [{"count": 40, "gpu_model": "L40S", "interconnect": "roce"}]
    spec = pod(many, leaves=2, backend="rails-spines", rail_hwsku="Accton-AS9726-32D", leaf_hwsku=SN5600)
    assert "rail2-2" in switches(spec)
    t = Simulator(spec).fabric.trace("gpu01:rdma0", "gpu40:rdma1", "roce")
    assert t["reachable"] and t["roce"]["lossless"], t["reason"]


def test_backend_is_separate_from_the_frontend():
    for design in ("single", "rails", "rails-spines"):
        for evpn in (False, True):
            spec = pod(backend=design, bgp_evpn=evpn)
            leaf = next(d for d in spec["devices"] if d["name"] == "leaf1")
            db = leaf.setdefault("config_db", {})
            db.setdefault("VLAN", {})["Vlan10"] = {"vlanid": "10"}
            db.setdefault("VLAN_MEMBER", {})["Vlan10|Ethernet0"] = {"tagging_mode": "untagged"}
            db.setdefault("VLAN_INTERFACE", {}).update({"Vlan10": {}, "Vlan10|10.1.0.1/24": {}})
            nodes(spec)["gpu01"]["nics"][0].update(address="10.1.0.11/24", gateway="10.1.0.1")
            t = Simulator(spec).fabric.trace("gpu01:eth0", "gpu02:rdma0")
            assert not t["reachable"], (design, evpn)


def test_nvl72():
    spec = pod([{"count": 20, "gpu_model": "GB200", "interconnect": "nvlink+roce"},
                {"count": 1, "gpu_model": "GB300", "interconnect": "nvlink"},
                {"count": 1, "gpu_model": "GB300"}, {"count": 2, "gpu_model": "H100"}, {"count": 1, "gpu_model": "L40S"}],
               backend="rails", leaf_hwsku=SN5600)
    n = nodes(spec)
    assert [n[x].get("nvlink_domain") for x in ("gpu01", "gpu18", "gpu19", "gpu21", "gpu22")] == \
        ["nvl72-1", "nvl72-1", "nvl72-2", "nvl72-3", None]
    sim = Simulator(spec)
    trace = lambda a, b: sim.fabric.trace(a, b, "nvlink")  # noqa: E731
    ok = trace("gpu01", "gpu18:eth0")
    assert ok["reachable"] and ok["nvlink"]["domain"] == "nvl72-1" and len(ok["nvlink"]["nodes"]) == 18
    assert trace("gpu01", "gpu01")["reachable"]
    for a, b, why in (("gpu01", "gpu19", "different NVLink domains (nvl72-1, nvl72-2)"),
                      ("gpu21", "gpu22", "gpu22: NVLink stays inside the server"),
                      ("gpu23", "gpu24", "gpu23: NVLink stays inside the server"),
                      ("gpu01", "gpu25", "gpu25: L40S has no NVLink"),
                      ("gpu01", "leaf1", "leaf1 is not a GPU node"), ("gpu01", "nope", "unknown device nope")):
        t = trace(a, b)
        assert not t["reachable"] and why in t["reason"]
    assert sim.fabric.trace("gpu01:rdma0", "gpu19:rdma0", "roce")["roce"]["lossless"]  # racks meet on the backend

    m = sim.fabric.matrix(None, "nvlink")
    assert m["matrix"]["gpu01"]["gpu02"] and not m["matrix"]["gpu01"]["gpu19"] and "gpu01" not in m["matrix"]["gpu01"]
    assert len(sim.fabric.matrix(["gpu01", "gpu02"], "nvlink")["endpoints"]) == 2

    sim.devices["gpu18"].reset_action("ForceOff")
    assert "gpu18 is not running" in trace("gpu01", "gpu18")["reason"]


def test_nvlink_domain_rules():
    def bad(match, change):
        spec = pod([{"count": 2, "gpu_model": "GB200", "interconnect": "nvlink"}])
        change(nodes(spec))
        with pytest.raises(TopologyError, match=match):
            Simulator(spec)

    bad("not H100", lambda n: n["gpu01"].update(gpu_model="H100"))
    bad("mixes GB200 and GB300", lambda n: n["gpu01"].update(gpu_model="GB300"))
    bad("holds 18 nodes and 72 GPUs", lambda n: n["gpu01"].update(gpus=72))


def test_nvidia_smi_shows_the_links():
    sim = Simulator(pod([{"count": 1, "gpu_model": "H100", "interconnect": "roce"}, {"count": 1, "gpu_model": "L40S"}],
                        backend="rails"))
    assert run(sim, "gpu01", "nvidia-smi nvlink -s").count("26.562 GB/s") == 8 * 18
    topo = run(sim, "gpu01", "nvidia-smi topo -m").splitlines()
    assert topo[1].split("\t")[:4] == ["GPU0", " X ", "NV18", "NV18"] and topo[1].split("\t")[9:11] == ["PIX", "NODE"]
    assert "inActive" in run(sim, "gpu02", "nvidia-smi nvlink -s")
    assert run(sim, "gpu02", "nvidia-smi topo -m").splitlines()[1].split("\t")[2] == "NODE"
    assert sim.devices["gpu01"].agent_info()["nvlink"]["links_per_gpu"] == 18
    assert sim.devices["gpu02"].agent_info()["nvlink"] is None


@pytest.mark.parametrize("kw, why", [
    ({"groups": [{"gpu_model": "X1"}]}, "unknown gpu_model"),
    ({"groups": [{"interconnect": "wifi"}]}, "unknown interconnect"),
    ({"groups": [{"gpu_model": "B300", "interconnect": "nvlink"}]}, "B300 has NVLink only inside the server"),
    ({"groups": [{"gpu_model": "L40", "interconnect": "nvlink"}]}, "L40 has no NVLink"),
    ({"groups": [{"rails": 4}]}, "rails need the roce interconnect"),
    ({"groups": [{"count": "many"}]}, "count must be a number"),
    ({"groups": [{"count": -1}]}, "count must be between"),
    ({"groups": [{"color": "red"}]}, "a node group is a mapping"),
    ({"groups": ["B300"]}, "a node group is a mapping"),
    ({"groups": [{"bmc": "ilo"}]}, "unknown bmc"),
    ({"backend": "mesh"}, "unknown backend"),
    ({"backend": "none"}, "choose a backend design"),
    ({"groups": [{"gpu_model": "L40"}], "backend": "rails"}, "nothing to connect"),
    ({"groups": [{"count": 9, "interconnect": "roce"}], "backend": "single"}, "needs 72 ports"),
    ({"groups": [{"count": 40, "interconnect": "roce"}], "backend": "rails", "leaf_hwsku": SN5600,
      "rail_hwsku": "Accton-AS9726-32D"}, "use rails-spines"),
    ({"backend": "rails-spines", "backend_spines": 0}, "backend_spines must be"),
    ({"backend": "rails", "backend_fabric": True}, "either backend or backend_fabric"),
    ({"groups": [{"count": 100}]}, "not enough for"),
])
def test_impossible_pods_say_why(kw, why):
    with pytest.raises(ValueError, match=why):
        pod(**kw)


def test_dual_homed_groups_share_leaf_pairs():
    spec = pod(dual_homed=True, backend="rails", leaves=4)
    n = nodes(spec)
    assert all(d["bonds"][0]["members"] == ["eth0", "eth1"] for d in n.values())
    ends = {tuple(sorted(e.split(":")[0] for e in l)) for l in spec["links"]}
    assert ("gpu01", "leaf1") in ends and ("gpu01", "leaf2") in ends and ("gpu08", "leaf4") in ends
    Simulator(spec)


def test_api_and_cli(ctl, capsys):
    r = ctl.post("/sim/generate", json={"firewalls": 0, "node_groups": GROUPS, "backend": "single"})
    assert r.status_code == 200 and "backend1" in switches(r.json())
    assert ctl.put("/sim/topology/spec", json=r.json()).status_code == 200
    r = ctl.post("/sim/reachability", json={"source": "gpu01", "destination": "gpu02", "protocol": "nvlink"})
    assert r.json()["reason"] == "gpu01: NVLink stays inside the server (not in an NVLink domain)"
    json.dumps(ctl.get("/sim/reachability/matrix?protocol=nvlink").json())
    r = ctl.post("/sim/generate", json={"node_groups": [{"gpu_model": "X1"}]})
    assert r.status_code == 400 and "unknown gpu_model" in r.json()["detail"]

    main(["generate", "--node-group", "count=2,gpu_model=GB300,interconnect=nvlink+roce", "--backend", "rails"])
    assert "nvlink_domain: nvl72-1" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["generate", "--node-group", "gpu=GB300"])
