"""A local, read-only view of a single CLI index. Loaded only by the dashboard command."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from importlib.resources import files
import json
from pathlib import Path
import resource
import secrets
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from .._files import lookup, reader, status, sync
from ._metrics import folders, page, resident_bytes

_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/tokens.css": ("tokens.css", "text/css; charset=utf-8"),
    "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/overview.js": ("overview.js", "text/javascript; charset=utf-8"),
    "/overview.css": ("overview.css", "text/css; charset=utf-8"),
    "/logo.svg": ("logo.svg", "image/svg+xml"),
}


def _peak_bytes():
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def _demo(folder):
    """Build a real file index inside the temporary directory, with no user files."""
    notes = folder / "notes"
    samples = {
        "runbooks/restore.md": "백업 복구 후 문서 수와 검색 결과를 확인합니다.\nVerify search results after backup recovery.",
        "guides/snapshots.md": "읽기 전용 색인을 백업할 때는 원본 경로와 미리보기도 보호하세요.\nKeep the snapshot backup private.",
        "logs/seoul.txt": "서울 리전의 백업을 복구했습니다.\nThe Seoul backup is ready.",
        "notes/backup.md": "Store a separate backup of the document IDs.\n문서 번호도 따로 백업하세요.",
        "network/uploads.md": "Retry failed uploads after 30 seconds.\nResume from the last saved part.",
        "travel/tickets.md": "東京駅の乗車券を予約しました。\n出発時刻は午前九時です。",
        "delivery/status.md": "快递已到上海。\n请在周五前取件。",
        "ops/alerts.md": "Las alertas se envían al equipo de guardia.\nEl informe incluye la hora del incidente.",
        "guides/ignore.md": "검색에서 제외할 경로는 .indexpierignore에 적습니다.\nUse a separate index for each folder.",
        "guides/refresh.md": "원본 문서를 고친 뒤 색인을 갱신합니다.\nRun indexpier index again to include edits.",
        "runbooks/uploads.md": "Recover interrupted uploads\nCheck the last successful part.\nRetry only the missing parts.\n중단된 업로드는 마지막으로 저장한 조각부터 확인합니다.",
        "runbooks/integrity.md": "Compare the file count and checksums before restoring the backup.\n백업을 복구하기 전에 파일 수와 체크섬을 비교합니다.",
        "runbooks/timeout.md": "If an upload times out, check the network before the next retry.",
        "network/limits.md": "A retry uses the same upload ID. Do not resubmit completed transfers.",
        "network/queue.md": "Keep one pending upload per file. Record progress after each chunk.",
        "logs/busan.txt": "부산 리전에서 복구 연습을 마쳤습니다.\nRecovery drill complete in Busan.",
        "logs/tokyo.txt": "東京のバックアップが完了しました。\nThe Tokyo backup is ready.",
        "guides/cli.md": "Use the search command to locate text in the current index.\n검색 결과에서 파일과 줄 번호를 확인합니다.",
        "guides/archives.md": "Store the daily backup in a separate folder and test its contents.\n백업 파일은 별도 폴더에 보관하세요.",
        "guides/teams.md": "The on-call team approves recovery after a failed restore.",
    }
    for name, text in samples.items():
        path = notes / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding="utf-8")
    database = folder / "db"
    sync(notes, database)
    return database


class _View:
    """Keep the search handle on one worker across requests."""

    def __init__(self, database, snapshot, demo, root, budget):
        self.database = database
        self.snapshot = snapshot
        self.demo = demo
        self.root = root
        self.budget = budget
        self.stack = ExitStack()
        self.index = None

    def close(self):
        self.stack.close()
        self.index = None

    def open(self):
        self.close()
        try:
            idx = self.stack.enter_context(reader(self.database, snapshot=self.snapshot))
            info = status(idx)
            if self.root is not None:
                from .._context import check_root
                self.root = check_root(idx, self.root)
            self.folders = folders(idx, info)
        except BaseException:
            self.close()
            raise
        self.index = idx
        # Only the folder name and relative hit paths are needed in the browser.
        info["name"] = Path(info.pop("root")).name or "/"
        info["mode"] = "demo" if self.demo else "snapshot" if self.snapshot else "db"
        info["version"] = version("indexpier")
        info["folder_count"] = len(self.folders)
        info["context"] = self.root is not None
        self.info = info

    def request(self, query=None, limit=10, refresh=False, action="status", term="", offset=0):
        if self.index is None or refresh:
            self.open()
        elif action in ("sample", "folders") and not self.snapshot:
            if self.index._metadata() != (self.index.codec, self.index._version, self.index.slots):
                self.open()
        response = {}
        if action in ("status", "sample", "folders"):
            response["folders"] = page(self.folders, term, offset)
            if action != "folders":
                response["rss_bytes"] = resident_bytes()
        if query is not None:
            for attempt in range(2):
                start = perf_counter_ns()
                try:
                    if action == "context":
                        if self.root is None:
                            raise ValueError("no source folder enabled")
                        from .._context import context
                        packet = context(self.index, self.root, query, self.budget)
                        response.update(packet=packet, used=self.budget.count(packet),
                                        budget=self.budget.limit, unit=self.budget.unit)
                    else:
                        response["hits"] = lookup(self.index, query, limit)["hits"]
                except RuntimeError:
                    # A concurrent index command can invalidate the file catalog.
                    if self.snapshot or attempt:
                        raise
                    self.open()
                else:
                    response["search_ms"] = (perf_counter_ns() - start) / 1_000_000
                    break
        response["index"] = dict(self.info, peak_bytes=_peak_bytes())
        return response


def _parameters(endpoint, body):
    if not isinstance(body, dict):
        raise ValueError
    if endpoint == "/api/status":
        if body:
            raise ValueError
        return {}
    if endpoint == "/api/refresh":
        if body:
            raise ValueError
        return {"refresh": True}
    if endpoint in ("/api/sample", "/api/folders"):
        if set(body) != {"term", "offset"}:
            raise ValueError
        term, offset = body["term"], body["offset"]
        if (not isinstance(term, str) or len(term) > 256 or "\0" in term
                or type(offset) is not int or not 0 <= offset <= 2**32):
            raise ValueError
        term.encode("utf-8")
        return {"action": endpoint[5:], "term": term.strip(), "offset": offset}
    evidence = endpoint == "/api/context"
    if set(body) != ({"query"} if evidence else {"query", "limit"}):
        raise ValueError
    query, limit = body["query"], body.get("limit", 7)
    if not isinstance(query, str) or not query.strip() or len(query) > 256 or "\0" in query:
        raise ValueError
    query.encode("utf-8")  # Reject unpaired surrogates.
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError
    return {"action": "context" if evidence else "search", "query": query.strip(), "limit": limit}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    # The viewer needs no access log or history of searches.
    def log_message(self, *args):
        pass

    def _send(self, code, data, content_type="application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data, allow_nan=False).encode()
        self.send_response(code)
        if code != 200:
            self.send_header("Connection", "close")
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "img-src 'self'; connect-src 'self'; base-uri 'none'; "
                         "frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Content-Length") or self.headers.get("Transfer-Encoding"):
            return self._send(400, {"error": "input"})
        if self.headers.get_all("Host") != [self.server.address]:
            return self._send(403, {"error": "origin"})
        asset = _ASSETS.get(self.path)
        if not asset:
            return self._send(404, {"error": "not_found"})
        name, content_type = asset
        self._send(200, files(__package__).joinpath(name).read_bytes(), content_type)

    def do_POST(self):
        if (self.headers.get_all("Host") != [self.server.address]
                or self.headers.get_all("Origin") != [self.server.origin]
                or not secrets.compare_digest(self.headers.get("X-IndexPier", "").encode(),
                                              self.server.token.encode())):
            return self._send(403, {"error": "session"})
        if self.path not in ("/api/status", "/api/refresh", "/api/search",
                             "/api/sample", "/api/folders", "/api/context"):
            return self._send(404, {"error": "not_found"})
        if self.path == "/api/context" and self.server.view.root is None:
            return self._send(403, {"error": "disabled"})
        if self.headers.get_content_type() != "application/json":
            return self._send(415, {"error": "json"})
        try:
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal():
                return self._send(400, {"error": "input"})
            size = int(lengths[0])
            if not 0 < size <= 4096 or self.headers.get("Transfer-Encoding") is not None:
                return self._send(413, {"error": "size"})
            params = _parameters(self.path, json.loads(self.rfile.read(size).decode("utf-8")))
        except (ValueError, RecursionError):
            return self._send(400, {"error": "input"})
        try:
            result = self.server.worker.submit(self.server.view.request, **params).result()
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            return self._send(503, {"error": "index"})
        self._send(200, result)


class _Server(ThreadingHTTPServer):
    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(5)
        return sock, addr


@contextmanager
def _dashboard(database, *, snapshot=None, demo=False, port=0, root=None, tokens=None):
    if not 0 <= port <= 65535:
        raise ValueError("--port must be between 0 and 65535")
    with ExitStack() as stack:
        if snapshot is not None and (demo or root is not None or tokens is not None):
            raise ValueError("snapshots cannot provide verified excerpts")
        budget = None
        if demo or root is not None:
            from .._context import Budget
            budget = Budget(tokens)
        if demo:
            temp = Path(stack.enter_context(TemporaryDirectory()))
            database, root = _demo(temp), temp / "notes"
        view = _View(database, snapshot, demo, root, budget)
        worker = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        worker.submit(view.open).result()
        stack.callback(lambda: worker.submit(view.close).result())
        http = stack.enter_context(_Server(("127.0.0.1", port), _Handler))
        http.view = view
        http.worker = worker
        http.address = f"127.0.0.1:{http.server_port}"
        http.origin = f"http://{http.address}"
        http.token = secrets.token_urlsafe(32)
        yield http


def serve(database, *, snapshot=None, demo=False, port=0, launch=True, root=None, tokens=None):
    """Open a loopback session. Its random access token travels in the URL fragment."""
    try:
        with _dashboard(database, snapshot=snapshot, demo=demo, port=port,
                        root=root, tokens=tokens) as http:
            url = f"{http.origin}/#session={http.token}"
            print(f"IndexPier · Local session (keep this link private)\n{url}", flush=True)
            print("Press Ctrl+C to stop.", flush=True)
            if launch:
                import webbrowser
                webbrowser.open(url)
            http.serve_forever()
    except KeyboardInterrupt:
        pass
