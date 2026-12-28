"""The handbook's labs (docs/book-*.md) run exactly as printed.

A chapter's lab starts from the topology in its ``fabric-sim serve X`` line. ```bash blocks run in
bash with lab.sh (the block in book-labs.md) loaded, and ```console blocks run in the device CLIs.
What they print must match the page.

After changing a lab, or the simulator's output: ``python tests/test_handbook.py --update`` rewrites
the printed output. Read the diff: the prose around it may need to change too.
"""

import re
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest
import uvicorn
import yaml
from conftest import ROOT

from fabricsim.app import build_control_app
from fabricsim.shells import shell_for
from fabricsim.simulator import Simulator

DOCS = ROOT / "docs"
SETUP = DOCS / "book-labs.md"
FENCE = re.compile(r"^```(\w*)\n(.*?)^```\n", re.MULTILINE | re.DOTALL)
PROMPT = re.compile(r"^(\w+)@([\w-]+)(?::[^ ]*)?[$>#] (.+)$")
OUTPUT_AFTER = re.compile(r"\n?```output\n(.*?)^```\n", re.MULTILINE | re.DOTALL)
CHAPTERS = [p for p in sorted(DOCS.glob("book-*.md")) if "fabric-sim serve " in p.read_text()]


def lab_topology(text):
    name = re.search(r"^fabric-sim serve (\S+)", text, re.MULTILINE).group(1)
    if name == "lab.yaml":
        return yaml.safe_load(next(b for _, b in FENCE.findall(text) if b.startswith("# lab.yaml")))
    return yaml.safe_load((ROOT / "topologies" / f"{name}.yaml").read_text())


CLOCK = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")
LAB_TIME = "2026-01-15 10:30:00"  # commit times differ on every run


class Lab:
    """A simulator with its control API on a free port, and one CLI session per device."""

    def __init__(self, spec, tmp):
        self.app = build_control_app(Simulator(spec))
        self.lab_sh = tmp / "lab.sh"
        self.lab_sh.write_text(next(b for _, b in FENCE.findall(SETUP.read_text()) if b.startswith("# lab.sh")))
        self.functions = tmp / "functions.sh"  # what earlier blocks defined, as in a reader's own terminal
        self.functions.touch()
        self.shells = {}
        sock = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        self.server = uvicorn.Server(uvicorn.Config(self.app, log_level="error"))
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [sock]}, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            assert time.monotonic() < deadline, "the lab server did not start"
            time.sleep(0.01)

    def close(self):
        self.server.should_exit = True
        self.thread.join(10)

    def bash(self, script):
        script = script.replace("http://127.0.0.1:8080", self.url)
        script = f"S={self.url}; . {self.lab_sh}; . {self.functions}\n{script}\ndeclare -f > {self.functions}"
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60, cwd=self.lab_sh.parent)
        return (r.stdout + r.stderr).replace(self.url, "http://127.0.0.1:8080")

    def console(self, block):
        out = []
        for line in block.splitlines():
            m = PROMPT.match(line)
            if not m:
                continue
            user, dev, cmd = m.groups()
            if dev not in self.shells:
                rt = self.app.state.runtime
                self.shells[dev] = shell_for(lambda: rt.sim, rt.sim.devices[dev], user)
            text = self.shells[dev].run(cmd)[0]
            out += [line] + ([x.rstrip() for x in text.rstrip("\n").splitlines()] if text.strip() else [])
        return CLOCK.sub(LAB_TIME, "\n".join(out)) + "\n"


def execute(text, tmp):
    """The chapter with every lab output as the simulator prints it now."""
    lab, parts, pos = Lab(lab_topology(text), tmp), [], 0
    try:
        for m in FENCE.finditer(text):
            lang, body = m.groups()
            if m.start() < pos or lang not in ("bash", "console") or body.startswith("# lab.sh"):
                continue
            parts.append(text[pos:m.start()])
            if lang == "console":
                parts.append(f"```console\n{lab.console(body)}```\n")
                pos = m.end()
                continue
            out = "\n".join(x.rstrip() for x in lab.bash(body).splitlines()).strip("\n")
            parts.append(m.group(0) + (f"\n```output\n{out}\n```\n" if out else ""))
            old = OUTPUT_AFTER.match(text, m.end())
            pos = old.end() if old else m.end()
    finally:
        lab.close()
    return "".join(parts) + text[pos:]


@pytest.mark.skipif(not all(map(shutil.which, ("bash", "curl", "jq"))), reason="the labs use bash, curl and jq")
@pytest.mark.parametrize("path", CHAPTERS, ids=lambda p: p.stem)
def test_labs_print_what_the_handbook_says(path, tmp_path):
    text = path.read_text()
    assert execute(text, tmp_path).splitlines() == text.splitlines(), \
        "lab output changed: run python tests/test_handbook.py --update and read the diff"


if __name__ == "__main__" and "--update" in sys.argv:
    import pathlib
    import tempfile

    only = [a for a in sys.argv[1:] if not a.startswith("-")]
    for p in CHAPTERS:
        if only and p.stem not in only:
            continue
        with tempfile.TemporaryDirectory() as d:
            before = p.read_text()
            after = execute(before, pathlib.Path(d))
        if after != before:
            p.write_text(after)
        print("updated  " if after != before else "unchanged", p.name)
