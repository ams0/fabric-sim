import pytest

from conftest import BMC
from fabricsim.generator import generate
from fabricsim.simulator import Simulator


def spec_with(node: dict) -> dict:
    return {"name": "t", "devices": [{"name": "n1", "type": "gpu_node", "port": 9500, **node}], "links": []}


def test_gpu_catalog_models():
    sim = Simulator(spec_with({"gpu_model": "B300"}))
    n = sim.devices["n1"]
    assert len(n.gpus) == 8 and n.gpus[0]["name"] == "NVIDIA B300 SXM6"
    assert n.gpus[0]["memory_total_mib"] > 250000
    gb = Simulator(spec_with({"gpu_model": "GB200"})).devices["n1"]
    assert len(gb.gpus) == 4 and gb.cpu_model == "NVIDIA Grace"   # catalog defaults per model
    custom = Simulator(spec_with({"gpu_model": "MI355X", "gpus": 4, "cpu_cores": 32, "memory_gib": 1536})).devices["n1"]
    assert len(custom.gpus) == 4 and custom.gpus[0]["vendor"] == "AMD" and custom.cpu_cores == 32


def test_nic_config_and_profiles():
    n = Simulator(spec_with({"nic_profile": "hgx-8rail-800g"})).devices["n1"]
    assert list(n.nics)[:2] == ["eth0", "rdma0"] and len(n.nics) == 9
    assert n.nics["rdma7"]["speed_mbps"] == 800000 and n.nics["rdma7"]["role"] == "backend"
    assert n.nics["rdma0"]["mtu"] == 9000
    explicit = Simulator(spec_with({"nics": [
        {"name": "eth0", "speed_gbps": 100},
        {"name": "ib0", "role": "backend", "model": "ConnectX-7"},
    ]})).devices["n1"]
    assert explicit.nics["eth0"]["speed_mbps"] == 100000
    assert explicit.nics["ib0"]["speed_mbps"] == 400000  # model default
    with pytest.raises(ValueError, match="duplicate NIC"):
        Simulator(spec_with({"nics": ["eth0", "eth0"]}))
    with pytest.raises(ValueError, match="invalid role"):
        Simulator(spec_with({"nics": [{"name": "eth0", "role": "bogus"}]}))


def test_redfish_and_agent_reflect_config(ctl, client):
    spec = ctl.get("/sim/topology/spec").json()
    for d in spec["devices"]:
        if d["name"] == "gpu01":
            d.update(gpu_model="B200", gpus=4, nic_profile="hgx-8rail-400g")
    assert ctl.put("/sim/topology/spec", json=spec).status_code == 200
    c = client("gpu01")
    eth = c.get("/redfish/v1/Systems/1/EthernetInterfaces", auth=BMC).json()
    assert eth["Members@odata.count"] == 9
    rd = c.get("/redfish/v1/Systems/1/EthernetInterfaces/rdma3", auth=BMC).json()
    assert rd["SpeedMbps"] == 400000 and rd["Oem"]["FabricSim"]["Role"] == "backend"
    gpus = [m for m in c.get("/redfish/v1/Systems/1/Processors", auth=BMC).json()["Members"] if "GPU" in m["@odata.id"]]
    assert len(gpus) == 4
    assert c.get("/agent/v1/info").json()["gpu_name"] == "NVIDIA B200"
    # invalid NIC config is rejected by the API
    for d in spec["devices"]:
        if d["name"] == "gpu01":
            d["nics"] = [{"name": "eth0"}, {"name": "eth0"}]
    r = ctl.put("/sim/topology/spec", json=spec)
    assert r.status_code == 400 and "duplicate NIC" in r.json()["detail"]


def test_generator_backend_rails():
    spec = generate(leaves=2, gpus_per_leaf=3, gpu_model="GB300", nic_profile="gb300-4rail-800g",
                    backend_fabric=True, firewalls=0)
    names = [d["name"] for d in spec["devices"]]
    assert [n for n in names if n.startswith("rail")] == ["rail1", "rail2", "rail3", "rail4"]
    node = next(d for d in spec["devices"] if d["name"] == "gpu01")
    assert node["gpus"] == 4 and len(node["nics"]) == 5
    rail_links = [l for l in spec["links"] if l[1].startswith("rail")]
    assert len(rail_links) == 6 * 4
    Simulator(spec)  # valid
    big = generate(leaves=5, gpus_per_leaf=14, nic_profile="hgx-8rail-400g", backend_fabric=True,
                   leaf_hwsku="Mellanox-SN5600-O64", spine_hwsku="Mellanox-SN5600-O64")
    assert "rail2-8" in [d["name"] for d in big["devices"]]  # 70 nodes > 64 ports -> 2 rail groups
    Simulator(big)
