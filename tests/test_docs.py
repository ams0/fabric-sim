"""The documentation in docs/: served by the API, listed in the TOC, and free of broken links."""

import re
import subprocess
import sys

import pytest
import yaml
from conftest import ROOT

DOCS = ROOT / "docs"
PAGES = sorted(p.stem for p in DOCS.glob("*.md"))
LINK_RE = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")


def slugify(heading: str) -> str:
    """GitHub-style heading anchors (the UI uses the same rule)."""
    h = heading.strip().lower().replace("`", "")
    h = re.sub(r"[^\w\- ]", "", h)
    return h.replace(" ", "-")


def anchors(slug: str) -> set[str]:
    text = re.sub(r"```.*?```", "", (DOCS / f"{slug}.md").read_text(), flags=re.DOTALL)
    return {slugify(m.group(1)) for m in re.finditer(r"^#{1,6} (.+)$", text, re.MULTILINE)}


def test_every_page_is_in_the_toc():
    toc = yaml.safe_load((DOCS / "toc.yaml").read_text())
    listed = [p for s in toc["sections"] for p in s["pages"]]
    assert sorted(listed) == PAGES, set(PAGES) ^ set(listed)
    assert len(listed) == len(set(listed))


@pytest.mark.parametrize("slug", PAGES)
def test_page_has_title_and_valid_links(slug):
    text = (DOCS / f"{slug}.md").read_text()
    assert text.startswith("# "), f"{slug}.md must start with a '# Title'"
    prose = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    for target in LINK_RE.findall(prose):
        if re.match(r"^[a-z]+://", target) or target.startswith("mailto:"):
            continue
        page, _, anchor = target.partition("#")
        dest = slug
        if page:
            assert page.endswith(".md") and "/" not in page, f"{slug}: link {target} must be a sibling .md page"
            dest = page[:-3]
            assert dest in PAGES, f"{slug}: broken link {target}"
        if anchor:
            assert anchor in anchors(dest), f"{slug}: link {target}: no heading #{anchor} in {dest}.md"


def test_docs_api(ctl):
    toc = ctl.get("/sim/docs").json()
    assert toc["available"] and toc["sections"][0]["pages"][0] == {"slug": "index", "title": "fabric-sim"}
    page = ctl.get("/sim/docs/routing").json()
    assert page["title"] == "BGP, EVPN and ECMP" and page["markdown"].startswith("# BGP")
    assert ctl.get("/sim/docs/nope").status_code == 404
    assert ctl.get("/sim/docs/..%2FREADME").status_code == 404


def test_changelog_and_version(ctl):
    from fabricsim import __version__

    log = (DOCS / "changelog.md").read_text()
    released = re.findall(r"^## v(\S+)", log, re.MULTILINE)
    assert released[0] == __version__
    assert ctl.get("/sim/version").json() == {"version": __version__, "unreleased": "\n## Unreleased" in log}
    # the release workflow must never take the Unreleased section for a release
    script = ROOT / ".github" / "scripts" / "release_entry.py"
    out = subprocess.run([sys.executable, script, "version", DOCS / "changelog.md"], capture_output=True, text=True)
    assert out.stdout.strip() == f"v{__version__}"
