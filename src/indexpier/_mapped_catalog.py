"""The optional folder catalog at the end of an IPR1 file.

The directory has one offset per document slot. Zero marks a deleted ID.
A lookup reads only one record. The paths and previews are private data.
"""

from array import array
from struct import Struct

SOURCE = Struct("<QII")  # revision, file count, root byte length
OFFSET = Struct("<I")
PASSAGE = Struct("<IIII")  # first line, last line, path bytes, preview bytes


def write(stream, db, slots, live, revision):
    root, = db.execute("SELECT root FROM source").fetchone()
    files, = db.execute("SELECT count(DISTINCT path) FROM passages").fetchone()
    root = root.encode()
    stream.write(SOURCE.pack(revision, files, len(root)))
    stream.write(root)
    start = stream.tell()
    offsets = array("I", [0]) * slots
    stream.seek(start + OFFSET.size * slots)
    count = 0
    for doc, path, line, last, preview in db.execute(
            "SELECT id,path,line,end_line,preview FROM passages ORDER BY id"):
        if not 0 <= doc < slots or stream.tell() >= 1 << 32:
            raise ValueError("invalid document ID or folder catalog exceeds 4 GiB")
        offsets[doc] = stream.tell()
        name, text = path.encode(), preview.encode()
        stream.write(PASSAGE.pack(line, last, len(name), len(text)))
        stream.write(name)
        stream.write(text)
        count += 1
    if count != live:
        raise ValueError("the file catalog is incomplete")
    end = stream.tell()
    stream.seek(start)
    offsets.tofile(stream)
    stream.seek(end)


class Catalog:
    def __init__(self, snapshot):
        data = self.data = snapshot._index
        self.slots = snapshot._slots
        at = snapshot._catalog_start
        if at == len(data):
            raise ValueError("no file catalog, use 'indexpier freeze' for folder snapshots")
        if at + SOURCE.size > len(data):
            raise ValueError("invalid folder catalog")
        self.revision, self.files, size = SOURCE.unpack_from(data, at)
        at += SOURCE.size
        self.directory = at + size
        self.start = self.directory + self.slots * OFFSET.size
        if self.start > len(data) or self.files > len(snapshot):
            raise ValueError("invalid folder catalog")
        self.root = data[at:self.directory].decode()

    def paths(self):
        """Yield the relative path of each live passage without decoding previews."""
        for doc in range(self.slots):
            pos, = OFFSET.unpack_from(self.data, self.directory + doc * OFFSET.size)
            if pos:
                yield self._record(pos)[0]

    def path_rows(self):
        first = {}
        for doc in range(self.slots):
            pos, = OFFSET.unpack_from(self.data, self.directory + doc * OFFSET.size)
            if pos:
                path, line, *_ = self._record(pos)
                if path not in first or line < first[path][0]:
                    first[path] = (line, doc)
        return ((first[path][1], path) for path in sorted(first))

    def _record(self, pos):
        if pos < self.start or pos + PASSAGE.size > len(self.data):
            raise ValueError("the file catalog is incomplete")
        line, last, name, text = PASSAGE.unpack_from(self.data, pos)
        pos += PASSAGE.size
        if not 0 < line <= last or pos + name + text > len(self.data):
            raise ValueError("invalid folder record")
        path = self.data[pos:pos + name].decode()
        return path, line, last, pos + name, text

    def row(self, doc):
        if not 0 <= doc < self.slots:
            raise ValueError("invalid document ID")
        pos, = OFFSET.unpack_from(self.data, self.directory + doc * OFFSET.size)
        path, line, last, start, size = self._record(pos)
        preview = self.data[start:start + size].decode()
        return path, line, last, preview
