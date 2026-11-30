from conftest import SONIC

V = "/restconf/data/sonic-vlan:sonic-vlan"


def test_auth_required(client):
    assert client("leaf1").get(V).status_code == 401


def test_vlan_crud(client):
    c = client("leaf1")
    r = c.post(f"{V}/VLAN", auth=SONIC, json={"sonic-vlan:VLAN_LIST": [{"name": "Vlan100", "vlanid": 100}]})
    assert r.status_code == 201, r.text
    r = c.post(f"{V}/VLAN", auth=SONIC, json={"sonic-vlan:VLAN_LIST": [{"name": "Vlan100", "vlanid": 100}]})
    assert r.status_code == 409
    assert c.get(f"{V}/VLAN/VLAN_LIST=Vlan100/vlanid", auth=SONIC).json() == {"sonic-vlan:vlanid": 100}
    r = c.patch(f"{V}/VLAN/VLAN_LIST=Vlan100/mtu", auth=SONIC, json={"sonic-vlan:mtu": 9000})
    assert r.status_code == 204
    assert c.get(f"{V}/VLAN/VLAN_LIST=Vlan100", auth=SONIC).json()["sonic-vlan:VLAN_LIST"][0]["mtu"] == 9000
    # member
    r = c.put(f"{V}/VLAN_MEMBER/VLAN_MEMBER_LIST=Vlan100,Ethernet0", auth=SONIC,
              json={"sonic-vlan:VLAN_MEMBER_LIST": [{"tagging_mode": "untagged"}]})
    assert r.status_code == 201, r.text
    # cannot delete a VLAN that still has members (CVL-style referential check)
    r = c.delete(f"{V}/VLAN/VLAN_LIST=Vlan100", auth=SONIC)
    assert r.status_code == 400
    assert "VLAN Vlan100 does not exist" in r.json()["ietf-restconf:errors"]["error"][0]["error-message"]
    assert c.delete(f"{V}/VLAN_MEMBER/VLAN_MEMBER_LIST=Vlan100,Ethernet0", auth=SONIC).status_code == 204
    assert c.delete(f"{V}/VLAN/VLAN_LIST=Vlan100", auth=SONIC).status_code == 204
    assert c.get(f"{V}/VLAN/VLAN_LIST=Vlan100", auth=SONIC).status_code == 404


def test_validation(client):
    c = client("leaf1")
    bad = [
        (f"{V}/VLAN", {"sonic-vlan:VLAN_LIST": [{"name": "Vlan5000", "vlanid": 5000}]}),
        (f"{V}/VLAN", {"sonic-vlan:VLAN_LIST": [{"name": "Vlan10", "vlanid": 11}]}),
        (f"{V}/VLAN_MEMBER", {"sonic-vlan:VLAN_MEMBER_LIST": [{"name": "Vlan10", "ifname": "Ethernet0"}]}),
    ]
    for path, body in bad:
        assert c.post(path, auth=SONIC, json=body).status_code == 400, body
    c.post(f"{V}/VLAN", auth=SONIC, json={"sonic-vlan:VLAN_LIST": [{"name": "Vlan10"}, {"name": "Vlan20"}]})
    assert c.post(f"{V}/VLAN_MEMBER", auth=SONIC, json={"sonic-vlan:VLAN_MEMBER_LIST": [
        {"name": "Vlan10", "ifname": "Ethernet999"}]}).status_code == 400
    # a port can be untagged in only one VLAN
    assert c.post(f"{V}/VLAN_MEMBER", auth=SONIC, json={"sonic-vlan:VLAN_MEMBER_LIST": [
        {"name": "Vlan10", "ifname": "Ethernet8", "tagging_mode": "untagged"},
        {"name": "Vlan20", "ifname": "Ethernet8", "tagging_mode": "untagged"}]}).status_code == 400
    # writes are atomic: nothing from the failed request was applied
    assert c.get(f"{V}/VLAN_MEMBER/VLAN_MEMBER_LIST", auth=SONIC).json() == {"sonic-vlan:VLAN_MEMBER_LIST": []}


def test_vrf_interface_ip(client):
    c = client("leaf1")
    c.post(f"{V}/VLAN", auth=SONIC, json={"sonic-vlan:VLAN_LIST": [{"name": "Vlan100"}]})
    vi = "/restconf/data/sonic-vlan-interface:sonic-vlan-interface/VLAN_INTERFACE"
    assert c.patch(vi, auth=SONIC, json={"sonic-vlan-interface:VLAN_INTERFACE": {
        "VLAN_INTERFACE_LIST": [{"name": "Vlan100", "vrf_name": "Vrf-a"}]}}).status_code == 400
    assert c.post("/restconf/data/sonic-vrf:sonic-vrf/VRF", auth=SONIC,
                  json={"sonic-vrf:VRF_LIST": [{"vrf_name": "Vrf-a", "vni": 50001}]}).status_code == 201
    r = c.patch(vi, auth=SONIC, json={"sonic-vlan-interface:VLAN_INTERFACE": {
        "VLAN_INTERFACE_LIST": [{"name": "Vlan100", "vrf_name": "Vrf-a"}],
        "VLAN_INTERFACE_IPADDR_LIST": [{"name": "Vlan100", "ip-prefix": "10.1.0.1/24"}]}})
    assert r.status_code == 201, r.text
    got = c.get(f"{vi}/VLAN_INTERFACE_IPADDR_LIST=Vlan100,10.1.0.1%2F24", auth=SONIC)
    assert got.status_code == 200, got.text
    cdb = c.get("/_sim/config_db", auth=SONIC).json()
    assert "Vlan100|10.1.0.1/24" in cdb["VLAN_INTERFACE"]


def test_openconfig_lldp(client):
    r = client("leaf1").get("/restconf/data/openconfig-lldp:lldp", auth=SONIC).json()
    ifs = {i["name"]: i for i in r["openconfig-lldp:lldp"]["interfaces"]["interface"]}
    n = ifs["Ethernet0"]["neighbors"]["neighbor"][0]["state"]
    assert n["system-name"] == "gpu01" and n["port-id"] == "eth0"
    assert ifs["Ethernet8"]["neighbors"]["neighbor"] == []
    oc = client("leaf1").get("/restconf/data/openconfig-interfaces:interfaces", auth=SONIC).json()
    st = {i["name"]: i["state"]["oper-status"] for i in oc["openconfig-interfaces:interfaces"]["interface"]}
    assert st["Ethernet0"] == "UP" and st["Ethernet8"] == "DOWN"
