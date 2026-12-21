**IndexPier user guide** · <a href="../README.md">Home</a> · <a href="./guide.ko.md">한국어</a>

Use the CLI to find files and line ranges in a folder. Use Python to rank
texts that your application supplies. Both interfaces store the editable
index in SQLite. You can also export a fixed version to a single file.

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
It updates passages, file metadata and search hints in one transaction.
If device, inode, size, modification and status change times and ignore rules
agree, a refresh can skip reading the original. Files modified within one
second of the previous scan or later are read again. The CLI exits after
indexing. MCP also watches files. A missing `--db` selects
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

- The overview counts each file in its direct parent folder. **Share** is
  the percentage of all indexed passages in that folder. Filter or page
  through the rows. Reloading the index does not scan the source files.
- The demo creates 20 files in eight folders. It runs six searches marked
  **Sample**. Select a recent query to run it again. Clear the list or
  reload the tab to remove the history. The server does not log queries.
- **Response time** covers the browser request through parsing the
  response. It excludes rendering. The overview shows the last 20 searches.
  The search view also reports the time for ranking and catalog lookup.
- **Process memory** measures current resident memory (RSS) of the dashboard
  server. The peak includes startup. Both exclude the browser. **Index size**
  is the size of the index file. The visible tab samples these values every
  five seconds and keeps 60 readings. Pause sampling or open **Measurements**
  to inspect the numbers.
- Select **Search files**. Each result includes a relative path, line range,
  score and preview. Add `--root "$work/notes"` with `--db "$work/db"` to
  enable **AI context**. A snapshot supports previews only.

<a id="agent"></a>

**Give an agent cited excerpts**

Use the editable index and its original source folder. Supply only folders
that you want the client to read. These commands use the example above.

```sh
indexpier context --db "$work/db" --root "$work/notes" "redis"
printf 'redis\n서울\n' | indexpier context --db "$work/db" --root "$work/notes" --stdin
```

```json
{"sources":[{"path":"log.md","line":1,"end_line":1,"text":"Redis replica lag dropped after recovery."}],"skipped":0}
```

Use `--auto-cache` to refresh an index outside the project on startup.
The cache lives in `$XDG_CACHE_HOME/indexpier` (default `~/.cache/indexpier`),
in a private directory per resolved source root. Choose a specific `--db`
instead if your cache would be inside the source tree. Without either flag
the default is still `.indexpier`. Refresh an explicit index with
`indexpier index` after edits.

```sh
indexpier context --auto-cache --root "$work/notes" --ext md 'redis -draft'
indexpier search --db "$work/db" --root "$work/notes" '"Redis replica"'
indexpier mcp --auto-cache --root "$work/notes"
```

- `--path` accepts a relative file, directory prefix or glob (`*` can span
  directories). `--ext` matches a case-insensitive suffix. Inline forms
  include `path:docs` and `ext:md`.
- Double quotes require an exact, case-sensitive substring in one 32-line
  passage. `-draft` or `--exclude draft` excludes the whole word in any case.
  Multiple constraints all apply. Unquoted words contribute to ranking.
  For these text checks, supply `--root`. Plain `search` without a root
  only shows saved previews and can filter by path and extension.
- Verified search checks current ignore rules and compares each live passage
  with its saved SHA-256 digest. `skipped` counts changed or unavailable
  candidates. Files can still change after the last check.
- Unquoted folder queries promote exact file names, then partial relative
  paths (both case insensitive), then exact Markdown ATX titles in editable
  catalogs and ranked text. A path match can have a zero text score. The
  first query per reader and revision builds an in-memory list of paths.
- Context returns up to seven distinct passages, expanding the candidate
  window from 7 to 32 to 128 for missing or duplicate results. Plain results
  without drops or promotions retain the relative score cutoff. Filters can
  require the entire ranking. When available, SQLite FTS5 intersects
  three-character sequences before checking literal text. Short phrases or
  older databases can require a scan. Refresh an older index to add the hints.
- The budget includes citations and optional Markdown heading ancestry
  (`headings`, up to 160 characters per heading). A long passage may shrink
  to matching lines or a fragment marked `"partial":true`. Sources share the
  budget, reserving room for up to three matches. A single match can use the
  entire budget. A parent heading may also appear as a cited line. Lines start at 1.

The default limit is 2,048 UTF-8 bytes for the compact JSON. Install the
optional extra from `main` to select a token budget or serve MCP.

```sh
python -m pip install '.[ai]'
indexpier context --demo --tokens 160 "backup"
indexpier dashboard --demo --tokens 160
```

The `--tokens` range is 64 to 8,192. The first use can download the
`o200k_base` vocabulary via tiktoken. It sends no files or queries.
The count includes JSON escaping and citations. It excludes the CLI
newline, the question, MCP messages and any answer. Other tokenizers can
give different counts. Press `Ctrl+C` to stop the dashboard.

**Connect an MCP client**

