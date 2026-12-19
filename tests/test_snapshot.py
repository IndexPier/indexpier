"""Verify read-only rankings, the term budget and invalid disk records."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from struct import pack
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from indexpier import Index, Snapshot, _native


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.file = self.root / "서울 #1 ?.sqlite"
        self.live = Index(self.root)
        self.addCleanup(self.live.close)

    def test_matches_after_edits_with_and_without_cache(self):
        texts = ["x " * 258 + "red fox", "red fox", "fox red", "x", "", "中文", "東京駅"] * 40
        self.live.build(texts)
        self.live.apply({1: "fox red", 2: None, 3: "서울"}, additions=["building café", "red"])
        self.live.freeze(self.file)
        for budget in (0, 300, 1 << 20):
            with self.subTest(budget=budget), Snapshot(self.file, cache_bytes=budget) as frozen:
                self.assertEqual(len(frozen), len(self.live))
                for q in ["red fox", "fox red", "cafe\u0301", "東京", "서울", "中文", "x x", "missing", ""]:
                    for k in (0, 1, 10, 180):
                        self.assertEqual(frozen.search(q, k), self.live.search(q, k))
            with self.assertRaises(RuntimeError):
                frozen.search("x")

    def test_terms_with_many_distinct_and_repeated_neighbors(self):
        # Cross multiple block boundaries and keep one very large pair together.
        self.live.build(f"common term{i} common other" for i in range(8300))
        self.live.freeze(self.file)
        with Snapshot(self.file) as snapshot:
            for n in (0, 255, 256, 257, 8191, 8299):
                for q in (f"common term{n}", f"term{n} common", "common other", "common common"):
                    self.assertEqual(snapshot.search(q), self.live.search(q))

    def test_snapshot_does_not_track_new_commits(self):
        self.live.build(["before"])
        self.live.freeze(self.file)
        self.live.replace(0, "after")
        second = self.root / "after"
        self.live.freeze(second)
        self.live.close()
        with Snapshot(self.file) as old, Snapshot(second) as new:
            self.assertEqual(old.search("before")[0].document_id, 0)
            self.assertFalse(old.search("after"))
            self.assertEqual(new.search("after")[0].document_id, 0)
            self.assertFalse(new.search("before"))
            with self.assertRaises(sqlite3.OperationalError):
                old._db.execute("DELETE FROM terms")

    def test_empty_and_deleted_indices(self):
        for i, docs in enumerate(([], [""], ["word"])):
            self.live.build(docs)
            if i == 2:
                self.live.delete(0)
            file = self.root / str(i)
            self.live.freeze(file)
            with Snapshot(file) as snapshot:
                self.assertEqual(len(snapshot), len(self.live))
                self.assertFalse(snapshot.search("word"))

    def test_uses_analyzer_in_snapshot(self):
        with Index(self.root, method="cjk") as index:
            index.build(["buildings", "東京駅"])
            index.freeze(self.file)
            with Snapshot(self.file) as snapshot:
                self.assertFalse(snapshot.search("building"))
                self.assertEqual(snapshot.search("buildings"), index.search("buildings"))
                self.assertEqual(snapshot.search("東京"), index.search("東京"))

    def test_atomic_publication_and_no_overwrite(self):
        self.live.build(["one two", "three"])
        with patch("indexpier._snapshot._pack", side_effect=OSError("out of space")):
            with self.assertRaises(OSError):
                self.live.freeze(self.file)
        self.assertFalse(self.file.exists())
        self.assertEqual(self.live.search("one")[0].document_id, 0)
        self.file.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            self.live.freeze(self.file)
        self.assertEqual(self.file.read_bytes(), b"keep")
        link = self.root / "link"
        link.symlink_to(self.root / "missing")
        with self.assertRaises(FileExistsError):
            self.live.freeze(link)
        self.assertFalse(link.exists())

    def test_reentrant_callback_cannot_invalidate_term_pointers(self):
        self.live.build(["one two"])
        def put(*args):
            self.live.search("one")

        with self.assertRaisesRegex(RuntimeError, "busy"):
            _native.snapshot(self.live._index, put, put)
        self.assertTrue(self.live.search("one"))

    def test_reject_invalid_records_before_accessing_scores(self):
        self.live.build(["x y", "x z"])
        self.live.freeze(self.file)
        for column, data in (("ordinal", 2**32),
                             ("rows", b"\x00" + pack("<I", 0x0201)),
                             ("rows", b"\x00" + pack("<II", 1, 0)),
                             ("rows", b"\x00" + pack("<I", 0)),
                             ("wide", b"\x00\xff"),
                             ("rows", b"\x01bad"),
                             ("pairs", b"\x00" + pack("<Q", 123456))):
            with self.subTest(column=column), closing(sqlite3.connect(self.file)) as db:
                db.execute(f"UPDATE terms SET {column}=? WHERE name=?", (data, b"wx"))
                db.commit()
                with Snapshot(self.file) as reader, self.assertRaises((ValueError, OverflowError)):
                    reader.search("x y")
            self.file.unlink()
            self.live.freeze(self.file)
        with closing(sqlite3.connect(self.file)) as db:
            db.execute("UPDATE meta SET live=100")
            db.commit()
        with self.assertRaises(ValueError):
            Snapshot(self.file)

    def test_argument_and_thread_checks(self):
        for size in (True, -1, 1.0):
            with self.assertRaises(ValueError):
                Snapshot(self.file, cache_bytes=size)
        with self.assertRaises(sqlite3.OperationalError):
            Snapshot(self.file)
        self.assertFalse(self.file.exists())
        self.live.build(["a"])
        self.live.freeze(self.file)
        with Snapshot(self.file) as snapshot, ThreadPoolExecutor(1) as pool:
            with self.assertRaises(RuntimeError):
                pool.submit(snapshot.search, "a").result()
            with self.assertRaises(ValueError):
                snapshot.search("a", -1)
            self.assertEqual(snapshot.search("a"), self.live.search("a"))
