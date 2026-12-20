**IndexPier user guide** · <a href="../README.md">Home</a> · <a href="./guide.ko.md">한국어</a>

Use the CLI to find files and line ranges in a folder. Use Python to rank
texts that your application supplies. Both interfaces store compressed
terms in SQLite.

**How folder search works**

<p align="center">
  <img src="./figures/folder-index.svg" alt="Index the notes folder in files.sqlite. Search it with --db or use freeze to export v1.sqlite and search that file with --snapshot.">
</p>

**Build a folder index**

Use little-endian CPython 3.10 or later, Python development headers and a
C++17 compiler on macOS or Linux. Start in the repository root.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
work=$(mktemp -d)
mkdir "$work/notes"
printf '%s\n' 'Redis replica lag dropped after recovery.' > "$work/notes/log.md"
printf '%s\n' '서울 서비스 복구 기록' > "$work/notes/events.txt"
indexpier index "$work/notes" --db "$work/db"
indexpier search "redis" --db "$work/db"
printf 'replicas\n서울\n' | indexpier search --stdin --db "$work/db"
indexpier status --db "$work/db" --json
indexpier freeze "$work/notes-v1.sqlite" --db "$work/db"
indexpier search "redis" --snapshot "$work/notes-v1.sqlite" --json
indexpier status --snapshot "$work/notes-v1.sqlite"
```

Run `indexpier index` again with the same two paths to refresh the editable index.
It reads the files and updates changed, new and removed passages in one
transaction. It does not watch the folder. A missing `--db` selects
`.indexpier` in the current directory. A database belongs to one source root.

The CLI stores analyzed terms and file locations as it scans. A refresh checks
each file against its saved rows and stages changed terms in SQLite. It needs
one byte per document slot to track removals. Allow temporary disk space and
run one refresh at a time. Only editable search and `freeze` need the full
inverted index in memory. A new editable search process rebuilds it from the
saved terms. Use `--stdin` to share this work across queries.

`freeze` writes a new file with the search index, original folder path, line
ranges and previews. You can run `search` or `status` on this file alone.
Use `--snapshot` with a file or `--db` with a directory. The snapshot keeps
the old paths and previews after you edit or move the source files. Run
`index` again and export to a new name when you want an updated copy.

**Open the local dashboard**

Use `indexpier dashboard --db "$work/db"` for the folder above or
`indexpier dashboard --snapshot "$work/notes-v1.sqlite"` for the exported
version. Use `--demo` on its own to index temporary example files.
The dashboard starts on a free loopback port. Use `--port` to specify one
or `--no-open` to open the private terminal link yourself. Press `Ctrl+C`
to stop the server.

- Search a word or phrase. Each hit shows the relative path, line range,
  score and first nonempty line. The copy button copies `path:start-end`.
  The count shows the returned passages up to your selected limit.
- The refresh button reopens the saved index. To include file edits, run
  `indexpier index` again with the original paths. An open folder index
  checks the revision on each search. A snapshot keeps its fixed version.
- **Search** measures the engine and catalog lookup. **Round trip** runs
  from the browser request to the parsed response. It excludes page rendering.
  The chart and median use up to 20 recent round trips in this tab. Reset
  clears the timing samples. The server does not log queries.
- **Process peak RAM** is the highest resident memory of the dashboard
  process since launch. It includes index loading and excludes the browser.
  **Index size** measures the SQLite file on disk.

**Search from Python**

```python
from tempfile import TemporaryDirectory
from indexpier import Index

with TemporaryDirectory() as folder, Index(folder) as index:
    index.build(["cache incident", "release notes", "東京駅"])
    hit = index.search("cache", limit=1)[0]
    print(hit.document_id, hit.score)
    index.replace(hit.document_id, "recovered")
    ids = index.apply({1: None}, additions=["서울 복구"])
    index.open()  # Reload the committed index.
    assert index.search("서울")[0].document_id == ids.start
    assert not index.search("cache")
