<p align="center">
  <img src="./docs/brand/indexpier.jpg" width="100%" alt="IndexPier">
</p>

<p align="center"><strong>Embedded full-text search with a C++ ranking core</strong></p>
<p align="center">
  <a href="./README.ko.md">한국어</a> · <a href="./docs/guide.md">Guide</a> · <a href="https://github.com/IndexPier/indexpier-bench/blob/main/research/mapped-release.md">Benchmarks</a> · <a href="./CONTRIBUTING.md">Contribute</a>
</p>

Search notes, documentation and code on your machine. Give an AI agent
the relevant lines, their file paths and a limit on the size of the result.
Python prepares the query. A C++17 extension ranks the matches. Keyword
search runs locally without a language model or a hosted search service.

**Try it with 20 sample files**

Use macOS or Linux with little-endian CPython 3.10 or later, Python
development headers and a C++17 compiler. Use `main` for the dashboard
overview, the `context` command and MCP. The v0.1.0a5 archive predates them.

```sh
git clone https://github.com/IndexPier/indexpier.git
cd indexpier
python3 -m venv .venv
. .venv/bin/activate
python -m pip install '.[ai]'
indexpier context --demo --tokens 160 "backup"
indexpier dashboard --demo --tokens 160
```

The demo builds a temporary index of eight folders. Select **backup** under
**Recent searches**, then select **AI context**. Seven passages match.
IndexPier returns four excerpts in **149 tokens**. This count includes the
JSON, paths and line numbers. It excludes the prompt and tool protocol.

<p align="center"><img src="./docs/figures/context.png" width="806" alt="Four cited excerpts for backup. The JSON uses 149 of 160 tokens."></p>

Use the same read-only tool from an MCP client.
The <a href="./docs/guide.md#agent">setup guide</a> includes a client configuration and a folder example.
The optional `[ai]` extra installs MCP and the token counter. The first use
of `--tokens` can download the `o200k_base` vocabulary.

**Monitor an index**

Check the number of files and passages in each folder. Repeat a search
and inspect response time, process memory and index size. Search history
stays in the current tab. The demo runs six sample searches.

<p align="center"><img src="./docs/figures/dashboard.png" width="100%" alt="Index overview. Charts track response time, resident memory and file size above a folder inventory and recent searches."></p>

The dashboard listens only on `127.0.0.1`. Keep the terminal link private.
Press `Ctrl+C` in the terminal to stop it.

**Search a folder**

The base install (`python -m pip install .`) supports all three commands
below. Without `--tokens`, `context` limits the JSON to 2,048 UTF-8 bytes.

```sh
indexpier index examples/notes
indexpier search "retry"
indexpier context --root examples/notes "retry"
```

```text
uploads.md:1-2  1.4269  Retry failed uploads after 30 seconds.
```

The match is in lines 1–2 of <a href="./examples/notes/uploads.md">uploads.md</a>.
The number after the range is the score for this query. Try `복구`, `東京`,
`上海` or `alertas`. IndexPier matches words and character sequences in
the text. It does not translate queries. Use `indexpier dashboard` to
view previews or add `--root examples/notes` to allow source excerpts.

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
- **SQLite.** Run `freeze` to save a fixed version. This default reader
  loads matching document lists into a cache as needed.
- **Mapped.** Use `--format mapped` to read the lists directly from a file.
  The operating system manages the file pages.
- **Compact.** Use `--format compact` to compress long lists of adjacent
  words. This saves space compared with `mapped` when the text has many
  word pairs. SQLite can still produce a smaller file.

```sh
indexpier freeze .indexpier/v1.sqlite
indexpier freeze .indexpier/notes.ipr --format compact
printf 'retry\n東京\n' | indexpier search --snapshot .indexpier/notes.ipr --stdin
indexpier dashboard --snapshot .indexpier/notes.ipr
```

The default index directory is `.indexpier`. Use a separate `--db` directory
for each source folder. Keep index files private. CLI exports include the
original folder path and text previews. Open only trusted files. To include
edits, export a new file. Never write to a file while a reader has it open.

**Search time and memory in 0.1.0a5**

We checked the ranked IDs and scores for **38,536 queries** on eight
public collections. Each reader matched the reference on its platform.
Changing readers kept the same passages for the AI prompt.

- **One million generated log entries on an Apple M4.** From process
  launch to the first result, the editable reader took 873 ms. The compact
  reader took 51 ms. Peak resident memory during search was 373 MiB and
  64 MiB respectively. The compact file took 116 MiB on disk. The SQLite
  snapshot took 58 MiB.
- **Repeated queries on macOS.** With the eight public indexes open, a
  warm pass took 0.683 s for editable search, 1.707 s for mapped, 1.752 s
  for compact and 2.004 s for SQLite.
- **A Linux VM with a memory limit per process group.** At 32 MiB, compact
  took 3.33 s for the same warm pass. Mapped took 6.60 s. At 64 MiB,
  mapped took 2.05 s and compact took 2.20 s.

Times are medians of three rounds. Each collection used a separate process.
The log test used 768 queries per run. Peak memory is the highest process
RSS across the runs. It excludes export. Exporting the million-entry
compact file from an open index took 0.40 s and peaked at 404 MiB in one run.
See the <a href="https://github.com/IndexPier/indexpier-bench/blob/main/research/mapped-release.md">test procedure and results</a>
in IndexPier Bench.

---

**MIT license · Alpha release**

For earlier versions, see the
<a href="https://github.com/IndexPier/indexpier/releases/tag/v0.1.0a5">GitHub prerelease</a>.
For a source install in a virtual environment, run
`python -m pip install https://github.com/IndexPier/indexpier/releases/download/v0.1.0a5/indexpier-0.1.0a5.tar.gz`.
See the <a href="./docs/guide.md">user guide</a> for supported files
and recovery. See <a href="./LICENSE">LICENSE</a> for the MIT terms.
