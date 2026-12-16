"""GPU node BMC types (OpenBMC, Dell iDRAC), the BMC web console and BMC credentials in the status API."""

import pytest
import yaml
from fastapi.testclient import TestClient

from conftest import BMC, ROOT
from fabricsim.app import build_control_app
from fabricsim.simulator import Simulator

IDRAC = ("root", "calvin")
SYS, MGR = "/redfish/v1/Systems/System.Embedded.1", "/redfish/v1/Managers/iDRAC.Embedded.1"


@pytest.fixture
def mixed():
    """Default topology with gpu02 on a Dell iDRAC; returns (control client, device client factory)."""
    spec = yaml.safe_load((ROOT / "topologies" / "default.yaml").read_text())
    for d in spec["devices"]:
        if d["name"] == "gpu02":
            d["bmc"] = "idrac"
    app = build_control_app(Simulator(spec))
    return TestClient(app), lambda dev: TestClient(app, base_url=f"http://testserver/devices/{dev}")


def test_idrac_resources_and_login(mixed):
    _, dev = mixed
    c = dev("gpu02")
    assert c.get(SYS, auth=BMC).status_code == 401  # factory password is calvin, not 0penBmc
    s = c.get(SYS, auth=IDRAC).json()
    assert s["Manufacturer"] == "Dell Inc." and s["Model"] == "PowerEdge XE9680"
    tag = s["Oem"]["Dell"]["DellSystem"]["ChassisServiceTag"]
    assert len(tag) == 7 and s["SerialNumber"] == tag
    assert c.get("/redfish/v1/Systems", auth=IDRAC).json()["Members"] == [{"@odata.id": SYS}]
    m = c.get(MGR, auth=IDRAC).json()
    assert m["FirmwareVersion"] == "7.10.70.00" and "DelliDRACCard" in m["Oem"]["Dell"]
    assert c.get("/redfish/v1/Systems/1", auth=IDRAC).status_code == 404
    # session login and logout
    r = c.post("/redfish/v1/SessionService/Sessions", json={"UserName": "root", "Password": "calvin"})
    tok, sid = r.headers["X-Auth-Token"], r.json()["Id"]
    assert c.get(SYS, headers={"X-Auth-Token": tok}).status_code == 200
    assert c.delete(f"/redfish/v1/SessionService/Sessions/{sid}", headers={"X-Auth-Token": tok}).status_code == 204
    assert c.get(SYS, headers={"X-Auth-Token": tok}).status_code == 401
    # the OpenBMC node next to it keeps the generic layout
    assert dev("gpu01").get("/redfish/v1/Systems/1", auth=BMC).json()["Manufacturer"] == "Supermicro"


def test_idrac_virtual_media_boot_and_power(mixed):
    _, dev = mixed
    c = dev("gpu02")
    assert c.post(f"{MGR}/VirtualMedia/CD/Actions/VirtualMedia.InsertMedia", auth=IDRAC,
                  json={"Image": "http://img/rocky-9.4.iso"}).status_code == 204
    c.patch(SYS, auth=IDRAC, json={"Boot": {"BootSourceOverrideTarget": "Cd", "BootSourceOverrideEnabled": "Once"}})
    c.post(f"{SYS}/Actions/ComputerSystem.Reset", auth=IDRAC, json={"ResetType": "PowerCycle"})
    assert c.get(SYS, auth=IDRAC).json()["Oem"]["FabricSim"]["OsImage"] == "rocky-9.4.iso"


def test_idrac_bios_job_applies_on_reboot(mixed):
    _, dev = mixed
    c = dev("gpu02")
    assert c.get(f"{SYS}/Bios", auth=IDRAC).json()["Attributes"]["SriovGlobalEnable"] == "Disabled"
    bad = c.patch(f"{SYS}/Bios/Settings", auth=IDRAC, json={"Attributes": {"SriovGlobalEnable": "Maybe"}})
    assert bad.status_code == 400 and "SYS426" in bad.text
    r = c.patch(f"{SYS}/Bios/Settings", auth=IDRAC, json={"Attributes": {"SriovGlobalEnable": "Enabled"},
                                                          "@Redfish.SettingsApplyTime": {"ApplyTime": "OnReset"}})
    assert r.status_code == 202
    job_url = r.headers["Location"]
    assert c.get(job_url, auth=IDRAC).json()["JobState"] == "Scheduled"
    assert c.get(f"{SYS}/Bios/Settings", auth=IDRAC).json()["Attributes"] == {"SriovGlobalEnable": "Enabled"}
    assert c.get(f"{SYS}/Bios", auth=IDRAC).json()["Attributes"]["SriovGlobalEnable"] == "Disabled"
    c.post(f"{SYS}/Actions/ComputerSystem.Reset", auth=IDRAC, json={"ResetType": "ForceRestart"})
    job = c.get(job_url, auth=IDRAC).json()
    assert job["JobState"] == "Completed" and job["MessageId"] == "PR19"
    assert c.get(f"{SYS}/Bios", auth=IDRAC).json()["Attributes"]["SriovGlobalEnable"] == "Enabled"
    assert c.get(f"{SYS}/Bios/Settings", auth=IDRAC).json()["Attributes"] == {}
    # explicit job creation, the other way iDRAC automation does it
    c.patch(f"{SYS}/Bios/Settings", auth=IDRAC, json={"Attributes": {"LogicalProc": "Disabled"}})
    r = c.post(f"{MGR}/Jobs", auth=IDRAC, json={"TargetSettingsURI": f"{SYS}/Bios/Settings"})
    assert r.status_code == 200 and r.headers["Location"].startswith(f"{MGR}/Jobs/JID_")
    assert len(c.get(f"{MGR}/Jobs", auth=IDRAC).json()["Members"]) == 2
    # OpenBMC nodes have no BIOS resource
    assert dev("gpu01").get("/redfish/v1/Systems/1/Bios", auth=BMC).status_code == 404


