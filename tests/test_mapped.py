"""Public snapshot behavior, native file boundaries and ranking parity."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from random import Random
from struct import pack_into, unpack_from
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from indexpier import Index, Snapshot, _native

FORMATS = ("mapped", "compact")


class MappedTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = Index(self.root)
        self.addCleanup(self.live.close)

    def compare(self, queries, limits=(0, 1, 7, 65, 10**30)):
        for fmt in FORMATS:
            file = self.root / ("문서 #1 " + fmt)
            self.live.freeze(file, format=fmt)
            with Snapshot(file, cache_bytes=0) as frozen:
                self.assertEqual(frozen.format, fmt)
                self.assertEqual(len(frozen), len(self.live))
                self.assertEqual(frozen.analyzer.name, self.live.analyzer.name)
                for k in limits:
                    for q in queries:
                        self.assertEqual(frozen.search(q, k), self.live.search(q, k), (fmt, q, k))
            file.unlink()

    def test_sparse_and_dense_lists_with_edits_holes_and_wide_frequencies(self):
        self.live.build(["red fox", "x " * 256 + "red fox", "a", "", "東京駅", "서울안전"] * 110)
        self.live.apply({0: None, 3: "rare", 12: "a a", 620: "rare", 652: None},
                        additions=["fox fox", "rare rare", "", "x fox", "紅葉 red"])
        self.compare(["rare", "red fox red fox", "missing", "a", "red missing fox", "rare rare",
                      "東京", "서울", "x", "fox fox", "서울안전", "紅葉", "x fox", "rare", ""])

    def test_empty_all_removed_and_blank(self):
        for docs in ([], [""], ["red"]):
            self.live.build(docs)
            if docs == ["red"]:
                self.live.delete(0)
            self.compare(["", "red"])

    def test_uniform_lengths_and_repeated_scores(self):
        self.live.build(f"hello note{i} hello world" for i in range(350))
        self.compare(["world", "hello", "hello note349", "hello world", "hello world hello", "note9"])

    def test_analysis_method_and_non_bmp_characters(self):
        with Index(self.root, method="cjk") as idx:
            self.live = idx
            idx.build(["buildings 東京駅", "buildings 𠀀𠀁", "café", "서울역中国", "東京駅"])
            self.compare(["building", "buildings", "𠀀", "𠀀𠀁", "cafe\u0301", "서울역中国", "東京駅"])

    def test_pair_boundaries_variable_gaps_and_duplicates(self):
        rng = Random(6021)
        docs, queries = [], []
        for n in (1, 31, 32, 63, 64, 65, 127, 128, 129, 513):
            left = f"a{n}"
            for i in range(n):
                right = f"b{rng.randrange(27)}"
                docs.append(f"{left} {right} {left} {right} 東京역")
                if i % 17 == 0:
                    queries.append(f"{left} {right} {left} {right}")
        rng.shuffle(docs)
        self.live.build(docs)
        self.compare(queries + ["a32 a31", "a1", "a65 b99", "東京역", "b1 a513", "a513 b2 a513"],
                     (1, 10, 80))

    def test_word_and_document_ids_beyond_16_bits(self):
        # One term crosses both 16-bit boundaries. The last block includes
        # only a few items, some of them far apart in the original list.
        self.live.build(f"common term{i} common tail" for i in range(65539))
        self.live.apply({0: None, 22: "common term65538", 1000: "rare", 65537: "rare rare"})
        self.compare(["common term65538", "term65536 common", "common tail", "rare",
                      "term65535", "common term1", "common term65537", "tail"], (1, 10, 90))

    def test_published_snapshot_is_immutable_and_thread_local(self):
        self.live.build(["one two", "three"])
        for fmt in FORMATS:
            file = self.root / fmt
            self.live.freeze(file, format=fmt)
            self.assertEqual(file.stat().st_mode & 0o077, 0)
            with self.assertRaises(FileExistsError):
                self.live.freeze(file, format=fmt)
        self.live.replace(0, "changed")
        for fmt in FORMATS:
            with Snapshot(self.root / fmt) as view, ThreadPoolExecutor(1) as pool:
                self.assertEqual(view.search("one")[0].document_id, 0)
                self.assertFalse(view.search("changed"))
                for limit in (True, -1, 1.5):
                    with self.assertRaises(ValueError):
                        view.search("one", limit)
                with self.assertRaises(TypeError):
                    view.search(None)
                with self.assertRaises(RuntimeError):
                    pool.submit(view.search, "one").result()
                with self.assertRaises(RuntimeError):
                    pool.submit(view.close).result()
            self.assertEqual(len(view), 0)
            view.close()
            with self.assertRaises(RuntimeError):
                view.search("one")

    def test_export_failure_leaves_no_destination(self):
        self.live.build(["one two"])
        file = self.root / "output"
        link = self.root / "link"
        link.symlink_to(file)
        with self.assertRaises(ValueError):
            self.live.freeze(file, format="unknown")
        for fmt in FORMATS:
            with self.assertRaises(FileExistsError):
                self.live.freeze(link, format=fmt)
            with patch("indexpier._native.write_mapped", side_effect=OSError("full")):
                with self.assertRaises(OSError):
                    self.live.freeze(file, format=fmt)
            self.assertFalse(file.exists())
            self.assertTrue(self.live.search("one"))

    def test_reentrant_and_short_writes_are_rejected(self):
        self.live.build(["a b"])

        class File:
            def seek(self, pos):
                return pos

            def write(self, data):
                return 0

        with self.assertRaises(OSError):
            _native.write_mapped(self.live._index, File(), False, False)
        with patch.object(File, "write", lambda f, data: self.live.search("a")):
            with self.assertRaisesRegex(RuntimeError, "busy"):
                _native.write_mapped(self.live._index, File(), True, False)
        self.assertTrue(self.live.search("a"))

    def test_invalid_headers_and_directory_offsets(self):
        self.live.build(f"common t{i} common other" for i in range(240))
        path = self.root / "file"
        self.live.freeze(path, format="compact")
        original = path.read_bytes()
        for raw in (b"IPR2", b"IPR1", original[:31], original[:-1], original + b"!"):
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                Snapshot(path)
        for field, value in ((4, 128), (8, 3), (12, 1), (20, 0), (24, 0), (28, 1)):
            data = bytearray(original)
            pack_into("<I", data, field, value)
            path.write_bytes(data)
            with self.assertRaises(ValueError):
                Snapshot(path)
        slots, = unpack_from("<I", original, 8)
        entries = [pos for pos in range(32, 32 + slots * 4, 4)
                   if unpack_from("<I", original, pos)[0]]
        slot = next(pos for pos in entries
                    if original.startswith(b"wcommon", unpack_from("<I", original, pos)[0] + 32))
        term, = unpack_from("<I", original, slot)
        pairs, = unpack_from("<I", original, term + 16)
        for pos, value in ((slot, 1), (term + 8, 50000), (term + 16, 0),
                           (term + 20, 2**32 - 1), (pairs + 4, 0)):
            with self.subTest(pos=pos):
                data = bytearray(original)
                pack_into("<I", data, pos, value)
                path.write_bytes(data)
                with Snapshot(path) as view, self.assertRaises(ValueError):
                    view.search("common t0")
