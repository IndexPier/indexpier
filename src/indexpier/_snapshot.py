"""Read-only search with a SQLite lookup on each term-cache miss."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
from threading import get_ident
import zlib

from . import _native
from ._analysis import Analyzer
from .index import Hit, _sqlite_uri

FORMAT = "indexpier-snapshot-1"
MAX_ARRAY = 256 << 20


def _pack(raw):
    if len(raw) > MAX_ARRAY:
        raise ValueError("snapshot array exceeds 256 MiB")
    if len(raw) < 192:
        return b"\x00" + raw
    packed = zlib.compress(raw, 1)
    return b"\x01" + packed if len(packed) < len(raw) else b"\x00" + raw


def _unpack(blob):
    if type(blob) is not bytes or not blob:
        raise ValueError("missing snapshot array")
    if blob[0] == 0 and len(blob) <= MAX_ARRAY + 1:
        return blob[1:]
    if blob[0] == 1:
        stream = zlib.decompressobj()
        try:
            data = stream.decompress(memoryview(blob)[1:], MAX_ARRAY + 1)
        except zlib.error as exc:
            raise ValueError("damaged snapshot array") from exc
        if stream.eof and not stream.unused_data and len(data) <= MAX_ARRAY:
            return data
    raise ValueError("invalid snapshot array")


def freeze(index, target, *, before_commit=None):
    """Publish one complete file. Never replace a path or follow a final symlink."""
    from tempfile import TemporaryDirectory

    index._maintenance_db()
    dest = Path(target).absolute()
    if os.path.lexists(dest):
        raise FileExistsError(dest)
    with TemporaryDirectory(dir=dest.parent) as folder:
        temp = Path(folder) / "snapshot.sqlite"
        temp.touch(mode=0o600)
        with closing(sqlite3.connect(temp)) as db, db:
            db.execute("CREATE TABLE meta (format TEXT, analyzer TEXT, live INTEGER, lengths BLOB)")
            db.execute("CREATE TABLE terms (name BLOB PRIMARY KEY, ordinal INTEGER, "
                       "rows BLOB, wide BLOB, pairs BLOB) WITHOUT ROWID")

            db.execute("CREATE TABLE neighbors (term INTEGER, boundary INTEGER, edges BLOB, "
                       "PRIMARY KEY(term, boundary)) WITHOUT ROWID")

            def put_block(ordinal, boundary, data):
                db.execute("INSERT INTO neighbors VALUES (?,?,?)", (ordinal, boundary, _pack(data)))

            def put(name, ordinal, rows, wide, pairs):
                db.execute("INSERT INTO terms VALUES (?,?,?,?,?)",
                           (name, ordinal, _pack(rows), _pack(wide),
                            None if pairs is None else _pack(pairs)))

            lengths = _native.snapshot(index._index, put, put_block)
            db.execute("INSERT INTO meta VALUES (?,?,?,?)",
                       (FORMAT, index.analyzer.name, len(index), _pack(lengths)))
            if before_commit is not None:
                before_commit(db)
        os.link(temp, dest)


class Snapshot:
    """Search a read-only copy of a committed index. Use one handle per thread.

    Only document lengths and a working set of terms stay in memory. cache_bytes
    is an approximate posting budget. It excludes scratch space and SQLite.
    A query can exceed it. After ranking, the reader evicts the least recently
    used terms until the estimate fits the budget.
    """

    def __init__(self, path: str | os.PathLike, *, cache_bytes: int = 16 << 20):
        if type(cache_bytes) is not int or cache_bytes < 0:
            raise ValueError("cache_bytes must be a non-negative integer")
        self.path = Path(path).resolve()
        self._owner = get_ident()
        self._db = sqlite3.connect(_sqlite_uri(self.path) + "?mode=ro", uri=True, isolation_level=None)
        try:
            self._db.execute("PRAGMA trusted_schema=OFF")
            self._db.execute("BEGIN")
            row = self._db.execute("SELECT format, analyzer, live, lengths FROM meta").fetchone()
            if not row or row[0] != FORMAT or type(row[2]) is not int or row[2] < 0:
                raise ValueError("invalid snapshot metadata")
            self.analyzer = Analyzer(row[1])
            self.n = row[2]
            self._index = _native.reader(_unpack(row[3]), cache_bytes, self.n)
        except BaseException:
            self._db.close()
            raise

    def __enter__(self) -> "Snapshot":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __len__(self) -> int:
        return self.n

    def _lookup(self, key, right=None):
        if right is not None:
            row = self._db.execute("SELECT edges FROM neighbors WHERE term=? AND boundary>=? "
                                   "ORDER BY boundary LIMIT 1", (key, right)).fetchone()
            return _unpack(row[0]) if row is not None else None
        row = self._db.execute("SELECT ordinal, rows, wide, pairs FROM terms WHERE name=?",
                               (key,)).fetchone()
        if row is None:
            return None
        return row[0], _unpack(row[1]), _unpack(row[2]), None if row[3] is None else _unpack(row[3])

    def search(self, query: str, limit: int = 7) -> list[Hit]:
        """Return ranked IDs and scores from the version saved by freeze()."""
        if type(limit) is not int or limit < 0:
            raise ValueError("limit must be a non-negative integer")
        if self._index is None:
            raise RuntimeError("closed snapshot")
        if get_ident() != self._owner:
            raise RuntimeError("use one snapshot per thread")
        runs = self.analyzer.runs(query)
        hits = _native.rank(self._index, runs, min(limit, self.n), self._lookup)
        return [Hit(i, score) for i, score in hits]

    def close(self) -> None:
        self._db.close()
        self._index = None
        self.n = 0
