"""Publish and open SQLite and memory-mapped read-only snapshots."""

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
FORMATS = ("sqlite", "mapped", "compact")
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


def freeze(index, target, *, format="sqlite", before_commit=None):
    """Publish one complete file. Never replace a path or follow a final symlink."""
    from tempfile import TemporaryDirectory

    index._maintenance_db()
    if format not in FORMATS:
        raise ValueError("expected sqlite, mapped or compact")
    dest = Path(target).absolute()
    if os.path.lexists(dest):
        raise FileExistsError(dest)
    with TemporaryDirectory(dir=dest.parent) as folder:
        temp = Path(folder) / "snapshot"
        temp.touch(mode=0o600)
        if format != "sqlite":
            with temp.open("r+b") as stream:
                _native.write_mapped(index._index, stream, format == "compact",
                                     index.analyzer.name == "cjk")
                if before_commit is not None:
                    before_commit(stream)
                    size = stream.tell()
                    if size >= 1 << 32:
                        raise ValueError("mapped snapshots must be smaller than 4 GiB, use sqlite")
                    # Last header field includes the optional folder catalog.
                    stream.seek(28)
                    stream.write(size.to_bytes(4, "little"))
            os.link(temp, dest)
            return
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


def _map(stream):
    import mmap

    if os.fstat(stream.fileno()).st_size >= 1 << 32:
        raise ValueError("invalid mapped snapshot size")
    mapping = mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)
    try:
        flags, slots, live, pairs, terms, end, scratch = _native.mapped_info(mapping)
        analyzer = Analyzer("cjk" if flags & 2 else "multilingual")
        compact = bool(flags & 1)
        # Limit this hint to complete pages of compressed word pairs. Other
        # sections benefit from the operating system's default read-ahead.
        if compact and hasattr(mapping, "madvise") and hasattr(mmap, "MADV_RANDOM"):
            page = mmap.PAGESIZE
            start = (pairs + page - 1) // page * page
            stop = terms // page * page
            if stop > start:
                try:
                    mapping.madvise(mmap.MADV_RANDOM, start, stop - start)
                except (OSError, ValueError):
                    pass  # This optimization is optional on every platform.
        return mapping, scratch, analyzer, slots, live, end, "compact" if compact else "mapped"
    except BaseException:
        mapping.close()
        raise


class Snapshot:
    """Search a trusted, immutable export. Use one handle per thread.

    cache_bytes sets the approximate SQLite posting budget after a query.
    It excludes scratch space and SQLite. For mapped and compact snapshots
    the operating system manages file pages. Never modify a mapped file.
    """

    def __init__(self, path: str | os.PathLike, *, cache_bytes: int = 16 << 20):
        if type(cache_bytes) is not int or cache_bytes < 0:
            raise ValueError("cache_bytes must be a non-negative integer")
        self.path = Path(path).resolve()
        self._owner = get_ident()
        self.format = "sqlite"
        self._db = None
        if self.path.is_file():
            with self.path.open("rb") as stream:
                magic = stream.read(4)
                if magic == b"IPR1":
                    (self._index, self._scratch, self.analyzer, self._slots, self.n,
                     self._catalog_start, self.format) = _map(stream)
                    return
                if magic.startswith(b"IPR"):
                    raise ValueError("unknown mapped snapshot version, export again")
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
        if self.format == "sqlite":
            hits = _native.rank(self._index, runs, min(limit, self.n), self._lookup)
        else:
            hits = _native.mapped_rank(self._index, self._scratch, runs, min(limit, self.n))
        return [Hit(i, score) for i, score in hits]

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
        elif self._index is not None:
            if get_ident() != self._owner:
                raise RuntimeError("use one snapshot per thread")
            self._index.close()
            self._scratch = None
        self._index = None
        self.n = 0
