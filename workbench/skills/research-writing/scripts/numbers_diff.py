#!/usr/bin/env python3
"""Fail if a rewrite pass changed, dropped or added any number.

  numbers_diff.py BEFORE AFTER        files or directories of .tex/.md

Run it around every pass that edits wording (academic-humanizer,
anti-defensive-writing, ARIS's improvement loop, manual polish). ARIS's
paper-claim-audit accepts standard rounding against raw results; this check
does not: 84.7 -> 85 is a change. LaTeX comments are ignored. Exit 0 means the
multiset of numbers is identical; rewording around a number is fine.
"""
from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

NUMBER = re.compile(r"(?<![\w.])[-+]?\d[\d,]*(?:\.\d+)?(?:[eE][-+]?\d+)?%?")
COMMENT = re.compile(r"(?<!\\)%.*$", re.MULTILINE)


def collect(path: Path) -> tuple[Counter, dict[str, str]]:
    """Count of each number, and one line of context per number for the report."""
    files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.suffix in {".tex", ".md"})
    counts, where = Counter(), {}
    for f in files:
        for lineno, line in enumerate(COMMENT.sub("", f.read_text(encoding="utf-8", errors="replace")).splitlines(), 1):
            for m in NUMBER.finditer(line):
                num = m.group().replace(",", "")
                counts[num] += 1
                where.setdefault(num, f"{f.name}:{lineno}: {line.strip()[:100]}")
    return counts, where


def main() -> int:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    (before, where_b), (after, where_a) = collect(Path(sys.argv[1])), collect(Path(sys.argv[2]))
    lost, gained = before - after, after - before
    for num, n in sorted(lost.items()):
        print(f"REMOVED or CHANGED: {num} x{n}   was at {where_b[num]}")
    for num, n in sorted(gained.items()):
        print(f"ADDED or CHANGED:   {num} x{n}   now at {where_a[num]}")
    if lost or gained:
        print("numbers_diff: FAIL - numbers differ; restore them or get the change ratified")
        return 1
    print(f"numbers_diff: PASS - {sum(before.values())} numbers unchanged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
