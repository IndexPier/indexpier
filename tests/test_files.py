from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from indexpier import Index, _native
from indexpier._files import MAX_BYTES, export, lookup, reader, status, sync
from indexpier.cli import main


class FolderTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.folder = self.root / "my notes"
        self.folder.mkdir()
        self.db = self.folder / "search db"

    def run_cli(self, *args):
        return self.invoke(*args, "--db", str(self.db))

    def invoke(self, *args):
        output = StringIO()
        with redirect_stdout(output):
            code = main([*args, "--json"])
        self.assertEqual(code, 0)
        return [json.loads(s) for s in output.getvalue().splitlines()]

    def test_cli_version_needs_no_subcommand(self):
        from importlib.metadata import version

        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as exit_info:
            main(["--version"])
        self.assertEqual(exit_info.exception.code, 0)
        self.assertTrue(output.getvalue().endswith(f" {version('indexpier')}\n"))

    def test_frozen_file_search_survives_edits_and_source_removal(self):
        f = self.folder / "notes.txt"
        f.write_text("old")
        self.run_cli("index", str(self.folder))
        f.write_text("redis recovery\n" + "\n"*31 + "서울 복구")
        self.run_cli("index", str(self.folder))
        queries = "서울\nredis\nmissing\n"
        with patch("sys.stdin", StringIO(queries)):
            expected = self.run_cli("search", "--stdin")
        snap = self.root / "read only #1.sqlite"
        saved = self.run_cli("freeze", str(snap))[0]
        self.assertEqual((saved["revision"], saved["passages"], saved["bytes"]),
                         (2, 2, snap.stat().st_size))
        self.assertEqual(snap.stat().st_mode & 0o077, 0)
        f.write_text("other")
        self.run_cli("index", str(self.folder))
        self.assertFalse(self.run_cli("search", "서울")[0]["hits"])
        self.folder.rename(self.root / "offline")
        with patch("sys.stdin", StringIO(queries)):
            self.assertEqual(self.invoke("search", "--stdin", "--snapshot", str(snap)), expected)
        self.assertEqual(self.invoke("search", "서울", "--snapshot", str(snap))[0], expected[0])
        info = self.invoke("status", "--snapshot", str(snap))[0]
        self.assertEqual((info["files"], info["passages"], info["revision"], info["readonly"]),
                         (1, 2, 2, True))
        self.assertFalse(self.folder.exists())

    def test_mapped_folders_keep_the_catalog_and_deleted_ids(self):
        note = self.folder / "a.txt"
        note.write_text("discard")
        (self.folder / "東京 #2.txt").write_text("東京駅\n" + "\n"*31 + "서울 복구")
        self.run_cli("index", str(self.folder))
        note.unlink()
        (self.folder / "retry.md").write_text("retry the task")
        self.run_cli("index", str(self.folder))
        queries = "retry the\n서울\n東京\ndiscard\nmissing\n"
        with patch("sys.stdin", StringIO(queries)):
            expected = self.run_cli("search", "--stdin")
        for fmt in ("mapped", "compact"):
            file = self.root / fmt
            saved = self.run_cli("freeze", str(file), "--format", fmt)[0]
            self.assertEqual(saved["format"], fmt)
            self.assertEqual(saved["bytes"], file.stat().st_size)
        self.folder.rename(self.root / "offline")
        for fmt in ("mapped", "compact"):
            file = self.root / fmt
            with patch("sys.stdin", StringIO(queries)):
                actual = self.invoke("search", "--stdin", "--snapshot", str(file))
            self.assertEqual(expected, actual)
            info = self.invoke("status", "--snapshot", str(file))[0]
            self.assertEqual((info["files"], info["passages"], info["revision"], info["format"]),
                             (2, 3, 2, fmt))
            self.assertTrue(info["readonly"])

    def test_empty_mapped_folder_and_missing_or_broken_catalog(self):
        from struct import pack_into, unpack_from

        sync(self.folder, self.db)
        file = self.root / "empty"
        self.run_cli("freeze", str(file), "--format", "compact")
        with reader(self.db, snapshot=file) as view:
            self.assertEqual(status(view)["files"], 0)
            self.assertEqual(lookup(view, "anything", 1)["hits"], [])
        with Index(self.db) as idx:
            idx.build(["hello"])
            plain = self.root / "plain"
            idx.freeze(plain, format="mapped")
        with self.assertRaisesRegex(ValueError, "no file catalog"), reader(self.db, snapshot=plain):
            pass
        data = bytearray(file.read_bytes())
        start, = unpack_from("<I", data, 24)
        pack_into("<I", data, start + 12, 2**32 - 1)
        file.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "invalid folder catalog"), reader(self.db, snapshot=file):
            pass

    def test_freeze_cannot_publish_a_stale_or_incomplete_catalog(self):
        note = self.folder / "file.txt"
        note.write_text("initial")
        sync(self.folder, self.db)
        snap = self.root / "file.sqlite"
        with reader(self.db) as stale:
            note.write_text("updated")
            sync(self.folder, self.db)
            for fmt in ("sqlite", "mapped", "compact"):
                with self.assertRaisesRegex(RuntimeError, "changed"):
                    export(stale, snap, format=fmt)
        self.assertFalse(snap.exists())
        with reader(self.db) as idx:
            idx._db.execute("DELETE FROM passages")
            for fmt in ("sqlite", "mapped", "compact"):
                with self.assertRaisesRegex(ValueError, "incomplete"):
                    export(idx, snap, format=fmt)
        self.assertFalse(snap.exists())

    def test_freeze_empty_folder_and_bad_inputs(self):
        snap = self.root / "empty.sqlite"
        sync(self.folder, self.db)
        self.run_cli("freeze", str(snap))
        self.assertEqual(self.invoke("search", "x", "--snapshot", str(snap))[0]["hits"], [])
        with reader(self.db) as idx, self.assertRaises(FileExistsError):
            export(idx, snap)
        with Index(self.db) as idx:
            idx.build(["term"])
            plain = self.root / "plain.sqlite"
            idx.freeze(plain)
        with redirect_stderr(StringIO()) as err:
            self.assertEqual(main(["search", "x", "--snapshot", str(plain)]), 1)
            self.assertIn("no file catalog", err.getvalue())
            with self.assertRaises(SystemExit) as status:
                main(["status", "--snapshot", str(snap), "--db", str(self.db)])
            self.assertEqual(status.exception.code, 2)

    def test_incremental_refresh_and_json_lines(self):
        f = self.folder / "cache.md"
        f.write_text("Redis outage\n" + "\n"*31 + "서울 복구\n")
        (self.folder / "東京.py").write_text("print('東京')")
        initial = self.run_cli("index", str(self.folder))[0]
        self.assertEqual((initial["files"], initial["passages"]), (2, 3))
        hit = self.run_cli("search", "서울")[0]["hits"][0]
        self.assertEqual((hit["path"], hit["line"], hit["end_line"]), ("cache.md", 33, 33))
        with patch("sys.stdin", StringIO("outage\n東京\nnonexistent\n")):
            rows = self.run_cli("search", "--stdin")
        self.assertEqual([len(r["hits"]) for r in rows], [1, 1, 0])
        self.assertEqual(rows[1]["hits"][0]["path"], "東京.py")
        self.assertEqual(sync(self.folder, self.db)["updated"], 0)
        self.assertEqual(self.run_cli("status")[0]["revision"], 1)
        f.write_text("Redis fixed")
        (self.folder / "東京.py").unlink()
        (self.folder / "other.txt").write_text("新的文档")
        stats = sync(self.folder, self.db)
        self.assertEqual((stats["updated"], stats["added"], stats["removed"]), (1, 1, 2))
        for q in ("東京", "서울", "outage"):
            self.assertFalse(self.run_cli("search", q)[0]["hits"])
        self.assertEqual(self.run_cli("search", "新的")[0]["hits"][0]["path"], "other.txt")
        self.assertEqual(self.run_cli("status")[0]["revision"], 2)
        f.write_text("REDIS FIXED!")
        self.assertEqual(sync(self.folder, self.db)["updated"], 1)
        self.assertEqual(self.run_cli("search", "fixed")[0]["hits"][0]["preview"], "REDIS FIXED!")

    def test_filter_symlinks_special_files_and_ignored_paths(self):
        for name in ("dist", "node_modules", "nested", "secret", ".git"):
            sub = self.folder / name
            sub.mkdir()
            (sub / "one.py").write_text("blocked")
        (self.folder / ".gitignore").write_text("secret/\npass*.txt\n")
        (self.folder / ".indexpierignore").write_text("private.md\n")
        (self.folder / "nested" / ".gitignore").write_text("one.py\n")
        for name in (".hidden.txt", "password.txt", "private.md", "a.dat"):
            (self.folder / name).write_text("blocked")
        (self.folder / "nested" / "two.py").write_text("ok")
        (self.folder / "alias.txt").symlink_to(self.folder / "password.txt")
        (self.folder / "loop").symlink_to(self.folder)
        (self.folder / "binary.txt").write_bytes(b"a\x00b")
        (self.folder / "large.md").write_bytes(b"b" * (MAX_BYTES+1))
        (self.folder / "invalid.txt").write_bytes(b"\xff")
        os.mkfifo(self.folder / "pipe.txt")
        stats = sync(self.folder, self.db)
        self.assertEqual((stats["files"], stats["skipped"]), (1, 3))
        self.assertFalse(self.run_cli("search", "blocked")[0]["hits"])
        self.assertEqual(self.run_cli("search", "ok")[0]["hits"][0]["path"], "nested/two.py")

    def test_different_folder_and_failed_scans_cannot_remove_data(self):
        note = self.folder / "old.md"
        note.write_text("first")
        sync(self.folder, self.db)
        with self.assertRaises(ValueError):
            sync(self.root, self.db)
        with patch("indexpier._files._read", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                sync(self.folder, self.db)
        with reader(self.db) as idx:
            self.assertTrue(lookup(idx, "first", 1)["hits"])
            note.write_text("second")
            sync(self.folder, self.db)
            with self.assertRaisesRegex(RuntimeError, "changed"):
                lookup(idx, "first", 1)

    def test_catalog_failure_rolls_back_search(self):
        note = self.folder / "note.md"
        note.write_text("original")
        sync(self.folder, self.db)
        with reader(self.db) as idx:
            idx._db.execute("""CREATE TRIGGER reject BEFORE INSERT ON passages
                               BEGIN SELECT RAISE(ABORT, 'fail'); END""")
        note.write_text("updated")
        with self.assertRaises(sqlite3.IntegrityError):
            sync(self.folder, self.db)
        with reader(self.db) as idx:
            self.assertEqual(status(idx)["revision"], 1)
            self.assertTrue(lookup(idx, "original", 1)["hits"])
            self.assertFalse(lookup(idx, "updated", 1)["hits"])

    def test_no_index_and_no_collision_with_programmatic_database(self):
        err = StringIO()
        with redirect_stderr(err):
            self.assertEqual(main(["status", "--db", str(self.db)]), 1)
        self.assertIn("indexpier index", err.getvalue())
        self.assertFalse(self.db.exists())
        with Index(self.db) as idx:
            idx.build(["test"])
            sync(self.folder, self.db)
            idx.open()
            self.assertEqual(len(idx), 1)
        with reader(self.db) as idx:
            self.assertEqual(len(idx), 0)

    def test_build_refresh_and_status_do_not_materialize_posting_lists(self):
        first = self.folder / "a.txt"
        second = self.folder / "b.txt"
        first.write_text("alpha\n" + "\n"*31 + "beta")
        second.write_text("zulu")
        with patch.object(_native, "load_block", side_effect=AssertionError("loaded postings")), \
                patch.object(_native, "change", side_effect=AssertionError("edited postings")):
            self.assertEqual(sync(self.folder, self.db)["added"], 3)
            self.assertEqual(self.run_cli("status")[0]["passages"], 3)
            self.assertEqual(sync(self.folder, self.db)["updated"], 0)
            self.assertEqual(self.run_cli("status")[0]["revision"], 1)
            first.write_text("alpha\n" + "\n"*31 + "replaced" + "\n"*32 + "newentry")
            second.unlink()
            stats = sync(self.folder, self.db)
            self.assertEqual((stats["updated"], stats["added"], stats["removed"]), (1, 1, 1))
            self.assertEqual(self.run_cli("status")[0]["revision"], 2)
        with reader(self.db) as idx:
            self.assertEqual((len(idx), idx.slots), (3, 4))
            for term, doc_id in (("alpha", 0), ("replaced", 1), ("newentry", 3)):
                self.assertEqual(idx.search(term)[0].document_id, doc_id)
            self.assertFalse(idx.search("zulu beta"))

    def test_bulk_refresh_keeps_slots_and_only_rewrites_affected_blocks(self):
        note = self.folder / "many.md"
        lines = [f"row{i}" for i in range(95)]
        note.write_text("".join(line + "\n"*32 for line in lines))
        sync(self.folder, self.db)

        def blocks():
            with reader(self.db) as idx:
                return [raw for _, raw, _ in idx._blocks()]

        old = blocks()
        lines[31] = ""
        lines[33] = "rOw33!"  # Same analyzed runs, different file preview.
        lines[64] = "changed"
        lines.extend(f"extra{i}" for i in range(68))
        note.write_text("".join(line + "\n"*32 for line in lines))
        stats = sync(self.folder, self.db)
        self.assertEqual((stats["added"], stats["removed"], stats["updated"]), (68, 1, 2))
        new = blocks()
        self.assertEqual(len(new), 6)
        self.assertNotEqual(old[0], new[0])
        self.assertEqual(old[1], new[1])
        self.assertNotEqual(old[2], new[2])
        with reader(self.db) as idx:
            self.assertEqual((len(idx), idx.slots), (162, 163))
            self.assertFalse(idx.search("row31 row64"))
            self.assertEqual(idx.search("extra67")[0].document_id, 162)
            self.assertEqual(lookup(idx, "row33", 1)["hits"][0]["preview"], "rOw33!")
        note.unlink()
        self.assertEqual(sync(self.folder, self.db)["removed"], 162)
        self.assertEqual(sync(self.folder, self.db)["removed"], 0)
        note.write_text("back")
        self.assertEqual(sync(self.folder, self.db)["added"], 1)
        with reader(self.db) as idx:
            self.assertEqual(idx.search("back")[0].document_id, 163)

    def test_late_read_failure_rolls_back_already_streamed_changes(self):
        a, b = self.folder / "a.md", self.folder / "b.md"
        a.write_text("original")
        b.write_text("unchanged")
        sync(self.folder, self.db)
        a.write_text("replacement")

        from indexpier._files import _read

        def fail_second(*args, **kwargs):
            if args[-1] == "b.md":
                raise PermissionError
            return _read(*args, **kwargs)

        with patch("indexpier._files._read", side_effect=fail_second):
            with self.assertRaises(PermissionError):
                sync(self.folder, self.db, verify=True)
        with reader(self.db) as idx:
            self.assertEqual(status(idx)["revision"], 1)
            self.assertEqual(lookup(idx, "original", 1)["hits"][0]["preview"], "original")
            self.assertFalse(idx.search("replacement"))

    def test_inconsistent_catalog_prevents_a_sync_even_with_the_same_row_count(self):
        (self.folder / "old.txt").write_text("original")
        sync(self.folder, self.db)
        with reader(self.db) as idx:
            idx._db.execute("UPDATE passages SET id=7 WHERE id=0")
        with self.assertRaisesRegex(ValueError, "catalog"):
            sync(self.folder, self.db)
