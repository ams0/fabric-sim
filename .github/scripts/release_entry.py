"""Read the newest entry of docs/changelog.md.

Entries are level-2 headings, newest first::

    ## v0.2.0 - 2026-11-30
    Notes...

A "## Unreleased" section above them is skipped. Links to other pages point to the published documentation.

Usage: release_entry.py version | notes [FILE]
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

HEADING = re.compile(r"^##\s+\[?(v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)\]?\b.*$", re.M)


def newest(text: str) -> tuple[str, str]:
    heads = list(HEADING.finditer(text))
    if not heads:
        raise SystemExit("docs/changelog.md has no '## vX.Y.Z' entry")
    first = heads[0]
    end = heads[1].start() if len(heads) > 1 else len(text)
    notes = re.sub(r"\]\(([\w-]+)\.md", r"](https://ams0.github.io/fabric-sim/\1.html", text[first.end():end])
    return first.group(1), notes.strip()


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "version"
    path = Path(sys.argv[2] if len(sys.argv) > 2 else "docs/changelog.md")
    version, notes = newest(path.read_text())
    print(version if what == "version" else notes)
