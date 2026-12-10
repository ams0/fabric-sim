"""Logical systems and tenant systems on the SRX, driven through the Junos REST API."""

from types import SimpleNamespace

import tenant_isolation as ti
from conftest import SRX
from fabricsim.netconf import NetconfSession
from fabricsim.shells import shell_for

LSYS_A = "set logical-systems LSYS-A "
TSYS_B = "set tenants TSYS-B "
PERMIT = "match source-address any\n{p} match destination-address any\n{p} match application any\n{p} then permit"

# Root: internet uplink, plus lt-0/0/0.0 towards LSYS-A. LSYS-A: VLAN 100, default route to the root.
# TSYS-B: VLAN 200 (a root unit handed over by its routing-instance), no way out.
FW_CONFIG = "\n".join([
    "set interfaces xe-0/0/0 vlan-tagging",
    "set interfaces xe-0/0/1 unit 0 family inet address 203.0.113.1/24",
    "set interfaces lt-0/0/0 unit 0 encapsulation ethernet",
    "set interfaces lt-0/0/0 unit 0 peer-unit 1",
    "set interfaces lt-0/0/0 unit 0 family inet address 10.255.0.1/30",
    "set security zones security-zone untrust interfaces xe-0/0/1.0",
    "set security zones security-zone tenants interfaces lt-0/0/0.0",
    "set routing-options static route 10.100.0.0/24 next-hop 10.255.0.2",
    "set security policies from-zone tenants to-zone untrust policy out " + PERMIT.format(
        p="set security policies from-zone tenants to-zone untrust policy out"),
    "set system security-profile SP-A policy maximum 10",
    "set system security-profile SP-A zone maximum 4",
    "set system security-profile SP-A logical-system LSYS-A",
    LSYS_A + "interfaces xe-0/0/0 unit 100 vlan-id 100",
    LSYS_A + "interfaces xe-0/0/0 unit 100 family inet address 10.100.0.1/24",
    LSYS_A + "interfaces lt-0/0/0 unit 1 encapsulation ethernet",
    LSYS_A + "interfaces lt-0/0/0 unit 1 peer-unit 0",
    LSYS_A + "interfaces lt-0/0/0 unit 1 family inet address 10.255.0.2/30",
    LSYS_A + "security zones security-zone trust interfaces xe-0/0/0.100 host-inbound-traffic system-services ping",
    LSYS_A + "security zones security-zone uplink interfaces lt-0/0/0.1",
    LSYS_A + "routing-options static route 0.0.0.0/0 next-hop 10.255.0.1",
    LSYS_A + "security policies from-zone trust to-zone uplink policy out " + PERMIT.format(
        p=LSYS_A + "security policies from-zone trust to-zone uplink policy out"),
    "set interfaces xe-0/0/0 unit 200 vlan-id 200",
    "set interfaces xe-0/0/0 unit 200 family inet address 10.200.0.1/24",
    "set system security-profile SP-B tenant TSYS-B",
    TSYS_B + "routing-instances B-vr instance-type virtual-router",
    TSYS_B + "routing-instances B-vr interface xe-0/0/0.200",
    TSYS_B + "security zones security-zone trust interfaces xe-0/0/0.200 host-inbound-traffic system-services ping",
])


def rpc(c, name, body=None, **params):
    return c.post(f"/rpc/{name}", auth=SRX, content=body or "", params=params)


def reach(ctl, src, dst, **kw):
    return ctl.post("/sim/reachability", json={"source": src, "destination": dst, **kw}).json()


def onboard(client, fw_config=FW_CONFIG):
    """Switches and hosts as in examples/tenant_isolation.py; the firewall uses logical/tenant systems."""
    for leaf in ti.LEAF_VTEPS:
        ti.sonic_ensure_vtep(client(leaf), leaf)
    for t in ti.TENANTS.values():
        for leaf in ti.LEAF_VTEPS:
            untagged = [p.split(":")[1] for p in t["nodes"].values() if p.startswith(leaf + ":")]
            tagged = [ti.BORDER[1]] if leaf == ti.BORDER[0] else []
            ti.sonic_add_tenant_vlan(client(leaf), t["vlan"], t["vni"], untagged, tagged)
        for i, node in enumerate(sorted(t["nodes"]), start=11):
            ti.ok(client(node).put("/agent/v1/nics/eth0", json={
                "address": f"{t['subnet']}.{i}/24", "gateway": f"{t['subnet']}.1"}))
    ti.srx_commit(client("fw1"), fw_config, "logical and tenant systems")


def commit_errors(c, config):
    rpc(c, "load-configuration", config, format="set")
    r = rpc(c, "commit-configuration", check="")
    assert r.status_code == 400, r.text
    rpc(c, "discard-changes")
    return r.json()["rpc-error"][0]["error-message"]


