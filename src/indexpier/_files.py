"""Local file snapshots for the command line. Keep path data and postings atomic."""

from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
from typing import NamedTuple

from pathspec import GitIgnoreSpec

from ._snapshot import Snapshot, freeze
from .index import Index

EXTENSIONS = frozenset("""
.md .markdown .txt .rst .adoc .py .pyi .js .jsx .ts .tsx .mjs .cjs .c .h .cpp
.cc .hpp .cs .go .rs .java .kt .kts .rb .php .swift .scala .sh .sql .lua .vue
.svelte .html .css .scss .yaml .yml .toml .json .xml
""".split())
SKIP_DIRS = {"node_modules", "vendor", "build", "dist", "target", "__pycache__", "venv"}
MAX_BYTES = 2 * 1024 * 1024
CHUNK_LINES = 32


class Passage(NamedTuple):
    path: str
    line: int
    end_line: int
    digest: bytes
    preview: str


def _read(path):
    # Fail the scan on I/O errors. Otherwise a temporary read failure could
    # make an indexed file look like a deletion.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or b"\x00" in data:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _walk(root, folder, database, rules=()):
    rules = list(rules)
    for name in (".gitignore", ".indexpierignore"):
        config = folder / name
        if not config.is_symlink() and config.is_file():
            text = _read(config)
            if text is None:
                raise ValueError(f"invalid ignore file {config}")
            rules.append((folder, GitIgnoreSpec.from_lines(text.splitlines())))
    for path in sorted(folder.iterdir()):
        if path.name.startswith(".") or path.is_symlink() or path == database:
            continue
        directory = path.is_dir()
        if directory and path.name in SKIP_DIRS:
            continue
        # Exclusions accumulate. A nested file cannot undo a parent exclusion.
        if any(spec.match_file(path.relative_to(base).as_posix() + ("/" if directory else ""))
               for base, spec in rules):
            continue
        if directory:
            yield from _walk(root, path, database, rules)
        elif path.suffix.lower() in EXTENSIONS and path.is_file():
            yield path.relative_to(root).as_posix(), path


def _passages(root, database, stats):
    for name, path in _walk(root, root, database):
        text = _read(path)
        if text is None:
            stats["skipped"] += 1
            continue
        lines = text.splitlines()
        used = False
        for offset in range(0, len(lines), CHUNK_LINES):
            block = lines[offset:offset + CHUNK_LINES]
            body = "\n".join(block)
            if not body.strip():
                continue
            used = True
            preview = next(line.strip()[:140] for line in block if line.strip())
            yield Passage(name, offset+1, offset+len(block), sha256(body.encode()).digest(), preview), body
        stats["files"] += int(used)


def _index(database):
    idx = Index(database)
    # The public Index API has no file mapping. Keep its database separate.
    idx.path = idx.path.with_name("files.sqlite")
    if idx.path.is_symlink():
        raise ValueError("the index file must not be a symbolic link")
    return idx


@contextmanager
def _catalog(idx):
    """Read catalog rows only when they match the revision loaded in RAM."""
    db = idx._db
    if isinstance(idx, Snapshot):
        # Snapshot keeps a read transaction open for the lifetime of the handle.
        yield db
        return
    db.execute("BEGIN")
    try:
        if idx._metadata() != (idx.codec, idx._version, idx.slots):
            raise RuntimeError("the index changed during this command, retry")
        yield db
    finally:
        db.rollback()


def _new(idx, root, passages, codec):
    locations = []

    def texts():
        for doc_id, (meta, body) in enumerate(passages):
            locations.append((doc_id, *meta))
            yield body

    def write(db):
        db.execute("CREATE TABLE source(root TEXT NOT NULL)")
        db.execute("INSERT INTO source VALUES (?)", (str(root),))
        db.execute("CREATE TABLE passages(id INTEGER PRIMARY KEY, path TEXT, line INTEGER, "
                   "end_line INTEGER, digest BLOB, preview TEXT, UNIQUE(path,line))")
        db.executemany("INSERT INTO passages VALUES(?,?,?,?,?,?)", locations)

    idx._build(texts(), codec, before_commit=write)
    return dict(added=len(locations), updated=0, removed=0)