```

- `build(texts)` replaces a database. Each text gets its zero-based position
  as its ID. Use `open()` to load a database that already exists. The default
  codec is zlib. Use `codec="zstd"` with CPython 3.14 or later for Zstandard.
- `search(query, limit=7)` returns a list of `Hit(document_id, score)`.
  A higher score ranks first. The lower ID wins a tie. A score is local to
  the query. Search uses normalized terms, English stemming and character
  features for CJK text. Select `Index(folder, method="cjk")` to turn off
  English stemming. Use the same method when you reopen the database.
- `append(text)` returns an ID. `replace(id, text)` and `delete(id)` commit
  immediately. Use `apply(changes, additions=...)` for one atomic batch.
  Use `None` for a deletion. The return value is a range of new IDs.
- Keep original texts and their IDs in your application. The Python index
  stores terms in `live.sqlite`. The CLI stores its own index, paths, line
  ranges and previews in `files.sqlite`. Treat both as sensitive data.
- Use one handle per thread. Readers keep a snapshot. After another writer
  commits, call `open()` to refresh it. A stale writer cannot overwrite edits.
- `compact()` rebuilds the index and keeps deleted slots. Only opt into
  `trim_tail=True` if future inserts may reuse deleted tail IDs.
  Read the recovery steps below before you change document IDs.

**Change document IDs**

1. Back up the mapping from IDs to original texts in your application.
2. Call `compact(preserve_ids=False, vacuum=False)`. Look up each new
   ID in the returned mapping to get the previous ID.
3. Save the new mapping before you call `vacuum()`.

SQLite commits before the mapping reaches the caller. A crash in this
interval requires recovery from an external backup.

**Use less memory for repeated reads**

Use `Index` for edits. Each open handle keeps the full inverted index in RAM.
If a service has many readers, call `freeze()` once. Each `Snapshot` loads
only the posting lists needed by the query. It returns the same ordered IDs
and scores for that version. Python exports do not include a file catalog.
For file paths and previews, use the CLI to create the snapshot.

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from indexpier import Index, Snapshot

with TemporaryDirectory() as folder:
    path = Path(folder) / "v1.sqlite"
    with Index(folder) as index:
        index.build(["redis recovery", "release notes"])
        expected = index.search("redis")
        index.freeze(path)
    with Snapshot(path) as reader:
        assert reader.search("redis") == expected
```

- The destination directory must exist. Choose a new file name each time.
  The reader keeps that version until you open another file. Treat this
  copy as sensitive data. It does not need the original database for search.
- Budget for the full editable index during export. If you keep both files,
  add their sizes. The snapshot cannot accept edits. It can take longer
  to search many common words for the first time.
- `Snapshot(path, cache_bytes=16 << 20)` sets a 16 MiB target for cached
  postings. It does not limit process RAM. Each reader also needs lengths,
  scores, SQLite pages and temporary space. It evicts terms after a query.
  A value of zero drops all terms after each query. Each uncompressed
  snapshot array must fit in 256 MiB.

**Memory and search time**

On an Apple M4, we searched one million synthetic documents with the
Python API at `aa2c849`. After 768 queries, median process RSS was 491.6 MB
for the editable reader and 76.4 MB for the read-only reader. The queries
took 30.2 ms and 36.0 ms respectively, excluding startup. Three extra queries
with terms in every document brought read-only RSS to 144.6 MB.
The export process peaked at 603.0 MB, including the benchmark code.

These numbers cover three fresh readers per mode and one export on one Mac. See the
<a href="https://github.com/IndexPier/indexpier-bench/blob/44c94495b5fe597091057cbc7ca9433379155e78/results/standalone/README.md">measurements and reproduction steps</a>
for sustained search, other collections, Lucene, Tantivy and SQLite FTS5.

We also measured the CLI on 1,000 generated files with one million short
passages. From 0.1.0a3 to 0.1.0a4, the median peak RSS of `index` fell from
972.6 to 71.5 MB. An unchanged refresh fell from 901.0 to 55.7 MB. Each
version ran four times. In 0.1.0a4, `freeze` still peaked at 517.8 MB.
For 768 queries in one CLI process, the peaks were 490.4 MB with `--db`
and 77.1 MB with `--snapshot`. The files used 274.5 and 218.8 MB respectively.
See the <a href="https://github.com/IndexPier/indexpier-bench/blob/44c94495b5fe597091057cbc7ca9433379155e78/results/standalone/cli.csv">per-command results</a>.

**File search limits**

The CLI searches UTF-8 text, Markdown and common source files in 32-line
passages. Each match shows its relative path, one-based line range, score
and first nonempty line (up to 140 characters). A preview can start before
the matching word. Use `--json` for structured output. Use `--stdin` to
keep one reader open and get one JSON object per line.

Hidden paths, symbolic links, common build and dependency directories are
excluded. The scanner uses `.gitignore` and `.indexpierignore` rules in each
directory. Nested rules cannot restore a parent exclusion. The `skipped`
counter covers candidate files with invalid UTF-8, NUL bytes or more than
2 MiB. See <a href="../src/indexpier/_files.py">_files.py</a> for the extension list. Check the
selected root and ignore rules before indexing. Keep the database out of
shared folders and source control. There is no OCR, PDF reader or file watcher.

**Development**

Run `python -m unittest discover -s tests` after installation. Reinstall after
editing the C++ extension. The starting point was IndexPier/indexpier-bench
at commit `1662530`. Benchmarks and competitor dependencies stay in that
repository. Search latency excludes startup only when you reuse a reader.
RAM, file size and startup time are separate costs.

<a href="../CONTRIBUTING.md">Contributing</a> · <a href="./brand/README.md">Project artwork</a>
