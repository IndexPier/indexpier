# Wave 2C folder search checks

This is a focused synthetic comparison of c77f55e and the accompanying change.
The inputs differ from the earlier mixed workload and from the user folder.
Use these numbers only for a within-fixture comparison. Independent review is pending.

## Results

| Measurement | [c77f55e](before-final.json) | [Wave 2C](after.json) |
|---|---:|---:|
| Warm quoted context p95, 40 queries | 349.838 ms | 2.722 ms |
| Filename first, competing mention in another file | 0/100 | 100/100 |
| Body query first file | 40/40 | 40/40 |
| Warm body preview lookup p95 | 0.061 ms | 0.129 ms |
| Evidence strings in 12 packets of 192 tokens | 24/36 | 36/36 |
| Parent heading in cited text, one probe | no | yes |
| Stable refresh, source reads | 1,200 | 0 |
| One same-length edit with restored mtime, source reads | 1,200 | 1 |
| Stable refresh elapsed | 209.48 ms | 78.77 ms |
| Subfolder ignore write through refresh p95 | 215.06 ms | 72.97 ms |
| Same write through next quoted query p95 | 591.01 ms | 81.74 ms |
| First build | 360.60 ms | 655.86 ms |
| Initial catalog bytes | 1,892,352 | 2,752,512 |
| Reader open | 7.50 ms | 7.56 ms |
| Process peak RSS including tokenizer and build | 123,624 KiB | 124,936 KiB |

The extra trigram postings, titles and metadata increase build time and storage.
Path matching checks the file list on each ordinary query. The body check only
covers the first file for these 40 queries. A short term matching many paths
can displace relevant text. One heading probe does not establish recall on
the earlier ten misses. The three-character intersection needs SQLite FTS5
with trigram and contentless-delete support. Short literals and catalogs
without the accelerator can still require a full scan.

## Protocol

Linux x86_64, Intel i5-9400F, CPU 2, CPython 3.14.4, GCC 15.2, SQLite 3.46.1.
Two sequential processes in baseline-first order, OS cache retained, one run
each. [The driver](../../ci/wave2c.py) creates 1,200 deterministic Markdown
files with 9,600 passages. No random sampling. Timing excludes interpreter
startup, fixture creation and tokenizer initialization. Linux peak RSS covers
the entire process. Raw JSON times are in nanoseconds, p95 uses nearest rank.
Build, refresh and open are single observations.

- Fresh sync connections count calls to the source reader. Stable timestamps
  predate the one-second race window. These counts exclude stat calls, ignore
  files, catalog reads and live citation checks. Recent writes and forced
  reconciliation deliberately reread content.
- After one warm-up, 40 case-sensitive quoted queries select one passage each
  under a 1,000-token o200k_base budget. Body preview timing excludes live
  checks. The filename test puts a decoy mention in another file. The clipping
  test checks three distinct markers per packet across twelve queries.
- Twelve writes to group2/.gitignore affect a subtree of 100 files. Each
  triggers explicit sync_paths and a query for an unaffected file on an open
  reader. This includes revision refresh, excludes poll and MCP delays and uses
  the maximum of twelve observations as p95. Root-level rule changes still
  cover the full tree.
- [before.json](before.json) retains an earlier baseline run with fewer
  measurements. The table uses the same final driver on both revisions.

## Reproduction

Run from the repository root with both revisions available, development
headers and an editable build. The native extension is unchanged between
these revisions. Use an unused directory for the baseline.

```sh
python -m pip install -e '.[ai,docs]'
export PYTHONHASHSEED=20261219 TIKTOKEN_CACHE_DIR="$PWD/build/tokens"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
python -c 'import tiktoken; tiktoken.get_encoding("o200k_base")'
mkdir -p build/reference
git archive c77f55e src/indexpier | tar -x -C build/reference
cp src/indexpier/_native*.so build/reference/src/indexpier/
PYTHONPATH="$PWD/build/reference/src" taskset -c 2 python ci/wave2c.py >build/baseline.json
taskset -c 2 python ci/wave2c.py >build/current.json
python -m unittest discover -s tests -v
bash ci/sanitize.sh
```
