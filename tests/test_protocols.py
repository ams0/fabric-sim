"""NETCONF (PyEZ, ncclient) and gNMI (pygnmi) against live listeners."""

import asyncio
import copy
import socket
import threading
import time

import pytest
import yaml

from conftest import ROOT
from fabricsim.runtime import Runtime
from fabricsim.simulator import Simulator

pyez = pytest.importorskip("jnpr.junos")
ncclient = pytest.importorskip("ncclient")
pygnmi = pytest.importorskip("pygnmi")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live():
    spec = yaml.safe_load((ROOT / "topologies" / "default.yaml").read_text())
    ports = {"netconf": free_port(), "gnmi": free_port()}
    for d in spec["devices"]:
        d["port"] = None
        d.pop("gnmi_port", None)
        d.pop("netconf_port", None)
        d.pop("ssh_port", None)
        if d["name"] == "fw1":
            d["netconf_port"] = ports["netconf"]
        if d["name"] == "leaf1":
            d["gnmi_port"] = ports["gnmi"]
    rt = Runtime(Simulator(spec), host="127.0.0.1")
    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    asyncio.run_coroutine_threadsafe(rt.sync_servers(), loop).result(15)
    assert rt.listening_all() == {"fw1": {"netconf": ports["netconf"]}, "leaf1": {"gnmi": ports["gnmi"]}}, \
        rt.port_errors
    yield rt, ports
    asyncio.run_coroutine_threadsafe(rt.stop_servers(), loop).result(15)
    loop.call_soon_threadsafe(loop.stop)


# ---- NETCONF -------------------------------------------------------------------

def test_pyez_config_workflow(live):
    from jnpr.junos import Device
    from jnpr.junos.exception import CommitError, ConfigLoadError
    from jnpr.junos.utils.config import Config

    rt, ports = live
    with Device(host="127.0.0.1", port=ports["netconf"], user="root", passwd="Juniper123",
                gather_facts=False) as dev:
        sw = dev.rpc.get_software_information()
        assert sw.findtext("host-name") == "fw1"
        assert sw.findtext("product-model") == "srx4600"
        with Config(dev, mode="exclusive") as cu:
            cu.load("set interfaces xe-0/0/1 unit 0 family inet address 198.51.100.1/24\n"
                    "set security zones security-zone untrust interfaces xe-0/0/1.0", format="set")
            diff = cu.diff()
            assert "198.51.100.1/24" in diff
            assert cu.commit_check()
            assert cu.commit(comment="pyez test")
            assert cu.diff() is None
            # curly-brace text format
            cu.load("system { ntp { server 192.0.2.123; } }", format="text")
            cu.commit()
            # invalid config is refused at commit
            cu.load("set security zones security-zone dmz interfaces xe-0/0/3.0", format="set")
            with pytest.raises(CommitError):
                cu.commit()
            cu.rollback(0)
            with pytest.raises(ConfigLoadError):
                cu.load("bogus command here", format="set")
        cfg = dev.rpc.get_config(options={"format": "set", "database": "committed"})
        assert "set system ntp server 192.0.2.123" in cfg.text
        hist = dev.rpc.get_commit_information()
        assert "pyez test" in [h.findtext("log") for h in hist.findall("commit-history")]
    fw = rt.sim.devices["fw1"]
    assert fw.zone_of("xe-0/0/1.0") == "untrust" and fw.lock_owner is None


def test_pyez_facts_and_cli(live):
    from jnpr.junos import Device

    rt, ports = live
    with Device(host="127.0.0.1", port=ports["netconf"], user="root", passwd="Juniper123") as dev:
        assert dev.facts["hostname"] == "fw1"
        assert dev.facts["version"].startswith("23.4")
        out = dev.cli("show version", format="text", warning=False)
        assert "fw1" in out


def test_netconf_bad_password(live):
    from jnpr.junos import Device
    from jnpr.junos.exception import ConnectAuthError

    rt, ports = live
    with pytest.raises(ConnectAuthError):
        Device(host="127.0.0.1", port=ports["netconf"], user="root", passwd="wrong", gather_facts=False).open()


def test_ncclient_standard_ops(live):
    from ncclient import manager

    rt, ports = live
    with manager.connect(host="127.0.0.1", port=ports["netconf"], username="root", password="Juniper123",
                         hostkey_verify=False, device_params={"name": "junos"}, look_for_keys=False,
                         allow_agent=False) as m:
        assert "urn:ietf:params:netconf:capability:candidate:1.0" in m.server_capabilities
        m.lock("candidate")
        m.load_configuration(action="set", config=["set system name-server 192.0.2.53"])
        m.validate("candidate")
        m.commit()
        m.unlock("candidate")
        running = m.get_config(source="running").tostring.decode()
        assert "set system name-server 192.0.2.53" in running
        reply = m.command("show version", format="xml")
        assert "<host-name>fw1</host-name>" in reply.tostring.decode()


# ---- gNMI ----------------------------------------------------------------------

def gnmi(ports):
    from pygnmi.client import gNMIclient

    return gNMIclient(target=("127.0.0.1", ports["gnmi"]), username="admin", password="YourPaSsWoRd",
                      insecure=True, skip_verify=True)


