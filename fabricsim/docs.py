"""Serve the Markdown documentation in ``docs/`` (ordered by ``docs/toc.yaml``)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def docs_dir() -> Path | None:
    """``$FABRIC_SIM_DOCS``, the repository's ``docs/`` or ``./docs``."""
    env = os.environ.get("FABRIC_SIM_DOCS")
    for cand in ([Path(env)] if env else []) + [Path(__file__).resolve().parent.parent / "docs",
                                                 Path.cwd() / "docs"]:
        if (cand / "index.md").is_file():
            return cand
    return None


def _title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def toc() -> dict[str, Any]:
    d = docs_dir()
    if d is None:
        return {"available": False, "sections": []}
    pages = {p.stem: p for p in d.glob("*.md")}
    try:
        spec = yaml.safe_load((d / "toc.yaml").read_text()) or {}
    except (OSError, yaml.YAMLError):
        spec = {}
    sections, listed = [], set()
    for sec in spec.get("sections") or []:
        items = []
        for slug in sec.get("pages") or []:
            if slug in pages and slug not in listed:
                listed.add(slug)
                items.append({"slug": slug, "title": _title(pages[slug].read_text(), slug)})
        if items:
            sections.append({"title": sec.get("title", ""), "pages": items})
    rest = sorted(s for s in pages if s not in listed and SLUG_RE.match(s))
    if rest:
        sections.append({"title": "More", "pages": [{"slug": s, "title": _title(pages[s].read_text(), s)}
                                                    for s in rest]})
    return {"available": True, "sections": sections}


def unreleased() -> bool:
    """Does this build contain changes that are in no release yet (an Unreleased section in the changelog)?"""
    log = page("changelog")
    return log is not None and "\n## Unreleased" in log["markdown"]


def page(slug: str) -> dict[str, Any] | None:
    d = docs_dir()
    if d is None or not SLUG_RE.match(slug):
        return None
    p = d / f"{slug}.md"
    if not p.is_file():
        return None
    text = p.read_text()
    return {"slug": slug, "title": _title(text, slug), "markdown": text}
