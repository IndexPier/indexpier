"""Local file snapshots for the command line. Keep path data and postings atomic."""

from contextlib import ExitStack, contextmanager
import errno
from hashlib import sha256
from itertools import groupby
import os
from pathlib import Path
import stat
from typing import NamedTuple

from ._snapshot import Snapshot, freeze
from .index import BLOCK, REMOVED, Index, _unpack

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


def _read(path, *, directory=None):
    # Fail the scan on I/O errors. Otherwise a temporary read failure could
    # make an indexed file look like a deletion.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(MAX_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_BYTES or b"\x00" in data:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _allowed(directory, todo):
    # Check current ignore files too. A newly excluded file can still be
    # present in a stale index. Never follow an ignore-file symlink.
    from pathspec import GitIgnoreSpec

    for filename in (".indexpierignore", ".gitignore"):
        try:
            rules = _read(filename, directory=directory)
        except FileNotFoundError:
            continue
        if rules is None:
            return False
        spec = GitIgnoreSpec.from_lines(rules.splitlines())
        for i in range(1, len(todo)+1):
            prefix = "/".join(todo[:i]) + ("/" if i < len(todo) else "")
            if spec.match_file(prefix):
                return False
    return True


def _source(root, path):
    parts = path.split("/")
    if (any(not p or p.startswith(".") or "\0" in p for p in parts)
            or SKIP_DIRS.intersection(parts[:-1]) or Path(path).suffix.lower() not in EXTENSIONS):
        return None
    with ExitStack() as stack:
        directory = None
        for i, name in enumerate([root, *parts[:-1]]):
            directory = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                dir_fd=directory)
            stack.callback(os.close, directory)
            if not _allowed(directory, parts[i:]):
                return None
        return _read(parts[-1], directory=directory)


def _walk(root, folder, database, rules=()):
    rules = list(rules)
    for name in (".gitignore", ".indexpierignore"):
        config = folder / name
        if not config.is_symlink() and config.is_file():
            from pathspec import GitIgnoreSpec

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


def _passages(root, database, stats, paths=None):
    names = (name for name, _ in _walk(root, root, database)) if paths is None else sorted(paths)
    for name in names:
        if database in (root / name).parents:
            continue
        try:
            text = _source(root, name)
        except OSError as exc:
            # Only a confirmed removal or a newly unsafe path is a deletion.
            if paths is None or exc.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                raise
            continue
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
def _catalog(idx, *, refresh=False):
    """Read catalog rows only when they match the revision loaded in RAM."""
    db = idx._db
    if isinstance(idx, Snapshot):
        # Snapshot keeps a read transaction open for the lifetime of the handle.
        yield db
        return
    db.execute("BEGIN")
    try:
        metadata = idx._metadata()
        if metadata != (idx.codec, idx._version, idx.slots):
            if not refresh:
                raise RuntimeError("the index changed during this command, retry")
            # A separate open/retry can race the next commit indefinitely.
            # Load native runs and path rows from one SQLite snapshot.
            idx._refresh(metadata)
        yield db
    finally:
        db.rollback()


def _new(idx, root, passages, codec):
    def texts():
        # _build consumes this iterator inside the same transaction as the blocks.
        db = idx._db
        db.execute("CREATE TABLE source(root TEXT NOT NULL)")
        db.execute("INSERT INTO source VALUES (?)", (str(root),))
        db.execute("CREATE TABLE passages(id INTEGER PRIMARY KEY, path TEXT, line INTEGER, "
                   "end_line INTEGER, digest BLOB, preview TEXT, UNIQUE(path,line))")
        for doc_id, (meta, body) in enumerate(passages):
            db.execute("INSERT INTO passages VALUES(?,?,?,?,?,?)", (doc_id, *meta))
            yield body

    idx._build(texts(), codec, materialize=False)
    return dict(added=len(idx), updated=0, removed=0)


def _live_ids(idx):
    """Validate the saved blocks against the catalog with one byte per slot."""
    ids = idx._db.execute("SELECT id FROM passages ORDER BY id")
    live = bytearray()
    for _, payload, count in idx._blocks():
        for row in _unpack(payload, count, idx.codec):
            row.decode("utf-8")
            if row != REMOVED and next(ids, None) != (len(live),):
                raise ValueError("the file catalog is incomplete")
            live.append(row != REMOVED)
    if next(ids, None) is not None:
        raise ValueError("unexpected file catalog entry")
    return live


