"""SRX source / destination / static NAT with proxy-ARP and stateful return."""

import tenant_isolation as ti
from conftest import ROOT, SRX
from fastapi.testclient import TestClient

from fabricsim.app import build_control_app
from fabricsim.simulator import Simulator


def commit(client, cmds):
    ti.srx_commit(client("fw1"), "\n".join(cmds), "nat test")


def reach(ctl, a, b, **kw):
    return ctl.post("/sim/reachability", json={"source": a, "destination": b, **kw}).json()


def test_source_nat_interface(client, ctl):
    ti.onboard(client)
    client("internet").put("/agent/v1/nics/eth0", json={"address": "203.0.113.10/24"})  # no route back to tenants
    t = reach(ctl, "gpu01", "203.0.113.10")
    assert not t["reachable"] and "return path failed" in t["reason"]
    rs = "set security nat source rule-set outbound"
    commit(client, [f"{rs} from zone tenant-a", f"{rs} to zone untrust",
                    f"{rs} rule snat match source-address 10.100.0.0/24",
                    f"{rs} rule snat then source-nat interface"])
    t = reach(ctl, "gpu01", "203.0.113.10")
    assert t["reachable"], t["reason"]
    assert t["delivered"]["src"] == "203.0.113.1"
    assert t["nat"][0]["orig_src"] == "10.100.0.11" and t["nat"][0]["nat_src"] == "203.0.113.1"
    assert any("reverse NAT" in h["action"] for h in t["return"])
    # tenant-b has no SNAT rule: still un-routable from the internet's point of view
    assert not reach(ctl, "gpu02", "203.0.113.10")["reachable"]


def test_destination_nat_needs_proxy_arp(client, ctl):
    ti.onboard(client)
    dp = "set security nat destination"
    cmds = [f"{dp} pool ssh-gpu01 address 10.100.0.11/32 port 22",
            f"{dp} rule-set inbound from zone untrust",
            f"{dp} rule-set inbound rule ssh match destination-address 203.0.113.50/32",
            f"{dp} rule-set inbound rule ssh match destination-port 2222",
            f"{dp} rule-set inbound rule ssh then destination-nat pool ssh-gpu01",
            "set security address-book global address gpu01 10.100.0.11/32"]
    p = "set security policies from-zone untrust to-zone tenant-a policy ssh-in"
    cmds += [f"{p} match source-address any", f"{p} match destination-address gpu01",
             f"{p} match application junos-ssh", f"{p} then permit"]
    commit(client, cmds)
    t = reach(ctl, "internet", "203.0.113.50", protocol="tcp", port=2222)
    assert not t["reachable"] and "no proxy-arp entry" in t["reason"]
    commit(client, ["set security nat proxy-arp interface xe-0/0/1.0 address 203.0.113.50/32"])
    t = reach(ctl, "internet", "203.0.113.50", protocol="tcp", port=2222)
    assert t["reachable"], t["reason"]
    assert t["delivered"] == {"to": "gpu01:eth0", "src": "203.0.113.10", "dst": "10.100.0.11", "port": 22}
    # the policy is evaluated on the translated destination: port 80 is not forwarded
    assert not reach(ctl, "internet", "203.0.113.50", protocol="tcp", port=80)["reachable"]


def test_static_nat_is_bidirectional(client, ctl):
    ti.onboard(client)
    st = "set security nat static rule-set one-to-one"
    p = "set security policies from-zone untrust to-zone tenant-b policy ping-in"
    commit(client, [f"{st} from zone untrust", f"{st} rule s1 match destination-address 203.0.113.60/32",
                    f"{st} rule s1 then static-nat prefix 10.200.0.11/32",
                    "set security nat proxy-arp interface xe-0/0/1.0 address 203.0.113.60/32",
                    f"{p} match source-address any", f"{p} match destination-address any",
                    f"{p} match application junos-icmp-all", f"{p} then permit"])
    inbound = reach(ctl, "internet", "203.0.113.60")
    assert inbound["reachable"] and inbound["delivered"]["dst"] == "10.200.0.11"
    outbound = reach(ctl, "gpu02", "203.0.113.10")
    assert outbound["reachable"] and outbound["delivered"]["src"] == "203.0.113.60"