def test_event_log(mixed):
    _, dev = mixed
    c = dev("gpu01")
    c.post("/redfish/v1/Systems/1/Actions/ComputerSystem.Reset", auth=BMC, json={"ResetType": "ForceOff"})
    c.post("/redfish/v1/SessionService/Sessions", json={"UserName": "root", "Password": "nope"})
    entries = c.get("/redfish/v1/Managers/1/LogServices/SEL/Entries", auth=BMC).json()["Members"]
    assert [e["Message"] for e in entries[:2]] == ["Login failed for user 'root'", "Server power off (ForceOff)"]
    assert entries[1]["Severity"] == "OK" and entries[0]["Severity"] == "Warning"
    c.post("/redfish/v1/Managers/1/LogServices/SEL/Actions/LogService.ClearLog", auth=BMC)
    assert [e["Message"] for e in c.get("/redfish/v1/Managers/1/LogServices/SEL/Entries", auth=BMC).json()["Members"]] \
        == ["Log cleared"]
    assert dev("gpu02").get(f"{MGR}/LogServices/Sel/Entries", auth=IDRAC).status_code == 200


def test_console_page(mixed):
    _, dev = mixed
    r = dev("gpu02").get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "<title>gpu02 BMC</title>" in r.text and '"label": "Dell iDRAC9"' in r.text
    assert '"system": "/redfish/v1/Systems/System.Embedded.1"' in r.text and "SriovGlobalEnable" in r.text
    r = dev("gpu01").get("/")
    assert '"label": "OpenBMC"' in r.text and "SriovGlobalEnable" not in r.text


def test_status_shows_bmc_credentials(mixed):
    ctl, _ = mixed
    devs = {d["name"]: d for d in ctl.get("/sim/status").json()["devices"]}
    assert devs["gpu01"]["credentials"] == {"username": "root", "password": "0penBmc"}
    assert devs["gpu01"]["bmc"] == "openbmc" and devs["gpu01"]["ssh"]["username"] == "ubuntu"
    assert devs["gpu02"]["credentials"] == {"username": "root", "password": "calvin"}
    assert devs["gpu02"]["bmc_label"] == "Dell iDRAC9" and devs["gpu02"]["bmc_firmware"] == "7.10.70.00"
    assert devs["internet"]["credentials"] is None  # plain hosts have no BMC
    bmc = ctl.get("/sim/catalog").json()["types"]["gpu_node"]["bmc_types"]
    assert bmc["idrac"]["password"] == "calvin" and bmc["openbmc"]["password"] == "0penBmc"


def test_custom_password_and_unknown_type():
    spec = yaml.safe_load((ROOT / "topologies" / "default.yaml").read_text())
    for d in spec["devices"]:
        if d["name"] == "gpu03":
            d.update(bmc="idrac", auth={"password": "S3cret!"})
    sim = Simulator(spec)
    assert sim.devices["gpu03"].summary()["credentials"]["password"] == "S3cret!"
    next(d for d in spec["devices"] if d["name"] == "gpu04")["bmc"] = "ilo"
    with pytest.raises(Exception, match="unknown bmc 'ilo'"):
        Simulator(spec)


def test_generator_bmc_type():
    from fabricsim.generator import generate

    spec = generate(leaves=1, gpus_per_leaf=2, firewalls=0)
    nodes = [d for d in spec["devices"] if d["type"] == "gpu_node"]
    assert nodes and all(d["bmc"] == "idrac" for d in nodes)  # pod-wide default: Dell iDRAC
    sim = Simulator(spec)
    s = sim.devices[nodes[0]["name"]].summary()
    assert s["credentials"]["password"] == "calvin" and s["bmc_label"] == "Dell iDRAC9"
    assert all(d["bmc"] == "openbmc" for d in generate(leaves=1, gpus_per_leaf=2, firewalls=0, bmc="openbmc")["devices"]
               if d["type"] == "gpu_node")
    with pytest.raises(ValueError, match="unknown bmc"):
        generate(bmc="ilo")
