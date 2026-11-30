from conftest import SONIC


def test_topology(ctl):
    t = ctl.get("/sim/topology").json()
    assert {d["name"] for d in t["devices"]} >= {"leaf1", "fw1", "gpu01", "internet"}


def test_sonic_get(client):
    r = client("leaf1").get("/restconf/data/sonic-port:sonic-port/PORT/PORT_LIST=Ethernet0", auth=SONIC)
    assert r.status_code == 200, r.text
    assert r.json()["sonic-port:PORT_LIST"][0]["admin_status"] == "up"
