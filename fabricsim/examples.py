"""Example topologies shipped in ``topologies/``.

Each file starts with a comment block: the first line is the title, the rest (up to the
first non-comment line) is the description, usually an ASCII diagram plus the design notes
and the reachability you should expect.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml


def examples_dir() -> Path | None:
    """``$FABRIC_SIM_TOPOLOGIES``, the repository's ``topologies/`` or ``./topologies``."""
    env = os.environ.get("FABRIC_SIM_TOPOLOGIES")
    for cand in ([Path(env)] if env else []) + [Path(__file__).resolve().parent.parent / "topologies",
                                                 Path.cwd() / "topologies"]:
        if cand.is_dir():
            return cand
    return None


def _header(text: str) -> tuple[str, str]:
    lines: list[str] = []
    for line in text.splitlines():
        if not line.startswith("#"):
            break
        lines.append(line[2:] if line.startswith("# ") else line[1:])
    title = lines[0].strip() if lines else ""
    return title, "\n".join(lines[1:]).strip("\n")


def list_examples() -> list[dict[str, Any]]:
    d = examples_dir()
    if d is None:
        return []
    out = []
    for f in sorted(d.glob("*.yaml")):
        text = f.read_text()
        title, desc = _header(text)
        try:
            spec = yaml.safe_load(text) or {}
        except yaml.YAMLError:
            continue
        devs = spec.get("devices") or []
        count = {t: sum(1 for x in devs if x.get("type") == t) for t in ("sonic", "srx", "gpu_node", "storage_server", "host")}
        out.append({"id": f.stem, "file": f.name, "name": spec.get("name", f.stem), "title": title,
                    "description": desc, "devices": len(devs), "links": len(spec.get("links") or []),
                    "counts": count})
    # the default topology first, then alphabetical
    return sorted(out, key=lambda e: (e["id"] != "default", e["id"]))


def example_path(example_id: str) -> Path | None:
    d = examples_dir()
    if d is None or not example_id or "/" in example_id or "\\" in example_id or example_id.startswith("."):
        return None
    p = d / f"{example_id}.yaml"
    return p if p.is_file() else None


def load_example(example_id: str) -> dict[str, Any] | None:
    p = example_path(example_id)
    if p is None:
        return None
    text = p.read_text()
    title, desc = _header(text)
    return {"id": example_id, "title": title, "description": desc, "spec": yaml.safe_load(text)}
