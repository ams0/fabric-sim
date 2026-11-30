import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "examples"))

from fabricsim.app import build_control_app  # noqa: E402
from fabricsim.simulator import Simulator  # noqa: E402

SONIC = ("admin", "YourPaSsWoRd")
SRX = ("root", "Juniper123")
BMC = ("root", "0penBmc")


@pytest.fixture
def sim():
    return Simulator.from_file(ROOT / "topologies" / "default.yaml")


@pytest.fixture
def app(sim):
    return build_control_app(sim)


@pytest.fixture
def ctl(app):
    return TestClient(app)


@pytest.fixture
def client(app):
    cache = {}

    def get(dev):
        if dev not in cache:
            cache[dev] = TestClient(app, base_url=f"http://testserver/devices/{dev}")
        return cache[dev]

    return get
