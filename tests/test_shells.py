"""SSH CLIs: SONiC, Junos and Linux shells (direct + over a real SSH connection)."""

import asyncio
import socket
import threading

import asyncssh
import pytest
import yaml

import tenant_isolation as ti
from conftest import ROOT, SONIC
from fabricsim.runtime import Runtime
from fabricsim.shells import ShellExit, shell_for
from fabricsim.simulator import Simulator


def sh(sim, dev, user="admin"):
    return shell_for(lambda: sim, sim.devices[dev], user)


def test_sonic_shell_config_and_show(sim):
    s = sh(sim, "leaf1")
    assert s.prompt() == "admin@leaf1:~$ "
    assert "SONiC.202405" in s.run("show version")[0]
    assert s.run("sudo config vlan add 100") == ("", 0)
    assert s.run("sudo config vlan member add -u 100 Ethernet0") == ("", 0)
    assert s.run("sudo config interface ip add Vlan100 10.1.0.1/24") == ("", 0)
    out, _ = s.run("show vlan brief")
    assert "100" in out and "Ethernet0" in out and "untagged" in out and "10.1.0.1/24" in out
    # validation errors come back like SONiC's CLI
    out, rc = s.run("sudo config vlan member add 100 Ethernet999")
    assert rc == 1 and out.startswith("Error:") and "Ethernet999" in out
    # visible through RESTCONF state
    assert "Vlan100|Ethernet0" in sim.devices["leaf1"].config_db["VLAN_MEMBER"]
    out, _ = s.run("show interfaces status | grep Ethernet0 ")
    assert out.splitlines()[0].startswith("Ethernet0") and " up " in out
    out, _ = s.run("show lldp table")
    assert "gpu01" in out and "Total entries displayed:  3" in out
    assert s.run("foo")[1] == 127
    with pytest.raises(ShellExit):
        s.run("exit")


def test_sonic_portchannel_cli(sim):
    s = sh(sim, "leaf2")
    assert s.run("config portchannel add PortChannel10")[1] == 0
    assert s.run("config portchannel member add PortChannel10 Ethernet120")[1] == 0
    out, _ = s.run("show interfaces portchannel")
    assert "PortChannel10" in out and "Ethernet120(D)" in out  # fw1 does not run LACP -> deselected


def test_junos_shell_configure_commit(sim):
    s = sh(sim, "fw1", "root")
    assert s.prompt() == "root@fw1> "
    assert s.run("configure")[0].endswith("Entering configuration mode")
    assert s.prompt().endswith("root@fw1# ") and "[edit]" in s.prompt()
    s.run("set interfaces xe-0/0/1 unit 0 family inet address 198.51.100.1/24")
    s.run("edit security zones security-zone untrust")
    assert "[edit security zones security-zone untrust]" in s.prompt()
    s.run("set interfaces xe-0/0/1.0")
    s.run("top")
    diff, _ = s.run("show | compare")
    assert "+ set security zones security-zone untrust interfaces xe-0/0/1.0" in diff
    assert s.run("commit check")[0] == "configuration check succeeds"
    assert s.run('commit comment "via ssh" and-quit')[0] == "commit complete\nExiting configuration mode"
    out, _ = s.run("show configuration security | display set")
    assert "set security zones security-zone untrust interfaces xe-0/0/1.0" in out
    out, _ = s.run("show security zones")
    assert "Security zone: untrust" in out
    out, _ = s.run("show interfaces terse | match xe-0/0/1")
    assert "198.51.100.1/24" in out
    # commit errors are reported Junos-style and nothing is committed
    s.run("configure")
    s.run("set security zones security-zone dmz interfaces xe-0/0/3.0")
    out, rc = s.run("commit")
    assert rc == 1 and "error: configuration check-out failed" in out
    s.run("rollback 0")
    s.run("exit")
    assert not s.config_mode


def test_junos_exclusive_mode_locks(sim):
    a, b = sh(sim, "fw1", "root"), sh(sim, "fw1", "netops")
    a.run("configure exclusive")
    b.run("configure")
    out, rc = b.run("set system host-name x")
    assert rc == 1 and "locked by root" in out
    a.run("set system host-name y")
    a.run("exit")  # exclusive: uncommitted changes discarded, lock released
    assert sim.devices["fw1"].lock_owner is None
    assert "host-name y" not in sim.devices["fw1"].candidate.get("system", {})


