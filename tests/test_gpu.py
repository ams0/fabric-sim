from conftest import BMC


def test_redfish_inventory(client):
    c = client("gpu01")
    assert c.get("/redfish/v1/Systems/1").status_code == 401
    s = c.get("/redfish/v1/Systems/1", auth=BMC).json()
    assert s["PowerState"] == "On"
    procs = c.get("/redfish/v1/Systems/1/Processors", auth=BMC).json()
    gpus = [m for m in procs["Members"] if "GPU_" in m["@odata.id"]]
    assert len(gpus) == 8
    g = c.get("/redfish/v1/Systems/1/Processors/GPU_0", auth=BMC).json()
    assert g["ProcessorType"] == "GPU" and "H100" in g["Model"]
    assert c.get("/agent/v1/gpus").json()[0]["uuid"].startswith("GPU-")


def test_session_token(client):
    c = client("gpu01")
    r = c.post("/redfish/v1/SessionService/Sessions", json={"UserName": "root", "Password": "0penBmc"})
    assert r.status_code == 201
    assert c.get("/redfish/v1/Systems/1", headers={"X-Auth-Token": r.headers["X-Auth-Token"]}).status_code == 200


def test_power_and_reprovision(client):
    c = client("gpu01")
    c.put("/agent/v1/nics/eth0", json={"address": "10.0.0.5/24", "gateway": "10.0.0.1"})
    c.post("/redfish/v1/Systems/1/Actions/ComputerSystem.Reset", auth=BMC, json={"ResetType": "ForceOff"})
    assert c.get("/agent/v1/info").status_code == 503
    c.post("/redfish/v1/Managers/1/VirtualMedia/Cd/Actions/VirtualMedia.InsertMedia", auth=BMC,
           json={"Image": "http://images/rocky-9.4-gpu.iso"})
    c.patch("/redfish/v1/Systems/1", auth=BMC,
            json={"Boot": {"BootSourceOverrideTarget": "Cd", "BootSourceOverrideEnabled": "Once"}})
    c.post("/redfish/v1/Systems/1/Actions/ComputerSystem.Reset", auth=BMC, json={"ResetType": "On"})
    info = c.get("/agent/v1/info").json()
    assert info["os"] == "rocky-9.4-gpu.iso"
    assert c.get("/agent/v1/nics/eth0").json()["address"] is None  # reinstall wiped host config
    assert c.get("/redfish/v1/Systems/1", auth=BMC).json()["Boot"]["BootSourceOverrideEnabled"] == "Disabled"
