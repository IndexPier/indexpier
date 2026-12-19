"""Exercise the public contract and both score accumulation paths."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from indexpier import Hit, Index


class SearchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_words_scripts_and_normalization(self):
        with Index(self.root) as idx:
            idx.build(["résumé building", "서울의 밤", "東京駅", "欢迎光临", "métricas", ""])
            for q, i in (("re\u0301sume\u0301", 0), ("buildings", 0), ("서울", 1),
                         ("東京", 2), ("欢迎", 3), ("MÉTRICAS", 4)):
                hit, = idx.search(q)
                self.assertIsInstance(hit, Hit)
                self.assertEqual(hit.document_id, i)
                self.assertGreater(hit.score, 0)
            self.assertEqual(idx.search("!!!"), [])
            self.assertEqual(idx.search("absent"), [])
            self.assertEqual(idx.search("東京", limit=0), [])
        with self.assertRaises(RuntimeError):
            idx.search("서울")

    def test_sparse_union_ties_and_pair_bonus_after_broad_query(self):
        corpus = ["common"] * 4096
        corpus[0] = "red fox"
        corpus[5] = "fox red"
        corpus[7] = "red fox"
        corpus[9] = "fox"
        with Index(self.root) as idx:
            idx.build(corpus)
            self.assertTrue(idx.search("common red"))
            hits = idx.search("red fox", limit=500)
            self.assertEqual([h.document_id for h in hits], [0, 7, 5, 9])
            self.assertEqual(hits[0].score, hits[1].score)
            self.assertGreater(hits[1].score, hits[2].score)
            for q in ("fox red", "common red", "fox", "common"):
                idx.search(q)
                self.assertEqual(idx.search("red fox", limit=2), hits[:2])
            idx.delete(7)
            idx.replace(0, "fox red")
            idx.replace(5, "red fox")
            revised = idx.search("red fox")
            self.assertEqual([h.document_id for h in revised], [5, 0, 9])
            idx.open()
            self.assertEqual(idx.search("red fox"), revised)

    def test_invalid_call_keeps_data(self):
        with Index(self.root) as idx:
            idx.build(["original"])
            for bad in (-1, True, "1", 3.5):
                with self.assertRaises(ValueError):
                    idx.search("word", limit=bad)
            with self.assertRaises(TypeError):
                idx.apply({}, additions="one")
            with self.assertRaises(TypeError):
                idx.build("one")
            self.assertEqual(idx.search("original")[0].document_id, 0)
            with self.assertRaises(TypeError):
                idx.build(["replaced", None])
            idx.open()
            self.assertEqual(idx.search("original")[0].document_id, 0)

    def test_wide_id_zero_and_adjacency_promotions(self):
        with Index(self.root) as idx:
            idx.build(["x " * 256 + "y", "y", "z"])
            self.assertEqual(idx.search("x")[0].document_id, 0)
            idx.replace(0, "x z")
            idx.replace(2, "x y")
            idx.append("x y")
            idx.delete(2)
            idx.replace(1, "x y")
            for q in ("x", "x y", "x z", "y x"):
                before = idx.search(q)
                idx.open()
                self.assertEqual(idx.search(q), before)
