"""Mutable evidence search. SQLite holds compressed analyzed runs, RAM holds postings."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from os import PathLike
from typing import NamedTuple
from itertools import islice
from pathlib import Path
import sqlite3
from threading import get_ident
import warnings
import zlib

from . import _native
from ._analysis import Analyzer

try:
    from compression import zstd
except ImportError:
    zstd = None

BLOCK = 32
MAX_BLOCK = 64 << 20
FORMAT = f"indexpier-runs-1-{BLOCK}"
REMOVED = b"\0"  # Empty bytes represent a live document with no tokens.


def _sqlite_uri(path):
    # Both callers supply an absolute path. Escape SQLite URI delimiters in
    # the filename before adding the mode. On Python 3.14, Path.as_uri()
    # imports the network request stack even for a local file.
    if path.drive:
        return path.as_uri()
    return "file://" + str(path).replace("%", "%25").replace("?", "%3F").replace("#", "%23")


def _check_codec(codec):
    if codec not in ("zlib", "zstd"):
        raise ValueError("unknown block codec")
    if codec == "zstd" and zstd is None:
        raise ImportError("Zstandard indexes need Python 3.14+ with compression.zstd")


def _pack(rows, codec):
    raw = b"\n".join(rows)
    if len(raw) > MAX_BLOCK:
        raise ValueError("analyzed block exceeds 64 MiB")
    if codec == "zstd":
        return zstd.compress(raw, options={zstd.CompressionParameter.checksum_flag: 1,
                                           zstd.CompressionParameter.compression_level: 3})
    return zlib.compress(raw, 2)


def _decompress(payload, codec):
    if type(payload) is not bytes:
        raise ValueError("expected a document block")
    if codec == "zstd":
        stream = zstd.ZstdDecompressor(options={zstd.DecompressionParameter.window_log_max: 26})
        error = zstd.ZstdError
    else:
        stream = zlib.decompressobj()
        error = zlib.error
    try:
        raw = stream.decompress(payload, MAX_BLOCK + 1)
    except error as exc:
        raise ValueError("damaged document block") from exc
    if not stream.eof or stream.unused_data or len(raw) > MAX_BLOCK:
        raise ValueError("invalid document block")
    return raw


def _unpack(payload, count, codec):
    rows = _decompress(payload, codec).split(b"\n", BLOCK)
    if len(rows) != count:
        raise ValueError("invalid document block")
    return rows


def _features(row):
    if row == REMOVED:
        return None
    # Match load_row even on noncanonical v1 input. Only ASCII space
    # separates runs. Tabs, CR and Unicode whitespace stay inside a run.
    runs = row.decode("utf-8").split(" ")
    return [run for run in runs if run] if "" in runs else runs


class Hit(NamedTuple):
    """A zero-based document ID and its relevance score for this query."""

    document_id: int
    score: float


class Index:
    """An embedded text index with stable, zero-based document IDs.

    Use one instance per thread. build() and open() leave a searchable snapshot.
    A separate reader sees external commits after open(). Stale writes fail.
    The caller keeps the source passages, using the same IDs for prompt assembly.
    Deleted IDs stay empty unless compact() explicitly trims or remaps them.
    """

    def __init__(self, root: str | PathLike, method: str = "multilingual"):
        self._native = _native
        self.analyzer = Analyzer(method)
        self.path = Path(root).resolve() / "live.sqlite"
        self._db = self._index = None
        self.codec = None
        self.n = self.slots = 0

    def __enter__(self) -> "Index":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __len__(self) -> int:
        """Number of live documents in this snapshot."""
        return self.n

    @property
    def index_bytes(self) -> int:
        return self.path.stat().st_size

    def _encode(self, text):
        if not isinstance(text, str):
            raise TypeError("a passage must be a string")
        return " ".join(self.analyzer.runs(text)).encode("utf-8")

    def _connect(self, create):
        self.close()
        uri = _sqlite_uri(self.path.resolve()) + ("?mode=rwc" if create else "?mode=rw")
        self._db = sqlite3.connect(uri, uri=True, isolation_level=None)
        self._owner = get_ident()
        if create:
            self._db.execute("PRAGMA page_size=1024")
        self._db.execute("PRAGMA synchronous=FULL")
        self._index = self._native.create()

    def _metadata(self):
        row = self._db.execute(
            "SELECT format, analyzer, codec, revision, slots FROM meta WHERE id=1").fetchone()
        if row is None or row[:2] != (FORMAT, self.analyzer.name):
            raise ValueError("unknown live index format or different analyzer")
        codec, revision, slots = row[2:]
        if type(revision) is not int or revision < 1 or type(slots) is not int or not 0 <= slots < 2**32:
            raise ValueError("invalid live index metadata")
        return codec, revision, slots

    def build(self, docs: Iterable[str], *, codec: str = "zlib") -> None:
        """Replace this index atomically. Do not overwrite unrelated databases."""
        self._build(docs, codec)

    def _build(self, docs, codec, *, materialize=True):
        _check_codec(codec)
        if isinstance(docs, (str, bytes)):
            raise TypeError("pass an iterable of documents, not a single string")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self._connect(True)
            db = self._db
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                _, version, _ = self._metadata()
                db.execute("DELETE FROM blocks")
            else:
                db.execute("CREATE TABLE meta (id INTEGER PRIMARY KEY, format TEXT, "
                           "analyzer TEXT, codec TEXT, revision INTEGER, slots INTEGER)")
                db.execute("CREATE TABLE blocks (id INTEGER PRIMARY KEY, payload BLOB NOT NULL)")
                version = 0
            iterator = iter(docs)
            size = 0
            while rows := [self._encode(doc) for doc in islice(iterator, BLOCK)]:
                db.execute("INSERT INTO blocks VALUES(?,?)", (size // BLOCK, _pack(rows, codec)))
                if materialize:
                    self._native.load_block(self._index, b"\n".join(rows), len(rows))
                size += len(rows)
                if size >= 2**32:
                    raise ValueError("too many documents")
            if materialize:
                self._native.finish(self._index)
            else:
                # A file indexing command closes immediately after the commit.
                self._index = None
            db.execute("INSERT OR REPLACE INTO meta VALUES(1,?,?,?,?,?)",
                       (FORMAT, self.analyzer.name, codec, version + 1, size))
            db.commit()
            self.codec = codec
            self._version = version + 1
            self.n = self.slots = size
        except BaseException:
            self.close()  # Rolls back the transaction and discards any partial RAM state.
            raise

    def _blocks(self):
        size = 0
        for block, payload in self._db.execute("SELECT id, payload FROM blocks ORDER BY id"):
            if size >= self.slots or block != size // BLOCK:
                raise ValueError("unexpected document block")
            count = min(BLOCK, self.slots - size)
            yield block, payload, count
            size += count
        if size != self.slots:
            raise ValueError("incomplete live index")

    def _restore(self):
        self.n = 0
        for _, payload, count in self._blocks():
            raw = _decompress(payload, self.codec)
            self.n += self._native.load_block(self._index, raw, count)
        self._native.finish(self._index)

    def _refresh(self, metadata):
        """Rebuild this thread's reader under the catalog's read transaction."""
        previous = self._index, self.codec, self._version, self.slots, self.n
        try:
            self.codec, self._version, self.slots = metadata
            _check_codec(self.codec)
            self._index = self._native.create()
            self._restore()
        except BaseException:
            self._index, self.codec, self._version, self.slots, self.n = previous
            raise

    def open(self) -> None:
        """Restore the inverted lists from committed runs, without the original texts."""
        try:
            self._connect(False)
            self._db.execute("BEGIN")
            self.codec, self._version, self.slots = self._metadata()
            _check_codec(self.codec)
            self._restore()
            self._db.commit()
        except BaseException:
            self.close()
            raise

    def _maintenance_db(self):
        db = self._db
        if db is None:
            raise RuntimeError("open the index before maintenance")
        if get_ident() != self._owner:
            raise RuntimeError("use one live index instance per thread")
        if db.in_transaction:
            raise RuntimeError("maintenance requires no active transaction")
        return db

    def freeze(self, path: str | PathLike, *, format: str = "sqlite") -> None:
        """Export a new read-only file in sqlite, mapped or compact format."""
        from ._snapshot import freeze
        freeze(self, path, format=format)

    def vacuum(self) -> None:
        """Reclaim unused SQLite pages outside a transaction. IDs stay unchanged.

        Errors propagate to the caller. This does not refresh a stale snapshot.
        """
        self._maintenance_db().execute("VACUUM")

    def compact(self, *, preserve_ids: bool = True, trim_tail: bool = False,
                vacuum: bool = True) -> list[int] | None:
        """Rebuild postings and reclaim space. All flags must be bools.

        By default return None and keep every slot, including deleted IDs.
        With trim_tail=True, call del texts[index.slots:] after compaction.
        Later append() calls can reuse the trimmed IDs.

        With preserve_ids=False, ignore trim_tail and return keep[new_id] =
        old_id. To receive the mapping before potentially lengthy VACUUM,
        use keep = index.compact(preserve_ids=False, vacuum=False), persist
        the mapping, reorder texts with [texts[i] for i in keep], then call
        index.vacuum(). Coordinate external writes separately.

        The rewrite commits before optional VACUUM. A SQLite error during
        automatic VACUUM emits a warning. An interruption after commit cannot
        roll back the rewrite and can prevent delivery of the mapping.
        """
        for name, flag in (("preserve_ids", preserve_ids), ("trim_tail", trim_tail),
                           ("vacuum", vacuum)):
            if type(flag) is not bool:
                raise TypeError(f"{name} must be a bool")
        db = self._maintenance_db()
        mutating = False
        db.execute("BEGIN IMMEDIATE")
        try:
            if self._metadata() != (self.codec, self._version, self.slots):
                raise RuntimeError("index changed, call open() before writing")
            db.execute("CREATE TEMP TABLE packed (id INTEGER PRIMARY KEY, payload BLOB NOT NULL)")
            keep = None if preserve_ids else []
            buffer = []
            slots = 0

            def store(block, payload):
                db.execute("INSERT INTO packed VALUES(?,?)", (block, payload))

            for block, payload, count in self._blocks():
                rows = _unpack(payload, count, self.codec)
                if preserve_ids:
                    end = len(rows)
                    while end and rows[end-1] == REMOVED:
                        end -= 1
                    # Empty blocks are still ordinary v1 compressed BLOBs.
                    store(block, payload if end else _pack(rows, self.codec))
                    if not trim_tail:
                        slots += count
                    elif end:
                        slots = block * BLOCK + end
                else:
                    for offset, row in enumerate(rows):
                        if row != REMOVED:
                            keep.append(block * BLOCK + offset)
                            buffer.append(row)
                            if len(buffer) == BLOCK:
                                store(slots // BLOCK, _pack(buffer, self.codec))
                                slots += BLOCK
                                buffer.clear()
            if preserve_ids:
                db.execute("DELETE FROM packed WHERE id>=?", ((slots + BLOCK-1) // BLOCK,))
                if slots < self.slots and slots % BLOCK:
                    last = slots // BLOCK
                    data, = db.execute("SELECT payload FROM packed WHERE id=?", (last,)).fetchone()
                    rows = _unpack(data, min(BLOCK, self.slots-last*BLOCK), self.codec)
                    db.execute("UPDATE packed SET payload=? WHERE id=?",
                               (_pack(rows[:slots % BLOCK], self.codec), last))
            elif buffer:
                store(slots // BLOCK, _pack(buffer, self.codec))
                slots += len(buffer)

            db.execute("DELETE FROM blocks")
            db.execute("INSERT INTO blocks SELECT * FROM packed ORDER BY id")
            db.execute("DROP TABLE packed")
            db.execute("UPDATE meta SET slots=?, revision=revision+1 WHERE id=1", (slots,))
            # Build and validate a fresh snapshot before committing. This
            # discards stale terms, wide lists, dense caches and scratch RAM.
            expected = self.n
            mutating = True
            self._index = self._native.create()
            self.slots = slots
            self._restore()
            if self.n != expected:
                raise ValueError("live count changed during compaction")
            self._native.trim(self._index)
            db.commit()
            self._version += 1
        except BaseException:
            if mutating:
                self.close()
            else:
                db.rollback()
            raise
        if vacuum:
            try:
                self.vacuum()
            except sqlite3.Error as exc:
                warnings.warn(f"compaction committed but VACUUM failed: {exc}", RuntimeWarning)
        return keep

    def _write_blocks(self, groups, *, collect):
        """Write sorted block edits. Only an open reader needs to replay them in RAM."""
        db = self._db
        pending = []
        for block, changes in groups:
            count = min(BLOCK, max(0, self.slots - block * BLOCK))
            rows = []
            if count:
                record = db.execute("SELECT payload FROM blocks WHERE id=?", (block,)).fetchone()
                if not record:
                    raise ValueError("missing document block")
                rows = _unpack(record[0], count, self.codec)
            dirty = False
            for doc_id, new in changes:
                i = doc_id % BLOCK
                if doc_id < self.slots:
                    old = rows[i]
                    if old == REMOVED:
                        raise KeyError(doc_id)
                    if old == new:
                        continue
                    rows[i] = new
                else:
                    if i != len(rows) or doc_id >= 2**32 - 1:
                        raise ValueError("invalid new document ID")
                    old = REMOVED
                    rows.append(new)
                dirty = True
                if collect:
                    pending.append((doc_id, old, new))
            if dirty:
                payload = _pack(rows, self.codec)
                if count:
                    db.execute("UPDATE blocks SET payload=? WHERE id=?", (payload, block))
                else:
                    db.execute("INSERT INTO blocks VALUES(?,?)", (block, payload))
        return pending

    def apply(self, replacements: Mapping[int, str | None], *,
              additions: Iterable[str] = ()) -> range:
        """Commit one batch. None removes a live ID. Return the range of new IDs."""
        if isinstance(additions, (str, bytes)):
            raise TypeError("pass an iterable of documents for additions")
        if self._db is None:
            raise RuntimeError("open the index before editing")
        if get_ident() != self._owner:
            raise RuntimeError("use one live index instance per thread")
        groups = defaultdict(list)
        for doc_id, text in replacements.items():
            if type(doc_id) is not int or not 0 <= doc_id < self.slots:
                raise KeyError(doc_id)
            encoded = REMOVED if text is None else self._encode(text)
            groups[doc_id // BLOCK].append((doc_id, encoded))
        start = end = self.slots
        for text in additions:
            groups[end // BLOCK].append((end, self._encode(text)))
            end += 1
        if not groups:
            return range(start, end)

        db = self._db
        db.execute("BEGIN IMMEDIATE")
        mutating = False
        try:
            if self._metadata() != (self.codec, self._version, self.slots):
                raise RuntimeError("index changed, call open() before writing")
            live = self.n
            pending = self._write_blocks(sorted(groups.items()), collect=True)
            # Validate all requested IDs before mutating RAM. If a native write
            # or commit fails, discard the snapshot and let SQLite roll back.
            changed = bool(pending)
            if changed:
                db.execute("UPDATE meta SET slots=?, revision=revision+1 WHERE id=1", (end,))
                mutating = True
                for doc_id, old, new in pending:
                    self._native.change(self._index, doc_id, _features(old), _features(new))
                    live += (old == REMOVED) - (new == REMOVED)
            db.commit()
            self._version += changed
            self.n, self.slots = live, end
        except BaseException:
            if mutating:
                self.close()
            else:
                db.rollback()
            raise
        return range(start, end)

    def replace(self, doc_id: int, text: str) -> None:
        if text is None:
            raise TypeError("use delete() to remove a passage")
        self.apply({doc_id: text})

    def append(self, text: str) -> int:
        return self.apply({}, additions=[text]).start

    def delete(self, doc_id: int) -> None:
        self.apply({doc_id: None})

    def search(self, query: str, limit: int = 7) -> list[Hit]:
        """Return the best matches, breaking ties by ascending document ID."""
        if type(limit) is not int or limit < 0:
            raise ValueError("limit must be a non-negative integer")
        if self._index is None:
            raise RuntimeError("build or open the index before searching")
        if get_ident() != self._owner:
            raise RuntimeError("use one live index instance per thread")
        runs = self.analyzer.runs(query)
        return [Hit(i, score) for i, score in self._native.rank(self._index, runs, min(limit, self.n))]

    def _rank_batches(self, query, *, exhaustive):
        """Yield disjoint windows of a stable ranking on this reader."""
        offset = 0
        for limit in (7, 32, 128, self.n):
            if limit <= offset:
                continue
            hits = self.search(query, limit)
            yield hits[offset:]
            if len(hits) < limit or len(hits) >= self.n or (limit == 128 and not exhaustive):
                break
            offset = limit

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None
        self._index = self.codec = None
        self.n = self.slots = 0