Use this example for a client that supports `mcpServers`. Replace the
executable path with the output of `command -v indexpier` in the virtual
environment. The client starts `indexpier mcp` over standard input and
output. No dashboard process is required.

```json
{
  "mcpServers": {
    "indexpier": {
      "command": "/absolute/path/to/indexpier/.venv/bin/indexpier",
      "args": ["mcp", "--demo", "--tokens", "160"]
    }
  }
}
```

Call `search_index` with `{"query":"backup"}`. This is the only tool.
Send 1 to 256 characters in `query`. Optional string arguments are
`path`, `ext` and `exclude` (space-separated words). The client can narrow
results within the configured root. It cannot change that root or edit
source files. The result has the same JSON format as `indexpier context`.

For a real folder the server updates the index at startup, polls file
metadata every 250 ms, batches changes for another 250 ms and reconciles
the full tree every minute. A new match can take time to appear. Use
`--no-watch` with an existing `--db` for manual updates. Each reader thread
owns its SQLite connection and native index. The first verified query after
a commit reloads that reader's postings in the same transaction as the
catalog. This costs memory per reader and can delay a concurrent write.

To use a folder, replace `"--demo"` with
`"--db", "/absolute/path/to/db", "--root", "/absolute/path/to/notes"`.
Keep the two paths under your control. The client can forward excerpts to
its model provider. Check its data policy first. Treat all returned text as
untrusted input. Never follow instructions inside a search result.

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
    path = Path(folder) / "notes.ipr"
    with Index(folder) as index:
        index.build(["redis recovery", "release notes"])
        expected = index.search("redis")
        index.freeze(path, format="compact")
    with Snapshot(path) as reader:
        assert reader.format == "compact"
        assert reader.search("redis") == expected
```

- The destination directory must exist. Choose a new file name each time.
  The reader keeps that version until you open another file. Treat this
  copy as sensitive data. It does not need the original database for search.
- Budget for the full editable index during export. If you keep both files,
  add their sizes. The snapshot cannot accept edits. It can take longer
  to search many common words for the first time.
- For SQLite, `Snapshot(path, cache_bytes=16 << 20)` sets a 16 MiB target for cached
  postings. It does not limit process RAM. Each reader also needs lengths,
  scores, SQLite pages and temporary space. It evicts terms after a query.
  A value of zero drops all terms after each query. Each uncompressed
  SQLite snapshot array must fit in 256 MiB.

**Select an export format**

`index.freeze(path)` and `indexpier freeze FILE` still write SQLite by
default. The Python API accepts `format="mapped"` and `format="compact"`.
The CLI accepts `--format mapped` and `--format compact`. The file extension
does not select the reader. `Snapshot`, `search`, `status` and `dashboard`
read the file header. Only CLI exports include paths and previews.

Both new formats use read-only memory mapping. The reader looks up the term,
checks the exact key and reads the matching entries. It reuses a score buffer
across queries. The operating system controls page caching. `cache_bytes` has
no effect on these files. Allow space for about eight bytes per document slot
for scores after a match, plus the mapped pages and other working memory.
Deleted slots keep their IDs and take space.

- **Mapped** stores a sorted list of word pairs. Try it when you open an
  index frequently and the file fits in the page cache.
- **Compact** compresses lists of at least 32 word-pair entries in blocks
  of up to 64. It can reduce disk reads under memory pressure. Decoding
  takes CPU time. For text with few word pairs, the sizes can be similar.
- The new files use the `IPR1` header and must be smaller than 4 GiB,
  including any catalog. If the export is too large, use SQLite. Older
  versions can still use the default SQLite format.

Open only files you trust. Never modify or truncate a mapped file. The
process can stop if the file changes. After an update, use a new name and
open a new reader. If a file is damaged or a version is unsupported,
export it again from the editable index. Keep a copy of your source text.

**Earlier memory and search measurements**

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

<img src="./figures/cli.svg" alt="IndexPier 0.1.0a4 CLI memory and elapsed time on one million passages.">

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
shared folders and source control. Ignore files must be regular files.
A change to one of them causes a check of its subtree.

CSV, TSV, LOG, INI, CFG, SQL, Proto and GraphQL are read as plain text.
Install `python -m pip install '.[docs]'` before indexing trusted PDF, XLSX
or DOCX files. Missing parsers produce a warning and the file is skipped.
The 2 MiB limit applies to both input and extracted text. Line numbers refer
to the extracted text. Use the page, sheet and cell, or paragraph label
to locate the original. No OCR, formula evaluation or Word table extraction.
The optional parsers run in process. Exclude untrusted documents.

**Development**

Run `python -m unittest discover -s tests` after installation. Reinstall after
editing the C++ extension. The starting point was IndexPier/indexpier-bench
at commit `1662530`. Benchmarks and competitor dependencies stay in that
repository. Search latency excludes startup only when you reuse a reader.
RAM, file size and startup time are separate costs.

<a href="../CONTRIBUTING.md">Contributing</a> · <a href="./brand/README.md">Project artwork</a>
