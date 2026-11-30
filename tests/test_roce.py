"""Backend (rail) fabric: tenant isolation + RoCE lossless checks."""

import pytest
from fastapi.testclient import TestClient

from conftest import SONIC
from fabricsim.app import build_control_app
from fabricsim.generator import generate
from fabricsim.simulator import Simulator

TENANTS = {"a": (1001, ["gpu01", "gpu02"]), "b": (1002, ["gpu03", "gpu04"])}


@pytest.fixture
def env():
    spec = generate(spines=0, leaves=1, gpus_per_leaf=4, firewalls=0, nic_profile="hgx-8rail-400g",
                    backend_fabric=True, roce_qos=True)
    sim = Simulator(spec)
    app = build_control_app(sim)
    ctl = TestClient(app)

    def dev(n):
        return TestClient(app, base_url=f"http://testserver/devices/{n}")

    # Onboard tenants on the backend: one VLAN per tenant on every rail, IPs per rail/tenant.
    for r in range(8):
        rail = dev(f"rail{r + 1}")
        for t, (vlan, nodes) in TENANTS.items():
            members = [{"name": f"Vlan{vlan}", "ifname": f"Ethernet{(int(n[3:]) - 1) * 4}",
                        "tagging_mode": "untagged"} for n in nodes]
            assert rail.patch("/restconf/data/sonic-vlan:sonic-vlan", auth=SONIC, json={"sonic-vlan:sonic-vlan": {
                "VLAN": {"VLAN_LIST": [{"name": f"Vlan{vlan}", "vlanid": vlan}]},
                "VLAN_MEMBER": {"VLAN_MEMBER_LIST": members}}}).status_code in (201, 204)
            for n in nodes:
                ti = 1 if t == "a" else 2
                dev(n).put(f"/agent/v1/nics/rdma{r}", json={"address": f"10.{100 + r}.{ti}.{int(n[3:])}/24"})
    return sim, ctl, dev


def trace(ctl, src, dst, proto="roce"):
    return ctl.post("/sim/reachability", json={"source": src, "destination": dst, "protocol": proto}).json()


def test_backend_isolation_and_lossless(env):
    sim, ctl, dev = env
    t = trace(ctl, "gpu01:rdma0", "10.100.1.2")
    assert t["reachable"] and t["port"] == 4791
    assert t["roce"]["lossless"] and t["roce"]["ecn"], [c for c in t["roce"]["checks"] if not c["ok"]]
    hop = t["path"][0]["hops"][0]
    assert hop == {"switch": "rail1", "segment": "Vlan1001", "in": "Ethernet0", "out": "Ethernet4", "via": None}
    assert not trace(ctl, "gpu01:rdma0", "10.100.2.3")["reachable"]  # tenant b on same rail
    m = ctl.get("/sim/reachability/matrix", params={"protocol": "roce"}).json()
    assert m["matrix"]["gpu01:rdma3"]["gpu02:rdma3"] and not m["matrix"]["gpu01:rdma3"]["gpu04:rdma3"]
    assert m["lossless"]["gpu01:rdma3"]["gpu02:rdma3"]


def test_missing_pfc_on_switch_port_is_detected(env):
    sim, ctl, dev = env
    r = dev("rail1").delete(
        "/restconf/data/sonic-port-qos-map:sonic-port-qos-map/PORT_QOS_MAP/PORT_QOS_MAP_LIST=Ethernet4/pfc_enable",
        auth=SONIC)
    assert r.status_code == 204, r.text
    t = trace(ctl, "gpu01:rdma0", "10.100.1.2")
    assert t["reachable"] and not t["roce"]["lossless"]
    bad = [c for c in t["roce"]["checks"] if c["severity"] == "fail"]
    assert bad[0]["device"] == "rail1" and bad[0]["where"] == "Ethernet4" and bad[0]["check"] == "pfc_egress"
    # other rails unaffected
    assert trace(ctl, "gpu01:rdma1", "10.101.1.2")["roce"]["lossless"]


def test_host_nic_qos_and_ecn(env):
    sim, ctl, dev = env
    dev("gpu02").put("/agent/v1/nics/rdma2/qos", json={"pfc": [], "trust": "pcp"})
    t = trace(ctl, "gpu01:rdma2", "10.102.1.2")
    fails = {(c["device"], c["check"]) for c in t["roce"]["checks"] if c["severity"] == "fail"}
    assert fails == {("gpu02", "trust"), ("gpu02", "pfc")}
    # ECN off on the rail: still lossless, but no congestion signalling
    r = dev("rail4").delete("/restconf/data/sonic-queue:sonic-queue/QUEUE/QUEUE_LIST=Ethernet4,3-4/wred_profile",
                            auth=SONIC)
    assert r.status_code == 204, r.text
    t = trace(ctl, "gpu01:rdma3", "10.103.1.2")
    assert t["roce"]["lossless"] and not t["roce"]["ecn"]


def test_qos_validation(env):
    sim, ctl, dev = env
    c = dev("rail1")
    base = "/restconf/data/sonic-port-qos-map:sonic-port-qos-map/PORT_QOS_MAP/PORT_QOS_MAP_LIST"
    r = c.patch(base, auth=SONIC, json={"sonic-port-qos-map:PORT_QOS_MAP_LIST": [
        {"ifname": "Ethernet0", "pfc_enable": "3,9"}]})
    assert r.status_code == 400 and "pfc_enable" in r.text
    r = c.patch(base, auth=SONIC, json={"sonic-port-qos-map:PORT_QOS_MAP_LIST": [
        {"ifname": "Ethernet0", "dscp_to_tc_map": "NOPE"}]})
    assert r.status_code == 400 and "not found in DSCP_TO_TC_MAP" in r.text
    r = c.patch("/restconf/data/sonic-wred-profile:sonic-wred-profile/WRED_PROFILE/WRED_PROFILE_LIST", auth=SONIC,
                json={"sonic-wred-profile:WRED_PROFILE_LIST": [{"name": "X", "ecn": "ecn_bogus"}]})
    assert r.status_code == 400
    r = c.delete("/restconf/data/sonic-buffer-profile:sonic-buffer-profile/BUFFER_PROFILE/BUFFER_PROFILE_LIST="
                 "pg_lossless_400000_5m_profile", auth=SONIC)
    assert r.status_code == 400 and "does not exist" in r.text  # still referenced by BUFFER_PG
