"""LACP / MCLAG behaviour."""

import copy

import pytest
from fastapi.testclient import TestClient

from conftest import SONIC
from fabricsim.app import build_control_app
from fabricsim.simulator import Simulator


def leaf_db(src_ip, peer_ip):
    return {
        "VLAN": {"Vlan100": {"vlanid": "100"}},
        "PORTCHANNEL": {"PortChannel1": {"admin_status": "up", "min_links": "1"},
                        "PortChannel99": {"admin_status": "up"}},
        "PORTCHANNEL_MEMBER": {"PortChannel1|Ethernet0": {}, "PortChannel99|Ethernet120": {},
                               "PortChannel99|Ethernet124": {}},
        "VLAN_MEMBER": {"Vlan100|PortChannel1": {"tagging_mode": "untagged"},
                        "Vlan100|PortChannel99": {"tagging_mode": "tagged"},
                        "Vlan100|Ethernet4": {"tagging_mode": "untagged"}},
        "MCLAG_DOMAIN": {"1": {"source_ip": src_ip, "peer_ip": peer_ip, "peer_link": "PortChannel99"}},
        "MCLAG_INTERFACE": {"1|PortChannel1": {"if_type": "PortChannel"}},
    }


TOPO = {
    "name": "mclag",
    "devices": [
        {"name": "leafA", "type": "sonic", "port": 9601, "config_db": leaf_db("10.9.9.1", "10.9.9.2")},
        {"name": "leafB", "type": "sonic", "port": 9602, "config_db": leaf_db("10.9.9.2", "10.9.9.1")},
        {"name": "gpu1", "type": "gpu_node", "port": 9611, "nics": ["eth0", "eth1"],
         "bonds": [{"name": "bond0", "mode": "802.3ad", "members": ["eth0", "eth1"], "address": "10.0.0.1/24"}]},
        {"name": "gpu2", "type": "gpu_node", "port": 9612, "nics": [{"name": "eth0", "address": "10.0.0.2/24"}]},
    ],
    "links": [
        ["gpu1:eth0", "leafA:Ethernet0"], ["gpu1:eth1", "leafB:Ethernet0"], ["gpu2:eth0", "leafB:Ethernet4"],
        ["leafA:Ethernet120", "leafB:Ethernet120"], ["leafA:Ethernet124", "leafB:Ethernet124"],
    ],
}


@pytest.fixture
def env():
    sim = Simulator(copy.deepcopy(TOPO))
    app = build_control_app(sim)
    ctl = TestClient(app)

    def dev(name):
        return TestClient(app, base_url=f"http://testserver/devices/{name}")

    return sim, ctl, dev


def reach(ctl, a, b):
    return ctl.post("/sim/reachability", json={"source": a, "destination": b}).json()


def test_mclag_bundles_both_members(env):
    sim, ctl, dev = env
    lag = sim.lag()
    assert lag.mclag[("leafA", "1")]["state"] == "up" and lag.mclag[("leafA", "1")]["peer"] == "leafB"
    assert lag.groups[("gpu1", "bond0")]["members"] == {"eth0": "bundled", "eth1": "bundled"}
    assert lag.groups[("leafA", "PortChannel99")]["members"] == {"Ethernet120": "bundled", "Ethernet124": "bundled"}
    assert reach(ctl, "gpu1", "10.0.0.2")["reachable"]
    bond = dev("gpu1").get("/agent/v1/bonds/bond0").json()
    assert bond["oper_up"] and bond["member_state"]["eth1"] == "bundled"
    lacp = dev("leafB").get("/restconf/data/openconfig-lacp:lacp", auth=SONIC).json()
    pc1 = next(i for i in lacp["openconfig-lacp:lacp"]["interfaces"]["interface"] if i["name"] == "PortChannel1")
    assert pc1["state"]["mclag-domain"] == "1"
    assert pc1["members"]["member"][0]["state"]["synchronization"] == "IN_SYNC"
    mc = dev("leafA").get("/restconf/data/openconfig-mclag:mclag", auth=SONIC).json()
    assert mc["openconfig-mclag:mclag"]["mclag-domains"]["mclag-domain"][0]["state"]["oper-status"] == "OPER_UP"


def test_mclag_member_failover(env):
    sim, ctl, dev = env
    link = next(l for l in sim.links if l.a == ("gpu1", "eth0"))
    ctl.post(f"/sim/links/{link.id}/down")
    lag = sim.lag()
    assert lag.groups[("gpu1", "bond0")]["members"] == {"eth0": "down", "eth1": "bundled"}
    assert reach(ctl, "gpu1", "10.0.0.2")["reachable"]


