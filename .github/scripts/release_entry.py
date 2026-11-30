"""Read the newest entry of RELEASES.md.

Entries are level-2 headings, newest first::

    ## v0.2.0 - 2026-11-30
    Notes...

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
        raise SystemExit("RELEASES.md has no '## vX.Y.Z' entry")
    first = heads[0]
    end = heads[1].start() if len(heads) > 1 else len(text)
    return first.group(1), text[first.end():end].strip()


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "version"
    path = Path(sys.argv[2] if len(sys.argv) > 2 else "RELEASES.md")
    version, notes = newest(path.read_text())
    print(version if what == "version" else notes)
