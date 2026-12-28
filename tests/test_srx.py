from conftest import SRX


def rpc(c, name, body=None, **params):
    return c.post(f"/rpc/{name}", auth=SRX, content=body or "", params=params)


def test_software_info(client):
    r = client("fw1").get("/rpc/get-software-information", auth=SRX)
    assert r.json()["software-information"][0]["host-name"][0]["data"] == "fw1"


def test_candidate_commit_rollback(client):
    c = client("fw1")
    r = c.post("/rpc/load-configuration@action=set@format=set", auth=SRX,
               content="set interfaces xe-0/0/1 unit 0 family inet address 203.0.113.1/24\n"
                       "set security zones security-zone untrust interfaces xe-0/0/1.0")
    assert r.status_code == 200, r.text
    committed = rpc(c, "get-configuration", format="set", database="committed").text
    assert "203.0.113.1" not in committed
    diff = c.get("/rpc/get-configuration@compare=rollback@rollback=0", auth=SRX).text
    assert "+ set interfaces xe-0/0/1 unit 0 family inet address 203.0.113.1/24" in diff
    assert rpc(c, "commit-configuration", log="first").status_code == 200
    assert "203.0.113.1/24" in rpc(c, "get-configuration", format="set", database="committed").text
    zones = c.get("/rpc/get-zones-information", auth=SRX).json()
    assert zones["zones-information"][0]["zones-security"][0]["zones-security-zonename"][0]["data"] == "untrust"
    # delete + commit, then rollback 1 restores it
    rpc(c, "load-configuration", "delete security zones security-zone untrust", format="set")
    assert rpc(c, "commit-configuration").status_code == 200
    assert "security-zone" not in rpc(c, "get-configuration", format="set", database="committed").text
    rpc(c, "load-configuration", rollback="1")
    rpc(c, "commit-configuration")
    assert "security-zone untrust" in rpc(c, "get-configuration", format="set", database="committed").text
    hist = c.get("/rpc/get-commit-information", auth=SRX).json()
    assert len(hist["commit-information"][0]["commit-history"]) == 4


def test_single_value_leaf_replaced(client):
    c = client("fw1")
    rpc(c, "load-configuration", "set interfaces xe-0/0/0 vlan-tagging\n"
                                 "set interfaces xe-0/0/0 unit 100 vlan-id 100\n"
                                 "set interfaces xe-0/0/0 unit 100 vlan-id 101", format="set")
    cfg = rpc(c, "get-configuration", format="set").text
    assert "vlan-id 101" in cfg and "vlan-id 100" not in cfg


def test_commit_check_errors(client):
    c = client("fw1")
    rpc(c, "load-configuration", "set security zones security-zone trust interfaces xe-0/0/2.0\n"
                                 "set interfaces xe-0/0/9 unit 0 family inet address 1.1.1.1/24\n"
                                 "set security policies from-zone trust to-zone nowhere policy p1 match "
                                 "source-address ghost destination-address any application any\n"
                                 "set security policies from-zone trust to-zone nowhere policy p1 then permit",
        format="set")
    r = rpc(c, "commit-configuration", check="")
    assert r.status_code == 400
    msg = r.json()["rpc-error"][0]["error-message"]
    for frag in ("xe-0/0/2.0 is not configured", "xe-0/0/9: interface does not exist",
                 "zone nowhere is not defined", "address ghost not found"):
        assert frag in msg, msg
    # committed config untouched, discard-changes restores the candidate
    rpc(c, "discard-changes")
    assert "trust" not in rpc(c, "get-configuration", format="set").text


def test_json_merge(client):
    c = client("fw1")
    body = '{"configuration": {"system": {"ntp": {"server": {"10.0.0.1": {}}}}}}'
    assert rpc(c, "load-configuration", body, format="json", action="merge").status_code == 200
    cfg = c.get("/rpc/get-configuration", auth=SRX).json()["configuration"]
    assert "10.0.0.1" in cfg["system"]["ntp"]["server"] and "host-name" in cfg["system"]


def test_text_format_replace_semantics(client):
    c = client("fw1")
    rpc(c, "load-configuration", "set system ntp server 10.0.0.1\nset system ntp server 10.0.0.2\n"
                                 "set system name-server 1.1.1.1", format="set")
    # action=replace only swaps the subtree tagged replace:, everything else merges
    rpc(c, "load-configuration", "system { replace: ntp { server 10.9.9.9; } domain-name lab; }",
        format="text", action="replace")
    cfg = rpc(c, "get-configuration", format="set").text
    assert "ntp server 10.9.9.9" in cfg and "10.0.0.1" not in cfg
    assert "name-server 1.1.1.1" in cfg and "domain-name lab" in cfg
    rpc(c, "load-configuration", "system { host-name only; }", format="text", action="override")
    assert rpc(c, "get-configuration", format="set").text.strip() == "set system host-name only"


def test_a_second_nat_pool_keeps_the_first(client):
    c = client("fw1")
    rpc(c, "load-configuration", "set security nat destination pool web address 10.0.0.1/32\n"
                                 "set security nat destination pool ssh address 10.0.0.2/32\n"
                                 "set security nat source pool out address 203.0.113.9/32\n"
                                 "set security nat source pool out2 address 203.0.113.8/32\n"
                                 "set security nat destination rule-set in rule r then destination-nat pool web\n"
                                 "set security nat destination rule-set in rule r then destination-nat pool ssh",
        format="set")
    cfg = rpc(c, "get-configuration", format="set").text
    for kept in ("destination pool web", "destination pool ssh", "source pool out ", "source pool out2 "):
        assert kept in cfg
    assert "destination-nat pool ssh" in cfg and "destination-nat pool web" not in cfg


def test_reordering_policies_is_a_change_that_commits(client):
    c = client("fw1")
    policy = "security policies from-zone a to-zone b policy {} "
    zones = "set security zones security-zone a\nset security zones security-zone b\n"

    def order():
        cfg = rpc(c, "get-configuration", format="set", database="committed").text
        return [line.split()[8] for line in cfg.splitlines() if " policy " in line and " then " in line]

    def add(name, action):
        return "".join(f"set {policy.format(name)}{part}\n" for part in (
            "match source-address any", "match destination-address any", "match application any", f"then {action}"))

    rpc(c, "load-configuration", zones + add("p1", "permit") + add("p2", "deny"), format="set")
    assert rpc(c, "commit-configuration").status_code == 200
    assert order() == ["p1", "p2"]
    rpc(c, "load-configuration", f"delete {policy.format('p1')}\n" + add("p1", "permit"), format="set")
    assert rpc(c, "commit-configuration").status_code == 200
    assert order() == ["p2", "p1"]