def test_logical_system_reaches_internet_through_root(client, ctl):
    onboard(client)
    r = reach(ctl, "gpu01", "internet")
    assert r["reachable"], r
    actions = [h["action"] for h in r["forward"] if h["device"] == "fw1"]
    assert any(a.startswith("[logical-system LSYS-A] policy out (trust -> uplink) permit") for a in actions), actions
    assert any(a.startswith("policy out (tenants -> untrust) permit") for a in actions), actions
    assert any("existing session" in h["action"] for h in r["return"] if h["device"] == "fw1")
    # the gateway answers ping inside the logical system; same-VLAN traffic never touches the firewall
    assert reach(ctl, "gpu01", "10.100.0.1")["reachable"]
    assert reach(ctl, "gpu01", "gpu03")["reachable"]
    # unsolicited inbound: the root has no untrust -> tenants policy
    r = reach(ctl, "internet", "gpu01")
    assert not r["reachable"] and r["reason"] == "fw1: no policy matched untrust -> tenants (default deny)"


def test_systems_are_isolated(client, ctl):
    onboard(client)
    assert reach(ctl, "gpu02", "10.200.0.1")["reachable"]  # tenant gateway, host-inbound ping
    r = reach(ctl, "gpu02", "internet")
    assert r["reason"] == "fw1 tenant TSYS-B: no route to 203.0.113.10 in routing-instance B-vr", r
    # LSYS-A hands everything to the root, which has no route into the tenant system
    r = reach(ctl, "gpu01", "gpu02")
    assert r["reason"] == "fw1: no route to 10.200.0.11 in routing-instance default", r
    r = reach(ctl, "gpu02", "gpu01")
    assert "no route to 10.100.0.11 in routing-instance B-vr" in r["reason"], r


def test_policy_in_one_system_does_not_leak(client, ctl):
    onboard(client)
    # a root policy named like LSYS-A's zones must not open anything inside LSYS-A
    p = "set security policies from-zone trust to-zone uplink policy root-only"
    cfg = f"set security zones security-zone trust\nset security zones security-zone uplink\n{p} " + PERMIT.format(p=p)
    ti.srx_commit(client("fw1"), cfg, "root zones with LSYS names")
    d = "delete logical-systems LSYS-A security policies"
    ti.srx_commit(client("fw1"), d, "drop LSYS-A policies")
    r = reach(ctl, "gpu01", "internet")
    assert r["reason"] == "fw1 logical-system LSYS-A: no policy matched trust -> uplink (default deny)", r


def test_scoped_rpcs(client):
    onboard(client)
    c = client("fw1")

    def zones(**p):
        z = rpc(c, "get-zones-information", **p).json()["zones-information"][0]["zones-security"]
        return sorted((x.get("logical-system-name", x.get("tenant-name", [{"data": ""}]))[0]["data"],
                       x["zones-security-zonename"][0]["data"]) for x in z)

    assert zones() == [("", "tenants"), ("", "untrust")]
    assert zones(**{"logical-system": "LSYS-A"}) == [("LSYS-A", "trust"), ("LSYS-A", "uplink")]
    assert zones(tenant="all") == [("TSYS-B", "trust")]
    r = rpc(c, "get-zones-information", **{"logical-system": "nope"})
    assert r.status_code == 400 and "logical-system nope does not exist" in r.text

    routes = rpc(c, "get-route-information", tenant="TSYS-B").json()["route-information"][0]["route-table"]
    assert [t["table-name"][0]["data"] for t in routes] == ["B-vr.inet.0"]
    assert routes[0]["tenant-name"][0]["data"] == "TSYS-B"
    ifs = rpc(c, "get-interface-information", **{"logical-system": "LSYS-A"}).json()
    names = [lu["name"][0]["data"] for p in ifs["interface-information"][0]["physical-interface"]
             for lu in p.get("logical-interface", [])]
    assert names == ["xe-0/0/0.100", "lt-0/0/0.1"]
    pols = rpc(c, "get-firewall-policies", **{"logical-system": "LSYS-A"}).json()
    ctx = pols["security-policies"][0]["security-context"][0]
    assert ctx["context-information"][0]["source-zone-name"][0]["data"] == "trust"
    assert ctx["logical-system-name"][0]["data"] == "LSYS-A"


