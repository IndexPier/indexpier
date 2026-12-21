"""File-level constraints, live evidence and concurrent revision changes."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
from itertools import product
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
import time
import unittest
from unittest.mock import patch

from indexpier._analysis import FileQuery
from indexpier._context import Budget, context, verified_lookup
from indexpier._files import cache_path, lookup, reader, status, sync, sync_paths
from indexpier._watch import watch
from indexpier.cli import main


class AgentSearchTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "repo"
        self.root.mkdir()
        self.db = self.home / "db"

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding="utf-8")
        return path

    def cli(self, *args):
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(list(map(str, args))), 0)
        return json.loads(out.getvalue())

    def test_scan_oracle(self):
        # Match sets are computed directly from the fixture strings, with
        # no dependency on the engine's tokenizer, query parser or ranking.
        data = {}
        for i in range(168):
            folder = "manual" if i >= 150 else "notes"
            suffix = ("txt", "md", "MD")[i % 3]
            phrase = ("서울 복구", "東京 復旧", "서울 긴급 복구", "备份 恢复")[i % 4]
            marker = ("DRAFT", "drafts", "ready", "ready", "draft")[i % 5]
            name = f"{folder}/{i:03}.{suffix}"
            data[name] = f"backup {phrase} {marker} lib++{i}"
            self.write(name, data[name])
        self.write(".gitignore", "secret*\n")
        self.write("manual/.indexpierignore", "private.md\n")
        self.write("secret.md", "backup 서울 복구")
        self.write("manual/private.md", "backup 서울 복구")
        sync(self.root, self.db)
        with reader(self.db) as idx:
            for path, ext, exclude, phrase in product(
                    (None, "manual"), (None, "md"), (None, "draft"),
                    ("", "서울 복구", "東京 復旧", "备份 恢复", "++", "ib++")):
                query = "backup" if not phrase else f'"{phrase}"'
                spec = FileQuery(query, path=path, ext=ext, exclude=exclude)
                expected = {k for k, body in data.items()
                            if (not path or k.startswith(path + "/"))
                            and (not ext or k.lower().endswith(".md"))
                            and (not exclude or "draft" not in body.lower().split())
                            and phrase in body}
                hits = verified_lookup(idx, self.root, spec, 200)["hits"]
                self.assertCountEqual([h["path"] for h in hits], expected,
                                      (path, ext, exclude, query))
            spec = FileQuery('path:manual/* ext:.md "서울 복구" -draft')
            hits = verified_lookup(idx, self.root, spec, 200)["hits"]
            self.assertCountEqual([h["path"] for h in hits],
                                  [k for k, v in data.items() if k.startswith("manual/")
                                   and k.lower().endswith(".md") and "서울 복구" in v
                                   and "draft" not in v.lower().split()])

    def test_backfill_past_duplicates_and_stale_hits(self):
        for i in range(40):
            self.write(f"a{i:02}.txt", "ping ping ping")
        for i in range(8):
            self.write(f"b{i}.txt", f"ping unique {i}")
        sync(self.root, self.db)
        for i in range(12):
            self.write(f"a{i:02}.txt", "gone")
        with reader(self.db) as idx, patch.object(idx, "search", wraps=idx.search) as search:
            packet = json.loads(context(idx, self.root, "ping", Budget()))
            self.assertEqual([c.args[1] for c in search.call_args_list], [7, 32, 128])
            self.assertEqual(packet["skipped"], 12)
            self.assertEqual(len({s["text"] for s in packet["sources"]}), 7)

    def test_title_fences_and_exact_phrase_under_budget(self):
        self.write("help.md", "# Guide\n~~~\n# Example\n~~~\n## Backup" + "\n"*28
                   + "x"*2500 + "exact phrase" + "y"*2500)
        sync(self.root, self.db)
        with reader(self.db) as idx:
            raw = context(idx, self.root, '"exact phrase"', Budget())
            self.assertLessEqual(len(raw.encode()), 2048)
            item, = json.loads(raw)["sources"]
            self.assertEqual(item["line"], 33)
            self.assertEqual(item["text"], "exact phrase")
            self.assertEqual(item["headings"], [{"line": 1, "text": "Guide"},
                                                {"line": 5, "text": "Backup"}])

    def test_late_change_triggers_backfill(self):
        for i in range(10):
            self.write(f"{i}.txt", f"keyword {i}")
        sync(self.root, self.db)
        budget = Budget()
        count = budget.count

        def change(text):
            if (self.root / "0.txt").exists():
                (self.root / "0.txt").unlink()
            return count(text)

        budget.count = change
        with reader(self.db) as idx:
            packet = json.loads(context(idx, self.root, "keyword", budget))
            self.assertNotIn("0.txt", [s["path"] for s in packet["sources"]])
            self.assertEqual(len(packet["sources"]), 7)
            self.assertEqual(packet["skipped"], 1)

    def test_late_change_during_collection(self):
        self.write("a.md", "unique")
        sync(self.root, self.db)
        with reader(self.db) as idx, patch("indexpier._context._source",
                                           side_effect=["unique", "changed", "changed"]):
            self.assertEqual(json.loads(context(idx, self.root, "unique", Budget())),
                             {"sources": [], "skipped": 1})

    def test_scoped_edit_move_delete_and_missed_event(self):
        self.write("a.md", "original")
        other = self.write("b.md", "unrelated")
        sync(self.root, self.db)
        other.unlink()
        a = self.write("a.md", "edited")
        with reader(self.db) as idx:
            def sources(q):
                return json.loads(context(idx, self.root, q, Budget()))["sources"]

            self.assertEqual(sources("original"), [])
            with patch("indexpier._files._walk", side_effect=AssertionError):
                result = sync_paths(self.root, self.db, "a.md")
            self.assertEqual((result["updated"], result["removed"]), (1, 0))
            self.assertTrue(sources("edited"))
            self.assertEqual(lookup(idx, "unrelated", 1)["hits"][0]["path"], "b.md")
            self.assertFalse(sources("unrelated"))
            dest = a.rename(self.root / "new.md")
            self.assertFalse(sources("edited"))
            sync_paths(self.root, self.db, ["a.md", "new.md"])
            self.assertEqual(sources("edited")[0]["path"], "new.md")
            dest.unlink()
            self.assertFalse(sources("edited"))
            self.assertEqual(sync_paths(self.root, self.db, ["new.md"])["removed"], 1)
            self.assertEqual(sync_paths(self.root, self.db, None)["removed"], 1)

    def test_append_and_file_becoming_directory(self):
        note = self.write("a.txt", "available")
        sync(self.root, self.db)
        note.write_text("available\nwithdrawn")
        sync(self.root, self.db)
        with reader(self.db) as idx:
            self.assertFalse(json.loads(context(idx, self.root, "available -withdrawn",
                                                Budget()))["sources"])
        note.unlink()
        note.mkdir()
        self.assertEqual(sync_paths(self.root, self.db, "a.txt")["removed"], 1)

    def test_bad_filter_and_quoted_syntax(self):
        for query in ('"broken', '""', "ext:md", "-draft", "backup path:../outside",
                      "backup ext:", "backup path:/absolute"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                FileQuery(query)

    def test_refresh_failure_preserves_reader(self):
        self.write("a.txt", "original")
        sync(self.root, self.db)
        with reader(self.db) as idx:
            self.write("a.txt", "new")
            sync_paths(self.root, self.db, "a.txt")
            with patch.object(idx, "_restore", side_effect=MemoryError):
                with self.assertRaises(MemoryError):
                    context(idx, self.root, "new", Budget())
            self.assertFalse(idx._db.in_transaction)
            self.assertTrue(idx.search("original"))
            self.assertIn("new", context(idx, self.root, "new", Budget()))

    def test_path_rollback_and_ignore_updates(self):
        self.write("a.txt", "old")
        self.write("b.txt", "old")
        sync(self.root, self.db)
        self.write("a.txt", "new")

        from indexpier._files import _source

        def fail_second(*args, **kwargs):
            if args[-1] == "b.txt":
                raise PermissionError
            return _source(*args, **kwargs)

        with patch("indexpier._files._source", side_effect=fail_second):
            with self.assertRaises(PermissionError):
                sync_paths(self.root, self.db, ["a.txt", "b.txt"])
        with reader(self.db) as idx:
            self.assertEqual(len(idx.search("old")), 2)
        for name in ("../a.txt", "/abs", "./b", "", "a//b"):
            with self.assertRaises(ValueError):
                sync_paths(self.root, self.db, name)
        self.write(".indexpierignore", "b.txt")
        self.assertEqual(sync_paths(self.root, self.db, ".indexpierignore")["removed"], 1)

    def test_reconcile_without_notifications(self):
        self.write("memo.md", "old")
        with patch("indexpier._watch._inventory", return_value={}):
            with watch(self.root, self.db, interval=.02, reconcile=.05):
                self.write("memo.md", "update")
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    with reader(self.db) as idx:
                        if idx.search("update"):
                            return
                    time.sleep(.02)
        self.fail("reconciliation missed an edit")

    def test_auto_cache_and_db(self):
        self.write("docs/a.md", "restore data")
        self.write("b.txt", "restore data draft")
        with patch.dict(os.environ, XDG_CACHE_HOME=str(self.home / "cache")):
            packet = self.cli("context", "--auto-cache", "--root", self.root,
                              "--ext", "md", "--path", "docs", '"restore data"')
            self.assertEqual(packet["sources"][0]["path"], "docs/a.md")
            self.assertTrue((cache_path(self.root) / "files.sqlite").is_file())
            self.assertFalse((self.root / ".indexpier").exists())
            with patch.dict(os.environ, XDG_CACHE_HOME=str(self.root)):
                with self.assertRaises(ValueError):
                    cache_path(self.root)
        self.cli("index", self.root, "--db", self.db, "--json")
        self.assertEqual(len(self.cli("search", "restore", "--db", self.db, "--json")["hits"]), 2)
        result = self.cli("search", "restore", "--db", self.db, "--root", self.root,
                          "--exclude", "draft", "--json")
        self.assertEqual([h["path"] for h in result["hits"]], ["docs/a.md"])

    def test_concurrent_readers_and_writer(self):
        self.write("fixed.txt", "constant")
        self.write("variable.md", "revised 0")
        sync(self.root, self.db)
        barrier = Barrier(11, timeout=15)
        finished = Event()

        def read():
            with reader(self.db) as idx:
                barrier.wait()
                for _ in range(60):
                    packet = context(idx, self.root, "constant revised", Budget())
                    sources = json.loads(packet)["sources"]
                    self.assertIn("fixed.txt", {s["path"] for s in sources})
                    for row in sources:
                        self.assertEqual(row["path"], "fixed.txt" if row["text"] == "constant"
                                         else "variable.md")
                finished.wait(15)
                packet = context(idx, self.root, "revised", Budget())
                self.assertEqual(json.loads(packet)["sources"][0]["text"], "revised 30")
                return status(idx)["revision"]

        with ThreadPoolExecutor(max_workers=10) as pool:
            readers = [pool.submit(read) for _ in range(10)]
            barrier.wait()
            for i in range(1, 31):
                self.write("variable.md", f"revised {i}")
                sync_paths(self.root, self.db, ["variable.md"])
            finished.set()
            versions = [r.result() for r in readers]
        self.assertEqual(len(set(versions)), 1)
