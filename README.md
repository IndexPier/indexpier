<p align="center">
  <img src="./docs/brand/indexpier.jpg" width="100%" alt="IndexPier">
</p>

<p align="center"><strong>Embedded full-text search with a C++ ranking core</strong></p>
<p align="center">
  <a href="./README.ko.md">한국어</a> · <a href="./docs/guide.md">Guide</a> · <a href="https://github.com/IndexPier/indexpier-bench/blob/44c94495b5fe597091057cbc7ca9433379155e78/results/standalone/README.md">Benchmarks</a> · <a href="./CONTRIBUTING.md">Contribute</a>
</p>

Search notes, documentation and source code on your own machine. Python
prepares each query. A C++17 extension scores and ranks the matches.
Use the CLI or local dashboard to find files and lines. Use the Python API
to get ranked document IDs and scores. Search needs no external service or
language model.

**Try it with five sample notes**

Start in a fresh checkout on macOS or Linux. You need little-endian CPython
3.10 or later, Python development headers and a C++17 compiler.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
indexpier index examples/notes
indexpier search "retry"
```

```text
uploads.md:1-2  1.4269  Retry failed uploads after 30 seconds.
```

The match is in lines 1–2 of <a href="./examples/notes/uploads.md">uploads.md</a>.
The number after the range is the score for this query. Try `복구`, `東京`,
`上海` or `alertas` on the same index. IndexPier matches words and character
sequences within the text. It does not translate queries.

**Search in your browser**

Run `indexpier dashboard` to open the index you just built. To try the
dashboard without your files, run `indexpier dashboard --demo`. The demo
builds a separate temporary index of ten sample notes.

<p align="center"><img src="./docs/figures/dashboard.png" width="100%" alt="A search for backup in the local dashboard with file paths, matching line ranges, index size and measured response times."></p>

The dashboard listens only on `127.0.0.1`. Keep the terminal link private.
Press `Ctrl+C` in the terminal to stop it.

**Search from Python**

```python
from tempfile import TemporaryDirectory
from indexpier import Index

texts = ["Retry failed uploads", "Back up the database"]
with TemporaryDirectory() as folder, Index(folder) as index:
    index.build(texts)
    hit = index.search("retry", limit=1)[0]
    print(texts[hit.document_id])  # Retry failed uploads
```

Keep the original texts in your application. Use `replace`, `append` or
`delete` to change the index. Use `apply` for a batch of changes.

**Choose how to read the index**

- **Editable.** Run `indexpier index examples/notes` again after edits.
  A search opens the full inverted index in memory. Use `--stdin` to run
  several queries in one process.
- **Read-only.** Export a fixed version with `freeze`. A reader loads the
  lists of matching document IDs as it needs them. Export to a new file
  when you want to include changes.

```sh
indexpier freeze .indexpier/v1.sqlite
printf 'retry\n東京\n' | indexpier search --snapshot .indexpier/v1.sqlite --stdin
```

The default index directory is `.indexpier`. Use a separate `--db` directory
for each source folder. Keep index files private. CLI exports include the
original folder path and text previews.

**Memory and time for one million passages**

<p align="center">
  <img src="./docs/figures/cli.svg" alt="Peak RSS and elapsed time. Index 71.5 MB in 7.58 s. Export 517.8 MB in 4.24 s. Editable search 490.4 MB in 1.31 s. Read-only search 77.1 MB in 0.20 s.">
</p>

IndexPier 0.1.0a4 on one Apple M4. We used 1,000 generated files and ran
each command four times. The chart shows the median peak resident memory
(RSS) and median elapsed time. Each search command ran **768 queries**
in one process. Times include startup and output.

Peak RSS was **490.4 MB** for editable search and **77.1 MB** for read-only
search. Exporting the read-only file took **517.8 MB**. For frequent edits,
keep a Python reader open to avoid repeated startup.

<a href="https://github.com/IndexPier/indexpier-bench/blob/44c94495b5fe597091057cbc7ca9433379155e78/results/standalone/cli.csv">Command data</a> · <a href="https://github.com/IndexPier/indexpier-bench/blob/44c94495b5fe597091057cbc7ca9433379155e78/results/standalone/README.md">Method and comparisons with Lucene, Tantivy and SQLite FTS5</a>
(require access to the benchmark repository).

---

**Private alpha.** Install from this checkout. There is no registry release
or open-source license yet. See the <a href="./docs/guide.md">user guide</a>
for supported files, updates, storage limits and recovery.
