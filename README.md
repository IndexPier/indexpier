**IndexPier** · English · 한국어는 README.ko.md

Search local text in a Python program or a terminal. IndexPier is an embedded
full-text engine. It stores compressed terms in SQLite and keeps an inverted
index in RAM. Searches run locally. They do not call a language model.

This is a private alpha. The examples install from a checkout. No registry
release or open-source license is in place.

**Try it**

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
```

Run `indexpier index` again with the same two paths to refresh a snapshot.
It reads the files and updates changed, new and removed passages in one
transaction. It does not watch the folder. A missing `--db` selects
`.indexpier` in the current directory. A database belongs to one source root.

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
  `compact(preserve_ids=False, vacuum=False)` returns a mapping from new ID to
  old ID. Back up the application mapping first. Save the new mapping before
  you call `vacuum()`. SQLite commits before the mapping reaches the caller.
  A crash in this interval requires recovery from an external backup.

**Use less memory for repeated reads**

Use `Index` for edits. Each open handle keeps the full inverted index in RAM.
If a service has many readers, call `freeze()` once. Each `Snapshot` loads
only the posting lists needed by the query. It returns the same ordered IDs
and scores for that version. This option is available in Python.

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

**File search limits**

The CLI searches UTF-8 text, Markdown and common source files in 32-line
passages. Each match shows its relative path, one-based line range, score
and first nonempty line (up to 140 characters). A preview can start before
the matching word. Use `--json` for structured output. Use `--stdin` to
keep one reader open and get one JSON object per line.

Hidden paths, symbolic links, common build and dependency directories are
excluded. The scanner uses .gitignore and .indexpierignore rules in each
directory. Nested rules cannot restore a parent exclusion. The `skipped`
counter covers candidate files with invalid UTF-8, NUL bytes or more than
2 MiB. See src/indexpier/_files.py for the extension list. Check the
selected root and ignore rules before indexing. Keep the database out of
shared folders and source control. There is no OCR, PDF reader or file watcher.

**Development**

Run `python -m unittest discover -s tests` after installation. Reinstall after
editing the C++ extension. The starting point was IndexPier/indexpier-bench
at commit `1662530`. Benchmarks and competitor dependencies stay in that
repository. Search latency excludes startup only when you reuse a reader.
RAM, file size and startup time are separate costs.
