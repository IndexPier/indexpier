"""Optional accelerators for editable folder catalogs. Never trust a stale revision."""

import re
import sqlite3


def _current(db):
    return (db.execute("SELECT 1 FROM sqlite_master WHERE name='file_revision'").fetchone()
            and db.execute("SELECT 1 FROM file_revision JOIN meta USING(revision)").fetchone())


def prepare(db, *, full):
    """Called inside the same writer transaction as postings and source rows.

    Old clients can edit the v1 catalog without maintaining these tables.
    After such an edit, wait for a full scan before trusting any hints.
    """
    current = _current(db)
    db.execute("CREATE TABLE IF NOT EXISTS file_revision(revision INTEGER, accelerated INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS file_state(path TEXT PRIMARY KEY, dev TEXT, ino TEXT, "
               "size INTEGER, mtime INTEGER, ctime INTEGER, scanned INTEGER, rules BLOB, digest BLOB)")
    db.execute("CREATE TABLE IF NOT EXISTS titles(path TEXT, line INTEGER, title TEXT, "
               "PRIMARY KEY(path,line)) WITHOUT ROWID")
    db.execute("CREATE INDEX IF NOT EXISTS title_lookup ON titles(title)")
    if not current:
        db.execute("DELETE FROM file_state")
        db.execute("DELETE FROM titles")
        db.execute("DELETE FROM file_revision")
        if not full:
            return False, False
    # With contentless-delete we need neither plaintext copies nor the old
    # source to remove postings. Older SQLite builds retain the scan path.
    enabled = _accelerated(db)
    if current and not enabled and not full:
        return True, False
    try:
        db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS literal USING fts5(
            body, content='', contentless_delete=1, detail=none,
            tokenize='trigram case_sensitive 1')""")
        db.execute("SELECT rowid FROM literal LIMIT 0")
    except sqlite3.OperationalError as exc:
        if not _unsupported(exc):
            raise
        return True, False
    if not enabled:
        # A first scan with FTS support must populate every posting.
        db.execute("DELETE FROM literal")
        db.execute("DELETE FROM file_state")
    return True, True


def _unsupported(exc):
    return any(reason in str(exc) for reason in (
        "no such module", "no such tokenizer", "unrecognized option"))


def _accelerated(db):
    return (_current(db) and db.execute("SELECT 1 FROM file_revision WHERE accelerated").fetchone()
            and db.execute("SELECT 1 FROM sqlite_master WHERE name='literal'").fetchone())


def publish(db, revision, literal):
    db.execute("DELETE FROM file_revision")
    db.execute("INSERT INTO file_revision VALUES(?,?)", (revision, literal))


def literal_ids(db, phrases):
    """Intersect raw Unicode trigrams. Stems would lose infix matches.

    An intersection is necessary but not sufficient. The final live substring
    check also covers order, duplicate grams and literals shorter than three.
    """
    grams = dict.fromkeys(q[i:i+3] for q in phrases for i in range(len(q)-2))
    if not grams or not _accelerated(db):
        return None
    query = " AND ".join('"' + g.replace('"', '""') + '"' for g in grams)
    try:
        return {i for i, in db.execute("SELECT rowid FROM literal WHERE literal MATCH ?", (query,))}
    except sqlite3.OperationalError as exc:
        if _unsupported(exc):
            return None
        raise


def headings(lines):
    """Yield the depth, line number and title of Markdown ATX headings."""
    fence = None
    for number, line in enumerate(lines, 1):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            if fence is None:
                fence = marker[1]
            elif marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = None
        if not fence:
            match = re.match(r"^ {0,3}(#{1,6})[ \t]+(.+)", line)
            if match:
                yield len(match[1]), number, match[2]


def title_ids(db, text):
    if not _current(db):
        return []
    return [i for i, in db.execute(
        "SELECT DISTINCT p.id FROM titles t JOIN passages p ON p.path=t.path "
        "AND t.line BETWEEN p.line AND p.end_line WHERE t.title=? ORDER BY p.id",
        (text.casefold(),))]


def path_ids(idx, db, text):
    """One anchor per path, then use normal BM25 ordering for body hits."""
    needle = text.casefold()
    if not needle:
        return []
    # Cache one anchor per file on this thread. A commit invalidates the
    # whole list. Immutable snapshots need the initial scan only once.
    revision = getattr(idx, "_version", None)
    cached = getattr(idx, "_path_cache", None)
    if cached is None or cached[0] != revision:
        if db is None:
            rows = idx._folder.path_rows()
        else:
            rows = db.execute("SELECT p.id,p.path FROM passages p JOIN "
                              "(SELECT path,min(line) AS line FROM passages GROUP BY path) first "
                              "USING(path,line) ORDER BY path")
        cached = (revision, [(doc, path.casefold()) for doc, path in rows])
        idx._path_cache = cached
    exact, partial = [], []
    for doc, name in cached[1]:
        if needle in name:
            if name.rsplit("/", 1)[-1] == needle:
                exact.append(doc)
            else:
                partial.append(doc)
    return exact + partial
