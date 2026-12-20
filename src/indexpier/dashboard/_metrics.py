"""Index inventory and process measurements. Never walk the source folder."""

from collections import Counter
import os
from pathlib import Path
import subprocess
import sys

from .._files import _catalog
from .._snapshot import Snapshot

PAGE_SIZE = 6


def resident_bytes():
    """Current resident set where available. A peak is a different measurement."""
    try:
        if sys.platform == "linux":
            return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        if sys.platform == "darwin":
            value = subprocess.check_output(
                ["/bin/ps", "-o", "rss=", "-p", str(os.getpid())],
                stderr=subprocess.DEVNULL, timeout=1,
            )
            return int(value) * 1024
    except (OSError, IndexError, ValueError, subprocess.SubprocessError):
        pass
    return None


def folders(index, info):
    # Count a file once even when its passages occupy disjoint document IDs.
    # Group by the immediate parent, so rows add up even for nested folders.
    groups = {}

    def add(rows):
        for path, count in rows:
            parent = path.rpartition("/")[0] or "."
            row = groups.setdefault(parent, dict(path=parent, files=0, passages=0))
            row["files"] += 1
            row["passages"] += count

    if isinstance(index, Snapshot) and index.format != "sqlite":
        add(Counter(index._folder.paths()).items())
    else:
        with _catalog(index) as db:
            add(db.execute("SELECT path, count(*) FROM passages GROUP BY path"))
    if any(sum(row[key] for row in groups.values()) != info[key] for key in ("files", "passages")):
        raise ValueError("inconsistent folder totals")
    return sorted(groups.values(), key=lambda row: (-row["passages"], row["path"]))


def page(rows, term, offset):
    if term:
        folded = term.casefold()
        rows = [row for row in rows if folded in row["path"].casefold()]
    if offset >= len(rows):
        offset = 0
    return dict(items=rows[offset:offset+PAGE_SIZE], offset=offset,
                total=len(rows), size=PAGE_SIZE)
