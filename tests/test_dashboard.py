from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from indexpier._files import export, lookup, reader, sync
from indexpier.dashboard import _dashboard


class DashboardTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.db = self.root / "db"
        self.notes = self.root / "notes"
        self.notes.mkdir()

    def start(self, **options):
        session = _dashboard(self.db, **options)
        server = session.__enter__()
        self.addCleanup(session.__exit__, None, None, None)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.assertEqual("127.0.0.1", server.server_address[0])
        self.server = server

    def request(self, path, data=None, expected=200, **overrides):
        http = HTTPConnection(*self.server.server_address, timeout=5)
        try:
            headers = {"Origin": self.server.origin, "X-IndexPier": self.server.token,
                       "Content-Type": "application/json", **overrides}
            if data is None:
                http.request("GET", path, headers=headers)
            else:
                http.request("POST", path, json.dumps(data), headers)
            res = http.getresponse()
            self.assertEqual(expected, res.status)
            self.assertEqual("no-store", res.getheader("Cache-Control"))
            self.assertIsNone(res.getheader("Access-Control-Allow-Origin"))
            raw = res.read()
            self.assertNotIn(self.server.token.encode(), raw)
            self.assertNotIn(str(self.root).encode(), raw)
            return json.loads(raw) if data is not None else raw
        finally:
            http.close()

    def search(self, query, limit=10):
        return self.request("/api/search", {"query": query, "limit": limit})

    def test_search_matches_cli_and_notices_reindexed_files(self):
        note = self.notes / "uploads.md"
        note.write_text("retry uploads\n" + "\n" * 31 + "retry later", encoding="utf-8")
        sync(self.notes, self.db)
        with reader(self.db) as idx:
            expected = lookup(idx, "retry", 1)["hits"]
        self.start()
        info = self.request("/api/status", {})["index"]
        self.assertEqual((info["name"], info["mode"], info["files"], info["passages"]),
                         ("notes", "db", 1, 2))
        self.assertGreater(info["peak_bytes"], 0)
        self.assertEqual(info["bytes"], (self.db / "files.sqlite").stat().st_size)
        result = self.search("retry", 1)
        self.assertGreaterEqual(result["search_ms"], 0)
        self.assertEqual(expected, result["hits"])
        note.write_text("복구 완료", encoding="utf-8")
        self.assertEqual([], self.search("복구")["hits"])
        sync(self.notes, self.db)
        result = self.search("복구")
        self.assertEqual("복구 완료", result["hits"][0]["preview"])
        self.assertEqual(info["revision"] + 1, result["index"]["revision"])
        self.assertEqual([], self.search("retry")["hits"])
        self.assertEqual(1, self.request("/api/refresh", {})["index"]["passages"])

    def test_snapshot_works_without_source_files(self):
        note = self.notes / "東京.txt"
        note.write_text("東京駅の乗車券", encoding="utf-8")
        sync(self.notes, self.db)
        snapshot = self.root / "saved.sqlite"
        with reader(self.db) as idx:
            export(idx, snapshot)
            expected = lookup(idx, "東京", 10)["hits"]
        self.notes.rename(self.root / "offline")
        self.start(snapshot=snapshot)
        result = self.search("東京")
        self.assertEqual("snapshot", result["index"]["mode"])
        self.assertEqual(expected, result["hits"])
        self.assertEqual(result["index"]["revision"], self.request("/api/refresh", {})["index"]["revision"])

    def test_demo_is_isolated_and_serves_only_ui_assets(self):
        self.start(demo=True)
        for path in ("/", "/logo.svg", "/tokens.css", "/dashboard.css", "/app.js",
                     "/overview.css", "/overview.js"):
            self.assertTrue(self.request(path))
        self.request("/__init__.py", expected=404)
        self.request("/api/status", expected=404)
        self.assertEqual("demo", self.request("/api/status", {})["index"]["mode"])
        for word in ("백업", "backup", "東京", "上海", "alertas"):
            self.assertTrue(self.search(word)["hits"])
        self.assertFalse(self.db.exists())

    def test_inventory_counts_direct_parents_and_finds_refreshed_index(self):
        for i in range(8):
            path = self.notes / f"Folder{i}"
            path.mkdir()
            (path / "log.txt").write_text("line\n" * 40)
        (self.notes / "root.txt").write_text("entry")
        sync(self.notes, self.db)
        self.start()
        initial = self.request("/api/status", {})
        self.assertEqual(initial["index"]["folder_count"], 9)
        self.assertEqual(initial["folders"]["total"], 9)
        self.assertEqual(len(initial["folders"]["items"]), 6)
        last = self.request("/api/folders", dict(term="", offset=6))["folders"]
        self.assertEqual(last["items"][-1], dict(path=".", files=1, passages=1))
        (self.notes / "Folder2" / "more.txt").write_text("archive")
        sync(self.notes, self.db)
        data = self.request("/api/sample", dict(term="folDER2", offset=0))
        self.assertEqual(data["folders"]["items"], [dict(path="Folder2", files=2, passages=3)])
        self.assertEqual(data["index"]["revision"], 2)
        self.assertEqual(data["index"]["passages"], 18)
        self.assertTrue(data["rss_bytes"] is None or data["rss_bytes"] > 0)
        self.assertNotIn("folders", self.search("line"))
        self.request("/api/context", {"query": "line"}, 403)
        for payload in (dict(term="", offset=True), dict(term="s", offset=-1),
                        dict(term="x"*257, offset=0), {"folder": "/"}):
            self.request("/api/folders", payload, 400)

    def test_demo_returns_same_bounded_result_as_cli(self):
        import subprocess
        import sys

        self.start(demo=True)
        query = "retry"
        output = self.request("/api/context", {"query": query})
        packet = subprocess.check_output(
            [sys.executable, "-m", "indexpier", "context", "--demo", query], text=True).strip()
        self.assertEqual(output["packet"], packet)
        self.assertEqual(output["used"], len(packet.encode("utf-8")))
        self.assertLessEqual(output["used"], output["budget"])
        self.assertEqual(output["unit"], "bytes")
        self.assertNotIn("root", output["index"])
        self.assertTrue(json.loads(packet)["sources"])
        self.request("/api/context", {"query": "retry", "path": "other.txt"}, 400)
        self.request("/api/context", {"query": "x"}, 403, Origin="https://example.com")

    def test_snapshot_inventory_ignores_deleted_slots_without_source_access(self):
        old = self.notes / "a.txt"
        old.write_text("obsolete")
        folder = self.notes / "서울"
        folder.mkdir()
        (folder / "notes.md").write_text("백업\n" * 40)
        sync(self.notes, self.db)
        old.unlink()
        sync(self.notes, self.db)
        with reader(self.db) as index:
            for mode in ("compact", "mapped", "sqlite"):
                export(index, self.root / mode, format=mode)
        self.notes.rename(self.root / "offline")
        for mode in ("compact", "mapped", "sqlite"):
            with self.subTest(mode=mode):
                self.start(snapshot=self.root / mode)
                result = self.request("/api/status", {})
                self.assertEqual(result["folders"]["items"], [dict(path="서울", files=1, passages=2)])
                self.assertFalse(result["index"]["context"])
                self.request("/api/context", {"query": "백업"}, 403)

    def test_context_needs_matching_root_and_rejects_stale_content(self):
        path = self.notes / "sample.md"
        path.write_text("backup in Seoul")
        sync(self.notes, self.db)
        with self.assertRaises(ValueError):
            self.start(root=self.root)
        self.start(root=self.notes)
        data = self.request("/api/context", {"query": "backup"})
        self.assertEqual(json.loads(data["packet"])["sources"][0]["text"], "backup in Seoul")
        path.write_text("private edits")
        result = self.request("/api/context", {"query": "backup"})
        self.assertEqual(json.loads(result["packet"]), {"sources": [], "skipped": 1})

    def test_compact_snapshot_reports_its_format_without_exposing_the_root(self):
        (self.notes / "서울.txt").write_text("서울 복구", encoding="utf-8")
        sync(self.notes, self.db)
        snapshot = self.root / "snapshot"
        with reader(self.db) as idx:
            export(idx, snapshot, format="compact")
        self.start(snapshot=snapshot)
        result = self.search("복구")
        self.assertEqual(result["index"]["format"], "compact")
        self.assertNotIn("root", result["index"])
        self.assertEqual(result["hits"][0]["path"], "서울.txt")
        self.assertEqual(self.request("/api/refresh", {})["index"]["passages"], 1)

    def test_session_boundary_and_input_validation(self):
        sync(self.notes, self.db)
        self.start()
        self.assertEqual(0, self.request("/api/status", {})["index"]["files"])
        self.request("/api/status", {}, 403, **{"X-IndexPier": ""})
        self.request("/api/status", {}, 403, Origin="https://example.org")
        self.request("/api/status", {}, 403, Host="example.org")
        self.request("/api/status", {}, 415, **{"Content-Type": "text/plain"})
        self.request("/api/refresh", {"path": "/tmp"}, 400)
        for text, limit in [("", 1), ("  ", 1), ("a" * 257, 5), ("a", True), ("a", 51), ("a", -1)]:
            self.request("/api/search", {"query": text, "limit": limit}, 400)
        self.request("/api/search", {"query": "x"*5000, "limit": 1}, 413)
        self.assertEqual([], self.search("no results")["hits"])