def _sync(idx, root, passages, paths=None):
    # This writer never shares its handle with a reader. Stage changes and
    # release the metadata for each file as soon as the next file starts.
    idx._connect(False)
    with idx._db as db:
        db.execute("PRAGMA temp_store=FILE")
        db.execute("BEGIN IMMEDIATE")
        idx.codec, idx._version, idx.slots = idx._metadata()
        if db.execute("SELECT root FROM source").fetchall() != [(str(root),)]:
            raise ValueError("this index belongs to another folder, use a different --db")
        if paths is None:
            unseen = _live_ids(idx)
            total = unseen.count(1)
        else:
            # Never infer removal outside the explicitly supplied file set.
            # Avoid decompressing unrelated blocks on a path notification.
            total, = db.execute("SELECT count(*) FROM passages").fetchone()
            unseen = {i for name in paths for i, in db.execute(
                "SELECT id FROM passages WHERE path=?", (name,))}
            if any(i < 0 or i >= idx.slots for i in unseen):
                raise ValueError("invalid catalog ID")
        db.execute("CREATE TEMP TABLE edits(id INTEGER PRIMARY KEY, encoded BLOB NOT NULL)")
        added = updated = 0
        active = None
        for meta, body in passages:
            if active != meta.path:
                active = meta.path
                previous = {line: (i, digest) for i, line, digest in db.execute(
                    "SELECT id,line,digest FROM passages WHERE path=?", (active,))}
            old = previous.get(meta.line)
            if old is None:
                doc_id = idx.slots + added
                added += 1
            else:
                doc_id, digest = old
                if paths is None:
                    unseen[doc_id] = 0
                else:
                    unseen.remove(doc_id)
                if digest == meta.digest:
                    continue
                updated += 1
                db.execute("DELETE FROM passages WHERE id=?", (doc_id,))
            db.execute("INSERT INTO passages VALUES(?,?,?,?,?,?)", (doc_id, *meta))
            db.execute("INSERT INTO edits VALUES(?,?)", (doc_id, idx._encode(body)))

        removed = unseen.count(1) if paths is None else len(unseen)
        if removed:
            missing = (i for i, stale in enumerate(unseen) if stale) if paths is None else unseen
            db.executemany("INSERT INTO edits VALUES(?,?)", ((i, REMOVED) for i in missing))
            db.execute("DELETE FROM passages WHERE id IN (SELECT id FROM edits WHERE encoded=?)",
                       (REMOVED,))
        if added or updated or removed:
            edits = db.execute("SELECT id,encoded FROM edits ORDER BY id")
            idx._write_blocks(groupby(edits, key=lambda row: row[0] // BLOCK), collect=False)
            db.execute("UPDATE meta SET slots=slots+?, revision=revision+1 WHERE id=1", (added,))
    idx.n = total + added - removed
    return dict(added=added, updated=updated, removed=removed)


def cache_path(folder):
    """Choose a private, per-canonical-root cache outside the project."""
    root = Path(folder).resolve(strict=True)
    home = Path(os.environ.get("XDG_CACHE_HOME", ""))
    if not home.is_absolute():
        home = Path.home() / ".cache"
    base = home.resolve() / "indexpier"
    if base == root or root in base.parents or base.is_symlink():
        raise ValueError("choose --db outside the source tree")
    database = base / sha256(os.fsencode(root)).hexdigest()
    for directory in (base, database):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("cache directories must be private and owned by the current user")
    return database


def sync_paths(folder, database, paths):
    """Refresh relative file names. Supply both names of a rename.

    Pass None for a lost event stream. Ignore-file changes affect descendants
    and require reconciliation of the full folder.
    """
    if paths is None:
        return sync(folder, database)
    if isinstance(paths, (str, os.PathLike)):
        paths = [paths]
    names = set()
    for item in paths:
        name = os.fspath(item)
        if not isinstance(name, str) or "\0" in name or any(
                part in ("", ".", "..") for part in name.split("/")):
            raise ValueError("expected a relative file path")
        names.add(name)
    if any(Path(n).name in (".gitignore", ".indexpierignore") for n in names):
        return sync(folder, database)
    return _update(folder, database, names)


def sync(folder, database):
    return _update(folder, database, None)


def _update(folder, database, paths):
    root = Path(folder).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("index requires a directory")
    database = Path(database).resolve()
    if root == database:
        raise ValueError("choose a separate directory for --db")
    stats = dict(files=0, skipped=0)
    with _index(database) as idx:
        if idx.path.exists() and idx.path.stat().st_size:
            changes = _sync(idx, root, _passages(root, database, stats, paths), paths)
        else:
            changes = _new(idx, root, _passages(root, database, stats), "zlib")
        return dict(**stats, **changes, passages=len(idx), bytes=idx.index_bytes)


def export(idx, destination, *, format="sqlite"):
    """Publish rankings and their matching path catalog in a single file."""
    def copy_catalog(out):
        with _catalog(idx) as db:
            if format != "sqlite":
                from ._mapped_catalog import write

                return write(out, db, idx.slots, len(idx), idx._version)
            root, = db.execute("SELECT root FROM source").fetchone()
            out.execute("CREATE TABLE source(root TEXT NOT NULL, revision INTEGER NOT NULL)")
            out.execute("INSERT INTO source VALUES (?,?)", (root, idx._version))
            out.execute("CREATE TABLE passages(id INTEGER PRIMARY KEY, path TEXT, line INTEGER, "
                        "end_line INTEGER, preview TEXT)")
            rows = db.execute("SELECT id,path,line,end_line,preview FROM passages")
            copied = out.executemany("INSERT INTO passages VALUES(?,?,?,?,?)", rows)
            if copied.rowcount != len(idx):
                raise ValueError("the file catalog is incomplete")

    freeze(idx, destination, format=format, before_commit=copy_catalog)
    return dict(snapshot=str(destination), revision=idx._version, passages=len(idx),
                bytes=destination.stat().st_size, format=format)


@contextmanager
def reader(database, *, snapshot=None, metadata_only=False):
    if snapshot is not None:
        with Snapshot(snapshot) as idx:
            if idx.format != "sqlite":
                from ._mapped_catalog import Catalog

                idx._folder = Catalog(idx)
                yield idx
                return
            tables = idx._db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                     "AND name IN ('source','passages')").fetchall()
            if len(tables) != 2:
                raise ValueError("no file catalog, use 'indexpier freeze' for folder snapshots")
            yield idx
        return
    with _index(database) as idx:
        if not idx.path.is_file():
            raise ValueError("no file index here, run 'indexpier index FOLDER' first")
        if metadata_only:
            idx._connect(False)
            with idx._db as db:
                db.execute("BEGIN")
                idx.codec, idx._version, idx.slots = idx._metadata()
                idx.n = _live_ids(idx).count(1)
                idx._index = None
        else:
            idx.open()
        yield idx


def status(idx):
    if isinstance(idx, Snapshot) and idx.format != "sqlite":
        folder = idx._folder
        return dict(root=folder.root, files=folder.files, passages=len(idx), bytes=len(idx._index),
                    revision=folder.revision, readonly=True, format=idx.format)
    with _catalog(idx) as db:
        root, = db.execute("SELECT root FROM source").fetchone()
        files, = db.execute("SELECT count(DISTINCT path) FROM passages").fetchone()
        if isinstance(idx, Snapshot):
            revision, = db.execute("SELECT revision FROM source").fetchone()
            return dict(root=root, files=files, passages=len(idx), bytes=idx.path.stat().st_size,
                        revision=revision, readonly=True, format=idx.format)
        return dict(root=root, files=files, passages=len(idx), bytes=idx.index_bytes,
                    revision=idx._version, codec=idx.codec)


def lookup(idx, query, limit):
    hits = idx.search(query, limit)
    if isinstance(idx, Snapshot) and idx.format != "sqlite":
        return _results(hits, idx._folder.root, idx._folder.row)
    with _catalog(idx) as db:
        root, = db.execute("SELECT root FROM source").fetchone()

        def row(i):
            return db.execute("SELECT path,line,end_line,preview FROM passages WHERE id=?", (i,)).fetchone()

        return _results(hits, root, row)


def _results(hits, root, fetch):
    results = []
    for i, score in hits:
        row = fetch(i)
        if row is None:
            raise ValueError("the file catalog is incomplete")
        path, line, end, preview = row
        results.append(dict(path=path, line=line, end_line=end, score=score, preview=preview))
    return dict(root=root, hits=results)
