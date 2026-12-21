"""Index text files, inspect a snapshot or query it from a shell."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys

from ._analysis import FileQuery
from ._files import cache_path, export, lookup, reader, status, sync
from ._snapshot import FORMATS


def _display(text):
    # File names and source lines can contain terminal control characters.
    return "".join(c if c.isprintable() else " " for c in str(text))


def _print(result, as_json):
    if as_json:
        print(json.dumps(result, ensure_ascii=False), flush=True)
    elif "hits" in result:
        for hit in result["hits"]:
            path = _display(hit["path"])
            print(f"{path}:{hit['line']}-{hit['end_line']}  {hit['score']:.5g}"
                  f"  {_display(hit['preview'])}")
        if not result["hits"]:
            print("No matches")
    else:
        print("  ".join(f"{key}={_display(value)}" for key, value in result.items()))


class _Version(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        from importlib.metadata import version

        print(f"{parser.prog} {version('indexpier')}")
        parser.exit()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="indexpier", description=__doc__)
    parser.add_argument("--version", action=_Version, nargs=0,
                        help="show program's version number and exit")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", type=Path,
                        help="index directory (default .indexpier in the current directory)")
    common.add_argument("--json", action="store_true", help="write machine-readable JSON")
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("index", parents=[common], help="create or refresh a folder index")
    build.add_argument("folder", type=Path)
    freeze = commands.add_parser("freeze", parents=[common], help="export a read-only folder index")
    freeze.add_argument("destination", type=Path, help="a new file, including paths and previews")
    freeze.add_argument("--format", choices=FORMATS, default="sqlite",
                        help="sqlite (default), mapped, or compact with compressed word pairs")
    info = commands.add_parser("status", parents=[common], help="show the source and snapshot size")
    search = commands.add_parser("search", parents=[common], help="return matching file and line ranges")
    for command in (info, search):
        command.add_argument("--snapshot", type=Path, help="open a file from 'indexpier freeze'")
    search.add_argument("query", nargs="?")
    search.add_argument("--stdin", action="store_true", help="read one query per line and return JSON lines")
    search.add_argument("-k", "--limit", type=int, default=7, help="maximum results per query")
    evidence = commands.add_parser("context", help="return cited passages as bounded JSON")
    evidence.add_argument("query", nargs="?")
    evidence.add_argument("--stdin", action="store_true", help="read one query per line")
    mcp = commands.add_parser("mcp", help="serve a read-only search tool on stdio (install [ai])")
    mcp.add_argument("--no-watch", action="store_true", help="disable automatic folder updates")
    for command in (search, evidence):
        command.add_argument("--path", help="relative file, directory or glob")
        command.add_argument("--ext", help="file extension such as md")
        command.add_argument("--exclude", help="space-separated words to exclude")
    for command in (search, info, freeze):
        command.add_argument("--root", type=Path, help="source folder for cache or verified search")
    for command in (evidence, mcp):
        command.add_argument("--db", type=Path, help="folder index (default .indexpier)")
        command.add_argument("--demo", action="store_true", help="use only temporary sample notes")
    dashboard = commands.add_parser("dashboard", help="inspect and search a folder index in a local browser")
    source = dashboard.add_mutually_exclusive_group()
    source.add_argument("--db", type=Path, help="folder index directory (default .indexpier)")
    source.add_argument("--snapshot", type=Path, help="file from 'indexpier freeze'")
    source.add_argument("--demo", action="store_true", help="create a temporary index of sample notes")
    dashboard.add_argument("--port", type=int, default=0, help="loopback port (default automatic)")
    dashboard.add_argument("--no-open", action="store_true", help="print the URL without opening a browser")
    for command in (evidence, mcp, dashboard):
        command.add_argument("--root", type=Path, help="allow excerpts from this indexed folder")
        command.add_argument("--tokens", type=int, help="o200k_base limit (install [ai], first load "
                             "downloads the vocabulary). Default: 2048 UTF-8 bytes")
    for command in (build, info, freeze, search, evidence, mcp, dashboard):
        command.add_argument("--auto-cache", action="store_true",
                             help="use a private per-root XDG cache instead of .indexpier")
    args = parser.parse_args(argv)
    snapshot = getattr(args, "snapshot", None)
    if args.db is not None and snapshot is not None:
        parser.error("choose either --db or --snapshot")
    database = args.db or Path(".indexpier")
    root = args.folder if args.command == "index" else args.root
    if args.auto_cache and (args.db or snapshot or not root or getattr(args, "demo", False)):
        parser.error("--auto-cache requires a folder and cannot use --db, --demo or --snapshot")
    if args.command in ("status", "freeze") and root and not args.auto_cache:
        parser.error("--root requires --auto-cache for this command")
    if snapshot and root and args.command == "search":
        parser.error("verified search requires an editable index")
    if args.command in ("context", "mcp", "dashboard"):
        if args.demo and (args.root is not None or args.db is not None):
            parser.error("--demo cannot use --root or --db")
        if args.root is not None and snapshot is not None:
            parser.error("snapshots do not store source digests, use --db with --root")
        if not args.demo and args.root is None and (args.command != "dashboard" or args.tokens is not None):
            parser.error("specify --root to allow source excerpts, or use --demo")
    if args.command in ("search", "context"):
        if (args.query is None) == (not args.stdin):
            parser.error("supply either QUERY or --stdin")
        if args.command == "search" and args.limit < 1:
            parser.error("--limit must be positive")
    try:
        if args.auto_cache:
            database = cache_path(root)
            if args.command in ("search", "context", "dashboard") or (
                    args.command == "mcp" and args.no_watch):
                sync(root, database)
        if args.command in ("context", "mcp"):
            from ._agent import run

            run(args, database)
            return 0
        if args.command == "dashboard":
            from .dashboard import serve

            serve(database, snapshot=snapshot, demo=args.demo, port=args.port, launch=not args.no_open,
                  root=args.root, tokens=args.tokens)
            return 0
        if args.command == "index":
            _print(sync(args.folder, database), args.json)
            return 0
        with reader(database, snapshot=snapshot, metadata_only=args.command == "status") as idx:
            def find(query):
                if not root and not (args.path or args.ext or args.exclude or '"' in query
                                     or any(t != "-" and t.startswith(("path:", "ext:", "-"))
                                            for t in query.split())):
                    return lookup(idx, query, args.limit)
                spec = FileQuery(query, path=args.path, ext=args.ext, exclude=args.exclude)
                if root is None:
                    if spec.phrases or spec.excluded:
                        raise ValueError("supply --root for phrase and exclusion checks")
                    result = lookup(idx, spec.text, len(idx))
                    result["hits"] = [h for h in result["hits"]
                                      if spec.accepts_path(h["path"])][:args.limit]
                    return result
                from ._context import verified_lookup
                return verified_lookup(idx, root, spec, args.limit)

            if args.command == "freeze":
                _print(export(idx, args.destination, format=args.format), args.json)
            elif args.command == "status":
                _print(status(idx), args.json)
            elif args.stdin:
                for line in sys.stdin:
                    _print(find(line.rstrip("\r\n")), True)
            else:
                _print(find(args.query), args.json)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        print(f"indexpier: {_display(exc)}", file=sys.stderr)
        return 1
    return 0
