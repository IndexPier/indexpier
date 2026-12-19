from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from indexpier import Index
from indexpier._files import MAX_BYTES, lookup, reader, status, sync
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
        output = StringIO()
        with redirect_stdout(output):
            code = main([*args, "--db", str(self.db), "--json"])
        self.assertEqual(code, 0)
        return [json.loads(s) for s in output.getvalue().splitlines()]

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