def _sync(idx, root, passages):
    idx.open()
    with _catalog(idx) as db:
        if db.execute("SELECT root FROM source").fetchall() != [(str(root),)]:
            raise ValueError("this index belongs to another folder, use a different --db")
        previous = {(path, line): (i, digest) for i, path, line, digest in
                    db.execute("SELECT id,path,line,digest FROM passages")}
    if len(previous) != len(idx):
        raise ValueError("the file catalog is incomplete")
    updates, additions, locations = {}, [], []
    for meta, body in passages:
        old = previous.pop((meta.path, meta.line), None)
        if old is None:
            doc_id = idx.slots + len(additions)
            additions.append(body)
        else:
            doc_id, digest = old
            if digest == meta.digest:
                continue
            updates[doc_id] = body
        locations.append((doc_id, *meta))

    def write(db):
        db.executemany("DELETE FROM passages WHERE id=?", ((i,) for i in updates))
        db.executemany("INSERT INTO passages VALUES(?,?,?,?,?,?)", locations)

    counts = dict(added=len(additions), updated=len(updates), removed=len(previous))
    updates.update((i, None) for i, _ in previous.values())
    if updates or additions:
        idx._apply(updates, additions, before_commit=write)
    return counts


def sync(folder, database):
    root = Path(folder).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("index requires a directory")
    database = Path(database).resolve()
    if root == database:
        raise ValueError("choose a separate directory for --db")
    stats = dict(files=0, skipped=0)
    with _index(database) as idx:
        passages = _passages(root, database, stats)
        if idx.path.exists() and idx.path.stat().st_size:
            changes = _sync(idx, root, passages)
        else:
            changes = _new(idx, root, passages, "zlib")
        return dict(**stats, **changes, passages=len(idx), bytes=idx.index_bytes)


def export(idx, destination):
    """Publish rankings and their matching path catalog in one SQLite file."""
    def copy_catalog(out):
        with _catalog(idx) as db:
            root, = db.execute("SELECT root FROM source").fetchone()
            out.execute("CREATE TABLE source(root TEXT NOT NULL, revision INTEGER NOT NULL)")
            out.execute("INSERT INTO source VALUES (?,?)", (root, idx._version))
            out.execute("CREATE TABLE passages(id INTEGER PRIMARY KEY, path TEXT, line INTEGER, "
                        "end_line INTEGER, preview TEXT)")
            rows = db.execute("SELECT id,path,line,end_line,preview FROM passages")
            copied = out.executemany("INSERT INTO passages VALUES(?,?,?,?,?)", rows)
            if copied.rowcount != len(idx):
                raise ValueError("the file catalog is incomplete")

    freeze(idx, destination, before_commit=copy_catalog)
    return dict(snapshot=str(destination), revision=idx._version, passages=len(idx),
                bytes=destination.stat().st_size)


@contextmanager
def reader(database, *, snapshot=None):
    if snapshot is not None:
        with Snapshot(snapshot) as idx:
            tables = idx._db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                     "AND name IN ('source','passages')").fetchall()
            if len(tables) != 2:
                raise ValueError("no file catalog, use 'indexpier freeze' for folder snapshots")
            yield idx
        return
    with _index(database) as idx:
        if not idx.path.is_file():
            raise ValueError("no file index here, run 'indexpier index FOLDER' first")
        idx.open()
        yield idx


def status(idx):
    with _catalog(idx) as db:
        root, = db.execute("SELECT root FROM source").fetchone()
        files, = db.execute("SELECT count(DISTINCT path) FROM passages").fetchone()
        if isinstance(idx, Snapshot):
            revision, = db.execute("SELECT revision FROM source").fetchone()
            return dict(root=root, files=files, passages=len(idx), bytes=idx.path.stat().st_size,
                        revision=revision, readonly=True)
        return dict(root=root, files=files, passages=len(idx), bytes=idx.index_bytes,
                    revision=idx._version, codec=idx.codec)


def lookup(idx, query, limit):
    hits = idx.search(query, limit)
    with _catalog(idx) as db:
        root, = db.execute("SELECT root FROM source").fetchone()
        results = []
        for i, score in hits:
            row = db.execute("SELECT path,line,end_line,preview FROM passages WHERE id=?", (i,)).fetchone()
            if row is None:
                raise ValueError("the file catalog is incomplete")
            path, line, end, preview = row
            results.append(dict(path=path, line=line, end_line=end, score=score, preview=preview))
        return dict(root=root, hits=results)
