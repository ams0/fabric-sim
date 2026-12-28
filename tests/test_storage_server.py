"""Storage servers: disks, dual-cabled network, BMC, agent and shell."""

import pytest
from conftest import ROOT
from fastapi.testclient import TestClient

from fabricsim.app import build_control_app
from fabricsim.shells import shell_for
from fabricsim.simulator import Simulator, TopologyError

IDRAC = ("root", "calvin")


def pod(**spec):
    return Simulator({"name": "t", "devices": [{"name": "st1", "type": "storage_server", **spec}], "links": []})


def api(sim, name="st1"):
    return TestClient(build_control_app(sim), base_url=f"http://testserver/devices/{name}")


def test_defaults_are_two_bonded_200g_frontend_nics_and_nvme():
    d = pod().devices["st1"]
    assert [(n["name"], n["role"], n["speed_mbps"]) for n in d.nics.values()] == [
        ("eth0", "frontend", 200000), ("eth1", "frontend", 200000)]
    assert d.bonds["bond0"]["members"] == ["eth0", "eth1"]
    assert len(d.disks) == 24 and d.capacity_tb == 368.64


def test_custom_network_has_no_default_bond():
    d = pod(nics=[{"name": "stor0", "role": "storage", "speed_gbps": 400}]).devices["st1"]
    assert list(d.nics) == ["stor0"] and d.bonds == {}


def test_disk_groups_mix_types_and_get_kernel_names():
    d = pod(disks=[{"count": 2, "model": "Solidigm D5-P5336"}, {"count": 27, "model": "Seagate Exos X24", "size_tb": 20},
                   {"model": "Acme X1", "type": "ssd", "size_tb": 1}]).devices["st1"]
    names = [x["name"] for x in d.disks]
    assert names[:3] == ["nvme0n1", "nvme1n1", "sda"] and names[27:] == ["sdz", "sdaa", "sdab"][:3]
    assert d.disks[0]["size_bytes"] == 61_440_000_000_000 and d.disks[-1]["manufacturer"] == "Acme"
    assert len({x["serial"] for x in d.disks}) == 30
    assert pod(disks=[]).devices["st1"].disks == []


@pytest.mark.parametrize("disks, message", [
    ([{"count": 129}], "0 to 128 disks"),
    ([{"count": -1}], "0 to 128 disks"),
    ([{"count": "many"}], "must be numbers"),
    ([{"model": "Acme X1"}], "size_tb above 0"),
    ([{"type": "tape"}], "unknown disk type"),
    (["nvme"], "a disk group needs fields"),
    ({"count": 2}, "must be a list"),
])
def test_invalid_disks(disks, message):
    with pytest.raises((TopologyError, ValueError), match=message):
        pod(disks=disks)


@pytest.mark.parametrize("bmc, auth, controller, drive", [
    ("idrac", IDRAC, "/redfish/v1/Systems/System.Embedded.1/Storage/CPU.1", "Disk.Bay.0:Enclosure.Internal.0-1"),
    ("openbmc", ("root", "0penBmc"), "/redfish/v1/Systems/1/Storage/1", "nvme0n1"),
])
def test_redfish_storage(bmc, auth, controller, drive):
    c = api(pod(bmc=bmc))
    system = c.get(controller.rsplit("/Storage", 1)[0], auth=auth).json()
    coll = c.get(system["Storage"]["@odata.id"], auth=auth).json()
    assert coll["Members"] == [{"@odata.id": controller}]
    storage = c.get(controller, auth=auth).json()
    assert storage["Drives@odata.count"] == 24
    assert storage["Drives"][0]["@odata.id"] == f"{controller}/Drives/{drive}"
    for ref in storage["Drives"]:
        assert c.get(ref["@odata.id"], auth=auth).status_code == 200
    d = c.get(storage["Drives"][0]["@odata.id"], auth=auth).json()
    assert (d["MediaType"], d["Protocol"], d["CapacityBytes"]) == ("SSD", "NVMe", 15_360_000_000_000)
    assert c.get(f"{controller}/Drives/nope", auth=auth).status_code == 404
    assert c.get(controller).status_code == 401


def test_gpu_nodes_have_no_storage(client):
    c = client("gpu01")
    assert "Storage" not in c.get("/redfish/v1/Systems/1", auth=("root", "0penBmc")).json()
    assert c.get("/redfish/v1/Systems/1/Storage", auth=("root", "0penBmc")).status_code == 404
    assert c.get("/agent/v1/disks").status_code == 404


def test_agent_and_power():
    sim = pod()
    ctl = TestClient(build_control_app(sim))
    assert api(sim).get("/agent/v1/info").json()["capacity_tb"] == 368.64
    assert len(api(sim).get("/agent/v1/disks").json()) == 24
    assert ctl.post("/sim/devices/st1/power", json={"action": "off"}).json()["power_state"] == "Off"
    assert api(sim).get("/agent/v1/disks").status_code == 503


def test_shell():
    sim = pod(disks=[{"count": 1}, {"count": 1, "model": "Samsung PM893"}])
    sh = shell_for(lambda: sim, sim.devices["st1"], "ubuntu")
    out = sh.run("lsblk")[0]
    assert "sda" in out and "7T" in out and "nvme0n1" in out and "14T" in out
    out = sh.run("nvme list")[0]
    assert "/dev/nvme0n1" in out and "15.36 TB" in out and "sda" not in out
    assert "command not found" in sh.run("nvidia-smi")[0]


def test_state_survives_reapply_but_disks_come_from_the_topology():
    a, b = pod(), pod(disks=[{"count": 2}])
    a.devices["st1"].reset_action("ForceOff")
    b.import_state(a.export_state())
    assert b.devices["st1"].power_state == "Off" and len(b.devices["st1"].disks) == 2


def test_default_topology_dual_cables_storage_to_the_frontend():
    sim = Simulator.from_file(ROOT / "topologies" / "default.yaml")
    assert {sim.peer("storage1", n)[0] for n in ("eth0", "eth1")} == {"leaf1", "leaf2"}
    for cut in ("eth0", "eth1"):
        link = next(x for x in sim.links if x.a == ("storage1", cut))
        link.up = False
        for t in (sim.fabric.trace("gpu01", "storage1"), sim.fabric.trace("storage1", "gpu08")):
            assert t["reachable"], (cut, t["reason"])
        link.up = True
