from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import random
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from indexpier import Index, Snapshot
from indexpier.index import BLOCK, zstd


class IndexTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.idx = Index(self.root, "cjk")
        self.addCleanup(self.idx.close)

    def compare(self, docs, queries):
        active = [i for i, text in enumerate(docs) if text is not None]
        self.assertEqual((self.idx.n, self.idx.slots), (len(active), len(docs)))
        if not active:
            self.assertEqual(self.idx.search("한 word"), [])
            return
        with Index(self.root / "rebuilt", "cjk") as ref:
            ref.build(docs[i] for i in active)
            for question in queries:
                expected = [(active[i], s) for i, s in ref.search(question, len(active))]
                for k in (1, 7, 64, 1234):
                    self.assertEqual(self.idx.search(question, k), expected[:k], question)

    def test_empty_slots_and_stable_ids_across_blocks(self):
        self.idx.build([])
        self.assertEqual(self.idx.append(""), 0)
        self.assertEqual(self.idx.append("anchor"), 1)
        self.idx.delete(0)
        self.assertEqual(self.idx.apply({}, additions=["anchor"] * (BLOCK+2)), range(2, BLOCK+4))
        self.idx.apply({1: None, BLOCK-1: "x", BLOCK: "y"}, additions=["z"])
        self.idx.open()
        self.assertEqual(self.idx.search("x")[0][0], BLOCK-1)
        self.assertEqual(self.idx.search("y")[0][0], BLOCK)
        self.assertEqual(self.idx.search("z")[0][0], BLOCK+4)
        self.assertEqual([i for i, _ in self.idx.search("anchor", 3)], [2, 3, 4])
        self.assertEqual(self.idx.search("anchor", 0), [])
        with self.assertRaises(KeyError):
            self.idx.replace(0, "recycled")
        with self.assertRaises(KeyError):
            self.idx.delete(-1)
        with self.assertRaises(TypeError):
            self.idx.replace(2, None)
        self.assertEqual(self.idx.n, BLOCK+3)

    def test_uri_metacharacters_are_part_of_the_filename(self):
        root = self.root / "서울 %2F #1 ?mode=ro&immutable=1"
        file = root / "résumé %00 ?mode=rw #1.sqlite"
        with Index(root) as idx:
            idx.build(["東京 cache", "test"])
            idx.open()
            idx.replace(0, "서울 cache")
            expected = idx.search("cache")
            idx.freeze(file)
        self.assertEqual(set(root.iterdir()), {root / "live.sqlite", file})
        with Snapshot(file) as reader:
            self.assertEqual(reader.search("cache"), expected)
            with self.assertRaises(sqlite3.OperationalError):
                reader._db.execute("DELETE FROM terms")

    def test_short_word_keys_match_incremental_analysis(self):
        # Exercise both sides of the short-word cutoff, final partial words,
        # overlapping prefixes, multi-byte text and direct-mapped cache collisions.
        values = ["a" * n for n in range(1, 12)] + ["é", "ééé", "𐐨", "abé"]
        docs = [f"{w} {w} x" for w in values] + [" ".join(values)]
        docs += [f"a{n} a{n+1} text" for n in range(1050)]
        self.idx.build(docs)
        with Index(self.root / "by-row", "cjk") as changed:
            changed.build([""] * len(docs))
            changed.apply(dict(enumerate(docs)))
            for q in values + docs:
                self.assertEqual(self.idx.search(q), changed.search(q), q)

    def test_neighbor_doc_width_and_uniform_edits(self):
        # Same right-hand term, then a different one, then an ID above 16 bits.
        self.idx.build(["red fox red fox", "red fox"] + [""] * (65535 - 2))
        self.idx.replace(1, "red bird")
        self.assertEqual(self.idx.append("red fox"), 65535)
        self.assertEqual(self.idx.append("red fox"), 65536)
        self.assertEqual(self.idx.append("fox red"), 65537)
        hits = dict(self.idx.search("red fox"))
        self.assertEqual(hits[65535], hits[65536])
        self.assertGreater(hits[65536], hits[65537])
        self.idx.delete(65535)
        self.idx.replace(65536, "red bird")
        self.idx.compact(vacuum=False)
        self.assertNotIn(65535, dict(self.idx.search("red")))
        scores = dict(self.idx.search("red bird"))
        self.assertEqual(scores[1], scores[65536])
        for q in ("red fox", "fox red", "red bird"):
            before = self.idx.search(q)
            self.idx.open()
            self.assertEqual(before, self.idx.search(q))

    def test_wide_neighbor_ordinal_and_snapshot(self):
        self.idx.build(["red fox", "red bird", " ".join(f"id{i}" for i in range(65536))])
        self.idx.apply({}, additions=["red cat", "cat red"])
        scores = dict(self.idx.search("red cat"))
        self.assertGreater(scores[3], scores[4])
        self.idx.open()
        self.assertEqual(dict(self.idx.search("red cat")), scores)
        target = self.root / "wide.sqlite"
        self.idx.freeze(target)
        with Snapshot(target) as snapshot:
            for q in ("red fox", "red bird", "red cat", "id65534 id65535"):
                self.assertEqual(snapshot.search(q), self.idx.search(q))

    def test_consecutive_neighbors_survive_gaps_edits_and_export(self):
        docs = ["fox red"] + ["red fox"] * (2 * BLOCK)
        self.idx.build(docs)
        self.idx.append("red fox")
        docs.append("red fox")
        target = self.root / "run.sqlite"
        self.idx.freeze(target)
        with Snapshot(target) as frozen:
            hits = frozen.search("red fox", len(docs))
            self.assertEqual(hits, self.idx.search("red fox", len(docs)))
            self.assertEqual([i for i, _ in hits], [*range(1, len(docs)), 0])
        for i, text in ((BLOCK, "fox red"), (0, "red fox"), (2, "red bird")):
            self.idx.replace(i, text)
            docs[i] = text
            self.compare(docs, ["red fox", "fox red", "red bird"])
        self.idx.open()
        self.compare(docs, ["red fox", "fox red", "red bird"])

    def test_order_frequency_length_and_collection_changes(self):
        docs = ["red fox red fox", "red", "red", "red fox", "a b", "a 中 b",
                "only here", "漢字서울", "some other words", ""]
        queries = ["red", "fox red fox red", "red missing fox", "a b a b", "only here",
                   "漢字", "字서", "서울", "x y", "", "red fox " * 3]
        self.idx.build(docs)
        self.compare(docs, queries)
        for i, new in [(0, "fox red fox red"), (0, "fox fox red red"), (6, "only here " * 305),
                       (9, "red"), (4, "x y"), (7, None), (6, "a 中 b"), (8, "red red red")]:
            docs[i] = new
            self.idx.apply({i: new})
            self.compare(docs, queries)
        self.idx.open()
        self.compare(docs, queries)

    def test_random_batches_match_full_rebuild(self):
        rng = random.Random(20261219)
        parts = ["동해", "東京", "京항구", "나한字", "test", "Á", "A", "tea", "B", "A",
                 "𠀂", "空abc", "해", "2026", "A!!!B", "e\u0301", "검색엔진"]

        def passage():
            return " ".join(rng.choices(parts, k=rng.randrange(0, 14)))

        docs = [passage() for _ in range(2*BLOCK+1)]
        self.idx.build(docs)
        for t in range(12):
            change = {i: passage() if rng.random() > .25 else None
                      for i in rng.sample([i for i,d in enumerate(docs) if d is not None], 6)}
            more = [passage() for _ in range(2)]
            self.idx.apply(change, additions=more)
            for i, text in change.items():
                docs[i] = text
            docs.extend(more)
            if t % 3 == 0:
                self.idx.open()
            self.compare(docs, parts + [passage() for _ in range(8)])

    def test_deleted_slots_survive_reopen_and_new_ids(self):
        self.idx.build(["old"] * (BLOCK+1))
        self.idx.apply(dict.fromkeys(range(BLOCK+1)))
        self.idx.open()
        self.assertEqual(self.idx.search("old"), [])
        self.assertEqual(self.idx.n, 0)
        self.assertEqual(self.idx.append("new"), BLOCK+1)
        self.assertEqual(self.idx.search("new")[0][0], BLOCK+1)
        self.assertEqual(self.idx.search("old"), [])

    def test_promote_existing_list_and_insert_in_middle(self):
        docs = ["red", "none", "red " * 255, "none", "red red"] + [""]*200
        queries = ["red", "red red", "red red red", "none red"]
        self.idx.build(docs)
        self.compare(docs, queries)
        for i, text in [(2, "red " * 256), (1, "red"), (2, "blue"), (3, "red " * 501), (0, None)]:
            docs[i] = text
            self.idx.apply({i: text})
            self.compare(docs, queries)
        self.idx.open()
        self.compare(docs, queries)

    def test_ids_beyond_16_bits(self):
        self.idx.build([""] * 65535 + ["m", "m"])
        self.assertEqual([i for i, _ in self.idx.search("m")], [65535, 65536])
        self.idx.delete(65535)
        self.idx.open()
        self.assertEqual(self.idx.search("m")[0][0], 65536)

    def test_repeated_pair_is_a_set_across_edits(self):
        docs = ["a b a b a b", "b a", "a b", "b", "a", "lone", ""] + ["other"]*40
        self.idx.build(docs)
        queries = ["a b", "b a", "a a", "a b a b", "b b", "a 서울 b", "lone"]
        for text in ["a b", "a 서울 b", "b a b a", "a a b b", "b b b a", "lone", "a b"]:
            docs[0] = text
            self.idx.replace(0, text)
            self.compare(docs, queries)
        self.idx.open()
        self.compare(docs, queries)

    @unittest.skipIf(zstd is None, "compression.zstd unavailable")
    def test_zstd_checksum_reopen_and_codec_change(self):
        self.idx.build(["hello", "검색어"] * BLOCK, codec="zstd")
        self.idx.replace(1, "fresh value")
        self.idx.open()
        self.assertEqual(self.idx.codec, "zstd")
        self.assertEqual(self.idx.search("fresh")[0][0], 1)
        self.idx.close()
        with closing(sqlite3.connect(self.idx.path)) as db:
            payload, = db.execute("SELECT payload FROM blocks WHERE id=0").fetchone()
            damaged = payload[:-1] + bytes([payload[-1] ^ 1])
            db.execute("UPDATE blocks SET payload=? WHERE id=0", (damaged,))
            db.commit()
        with self.assertRaises(ValueError):
            self.idx.open()
        self.idx.build(["rebuilt"])
        self.idx.open()
        self.assertEqual(self.idx.codec, "zlib")
        self.assertTrue(self.idx.search("rebuilt"))

    def test_handles_are_thread_local(self):
        self.idx.build(["first"])
        with ThreadPoolExecutor(max_workers=1) as pool:
            for action, args in [(self.idx.search, ("second",)), (self.idx.append, ("second",)),
                                 (self.idx.compact, ()), (self.idx.vacuum, ())]:
                with self.assertRaisesRegex(RuntimeError, "per thread"):
                    pool.submit(action, *args).result()
        self.assertFalse(self.idx.search("second"))
        self.assertTrue(self.idx.search("first"))

    def test_multiple_handles_detect_stale_writes(self):
        self.idx.build(["old value"])
        with closing(Index(self.root, "cjk")) as other:
            other.open()
            self.idx.replace(0, "new value")
            self.assertTrue(other.search("old"))
            with self.assertRaisesRegex(RuntimeError, "changed"):
                other.append("conflict")
            other.open()
            self.assertEqual(other.search("old"), [])
            self.assertTrue(other.search("new"))
            self.assertEqual(other.slots, 1)
            other.replace(0, "NEW value!")  # Same analyzed runs, no revision bump.
            self.idx.append("second")
        self.idx.open()
        self.assertTrue(self.idx.search("second"))

    def test_batch_error_and_failed_write_roll_back(self):
        self.idx.build(["original"]*(BLOCK+1))
        self.idx.delete(BLOCK)
        with self.assertRaises(KeyError):
            self.idx.apply({0: "partial", BLOCK: "bad"})
        self.assertFalse(self.idx.search("partial"))
        native = self.idx._native.change

        def fail_after_mutation(*args):
            native(*args)
            raise RuntimeError("injected")

        with patch.object(self.idx._native, "change", fail_after_mutation):
            with self.assertRaisesRegex(RuntimeError, "injected"):
                self.idx.apply({0: "partial"}, additions=["notcommitted"])
        with self.assertRaises(RuntimeError):
            self.idx.search("partial")
        self.idx.open()
        self.assertEqual(self.idx.n, BLOCK)
        self.assertEqual(self.idx.search("partial notcommitted"), [])
        self.assertEqual(self.idx.search("original")[0][0], 0)
        with self.assertRaises(TypeError):
            self.idx.build(["temporary"] * BLOCK + [None])
        self.idx.open()
        self.assertEqual(self.idx.search("temporary"), [])
        self.assertTrue(self.idx.search("original"))

    def test_corrupt_or_missing_block_fails_closed(self):
        for sql in ("DELETE FROM blocks WHERE id=1",
                    "UPDATE blocks SET payload=0 WHERE id=0",
                    "UPDATE blocks SET payload=x'426164' WHERE id=0",
                    "UPDATE meta SET analyzer='other'", "UPDATE meta SET slots='wrong'",
                    "UPDATE meta SET codec='wrong'", "UPDATE blocks SET payload='wrong' WHERE id=0"):
            with TemporaryDirectory() as tmp, closing(Index(tmp, "cjk")) as idx:
                idx.build(["hello"] * (BLOCK+1))
                idx.close()
                with closing(sqlite3.connect(idx.path)) as db:
                    db.execute(sql)
                    db.commit()
                with self.assertRaises(ValueError):
                    idx.open()
                with self.assertRaises(RuntimeError):
                    idx.search("hello")

    def test_v1_batch_multilingual_and_wide_rows(self):
        import zlib
        # Handwritten legacy DB, independent of the current writer.
        rows = ["wred wfox wred wfox", "", "\0", "한글 東京 𠀂中 wcafé",
                " ".join(["wred"] * 301), "wred 한 wfox"]
        docs = ["red fox red fox", "", None, "한글 東京 𠀂中 café", "red " * 301, "red 한 fox"]
        with closing(sqlite3.connect(self.idx.path)) as db:
            db.execute("CREATE TABLE meta(id INTEGER PRIMARY KEY,format,analyzer,codec,revision,slots)")
            db.execute("INSERT INTO meta VALUES(1,'indexpier-runs-1-32','cjk','zlib',1,6)")
            db.execute("CREATE TABLE blocks(id INTEGER PRIMARY KEY,payload BLOB NOT NULL)")
            db.execute("INSERT INTO blocks VALUES(0,?)", (zlib.compress("\n".join(rows).encode()),))
            db.commit()
        with patch("indexpier.index._features", side_effect=AssertionError("per-row decoding")):
            self.idx.open()
        queries = ["red fox", "red", "東京", "𠀂中", "한글", "café"]
        self.compare(docs, queries)
        docs[4] = "fox"
        self.idx.replace(4, docs[4])
        self.idx.open()
        self.compare(docs, queries)

    def test_batch_rejects_invalid_bytes_and_counts(self):
        native = self.idx._native
        for raw, count in [(b"\xff", 1), (b"w\xe2\x80", 1), (b"wfoo\n", 1),
                           (b"", 2), (b"", 0), (b"\n" * 32, 33)]:
            obj = native.create()
            with self.assertRaises(ValueError):
                native.load_block(obj, raw, count)
            with self.assertRaises(RuntimeError):
                native.finish(obj)

    def test_large_pair_lists(self):
        docs = [f"red x{i % 600} red x{i % 600}" for i in range(2200)]
        self.idx.build(docs)
        self.idx.open()
        self.idx.delete(11)
        docs[11] = None
        self.compare(docs, ["red x11", "red x512", "x19 red x19"])

    def test_compact_random_batches(self):
        docs = [f"red fox {i} 東京 한글 𠀂" if i % 9 else "" for i in range(320)]
        queries = ["red fox", "東京", "한글", "𠀂", "red", "19", "135", "309"]
        for pct in (50, 80):
            removed = random.Random(20261219).sample(range(len(docs)), len(docs)*pct//100)
            keep = sorted(set(range(len(docs))) - set(removed))
            compacted = [docs[i] for i in keep]
            for stable in (True, False):
                self.idx.build(docs, codec="zstd" if zstd else "zlib")
                self.idx.apply(dict.fromkeys(removed))
                self.assertEqual(self.idx.compact(preserve_ids=stable), None if stable else keep)
                expected = ([None if i in removed else docs[i] for i in range(len(docs))]
                            if stable else compacted)
                self.compare(expected, queries)
                self.idx.open()
                self.compare(expected, queries)
                self.assertEqual(self.idx.append("new"), len(expected))

    def test_compact_default_keeps_slots_and_v1_blobs(self):
        from indexpier.index import REMOVED, _pack
        for codec in (["zlib", "zstd"] if zstd else ["zlib"]):
            with self.subTest(codec=codec):
                size = BLOCK*4+1
                self.idx.build(["old"]*size, codec=codec)
                self.idx.apply(dict.fromkeys([*range(BLOCK, 2*BLOCK), *range(2*BLOCK+2, size)]))
                self.assertIsNone(self.idx.compact())
                self.idx.open()
                self.assertEqual((self.idx.n, self.idx.slots), (BLOCK+2, size))
                db = self.idx._db
                self.assertEqual(db.execute("SELECT format FROM meta").fetchone(),
                                 ("indexpier-runs-1-32",))
                self.assertEqual(db.execute("SELECT DISTINCT typeof(payload) FROM blocks").fetchall(),
                                 [("blob",)])
                blocks = dict(db.execute("SELECT id,payload FROM blocks"))
                for i in (1, 3):
                    self.assertEqual(blocks[i], _pack([REMOVED]*BLOCK, codec))
                self.assertEqual(blocks[4], _pack([REMOVED], codec))
                self.assertEqual(self.idx.append("next"), size)
                self.idx.apply(dict.fromkeys([*range(BLOCK), 2*BLOCK, 2*BLOCK+1, size]))
                self.idx.compact()
                self.idx.open()
                self.assertEqual((self.idx.n, self.idx.slots), (0, size+1))
                self.assertEqual(self.idx.append("first"), size+1)

    def test_compact_rejects_non_bool_and_closed_or_busy_handle(self):
        for action in (self.idx.compact, self.idx.vacuum):
            with self.assertRaisesRegex(RuntimeError, "open"):
                action()
        self.idx.build(["a", "b"])
        for key in ("preserve_ids", "trim_tail", "vacuum"):
            for value in (1, 0, None, "false"):
                with self.assertRaisesRegex(TypeError, key):
                    self.idx.compact(**{key: value})
        db = self.idx._db
        db.execute("BEGIN")
        for action in (self.idx.compact, self.idx.vacuum):
            with self.assertRaisesRegex(RuntimeError, "transaction"):
                action()
            self.assertTrue(db.in_transaction)
        db.rollback()
        self.assertTrue(self.idx.search("a"))

    def test_compact_deferred_vacuum(self):
        texts = [f"term{i}" for i in range(1024)]
        self.idx.build(texts)
        self.idx.apply(dict.fromkeys(range(1, len(texts)-1)))
        with patch.object(self.idx, "vacuum", side_effect=KeyboardInterrupt):
            keep = self.idx.compact(preserve_ids=False, trim_tail=True, vacuum=False)
            self.idx.vacuum.assert_not_called()
        self.assertEqual(keep, [0, 1023])
        texts = [texts[i] for i in keep]
        self.assertEqual(self.idx.search(texts[1])[0][0], 1)
        before = self.idx.index_bytes
        revision = self.idx._version
        self.idx._db.set_authorizer(lambda action, *_: sqlite3.SQLITE_DENY
                                    if action == sqlite3.SQLITE_ATTACH else sqlite3.SQLITE_OK)
        with self.assertRaises(sqlite3.Error):
            self.idx.vacuum()
        self.assertEqual(self.idx.search(texts[1])[0][0], 1)
        self.idx.open()  # A fresh connection clears the test authorizer on Python 3.10 too.
        self.idx.vacuum()
        self.assertLess(self.idx.index_bytes, before)
        self.idx.open()
        self.assertEqual((self.idx.slots, self.idx._version), (2, revision))
        self.assertEqual(self.idx.search(texts[1])[0][0], 1)

    def test_noncanonical_spaces_match_across_load_and_mutation(self):
        from indexpier.index import _pack
        rows = [b"wfoo\twbar", b"wfoo\rwbar", b"  wfoo   wbar ",
                "서울\t東京".encode(), "wfoo\u00a0wbar".encode(), b"   "]
        self.idx.build(["old"]*len(rows))
        self.idx._db.execute("UPDATE blocks SET payload=?", (_pack(rows, "zlib"),))
        self.idx.open()
        self.assertEqual([i for i, _ in self.idx.search("foo")], [2])
        self.idx.apply({0: None, 1: "new", 2: None, 3: "한글", 4: None, 5: "space"})
        self.idx.open()
        self.assertEqual(self.idx.search("foo"), [])
        for i, term in [(1, "new"), (3, "한글"), (5, "space")]:
            self.assertEqual(self.idx.search(term)[0][0], i)

    def test_compact_empty_blocks_trim_and_reuse(self):
        self.idx.build(["old"]*(4*BLOCK+1))
        self.idx.apply(dict.fromkeys([*range(BLOCK, 2*BLOCK), *range(2*BLOCK+2, 4*BLOCK+1)]))
        self.assertIsNone(self.idx.compact(trim_tail=True))
        self.assertEqual(self.idx.slots, 2*BLOCK+2)
        self.assertEqual(self.idx._db.execute("PRAGMA freelist_count").fetchone(), (0,))
        self.idx.open()
        with self.assertRaises(KeyError):
            self.idx.replace(BLOCK, "ghost")
        self.assertEqual(self.idx.append("new"), 2*BLOCK+2)
        self.assertEqual(self.idx.compact(preserve_ids=False), [*range(BLOCK), *range(2*BLOCK, 2*BLOCK+3)])
        self.assertEqual(self.idx.search("new")[0][0], BLOCK+2)
        self.idx.apply(dict.fromkeys(range(self.idx.slots)))
        self.idx.compact(trim_tail=True)
        self.idx.open()
        self.assertEqual((self.idx.n, self.idx.slots), (0, 0))
        self.assertEqual(self.idx.compact(preserve_ids=False), [])

    def test_compact_staging_failure_preserves_handle(self):
        self.idx.build(["old", "kept"])
        self.idx.delete(0)
        with patch("indexpier.index._pack", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.idx.compact(preserve_ids=False)
        self.assertFalse(self.idx._db.in_transaction)
        self.assertEqual(self.idx.search("kept")[0][0], 1)
        self.assertEqual(self.idx.compact(preserve_ids=False), [1])

    def test_compact_interruption_and_stale_writer(self):
        self.idx.build(["one", "two", "three"])
        self.idx.delete(0)
        revision = self.idx._version
        for stable in (False, True):
            with patch.object(self.idx._native, "trim", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    self.idx.compact(preserve_ids=stable)
            with self.assertRaises(RuntimeError):
                self.idx.search("two")
            self.idx.open()
            self.assertEqual((self.idx._version, self.idx.slots), (revision, 3))
            self.assertEqual(self.idx.search("two")[0][0], 1)
        with closing(Index(self.root, "cjk")) as other:
            other.open()
            self.idx.compact()
            with self.assertRaisesRegex(RuntimeError, "changed"):
                other.compact(preserve_ids=False)
            self.assertEqual(other.search("two")[0][0], 1)
            self.assertFalse(other._db.in_transaction)
            self.assertEqual(self.idx.append("four"), 3)

    def test_compact_vacuum_failure_after_commit(self):
        self.idx.build(["one", "two"])
        self.idx.delete(0)
        # VACUUM attaches a temporary database. Refuse just that operation.
        self.idx._db.set_authorizer(lambda action, *_: sqlite3.SQLITE_DENY
                                    if action == sqlite3.SQLITE_ATTACH else sqlite3.SQLITE_OK)
        with self.assertWarnsRegex(RuntimeWarning, "committed"):
            self.assertEqual(self.idx.compact(preserve_ids=False), [1])
        self.idx.open()
        self.assertEqual(self.idx.search("two")[0][0], 0)

    def test_edit_and_append_across_partial_block(self):
        self.idx.build(["old"] * (BLOCK-1))
        # Reject a delete-and-reinsert of the existing block, but allow new IDs.
        self.idx._db.execute("""
            CREATE TEMP TRIGGER reject_reinsert BEFORE INSERT ON blocks
            WHEN EXISTS (SELECT 1 FROM blocks WHERE id = NEW.id)
            BEGIN SELECT RAISE(ABORT, 'reinserted block'); END
        """)
        added = self.idx.apply({0: "replace", 1: None}, additions=["tail", "next"])
        self.assertEqual(added, range(BLOCK-1, BLOCK+1))
        self.idx.open()
        self.assertEqual((self.idx.n, self.idx.slots), (BLOCK, BLOCK+1))
        for query, doc in (("replace", 0), ("tail", BLOCK-1), ("next", BLOCK)):
            self.assertEqual([i for i, _ in self.idx.search(query)], [doc])
        self.assertEqual([i for i, _ in self.idx.search("old", BLOCK)], list(range(2, BLOCK-1)))

    def test_only_changed_blocks_are_modified(self):
        docs = ["some text"]*(BLOCK*3)
        self.idx.build(docs)
        def snapshot():
            with closing(sqlite3.connect(self.idx.path)) as db:
                return dict(db.execute("SELECT id,payload FROM blocks"))
        before = snapshot()
        self.idx.replace(BLOCK+1, "new text")
        after = snapshot()
        self.assertEqual([i for i in before if before[i] != after[i]], [1])


if __name__ == "__main__":
    unittest.main()
