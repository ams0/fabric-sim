"""Tab completion in the SONiC, Junos and Linux CLIs, over SSH and in the built-in console."""

import asyncio
import re
import threading

import asyncssh
import pytest
import yaml

from conftest import ROOT
from fabricsim import completion
from fabricsim.runtime import Runtime
from fabricsim.shells import shell_for
from fabricsim.simulator import Simulator
from fabricsim.terminal import LineEditor
from test_shells import free_port


@pytest.fixture(scope="module")
def pod():
    return Simulator(yaml.safe_load((ROOT / "topologies" / "default.yaml").read_text()))


@pytest.fixture()
def firewall():
    return Simulator(yaml.safe_load((ROOT / "topologies" / "l3-ecmp-firewalls.yaml").read_text()))


def sh(sim, dev, user="admin"):
    return shell_for(lambda: sim, sim.devices[dev], user)


def tab(shell, line):
    done = shell.complete(line, len(line))
    return done and (done.choices or done.line)


@pytest.mark.parametrize("line, expected", [
    ("sh", "show "),
    ("show ver", "show version "),
    ("sudo config vl", "sudo config vlan "),
    ("show interfaces ", ["portchannel", "status"]),
    ("config vlan del ", "config vlan del 100 "),
    ("config vlan member add -u 100 PortChannel", [f"PortChannel{i}" for i in range(1, 10)]),
    ("config interface shutdown Ethernet12", ["Ethernet12", "Ethernet120", "Ethernet124"]),
    ("config portchannel member del PortChannel9 ", "config portchannel member del PortChannel9 Ethernet32 "),
    ("show vlan brief | gr", "show vlan brief | grep "),
    ("show nonsense ", None),
    ("config vlan add ", None),
    ('show "ver', None),
])
def test_sonic(pod, line, expected):
    assert tab(sh(pod, "leaf1"), line) == expected


@pytest.mark.parametrize("line, expected", [
    ("nvid", "nvidia-smi "),
    ("ip link set dev ", ["bond0", "eth0", "eth1"] + [f"rdma{i}" for i in range(8)]),
    ("ip link set dev bond0 m", ["master", "mtu"]),
    ("ip addr del 10.", "ip addr del 10.100.0.11/24 "),
    ("cat /proc", "cat /proc/net/bonding/bond0 "),
    ("ping -c 2 st", "ping -c 2 storage1 "),
    ("rocm", None),
])
def test_linux(pod, line, expected):
    assert tab(sh(pod, "gpu01", "ubuntu"), line) == expected


def test_gpu_tools_only_where_they_exist(pod):
    assert tab(sh(pod, "storage1", "ubuntu"), "nvi") is None
    assert tab(sh(pod, "storage1", "ubuntu"), "lsb") == "lsblk "


def test_junos(firewall):
    s = sh(firewall, "fw1", "root")
    zones = sorted(firewall.devices["fw1"].committed["security"]["zones"]["security-zone"])
    assert tab(s, "conf") == "configure "
    assert "security" in tab(s, "show configuration ")
    s.run("configure")
    assert tab(s, "set security zones security-zone ") == zones
    s.run("set security zones security-zone zz-new")
    assert tab(s, "set security policies from-zone zz") == "set security policies from-zone zz-new "  # uncommitted
    assert tab(s, "delete security zones security-zone zz") == "delete security zones security-zone zz-new "
    assert tab(s, "set security pol") == "set security policies "
    assert tab(s, "show | comp") == "show | compare "
    s.run("edit security zones security-zone zz-new")
    assert tab(s, "set host") == "set host-inbound-traffic "  # relative to the edit path
    assert tab(s, "run show ver") == "run show version "
    assert s.format_choices(["a", "b"]) == "Possible completions:\n  a\n  b"


