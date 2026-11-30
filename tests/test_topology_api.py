import tenant_isolation as ti
from conftest import SONIC


def test_catalog_and_generate(ctl):
    cat = ctl.get("/sim/catalog").json()
    assert "Mellanox-SN5600-O64" in cat["types"]["sonic"]["hwskus"]
    spec = ctl.post("/sim/generate", json={"spines": 2, "leaves": 3, "gpus_per_leaf": 2}).json()
    names = {d["name"] for d in spec["devices"]}
    assert {"spine1", "spine2", "leaf3", "gpu06", "fw1", "internet"} <= names
    assert ctl.post("/sim/topology/validate", json=spec).json()["valid"]
    assert ctl.post("/sim/generate", json={"leaves": 1, "gpus_per_leaf": 40}).status_code == 400


def test_apply_topology_hot(ctl, client):
    spec = ctl.post("/sim/generate", json={"spines": 1, "leaves": 2, "gpus_per_leaf": 1}).json()
    r = ctl.put("/sim/topology/spec", json=spec)
    assert r.status_code == 200, r.text
    assert ctl.get("/sim/status").json()["generation"] == 1
    # new devices are immediately reachable through the dynamic router
    r = client("leaf2").get("/restconf/data/openconfig-lldp:lldp", auth=SONIC)
    assert r.status_code == 200
    assert client("gpu03").get("/agent/v1/info").status_code == 404  # gpu03 no longer exists


def test_apply_preserves_config_and_reconciles_ports(ctl, client):
    ti.onboard(client)
    spec = ctl.get("/sim/topology/spec").json()
    for d in spec["devices"]:
        if d["name"] == "leaf1":
            d["hwsku"] = "Mellanox-SN5600-O64"  # 64 ports
            d["version"] = "202411"
    assert ctl.put("/sim/topology/spec", json=spec).status_code == 200
    m = ctl.get("/sim/reachability/matrix").json()["matrix"]
    assert m["gpu01:eth0"]["gpu03:eth0"] and not m["gpu01:eth0"]["gpu02:eth0"]
    st = {d["name"]: d for d in ctl.get("/sim/status").json()["devices"]}
    assert len(st["leaf1"]["interfaces"]) == 64 and st["leaf1"]["version"] == "202411"
    # shrink back to 32 ports: members on removed ports are dropped, config still valid
    for d in spec["devices"]:
        if d["name"] == "leaf1":
            d["hwsku"] = "Accton-AS9726-32D"
    assert ctl.put("/sim/topology/spec", json=spec).status_code == 200
    assert ctl.put("/sim/topology/spec?preserve_state=false", json=spec).status_code == 200
    assert ctl.get("/sim/reachability/matrix").json()["matrix"] == {"internet:eth0": {}}  # fresh state


def test_invalid_topology_rejected(ctl):
    spec = ctl.get("/sim/topology/spec").json()
    spec["links"].append(["gpu01:eth0", "leaf2:Ethernet8"])  # gpu01:eth0 already cabled
    r = ctl.put("/sim/topology/spec", json=spec)
    assert r.status_code == 400 and "already used" in r.json()["detail"]
    spec = ctl.get("/sim/topology/spec").json()
    spec["devices"][1]["port"] = spec["devices"][0]["port"]
    assert ctl.put("/sim/topology/spec", json=spec).status_code == 400


def test_power_endpoint(ctl):
    assert ctl.post("/sim/devices/gpu01/power", json={"action": "off"}).json()["power_state"] == "Off"
    assert ctl.post("/sim/devices/leaf1/power", json={"action": "off"}).status_code == 400