def test_without_mclag_one_aggregator_goes_standby(env):
    sim, ctl, dev = env
    r = dev("leafB").delete("/restconf/data/sonic-mclag:sonic-mclag/MCLAG_INTERFACE/MCLAG_INTERFACE_LIST=1,PortChannel1",
                            auth=SONIC)
    assert r.status_code == 204, r.text
    lag = sim.lag()
    assert lag.groups[("gpu1", "bond0")]["members"] == {"eth0": "bundled", "eth1": "standby"}
    assert reach(ctl, "gpu1", "10.0.0.2")["reachable"]  # still works through leafA + peer link


def test_peer_link_down_breaks_mclag(env):
    sim, ctl, dev = env
    for l in sim.links:
        if l.a[1] in ("Ethernet120", "Ethernet124"):
            ctl.post(f"/sim/links/{l.id}/down")
    lag = sim.lag()
    assert lag.mclag[("leafA", "1")]["state"] == "down" and "peer link" in lag.mclag[("leafA", "1")]["reason"]


def test_bond_mode_mismatch_suspends_switch_side(env):
    sim, ctl, dev = env
    r = dev("gpu1").put("/agent/v1/bonds/bond0", json={"mode": "active-backup", "members": ["eth0", "eth1"],
                                                       "address": "10.0.0.1/24"})
    assert r.status_code == 200 and r.json()["member_state"] == {"eth0": "active", "eth1": "backup"}
    lag = sim.lag()
    assert lag.port_state[("leafA", "Ethernet0")]["state"] == "suspended"
    res = reach(ctl, "gpu1", "10.0.0.2")
    assert not res["reachable"] and "ARP failed" in res["reason"]


def test_lag_validation(env):
    sim, ctl, dev = env
    c = dev("leafA")
    pcm = "/restconf/data/sonic-portchannel:sonic-portchannel/PORTCHANNEL_MEMBER"
    r = c.post(pcm, auth=SONIC, json={"sonic-portchannel:PORTCHANNEL_MEMBER_LIST": [
        {"name": "PortChannel99", "ifname": "Ethernet0"}]})
    assert r.status_code == 400 and "already member" in r.text
    r = c.post(pcm, auth=SONIC, json={"sonic-portchannel:PORTCHANNEL_MEMBER_LIST": [
        {"name": "PortChannel1", "ifname": "Ethernet4"}]})
    assert r.status_code == 400 and "has VLAN membership" in r.text
    r = c.post("/restconf/data/sonic-mclag:sonic-mclag/MCLAG_INTERFACE", auth=SONIC, json={
        "sonic-mclag:MCLAG_INTERFACE_LIST": [{"domain_id": "1", "if_name": "PortChannel7"}]})
    assert r.status_code == 400 and "PORTCHANNEL PortChannel7 does not exist" in r.text
    r = c.post("/restconf/data/sonic-portchannel:sonic-portchannel/PORTCHANNEL", auth=SONIC, json={
        "sonic-portchannel:PORTCHANNEL_LIST": [{"name": "Po5"}]})
    assert r.status_code == 400
    bad = dev("gpu1").put("/agent/v1/bonds/bond1", json={"members": ["eth0"]})
    assert bad.status_code == 400 and "already belongs" in bad.text


def test_status_reports_lags(env):
    sim, ctl, dev = env
    st = {d["name"]: d for d in ctl.get("/sim/status").json()["devices"]}
    assert {l["name"] for l in st["leafA"]["lags"]} == {"PortChannel1", "PortChannel99"}
    assert st["leafA"]["mclag"][0]["state"] == "up"
    eth0 = next(i for i in st["gpu1"]["interfaces"] if i["name"] == "eth0")
    assert eth0["lag"] == {"group": "bond0", "state": "bundled"}


@pytest.mark.parametrize("fields", [{"min_links": "2"}, {"admin_status": "down"}])
def test_a_portchannel_that_is_down_carries_no_traffic(env, fields):
    sim, ctl, _ = env
    ctl.post("/sim/links/link1/down")  # gpu1 now depends on leafA's PortChannel1, which has one member
    assert reach(ctl, "gpu1", "10.0.0.2")["reachable"]
    db = copy.deepcopy(sim.devices["leafA"].config_db)
    db["PORTCHANNEL"]["PortChannel1"].update(fields)
    sim.devices["leafA"].commit(db)
    assert not sim.lag().groups[("leafA", "PortChannel1")]["oper_up"]
    assert not reach(ctl, "gpu1", "10.0.0.2")["reachable"]
