import asyncio
from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from indexpier._context import Budget, check_root, context
from indexpier._files import reader, sync


class ContextTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.db = self.base / "db"
        self.notes = self.base / "notes"
        self.folder = self.notes / "guides"
        self.folder.mkdir(parents=True)
        self.file = self.folder / "restore.md"
        self.file.write_text("Intro\nRecover backups after a failure.\nVerify the result.")
        sync(self.notes, self.db)

    def raw(self, query="backups", tokens=None):
        with reader(self.db) as idx:
            return context(idx, check_root(idx, self.notes), query, Budget(tokens))

    def test_no_absolute_paths_verify_lines_and_deduplicate(self):
        (self.notes / "other.txt").write_bytes(self.file.read_bytes())
        sync(self.notes, self.db)
        text = self.raw()
        self.assertNotIn(str(self.base), text)
        self.assertEqual(json.loads(text), dict(skipped=0, sources=[
            dict(path="guides/restore.md", line=1, end_line=3, text=self.file.read_text())]))
        self.assertEqual(json.loads(self.raw("notpresent"))["sources"], [])
        for bad in ["", "\0", " ", "x"*257]:
            with self.assertRaises(ValueError):
                self.raw(bad)
        with reader(self.db) as idx:
            with self.assertRaisesRegex(ValueError, "--root"):
                check_root(idx, self.base)

    def test_stale_symlink_and_new_exclusions_are_not_returned(self):
        skipped = dict(sources=[], skipped=1)
        original = self.file.read_bytes()
        self.file.write_text("backups are now private")
        self.assertEqual(json.loads(self.raw()), skipped)
        self.file.unlink()
        self.assertEqual(json.loads(self.raw()), skipped)
        other = self.base / "outside"
        other.write_bytes(original)
        self.file.symlink_to(other)
        self.assertEqual(json.loads(self.raw()), skipped)
        self.file.unlink()
        self.file.write_bytes(original)
        self.folder.rename(self.base / "moved")
        self.folder.symlink_to(self.base / "moved")
        self.assertEqual(json.loads(self.raw()), skipped)
        self.folder.unlink()
        (self.base / "moved").rename(self.folder)
        for name, rule in [(self.notes/".indexpierignore", "guides/"),
                           (self.folder/".gitignore", "*.md")]:
            name.write_text(rule)
            self.assertEqual(json.loads(self.raw()), skipped)
            name.unlink()

    def test_wrong_catalog_path_never_reads_outside_root(self):
        sibling = self.base / "outside.md"
        sibling.write_bytes(self.file.read_bytes())
        with reader(self.db) as idx:
            for path in ("../outside.md", str(sibling), "guides/../../outside.md"):
                idx._db.execute("UPDATE passages SET path=?", (path,))
                self.assertEqual(json.loads(context(idx, self.notes, "backups", Budget())),
                                 dict(sources=[], skipped=1))

    def test_byte_cap_is_on_serialized_json_and_keeps_the_match(self):
        self.file.write_text("header\n"*32 + "x"*3000 + "\n핵심 백업 복구\n" + "y"*3100)
        sync(self.notes, self.db)
        packet = self.raw("백업")
        self.assertLessEqual(len(packet.encode()), 2048)
        self.assertEqual(json.loads(packet)["sources"][0], dict(
            path="guides/restore.md", line=34, end_line=34, text="핵심 백업 복구"))
        self.file.write_text('a"\\'*1400 + " correct " + "復"*3600)
        sync(self.notes, self.db)
        packet = self.raw("correct")
        self.assertLessEqual(len(packet.encode()), 2048)
        source, = json.loads(packet)["sources"]
        self.assertTrue(source["partial"])
        self.assertIn("correct", source["text"])
        self.assertIn(source["text"], self.file.read_text())

    def test_two_long_lines_share_budget_and_label_both_fragments(self):
        self.file.write_text("restore " + "a " * 690)
        (self.folder / "policy.md").write_text("restore " + "b " * 690)
        sync(self.notes, self.db)
        packet = json.loads(self.raw("restore"))
        self.assertEqual(len(packet["sources"]), 2)
        for source in packet["sources"]:
            self.assertTrue(source["partial"])
            self.assertIn("restore", source["text"])
            self.assertIn(source["text"], (self.notes / source["path"]).read_text())
        self.assertEqual(packet["skipped"], 0)

    def test_cli_stream_and_root_required(self):
        cli = [sys.executable, "-m", "indexpier", "context", "--db", str(self.db)]
        result = subprocess.run(cli + ["backups"], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(result.stdout)
        results = subprocess.check_output(cli + ["--root", str(self.notes), "--stdin"],
                                          text=True, input="backups\nnotpresent\n").splitlines()
        self.assertEqual(results, [self.raw(), self.raw("notpresent")])

    @unittest.skipUnless(find_spec("tiktoken") and os.getenv("TIKTOKEN_CACHE_DIR"),
                         "requires a cached o200k_base tokenizer")
    def test_tokens_count_even_escaped_text(self):
        import tiktoken

        enc = tiktoken.get_encoding("o200k_base")
        self.file.write_text("hello " + '"\\\\ 복구 <|endoftext|>' * 1000)
        sync(self.notes, self.db)
        for limit in (64, 128, 512, 1024):
            packet = self.raw("hello", limit)
            self.assertIn("hello", packet)
            self.assertLessEqual(len(enc.encode_ordinary(packet)), limit)

    @unittest.skipUnless(find_spec("mcp"), "optional MCP SDK")
    def test_real_stdio_client_and_live_update(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def scenario():
            env = {name: os.environ[name] for name in (
                "PYTHONPATH", "PYTHONMALLOC", "ASAN_OPTIONS", "UBSAN_OPTIONS", "LD_PRELOAD"
            ) if name in os.environ}
            params = StdioServerParameters(command=sys.executable, env=env, args=[
                "-m", "indexpier", "mcp", "--db", str(self.db), "--root", str(self.notes)])
            async with stdio_client(params) as streams, ClientSession(*streams) as client:
                await client.initialize()
                tool, = (await client.list_tools()).tools
                self.assertEqual(tool.name, "search_index")
                self.assertEqual(set(tool.inputSchema["properties"]), {"query", "path", "ext", "exclude"})
                self.assertTrue(tool.annotations.readOnlyHint)
                result = await client.call_tool(tool.name, {"query": "backups"})
                self.assertFalse(result.isError)
                self.assertEqual(result.content[0].text, self.raw())
                self.file.write_text("Sydney weather")
                async def ask(word, **options):
                    reply = await client.call_tool(tool.name, {"query": word, **options})
                    self.assertFalse(reply.isError)
                    return json.loads(reply.content[0].text)["sources"]

                self.assertFalse(await ask("backups"))
                while not await ask("weather", path="guides", ext="md"):
                    await asyncio.sleep(.05)
                self.assertFalse(await ask("weather", exclude="Sydney"))
                moved = self.notes / "moved.md"
                self.file.rename(moved)
                self.assertFalse(await ask("weather", path="guides"))
                while not await ask('"Sydney weather"', path="moved.md"):
                    await asyncio.sleep(.05)
                moved.unlink()
                self.assertFalse(await ask("weather"))

        asyncio.run(asyncio.wait_for(scenario(), timeout=25))