def test_nat_commit_check_and_rpcs(client, ctl):
    ti.onboard(client)
    c = client("fw1")
    c.post("/rpc/load-configuration@format=set", auth=SRX, content=(
        "set security nat source rule-set x from zone tenant-a\nset security nat source rule-set x to zone nowhere\n"
        "set security nat source rule-set x rule r match source-address 10.0.0.0/8\n"
        "set security nat source rule-set x rule r then source-nat pool missing"))
    r = c.post("/rpc/commit-configuration", auth=SRX)
    assert r.status_code == 400 and "pool missing is not defined" in r.text and "zone nowhere" in r.text
    c.post("/rpc/discard-changes", auth=SRX)
    commit(client, ["set security nat source rule-set o from zone tenant-a", "set security nat source rule-set o to zone untrust",
                    "set security nat source rule-set o rule r match source-address 10.100.0.0/24",
                    "set security nat source rule-set o rule r then source-nat interface"])
    info = c.get("/rpc/retrieve-source-nat-rule-information", auth=SRX).json()
    entry = info["source-nat-rule-detail-information"][0]["source-nat-rule-entry"][0]
    assert entry["rule-name"][0]["data"] == "r" and "interface" in entry["rule-action"][0]["data"]


def _edit(sim, name, commands):
    rpc, c = f"/devices/{name}/rpc", TestClient(build_control_app(sim))
    c.post(f"{rpc}/load-configuration@action=set@format=set", auth=SRX, content=commands)
    assert c.post(f"{rpc}/commit-configuration", auth=SRX).status_code == 200


def test_a_reply_through_a_firewall_without_the_session_is_dropped():
    """Two firewalls that don't share sessions: without source NAT, replies all return through fw1."""
    sim = Simulator.from_file(ROOT / "topologies" / "l3-ecmp-firewalls.yaml")

    def flows():
        out = {}
        for port in range(1001, 1009):
            r = sim.fabric.trace("gpu01", "203.0.113.10", "tcp", port)
            out.setdefault(next(h["device"] for h in r["forward"] if h["device"].startswith("fw")), []).append(r)
        return out

    assert all(r["reachable"] for rs in flows().values() for r in rs)
    for fw in ("fw1", "fw2"):
        _edit(sim, fw, "delete security nat source")
    by_fw = flows()
    assert by_fw["fw1"] and all(r["reachable"] and r["nat"] == [] for r in by_fw["fw1"])
    assert by_fw["fw2"] and all(not r["reachable"] for r in by_fw["fw2"])
    assert "return path failed: fw1: no session for the reply" in by_fw["fw2"][0]["reason"]


def test_source_nat_is_reversed_when_the_way_out_is_a_static_route():
    spec = {"name": "up", "devices": [
        {"name": "fw", "type": "srx", "port": 9100, "initial_config": """
            set interfaces xe-0/0/0 unit 0 family inet address 10.0.0.1/24
            set interfaces xe-0/0/1 unit 0 family inet address 198.51.100.1/24
            set routing-options static route 0.0.0.0/0 next-hop 198.51.100.2
            set security zones security-zone trust interfaces xe-0/0/0.0
            set security zones security-zone untrust interfaces xe-0/0/1.0
            set security policies from-zone trust to-zone untrust policy p match source-address any
            set security policies from-zone trust to-zone untrust policy p match destination-address any
            set security policies from-zone trust to-zone untrust policy p match application any
            set security policies from-zone trust to-zone untrust policy p then permit
            set security nat source rule-set o from zone trust
            set security nat source rule-set o to zone untrust
            set security nat source rule-set o rule r match source-address 10.0.0.0/24
            set security nat source rule-set o rule r then source-nat interface"""},
        {"name": "sw", "type": "sonic", "port": 9001, "config_db": {
            "INTERFACE": {"Ethernet0": {}, "Ethernet0|198.51.100.2/24": {}, "Ethernet4": {},
                          "Ethernet4|203.0.113.1/24": {}}}},
        {"name": "a", "type": "host", "nics": [{"name": "eth0", "address": "10.0.0.2/24", "gateway": "10.0.0.1"}]},
        {"name": "b", "type": "host", "nics": [{"name": "eth0", "address": "203.0.113.9/24",
                                               "gateway": "203.0.113.1"}]}],
        "links": [["a:eth0", "fw:xe-0/0/0"], ["fw:xe-0/0/1", "sw:Ethernet0"], ["sw:Ethernet4", "b:eth0"]]}
    r = Simulator(spec).fabric.trace("a", "203.0.113.9", "tcp", 443)
    assert r["reachable"], r["reason"]
    assert any("reverse NAT" in h["action"] for h in r["return"])