def test_commit_check(client):
    c = client("fw1")
    lsys = "set logical-systems L1 "
    msg = commit_errors(c, "\n".join([
        lsys + "interfaces xe-0/0/2 unit 0 family inet address 10.1.0.1/24",
        "set interfaces xe-0/0/2 unit 0 family inet address 10.1.0.1/24",           # same unit in root and L1
        lsys + "security zones security-zone z interfaces xe-0/0/3.0",            # not configured anywhere
        "set interfaces xe-0/0/3 unit 0 family inet address 10.3.0.1/24",
        "set security zones security-zone r interfaces xe-0/0/3.0",
        lsys + "interfaces lt-0/0/0 unit 5 peer-unit 6",                           # peer missing
        "set interfaces lt-0/0/0 unit 7 peer-unit 8",
        "set interfaces lt-0/0/0 unit 8 peer-unit 9",                              # 7 -> 8 -> 9 (missing)
        "set tenants T1 routing-instances a instance-type virtual-router",
        "set tenants T1 routing-instances b instance-type vrf",
        "set system security-profile P2 logical-system NOPE",
        "set system security-profile P1 tenant T1",
    ]))
    for expect in [
        "logical-systems L1 interfaces xe-0/0/2.0: already configured in the root",
        "logical-systems L1 security-zone z: interface xe-0/0/3.0 belongs to the root",
        "logical-systems L1 interfaces lt-0/0/0 unit 5: peer-unit 6 is not configured",
        "interfaces lt-0/0/0 unit 8: peer-unit 9 is not configured",
        "interfaces lt-0/0/0 unit 7: peer-unit 8 does not point back to unit 7",
        "tenants T1: a tenant system supports only one routing-instance (a, b)",
        "tenants T1 routing-instances b: instance-type must be virtual-router",
        "system security-profile P2: logical-system NOPE is not defined",
        "logical-systems L1: not bound to a security profile",
    ]:
        assert expect in msg, (expect, msg)
    assert "tenants T1: not bound" not in msg

    # security-profile maximums
    p = lsys + "security policies from-zone a to-zone a policy"
    cfg = "\n".join(["set system security-profile P policy maximum 1",
                     "set system security-profile P logical-system L1",
                     lsys + "security zones security-zone a"]
                    + [f"{p} p{i} " + PERMIT.format(p=f"{p} p{i}") for i in (1, 2)])
    assert "logical-systems L1: policy count 2 exceeds security-profile P maximum 1" in commit_errors(c, cfg)
    rpc(c, "load-configuration", cfg.replace("maximum 1", "maximum 2"), format="set")
    assert rpc(c, "commit-configuration").status_code == 200


def test_tenant_unit_cannot_stay_in_root_zone(client):
    c = client("fw1")
    msg = commit_errors(c, "\n".join([
        "set interfaces xe-0/0/2 unit 0 family inet address 10.2.0.1/24",
        "set security zones security-zone r interfaces xe-0/0/2.0",
        "set system security-profile P tenant T",
        "set tenants T routing-instances vr instance-type virtual-router",
        "set tenants T routing-instances vr interface xe-0/0/2.0",
    ]))
    assert "security-zone r: interface xe-0/0/2.0 belongs to tenant T" in msg, msg


def test_junos_cli(sim, client):
    onboard(client)
    s = shell_for(lambda: sim, sim.devices["fw1"], "root")
    out, _ = s.run("show security zones logical-system LSYS-A")
    assert "Logical system: LSYS-A" in out and "Security zone: uplink" in out and "untrust" not in out
    assert "Tenant: TSYS-B" in s.run("show security zones tenant all")[0]
    out, rc = s.run("set cli logical-system NOPE")
    assert rc == 1 and "logical-system NOPE does not exist" in out

    # "set cli logical-system" scopes the prompt, show commands and configuration mode
    assert s.run("set cli logical-system LSYS-A")[0] == "Logical system: LSYS-A"
    assert s.prompt() == "root@fw1:LSYS-A> "
    out, _ = s.run("show route")
    assert "10.100.0.0/24" in out and "0.0.0.0/0" in out and "203.0.113.0/24" not in out
    s.run("configure")
    s.run("set security zones security-zone dmz")
    s.run("edit security policies from-zone trust to-zone uplink policy web")
    for line in ("match source-address any", "match destination-address any", "match application junos-http",
                 "then deny"):
        s.run(f"set {line}")
    s.run("top")
    assert "set security-zone dmz" in s.run("show security zones | display set")[0]  # relative, as at the root
    assert s.run("commit and-quit")[0].startswith("commit complete")
    cfg = sim.devices["fw1"].committed
    assert "dmz" in cfg["logical-systems"]["LSYS-A"]["security"]["zones"]["security-zone"]
    assert "dmz" not in cfg["security"]["zones"]["security-zone"]
    out, _ = s.run("show configuration security policies | display set")
    assert "set security policies from-zone trust to-zone uplink policy web then deny" in out
    out, _ = s.run("show security policies")
    assert "Policy: web" in out and "From zone: tenants" not in out

    assert s.run("clear cli logical-system")[0] == "Cleared default logical system"
    assert s.prompt() == "root@fw1> "
    out, _ = s.run("show security policies")
    assert "From zone: tenants" in out and "Policy: web" not in out
    out, _ = s.run("show interfaces terse")
    assert "lt-0/0/0.0" in out and "10.255.0.2/30" in out


def test_netconf(sim, client):
    onboard(client)
    nc = NetconfSession(SimpleNamespace(sim=sim), "fw1", "root")
    reply, _ = nc.handle(b"<rpc><get-zones-information><logical-system>LSYS-A</logical-system>"
                         b"</get-zones-information></rpc>")
    assert b"<zones-security-zonename>uplink</zones-security-zonename>" in reply
    assert b"<logical-system-name>LSYS-A</logical-system-name>" in reply and b"untrust" not in reply
    reply, _ = nc.handle(b"<rpc><command>show route tenant TSYS-B</command></rpc>")
    assert b"<table-name>B-vr.inet.0</table-name>" in reply and b"203.0.113" not in reply
    reply, _ = nc.handle(b"<rpc><command>show security zones logical-system NOPE</command></rpc>")
    assert b"logical-system NOPE does not exist" in reply