def test_linux_shell(sim, client):
    ti.onboard(client)
    s = sh(sim, "gpu01", "ubuntu")
    assert s.prompt() == "ubuntu@gpu01:~$ "
    out, _ = s.run("nvidia-smi")
    assert "NVIDIA H100 80GB HBM3" in out and out.count("MiB /") == 8
    table_lines = [ln for ln in out.splitlines()[:12] if ln.startswith(("|", "+"))]
    assert len({len(ln) for ln in table_lines}) == 1, "nvidia-smi columns must line up"
    assert s.run("nvidia-smi -L")[0].count("GPU ") == 8
    out, _ = s.run("ip -br a")
    assert "eth0" in out and "10.100.0.11/24" in out
    out, rc = s.run("ping -c 2 10.100.0.12")
    assert rc == 0 and "2 received" in out
    out, rc = s.run("ping -c 1 10.200.0.11")
    assert rc == 1 and "default deny" in out
    assert s.run("ip route | grep default")[0] == "default via 10.100.0.1 dev eth0 proto static"
    # reconfigure the NIC from the shell -> visible to the fabric engine
    assert s.run("sudo ip addr flush dev eth0")[1] == 0
    assert s.run("ping -c 1 10.100.0.12")[1] == 1
    assert s.run("sudo ip addr add 10.100.0.11/24 dev eth0")[1] == 0
    assert s.run("sudo ip route add default via 10.100.0.1")[1] == 0
    assert s.run("ping -c 1 8.8.8.8")[1] == 1  # no such host; 203.0.113.10 is the internet box
    assert s.run("ping -c 1 203.0.113.10")[1] == 0
    out, _ = s.run("mlnx_qos -i eth0 --trust dscp --pfc 0,0,0,1,0,0,0,0")
    assert "Priority trust state: dscp" in out and "enabled     0   0   0   1" in out
    assert sim.devices["gpu01"].nics["eth0"]["qos"]["pfc"] == [3]
    assert s.run("echo 1 > /sys/class/net/eth0/ecn/roce_np/enable/3")[1] == 0
    assert sim.devices["gpu01"].nics["eth0"]["qos"]["ecn"] is True
    assert "gpu01" in s.run("lldpctl")[0] or "leaf1" in s.run("lldpctl")[0]
    assert s.run("rocm-smi")[1] == 127


def test_linux_bond_from_shell():
    sim = Simulator({"name": "t", "devices": [
        {"name": "h", "type": "gpu_node", "nics": ["eth0", "eth1"]}], "links": []})
    s = sh(sim, "h", "ubuntu")
    assert s.run("ip link add bond0 type bond mode 802.3ad")[1] == 0
    assert s.run("ip link set eth0 master bond0")[1] == 0
    assert s.run("ip link set eth1 master bond0")[1] == 0
    assert s.run("ip addr add 10.9.0.1/24 dev bond0")[1] == 0
    assert sim.devices["h"].bonds["bond0"]["members"] == ["eth0", "eth1"]
    out, _ = s.run("cat /proc/net/bonding/bond0")
    assert "IEEE 802.3ad" in out and "Slave Interface: eth1" in out


# ---- over SSH ---------------------------------------------------------------------

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live_ssh():
    spec = yaml.safe_load((ROOT / "topologies" / "default.yaml").read_text())
    ports = {}
    for d in spec["devices"]:
        for k in ("port", "gnmi_port", "netconf_port", "ssh_port"):
            d.pop(k, None)
        if d["name"] in ("leaf1", "fw1", "gpu01", "gpu02"):
            d["ssh_port"] = ports[d["name"]] = free_port()
    rt = Runtime(Simulator(spec), host="127.0.0.1")
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    asyncio.run_coroutine_threadsafe(rt.sync_servers(), loop).result(15)
    assert set(rt.listening_all()) == set(ports), rt.port_errors
    yield rt, ports, loop
    asyncio.run_coroutine_threadsafe(rt.stop_servers(), loop).result(15)
    loop.call_soon_threadsafe(loop.stop)


async def _ssh(port, user, pw, cmd=None, lines=None):
    async with asyncssh.connect("127.0.0.1", port, username=user, password=pw, known_hosts=None) as conn:
        if cmd is not None:
            r = await conn.run(cmd)
            return r.stdout, r.exit_status
        proc = await conn.create_process(term_type="xterm")
        for line in lines:
            proc.stdin.write(line + "\n")
        proc.stdin.write("exit\n")
        out = await asyncio.wait_for(proc.stdout.read(), 10)
        return out, proc.exit_status


def test_ssh_exec_and_interactive(live_ssh):
    rt, ports, _ = live_ssh
    out, rc = asyncio.run(_ssh(ports["gpu01"], "ubuntu", "ubuntu", "hostname; nvidia-smi -L"))
    assert rc == 0 and out.startswith("gpu01") and "GPU 7:" in out
    out, rc = asyncio.run(_ssh(ports["leaf1"], "admin", "YourPaSsWoRd",
                               lines=["sudo config vlan add 42", "show vlan brief"]))
    assert "SONiC" in out and "42" in out and "admin@leaf1:~$" in out
    assert "Vlan42" in rt.sim.devices["leaf1"].config_db["VLAN"]
    out, rc = asyncio.run(_ssh(ports["fw1"], "root", "Juniper123",
                               lines=["configure", "set system ntp server 192.0.2.1", "commit and-quit",
                                      "show configuration system | display set"]))
    assert "commit complete" in out and "set system ntp server 192.0.2.1" in out


def test_ssh_auth_and_power(live_ssh):
    rt, ports, loop = live_ssh
    with pytest.raises(asyncssh.PermissionDenied):
        asyncio.run(_ssh(ports["leaf1"], "admin", "wrong", "show version"))
    rt.sim.devices["gpu02"].reset_action("ForceOff")
    with pytest.raises(asyncssh.DisconnectError, match="powered off"):
        asyncio.run(_ssh(ports["gpu02"], "ubuntu", "ubuntu", "hostname"))
    rt.sim.devices["gpu02"].reset_action("On")
    assert asyncio.run(_ssh(ports["gpu02"], "ubuntu", "ubuntu", "hostname"))[0].strip() == "gpu02"
