"""Index text files, inspect a snapshot or query it from a shell."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys

from ._files import export, lookup, reader, status, sync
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
    dashboard = commands.add_parser("dashboard", help="inspect and search a folder index in a local browser")
    source = dashboard.add_mutually_exclusive_group()
    source.add_argument("--db", type=Path, help="folder index directory (default .indexpier)")
    source.add_argument("--snapshot", type=Path, help="file from 'indexpier freeze'")
    source.add_argument("--demo", action="store_true", help="create a temporary index of sample notes")
    dashboard.add_argument("--port", type=int, default=0, help="loopback port (default automatic)")
    dashboard.add_argument("--no-open", action="store_true", help="print the URL without opening a browser")
    args = parser.parse_args(argv)
    snapshot = getattr(args, "snapshot", None)
    if args.db is not None and snapshot is not None:
        parser.error("choose either --db or --snapshot")
    database = args.db or Path(".indexpier")
    if args.command == "search":
        if (args.query is None) == (not args.stdin):
            parser.error("supply either QUERY or --stdin")
        if args.limit < 1:
            parser.error("--limit must be positive")
    try:
        if args.command == "dashboard":
            from .dashboard import serve

            serve(database, snapshot=snapshot, demo=args.demo, port=args.port, launch=not args.no_open)
            return 0
        if args.command == "index":
            _print(sync(args.folder, database), args.json)
            return 0
        with reader(database, snapshot=snapshot, metadata_only=args.command == "status") as idx:
            if args.command == "freeze":
                _print(export(idx, args.destination, format=args.format), args.json)
            elif args.command == "status":
                _print(status(idx), args.json)
            elif args.stdin:
                for line in sys.stdin:
                    _print(lookup(idx, line.rstrip("\r\n"), args.limit), True)
            else:
                _print(lookup(idx, args.query, args.limit), args.json)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        print(f"indexpier: {_display(exc)}", file=sys.stderr)
        return 1
    return 0