def test_junos_offers_every_documented_statement(firewall):
    fw = sh(firewall, "fw1", "root")
    fw.run("configure")
    docs = "\n".join((ROOT / "docs" / f"{d}.md").read_text() for d in ("srx", "nat"))
    lines = [ln.split() for ln in re.findall(r"^ *set ((?:security|interfaces|applications|routing-\S+) .*)$", docs, re.M)]
    assert len(lines) > 20
    for words in lines:
        rules = completion.JUNOS_STATEMENTS
        for i, word in enumerate(words):
            rules = [r for r in rules if len(r) > i and (r[i].startswith("<") or word in r[i].split("|"))]
        assert rules, " ".join(words)


def test_junos_show_commands_exist(firewall):
    s = sh(firewall, "fw1", "root")
    for rule in completion.JUNOS_SHOW:
        plain = rule[:next((i for i, t in enumerate(rule) if "logical-system" in t), len(rule))]
        for last in plain[-1].split("|"):
            assert s.run(" ".join([*(t.split("|")[0] for t in plain[:-1]), last]))[1] == 0, rule


def test_junos_logical_system(firewall):
    s = sh(firewall, "fw1", "root")
    s.run("configure")
    s.run("set logical-systems LS1 security zones security-zone inner")
    assert tab(s, "set logical-systems LS1 security policies from-zone ") == \
        "set logical-systems LS1 security policies from-zone inner "


def test_completes_in_the_middle_of_a_line(pod):
    done = sh(pod, "leaf1").complete("show vl brief", 7)
    assert (done.line, done.pos) == ("show vlan brief", 9)


def test_removed_device_does_not_end_the_session(pod):
    sim = Simulator(yaml.safe_load((ROOT / "topologies" / "starter.yaml").read_text()))
    s = sh(sim, "leaf1")
    del sim.devices["leaf1"]
    assert s.complete("sh", 2) is None


def test_columns():
    assert completion.columns(["a", "b", "c"], 6) == "a  c\nb"


@pytest.mark.parametrize("dev, rules", [("leaf1", completion.SONIC), ("gpu01", completion.LINUX + completion.NVIDIA)])
def test_every_command_offered_is_known_to_the_shell(pod, dev, rules):
    s = sh(pod, dev)
    for first in {c for r in rules for c in r[0].split("|")} - {"exit"}:
        assert "command not found" not in s.run(first)[0], first
    for rule in rules:
        if rule[0] == "show" and not any(t.startswith("<") for t in rule):
            for last in rule[-1].split("|"):
                assert s.run(" ".join([*rule[:-1], last]))[1] == 0, rule


def test_line_editor():
    ed = LineEditor(lambda line: ("w ", line + "w "))
    assert ed.feed("sho\t") == ("show ", [])
    assert ed.feed("x\r")[1] == ["show x"]
    assert LineEditor().feed("a\t\r")[1] == ["a"]


def test_over_ssh():
    spec = yaml.safe_load((ROOT / "topologies" / "starter.yaml").read_text())
    for d in spec["devices"]:
        for k in ("port", "gnmi_port", "netconf_port", "ssh_port"):
            d.pop(k, None)
    port = next(d for d in spec["devices"] if d["name"] == "leaf1")["ssh_port"] = free_port()
    rt = Runtime(Simulator(spec), host="127.0.0.1")
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    asyncio.run_coroutine_threadsafe(rt.sync_servers(), loop).result(15)

    async def session():
        async with asyncssh.connect("127.0.0.1", port, username="admin", password="YourPaSsWoRd",
                                    known_hosts=None) as conn:
            proc = await conn.create_process(term_type="xterm", term_size=(100, 30))

            received = ""

            async def until(pattern):  # over everything received, as text may be split across packets
                nonlocal received
                while not re.search(pattern, received):
                    chunk = await asyncio.wait_for(proc.stdout.read(4096), 10)
                    assert chunk, received
                    received += chunk

            await until(r"~\$ ")
            proc.stdin.write("sho\tint\t\t")
            await until(r"portchannel\s+status\r\n.*\$ show interfaces ")
            proc.stdin.write("st\t\r")
            await until(r"Lanes[^$]*Ethernet0")

    try:
        asyncio.run(session())
    finally:
        asyncio.run_coroutine_threadsafe(rt.stop_servers(), loop).result(15)
        loop.call_soon_threadsafe(loop.stop)
