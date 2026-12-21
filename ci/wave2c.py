"""Run against either source tree with PYTHONPATH, on one CPU with a cached tokenizer."""
import json
import math
import os
import resource
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

from indexpier import _files
from indexpier._context import Budget, context
from indexpier._files import lookup, reader, sync, sync_paths


def measure(root, db):
    budget = Budget(1000)
    old = 1600000000
    for i in range(1200):
        folder = root / f"group{i//100}"
        folder.mkdir(exist_ok=True)
        file = folder / f"DiffTable{i:04}.md"
        blocks = [f"서비스 文書 section {n} backup retry policy node {i} unit {n}"
                  for n in range(8)]
        blocks[0] += f" mentions DiffTable{(i+1)%1200:04}.md"
        if i < 12:
            blocks[0] = "noise padding here\n"*14 + f"key{i} reference{i}\n" + "more data abc\n"*15
            blocks[1] = f"key{i} exception{i}\n" + "additional details\n"*30
            blocks[2] = f"key{i} fallback{i}\n" + "additional details\n"*30
        if i == 15:
            blocks[0] = "# retention\n" + "misc unrelated\n"*29
            blocks[1] = "recoveryflag"
        file.write_text(("\n"*32).join(blocks) if i >= 16 else
                        "".join(s + "\n"*(32-s.count("\n")) for s in blocks))
        os.utime(file, (old, old))
    start = perf_counter_ns()
    result = sync(root, db)
    result["build_ns"] = perf_counter_ns()-start
    reads = 0
    source = _files._source

    def counted(*args, **kwargs):
        nonlocal reads
        reads += 1
        return source(*args, **kwargs)

    with patch.object(_files, "_source", counted):
        start = perf_counter_ns()
        sync(root, db)
        result["resync_ns"] = perf_counter_ns()-start
        result["restart_reads"] = reads
        reads = 0
        path = root / "group3/DiffTable0301.md"
        path.write_text(path.read_text().replace("unit 0", "unit A"))
        os.utime(path, (old, old))
        sync(root, db)
        result["one_edit_reads"] = reads
    start = perf_counter_ns()
    with reader(db) as idx:
        result["open_ns"] = perf_counter_ns()-start
        def ask(i):
            query = f'"node {i} unit 5"'
            start = perf_counter_ns()
            raw = context(idx, root, query, budget)
            elapsed = perf_counter_ns()-start
            source, = json.loads(raw)["sources"]
            assert query[1:-1] in source["text"] and budget.count(raw) <= budget.limit
            return elapsed

        ask(100)
        raw = [ask(101 + i * 13) for i in range(40)]
        result["phrase_ns"] = raw
        result["phrase_p95_ns"] = sorted(raw)[math.ceil(.95*len(raw))-1]
        result["filename_top1_of_100"] = sum(
            lookup(idx, name, 1)["hits"][0]["path"].endswith("/"+name)
            for name in (f"DiffTable{i:04}.md" for i in range(101,201)))
        result["window_evidence_of_36"] = 0
        for i in range(12):
            packet = context(idx, root, f"key{i}", Budget(192))
            assert budget.count(packet) <= 192
            result["window_evidence_of_36"] += sum(
                f"{term}{i}" in packet for term in ("reference", "exception", "fallback"))
        result["body_top1_of_40"] = 0
        result["body_ns"] = []
        for i in range(101, 141):
            start = perf_counter_ns()
            hit = lookup(idx, f"node {i} unit 5", 1)["hits"][0]
            result["body_ns"].append(perf_counter_ns()-start)
            result["body_top1_of_40"] += int(hit["path"].endswith(f"Table{i:04}.md"))
        result["heading_in_source"] = any("# retention" in s["text"] for s in json.loads(
            context(idx, root, "recoveryflag", budget))["sources"])
        ignore = root / "group2/.gitignore"
        times = []
        refresh = []
        for i in range(12):
            start = perf_counter_ns()
            ignore.write_text(f"DiffTable02{i:02}.md\n")
            sync_paths(root, db, ["group2/.gitignore"])
            refresh.append(perf_counter_ns()-start)
            ask(101)
            times.append(perf_counter_ns()-start)
        result["ignore_to_query_ns"] = times
        result["ignore_refresh_ns"] = refresh
    result["sqlite"] = sqlite3.sqlite_version
    result["peak_rss_kib_linux"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return result


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve() / "docs"
        root.mkdir()
        print(json.dumps(measure(root, root.parent / "db"), indent=2))
