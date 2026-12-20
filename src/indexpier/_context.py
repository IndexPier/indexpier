"""Return bounded, source-checked JSON for local tools. No user-supplied paths."""

from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path

from ._analysis import words
from ._files import CHUNK_LINES, EXTENSIONS, SKIP_DIRS, _catalog, _read


class Budget:
    """Count the serialized tool result, including citations and JSON escaping."""

    def __init__(self, tokens=None):
        self.limit = 2048 if tokens is None else tokens
        self.unit = "bytes" if tokens is None else "o200k_base"
        self.encoding = None
        if tokens is not None:
            if type(tokens) is not int or not 64 <= tokens <= 8192:
                raise ValueError("--tokens must be between 64 and 8192")
            try:
                import tiktoken
            except ImportError as exc:
                raise RuntimeError("install the [ai] extra from the repository for token counting") from exc
            # The first load can fetch the public vocabulary. Do it before
            # receiving questions or opening files, never per tool call.
            try:
                self.encoding = tiktoken.get_encoding("o200k_base")
            except Exception as exc:
                raise RuntimeError("cannot load the o200k_base vocabulary") from exc

    def count(self, text):
        if self.encoding is None:
            return len(text.encode("utf-8"))
        return len(self.encoding.encode_ordinary(text))


def _allowed(directory, todo):
    # Check current ignore files too. A newly excluded file can still be
    # present in a stale index. Never follow an ignore-file symlink.
    from pathspec import GitIgnoreSpec

    for filename in (".indexpierignore", ".gitignore"):
        try:
            rules = _read(filename, directory=directory)
        except FileNotFoundError:
            continue
        if rules is None:
            return False
        spec = GitIgnoreSpec.from_lines(rules.splitlines())
        for i in range(1, len(todo)+1):
            prefix = "/".join(todo[:i]) + ("/" if i < len(todo) else "")
            if spec.match_file(prefix):
                return False
    return True


def _source(root, path):
    parts = path.split("/")
    if (any(not p or p.startswith(".") or "\0" in p for p in parts)
            or SKIP_DIRS.intersection(parts[:-1]) or Path(path).suffix.lower() not in EXTENSIONS):
        return None
    with ExitStack() as stack:
        directory = None
        for i, name in enumerate([root, *parts[:-1]]):
            directory = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                dir_fd=directory)
            stack.callback(os.close, directory)
            if not _allowed(directory, parts[i:]):
                return None
        return _read(parts[-1], directory=directory)


def _rows(idx, root, query):
    hits = idx.search(query, limit=7)
    with _catalog(idx) as db:
        if db.execute("SELECT root FROM source").fetchall() != [(str(root),)]:
            raise ValueError("--root must match the indexed folder")
        if not hits:
            return []
        # Same relative score cutoff as adaptive7 in the benchmark.
        floor = .6 * hits[0].score + (.2 * hits[6].score if len(hits) == 7 else 0.)
        return [db.execute("SELECT path,line,end_line,digest FROM passages WHERE id=?",
                           (hit.document_id,)).fetchone() for hit in hits if hit.score >= floor]


def _serialize(sources, skipped):
    return json.dumps({"sources": sources, "skipped": skipped},
                      separators=(",", ":"), ensure_ascii=False)


def _fit(path, start, lines, query, fits, *, allow_partial):
    """Prefer complete passages. Narrow to the best matching line if needed."""
    def part(first, last):
        return dict(path=path, line=start+first, end_line=start+last,
                    text="\n".join(lines[first:last+1]))

    whole = part(0, len(lines)-1)
    # Avoid feeding arbitrarily long tokens to a subword tokenizer.
    if len(whole["text"]) <= 32768 and fits(whole):
        return whole
    terms = set(words(query))
    folded = [line.casefold() for line in lines]
    pivot = max((i for i, s in enumerate(folded) if s.strip()),
                key=lambda i: sum(t in folded[i] for t in terms))
    line = lines[pivot]
    best = part(pivot, pivot)
    if len(line) <= 32768 and fits(best):
        for width in range(1, len(lines)):
            trial = part(max(0, pivot-width), min(len(lines)-1, pivot+width))
            if len(trial["text"]) > 32768 or not fits(trial):
                break
            best = trial
        return best
    # A fragment can lose a negation or a condition. Only use one when even
    # the first source has no matching line that fits the entire budget.
    if not allow_partial:
        return None
    anchor = min((folded[pivot].find(t) for t in terms if t in folded[pivot]), default=0)
    width = min(32768, len(line))
    while width:
        left = min(max(0, anchor - width//4), len(line)-width)
        trial = dict(best, text=line[left:left+width], partial=True)
        if trial["text"].strip() and fits(trial):
            return trial
        width //= 2
    return None


def check_root(idx, root):
    if root is None:
        raise ValueError("supply --root with the indexed source folder")
    root = Path(root).resolve(strict=True)
    with _catalog(idx) as db:
        if not root.is_dir() or db.execute("SELECT root FROM source").fetchall() != [(str(root),)]:
            raise ValueError("--root must match the indexed folder")
    return root


def context(idx, root, query, budget):
    """Read only passages which still match their indexed SHA-256 digest."""
    if not isinstance(query, str) or not query.strip() or len(query) > 256 or "\0" in query:
        raise ValueError("supply a query of 1 to 256 characters")
    query.encode()
    pending = []
    seen = set()
    skipped = 0
    for row in _rows(idx, root, query):
        if row is None:
            raise ValueError("the file catalog is incomplete")
        path, first, last, digest = row
        if not 1 <= first <= last < first + CHUNK_LINES:
            raise ValueError("invalid catalog line range")
        if digest in seen:
            continue
        try:
            text = _source(root, path)
        except (OSError, ValueError):
            text = None
        lines = text.splitlines()[first-1:last] if text is not None else []
        if (len(lines) != last-first+1 or not any(s.strip() for s in lines)
                or sha256("\n".join(lines).encode()).digest() != digest):
            skipped += 1
            continue
        seen.add(digest)
        pending.append((path, first, lines))
    sources = []

    def fits(candidate):
        return budget.count(_serialize([*sources, candidate], skipped)) <= budget.limit

    for path, first, lines in pending:
        result = _fit(path, first, lines, query, fits, allow_partial=not sources)
        if result:
            sources.append(result)
    return _serialize(sources, skipped)