def test_gnmi_capabilities_get_set(live):
    rt, ports = live
    with gnmi(ports) as gc:
        caps = gc.capabilities()
        names = {m["name"] for m in caps["supported_models"]}
        assert {"sonic-vlan", "openconfig-interfaces"} <= names
        gc.set(update=[("/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST", [{"name": "Vlan300", "vlanid": 300}]),
                       ("/sonic-vlan:sonic-vlan/VLAN_MEMBER/VLAN_MEMBER_LIST",
                        [{"name": "Vlan300", "ifname": "Ethernet8", "tagging_mode": "untagged"}])],
               encoding="json_ietf")
        res = gc.get(path=["/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST[name=Vlan300]"], encoding="json_ietf")
        val = res["notification"][0]["update"][0]["val"]
        assert val["vlanid"] == 300
        leaf = gc.get(path=["/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST[name=Vlan300]/vlanid"], encoding="json_ietf")
        assert leaf["notification"][0]["update"][0]["val"] == 300
        ctr = gc.get(path=["/openconfig-interfaces:interfaces/interface[name=Ethernet0]/state/counters"],
                     encoding="json_ietf")
        assert ctr["notification"][0]["update"][0]["val"]["in-octets"] >= 0
    assert "Vlan300|Ethernet8" in rt.sim.devices["leaf1"].config_db["VLAN_MEMBER"]


def test_gnmi_set_is_atomic(live):
    rt, ports = live
    before = dict(rt.sim.devices["leaf1"].config_db.get("VLAN", {}))
    with gnmi(ports) as gc:
        with pytest.raises(Exception):
            gc.set(update=[("/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST", [{"name": "Vlan301", "vlanid": 301}]),
                           ("/sonic-vlan:sonic-vlan/VLAN_MEMBER/VLAN_MEMBER_LIST",
                            [{"name": "Vlan999", "ifname": "Ethernet0"}])], encoding="json_ietf")
    assert rt.sim.devices["leaf1"].config_db.get("VLAN", {}) == before  # Vlan301 not created


def test_gnmi_auth(live):
    from pygnmi.client import gNMIclient

    rt, ports = live
    with pytest.raises(Exception):
        with gNMIclient(target=("127.0.0.1", ports["gnmi"]), username="admin", password="nope",
                        insecure=True) as gc:
            gc.get(path=["/sonic-vlan:sonic-vlan"], encoding="json_ietf")


# pygnmi's background thread re-raises CANCELLED when the client closes a STREAM subscription.
@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_gnmi_subscribe_once_and_stream(live):
    rt, ports = live
    path = "/openconfig-interfaces:interfaces/interface[name=Ethernet0]/state/counters"
    with gnmi(ports) as gc:
        once = list(gc.subscribe2(subscribe={"subscription": [{"path": path, "mode": "sample"}],
                                             "mode": "once", "encoding": "json_ietf"}))
        assert any("update" in m for m in once) and any(m.get("sync_response") for m in once)
        stream = gc.subscribe2(subscribe={"subscription": [{"path": path, "mode": "sample",
                                                            "sample_interval": 200_000_000}],
                                          "mode": "stream", "encoding": "json_ietf"})
        vals = []
        t0 = time.time()
        for msg in stream:
            if "update" in msg:
                vals.append(msg["update"]["update"][0]["val"]["in-octets"])
            if len(vals) >= 3 or time.time() - t0 > 10:
                break
        stream.close()
        assert len(vals) >= 3 and vals[-1] > vals[0]


def test_gnmi_openconfig_set_get_delete(live):
    rt, ports = live
    vlan = "/openconfig-interfaces:interfaces/interface[name=Vlan320]"
    port = "/openconfig-interfaces:interfaces/interface[name=Ethernet12]"
    member = f"{port}/ethernet/switched-vlan/config"
    with gnmi(ports) as gc:
        names = {m["name"] for m in gc.capabilities()["supported_models"]}
        assert {"openconfig-acl", "openconfig-routing-policy"} <= names
        gc.set(update=[(vlan, {"config": {"name": "Vlan320"}}),
                       (member, {"openconfig-vlan:config": {"interface-mode": "ACCESS", "access-vlan": 320}}),
                       (f"{port}/config/description", '"oc"')], encoding="json_ietf")
        db = rt.sim.devices["leaf1"].config_db
        assert "Vlan320|Ethernet12" in db["VLAN_MEMBER"] and db["PORT"]["Ethernet12"]["description"] == "oc"
        got = gc.get(path=[f"{member}/access-vlan"], encoding="json_ietf")
        assert got["notification"][0]["update"][0]["val"] == 320
        gc.set(delete=[member, vlan, "/openconfig-interfaces:interfaces/interface[name=Vlan321]"])
        assert "Vlan320" not in rt.sim.devices["leaf1"].config_db["VLAN"]


def test_gnmi_openconfig_errors(live):
    rt, ports = live
    before = copy.deepcopy(rt.sim.devices["leaf1"].config_db)
    good = ("/openconfig-interfaces:interfaces/interface[name=Vlan330]", {"config": {"name": "Vlan330"}})
    with gnmi(ports) as gc:
        for path, body, message in (
                ("/openconfig-interfaces:interfaces/interface[name=Ethernet0]/config", {"tpid": "X"}, "not modelled"),
                ("/openconfig-interfaces:interfaces/interface[name=Ethernet0]/config/mtu", "{", "not valid JSON"),
                ("/openconfig-lldp:lldp/config", {"enabled": True}, "read-only")):
            with pytest.raises(Exception, match=message):
                gc.set(update=[good, (path, body)], encoding="json_ietf")
    assert rt.sim.devices["leaf1"].config_db == before


def test_gnmi_sonic_list_wrapped_in_its_own_name(live):
    rt, ports = live
    with gnmi(ports) as gc:
        gc.set(update=[("/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST[name=Vlan340]",
                        {"VLAN_LIST": [{"name": "Vlan340", "vlanid": 340}]})], encoding="json_ietf")
    assert "Vlan340" in rt.sim.devices["leaf1"].config_db["VLAN"]
