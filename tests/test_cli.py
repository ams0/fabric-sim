"""CLI argument handling, including the forms used as `docker run IMAGE ...` arguments."""

import pytest

import fabricsim.cli as cli


@pytest.fixture
def served(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "_serve", lambda *a: calls.append(a))
    monkeypatch.setattr(cli.asyncio, "run", lambda coro: None)
    return calls


@pytest.mark.parametrize("argv, name, host, port", [
    (["serve"], "gpu-pod-1", "127.0.0.1", 8080),               # topology defaults to the default example
    (["serve", "evpn-vxlan"], "evpn-vxlan", "127.0.0.1", 8080),  # example by name
    (["--host", "0.0.0.0"], "gpu-pod-1", "0.0.0.0", 8080),      # leading option means `serve`
    (["--port", "8081", "--host", "0.0.0.0"], "gpu-pod-1", "0.0.0.0", 8081),
])
def test_serve_arguments(served, monkeypatch, argv, name, host, port):
    monkeypatch.delenv("FABRIC_SIM_HOST", raising=False)
    cli.main(argv)
    sim, h, p, *_ = served[0]
    assert (sim.name, h, p) == (name, host, port)


def test_host_from_environment(served, monkeypatch):
    monkeypatch.setenv("FABRIC_SIM_HOST", "0.0.0.0")   # set in the container image
    cli.main(["serve", "vlans-l2"])
    assert served[0][1] == "0.0.0.0"


def test_help_is_not_rewritten(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "{serve,validate,examples,generate}" in capsys.readouterr().out
