"""Regressions from the folder API review and follow-up workload."""

from contextlib import redirect_stdout
from hashlib import sha256
from importlib.util import find_spec
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from indexpier import _files
from indexpier._analysis import FileQuery
from indexpier._catalog_search import literal_ids
from indexpier._context import Budget, _pack, context, verified_lookup
from indexpier._files import export, lookup, reader, sync, sync_paths
from indexpier._watch import _inventory
from indexpier.cli import main


class FolderRegressions(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "src"
        self.root.mkdir()
        self.db = self.root.parent / "db"

    def write(self, name, text, *, stable=False):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        if stable:
            os.utime(file, (1600000000, 1600000000))
        return file

    def query(self, q, budget=None, **opts):
        budget = budget or Budget()
        with reader(self.db) as idx:
            raw = context(idx, self.root, q, budget, **opts)
        self.assertLessEqual(budget.count(raw), budget.limit)
        return json.loads(raw)["sources"]

    def test_short_window_loses_first_during_packing(self):
        first = self.write("0.txt", "needle " + "a"*1400)
        for i in (1, 2):
            self.write(f"{i}.txt", f"needle {i} " + "x"*1400)
        sync(self.root, self.db)
        budget = Budget()
        count = budget.count

        def change(text):
            if first.exists():
                first.unlink()
            return count(text)

        budget.count = change
        with patch("indexpier._context._pack", wraps=_pack) as pack:
            sources = self.query("needle", budget)
        self.assertEqual(pack.call_count, 2)
        self.assertEqual({s["path"] for s in sources}, {"1.txt", "2.txt"})

    def test_heading_budget_uses_survivors_before_retry(self):
        heading = "# " + "A"*150
        live = heading + "\n"*32 + "key " + "x"*880
        self.write("live.md", live)
        rows = [(3., "gone.txt", 1, ["key " + "b"*880], b""),
                (2., "live.md", 33, live.splitlines()[32:], sha256(live.encode()).digest())]
        raw, changed = _pack(self.root, FileQuery("key"), rows, 0, Budget())
        self.assertTrue(changed)
        self.assertEqual(json.loads(raw)["sources"][0]["headings"][0]["text"], "A"*150)
        self.assertLessEqual(len(raw.encode()), 2048)

    def test_nonregular_ignore_policy(self):
        outside = self.root.parent / "private"
        outside.write_text("*.txt")
        self.write("sub/one.txt", "visible")
        for name in (".gitignore", ".indexpierignore"):
            config = self.root / "sub" / name
            for make in (lambda: config.symlink_to(outside), config.mkdir):
                make()
                sync(self.root, self.db)
                self.assertIn("sub/one.txt", _inventory(self.root, self.db))
                for event in (f"sub/{name}", "sub/one.txt"):
                    self.assertEqual(sync_paths(self.root, self.db, event)["removed"], 0)
                    self.assertEqual(self.query("visible")[0]["text"], "visible")
                if config.is_symlink():
                    config.unlink()
                else:
                    config.rmdir()

    def test_plain_hyphen_and_validation(self):
        self.write("docs/test.txt", "needle")
        sync(self.root, self.db)
        with redirect_stdout(StringIO()), patch("indexpier.cli.FileQuery", side_effect=AssertionError):
            self.assertEqual(main(["search", "needle - " + "x"*260, "--db", str(self.db)]), 0)
        for option in ("path", "ext", "exclude"):
            with self.assertRaises(ValueError):
                FileQuery("a", **{option: "\ud800"})
        with self.assertRaises(ValueError):
            FileQuery("a", exclude="+++")
        self.assertEqual(self.query("needle", path="./docs"), self.query("needle path:docs"))
        self.assertTrue(self.query("needle path:./docs"))

    def test_restart_stable_one_edit_and_rename(self):
        file = self.write("a.txt", "111", stable=True)
        self.write("b.txt", "222", stable=True)
        sync(self.root, self.db)
        with patch("indexpier._files._source", wraps=_files._source) as read:
            sync(self.root, self.db)
            self.assertFalse(read.called)
            self.write("a.txt", "333", stable=True)
            self.assertEqual(sync(self.root, self.db)["updated"], 1)
            self.assertEqual(read.call_count, 1)
            self.write("temporary", "444", stable=True).replace(file)
            self.assertEqual(sync(self.root, self.db)["updated"], 1)
            self.assertEqual(read.call_count, 2)
        self.assertFalse(self.query("111"))
        self.assertEqual(self.query("444")[0]["text"], "444")

    def test_racy_identical_stat_and_forced_reconciliation(self):
        file = self.write("tick.txt", "before")
        previous = _files._signature(file.stat())
        with patch("indexpier._files.time_ns", return_value=previous[3]+1):
            sync(self.root, self.db)
        file.write_text("after!")
        with patch("indexpier._files._signature", return_value=previous):
            self.assertEqual(sync(self.root, self.db)["updated"], 1)
            file.write_text("latest")
            self.assertEqual(sync_paths(self.root, self.db, None)["updated"], 1)
        self.assertTrue(self.query("latest"))

    def test_parent_ignore_digest_and_scoped_removal(self):
        self.write("sibling/b.txt", "keep", stable=True)
        self.write("sub/nested/a.txt", "inside", stable=True)
        self.write("sub/nested/c.txt", "also", stable=True)
        sync(self.root, self.db)
        for ignore in (".gitignore", ".indexpierignore"):
            path = f"sub/{ignore}"
            self.write(path, "a.txt", stable=True)
            with patch("indexpier._files._source", wraps=_files._source) as read:
                self.assertEqual(sync_paths(self.root, self.db, path)["removed"], 1)
                self.assertEqual([c.args[1] for c in read.call_args_list], ["sub/nested/c.txt"])
            self.assertFalse(self.query("inside"))
            self.assertTrue(self.query("keep"))
            self.write(path, "z.txt", stable=True)
            self.assertEqual(sync_paths(self.root, self.db, path)["added"], 1)
            self.assertTrue(self.query("inside"))

    def test_v1_migration_and_no_fts_fallback(self):
        self.write("old.md", "# Title\nold content", stable=True)
        sync(self.root, self.db)
        with reader(self.db) as idx:
            for table in ("literal", "file_revision", "file_state", "titles"):
                idx._db.execute(f"DROP TABLE IF EXISTS {table}")
        self.assertTrue(self.query('"old cont"'))
        sync(self.root, self.db)
        with reader(self.db) as idx:
            self.assertEqual(idx._db.execute("SELECT title FROM titles").fetchone(), ("title",))
            idx._db.execute("UPDATE file_revision SET accelerated=0")
            idx._db.commit()
        self.write("old.md", "updated query")
        sync_paths(self.root, self.db, "old.md")
        self.assertTrue(self.query('"dated q"'))
        sync(self.root, self.db)
        self.assertTrue(self.query('"dated q"'))

    def test_watch_notices_unchanged_membership_rule_rewrite(self):
        self.write("sub/inner/a.txt", "ok", stable=True)
        self.write("sub/.indexpierignore", "*.bin", stable=True)
        first = _inventory(self.root, self.db)
        self.write("sub/.indexpierignore", "*.obj", stable=True)
        second = _inventory(self.root, self.db)
        self.assertNotEqual(first, second)
        self.assertEqual(first["sub/inner/a.txt"], second["sub/inner/a.txt"])

    def test_rollback_and_old_writer(self):
        self.write("a.txt", "first", stable=True)
        sync(self.root, self.db)
        with reader(self.db) as idx:
            idx._db.execute("CREATE TRIGGER reject BEFORE INSERT ON passages "
                            "BEGIN SELECT RAISE(ABORT, 'stop'); END")
        self.write("a.txt", "later", stable=True)
        with self.assertRaises(sqlite3.IntegrityError):
            sync(self.root, self.db)
        with reader(self.db) as idx:
            db = idx._db
            self.assertEqual(db.execute("SELECT digest FROM file_state").fetchone()[0],
                             sha256(b"first").digest())
            db.execute("DROP TRIGGER reject")
            db.execute("UPDATE meta SET revision=revision+1")
            self.assertIsNone(literal_ids(db, ["first"]))
        sync_paths(self.root, self.db, "a.txt")
        self.assertTrue(self.query('"ater"'))
        sync(self.root, self.db)
        self.assertTrue(self.query('"ater"'))

    def test_quoted_infix_oracle_and_updates(self):
        sample = ["xpolicy red!+ abc def", "policy! red", "abc defghi", "def\nabc",
                  "한글 東京🎉 \tBaR", "deF abc", "abcde x cdef", "bcd abc cde def"]
        for i, body in enumerate(sample):
            self.write(f"{i}.txt", body)
        sync(self.root, self.db)
        with reader(self.db) as idx:
            for literals in (["olic", "red"], ["cy r"], ["++"], ["ef"], ["BaR"],
                             ["글 東"], ["東京🎉"], ["abcdef"], ["abc", "def"], ["def\na"]):
                spec = FileQuery(" ".join(f'"{q}"' for q in literals))
                results = verified_lookup(idx, self.root, spec, 99)["hits"]
                self.assertCountEqual([h["path"] for h in results],
                                      [f"{i}.txt" for i, s in enumerate(sample)
                                       if all(q in s for q in literals)])
            narrowed = literal_ids(idx._db, ["olic", "cy r"])
            if narrowed is not None:
                self.assertEqual(narrowed, {0})
            self.write("0.txt", "newValue")
            sync_paths(self.root, self.db, "0.txt")
            self.assertFalse(self.query('"cy r"'))
            self.assertTrue(self.query('"wVal"'))
            (self.root / "0.txt").unlink()
            sync_paths(self.root, self.db, "0.txt")
            self.assertFalse(self.query('"wVal"'))

    def test_path_order_live_and_frozen(self):
        names = ["docs/DiffTable.md", "old/DiffTable.md.bak.txt", "Dialog.md"]
        for name, body in zip(names, ("first", "second", "DiffTable.md mentions DiffTable.md")):
            self.write(name, body)
        sync(self.root, self.db)
        self.assertEqual([s["path"] for s in self.query("DiffTable.md")], names)
        self.assertEqual(self.query("docs/DiffTab")[0]["path"], names[0])
        with reader(self.db) as idx:
            for fmt in ("mapped", "compact", "sqlite"):
                file = self.root.parent / fmt
                export(idx, file, format=fmt)
                with reader(self.db, snapshot=file) as snap:
                    hits = lookup(snap, "DIFFTABLE.md", 3)["hits"]
                    self.assertEqual([s["path"] for s in hits], names)

    def test_title_and_distinct_body_evidence(self):
        self.write("a.md", "Timeout policy "*4)
        self.write("b.md", "# Timeout policy" + "\n"*32 + "retry_window")
        sync(self.root, self.db)
        self.assertEqual(self.query("timeout policy")[0]["path"], "b.md")
        self.assertEqual([i["text"] for i in self.query("retry_window")],
                         ["retry_window", "# Timeout policy"])
        self.assertEqual(len(self.query('"retry_window"')), 1)
        self.write("b.md", "# New policy" + "\n"*32 + "retry_window")
        sync_paths(self.root, self.db, "b.md")
        self.assertEqual(self.query("timeout policy")[0]["path"], "a.md")

    def test_multiple_windows_and_single_candidate(self):
        for i in range(3):
            self.write(f"{i}.txt", "filler 始\n"*14 + f"needle {i}\n" + "end "*180)
        sync(self.root, self.db)
        for budget in [Budget()] + ([Budget(192)] if find_spec("tiktoken")
                                                   and os.getenv("TIKTOKEN_CACHE_DIR") else []):
            rows = self.query("needle", budget)
            self.assertEqual({r["path"] for r in rows}, {"0.txt", "1.txt", "2.txt"})
            self.assertTrue(all("needle" in r["text"] for r in rows))
        self.assertEqual(self.query("needle", path="1.txt")[0]["text"],
                         (self.root / "1.txt").read_text())

    def test_text_extensions_and_missing_parser(self):
        extensions = "csv tsv log cfg ini sql proto graphql".split()
        for ext in extensions:
            self.write("file." + ext, f"needle {ext}")
        self.write("broken.pdf", "no parser")
        with patch.dict(sys.modules, pypdf=None), self.assertWarnsRegex(RuntimeWarning, "docs"):
            self.assertEqual(sync(self.root, self.db)["skipped"], 1)
        with reader(self.db) as idx:
            self.assertEqual(len(lookup(idx, "needle", 10)["hits"]), len(extensions))

    @unittest.skipUnless(all(find_spec(m) for m in ("pypdf", "openpyxl", "docx")), "docs extra")
    def test_optional_document_locations(self):
        from docx import Document
        from openpyxl import Workbook
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        writer = PdfWriter()
        writer.add_blank_page(240, 200)
        page = writer.add_blank_page(240, 200)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 10 100 Td (StatusReport) Tj ET")
        page[NameObject("/Contents")] = stream
        writer.write(self.root / "policy.pdf")
        book = Workbook()
        book.active.title = "규정"
        book.active["B7"] = "SheetNeedle"
        book.save(self.root / "sheet.xlsx")
        doc = Document()
        doc.add_paragraph("start")
        doc.add_paragraph("ParagraphNeedle")
        doc.save(self.root / "notes.docx")
        sync(self.root, self.db)
        for term, label in (("StatusReport", "[page 2]"), ("SheetNeedle", "[규정!B7]"),
                            ("ParagraphNeedle", "[paragraph 2]")):
            self.assertIn(label + " " + term, self.query(term)[0]["text"])
