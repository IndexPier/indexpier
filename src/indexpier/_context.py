"""Return bounded, source-checked JSON for local tools. No user-supplied paths."""

from contextlib import closing
from hashlib import sha256
import json
import re
from pathlib import Path

from ._analysis import FileQuery, words
from ._files import CHUNK_LINES, _catalog, _source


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


def _serialize(sources, skipped):
    return json.dumps({"sources": sources, "skipped": skipped},
                      separators=(",", ":"), ensure_ascii=False)


def _fit(path, start, lines, spec, fits, *, allow_partial):
    """Prefer complete passages. Narrow to the best matching line if needed."""
    def part(first, last):
        return dict(path=path, line=start+first, end_line=start+last,
                    text="\n".join(lines[first:last+1]))

    whole = part(0, len(lines)-1)
    # Avoid feeding arbitrarily long tokens to a subword tokenizer.
    if len(whole["text"]) <= 32768 and fits(whole):
        return whole
    terms = set(words(spec.text))
    folded = [line.casefold() for line in lines]
    pivot = max((i for i, s in enumerate(folded) if s.strip()),
                key=lambda i: sum(t in folded[i] for t in terms))
    if spec.phrases:
        # Never crop the required literal out of a citation.
        body = whole["text"]
        positions = [body.index(q) for q in spec.phrases]
        left = min(positions)
        right = max(i + len(q) for i, q in zip(positions, spec.phrases))
        pivot = body.count("\n", 0, left)
        last = body.count("\n", 0, right)
        best = part(pivot, last)
        if len(best["text"]) <= 32768 and fits(best):
            return best
        fragment = dict(best, text=body[left:right], partial=True)
        if allow_partial and len(fragment["text"]) <= 32768 and fits(fragment):
            return fragment
        return None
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


def _resolve(root):
    if root is None:
        raise ValueError("supply --root with the indexed source folder")
    return Path(root).resolve(strict=True)


def check_root(idx, root):
    root = _resolve(root)
    with _catalog(idx, refresh=True) as db:
        _require_root(db, root)
    return root


def _require_root(db, root):
    if not root.is_dir() or db.execute("SELECT root FROM source").fetchall() != [(str(root),)]:
        raise ValueError("--root must match the indexed folder")


def _candidates(idx, root, spec, exhaustive):
    """Keep the native tie order. Read each window at one catalog revision."""
    ranked = set()
    with _catalog(idx, refresh=True) as db:
        _require_root(db, root)
        for batch in idx._rank_batches(spec.text, exhaustive=exhaustive):
            for doc_id, score in batch:
                row = db.execute("SELECT path,line,end_line,digest FROM passages WHERE id=?",
                                 (doc_id,)).fetchone()
                if row is None:
                    raise ValueError("the file catalog is incomplete")
                if spec.phrases:
                    ranked.add(doc_id)
                yield score, row
        # Quoted literals such as "++" or infixes may have no indexed term.
        # Scan the remaining passages only if ranked matches did not suffice.
        if spec.phrases:
            for doc_id, *row in db.execute(
                    "SELECT id,path,line,end_line,digest FROM passages ORDER BY id"):
                if doc_id not in ranked:
                    yield 0., row


def _headings(lines, before):
    """ATX heading ancestry outside the cited range, from the same live file."""
    stack = {}
    fence = None
    for number, line in enumerate(lines[:before], 1):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            if fence is None:
                fence = marker[1]
            elif marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = None
        if fence:
            continue
        match = re.match(r"^ {0,3}(#{1,6})[ \t]+(.+)", line)
        if match:
            depth = len(match[1])
            stack = {k: v for k, v in stack.items() if k < depth}
            stack[depth] = dict(line=number, text=match[2][:160])
    return list(stack.values())


def _live(root, path):
    try:
        return _source(root, path)
    except (OSError, ValueError):
        return None


def _verified(idx, root, spec, limit, *, distinct):
    """Apply constraints before counting toward the requested result limit."""
    seen = set()
    matches = []
    skipped = duplicates = 0
    with closing(_candidates(idx, root, spec, spec.filtered or not distinct)) as rows:
        for item in _matches(root, spec, rows):
            if item is None:
                skipped += 1
                continue
            score, path, first, lines, digest, stamp = item
            if distinct and digest in seen:
                duplicates += 1
                continue
            seen.add(digest)
            matches.append((score, path, first, lines, stamp))
            if len(matches) == limit:
                break
    if distinct and matches and not (spec.filtered or skipped or duplicates):
        floor = .6 * matches[0][0] + (.2 * matches[6][0] if len(matches) == 7 else 0.)
        matches = [row for row in matches if row[0] >= floor]
    return matches, skipped


def _matches(root, spec, rows):
    """Yield None for stale candidates and skip intentional exclusions."""
    previous = None
    for score, (path, first, last, digest) in rows:
        if not spec.accepts_path(path):
            continue
        if not 1 <= first <= last < first + CHUNK_LINES:
            raise ValueError("invalid catalog line range")
        if previous != path:
            text = _live(root, path)
            full = text.splitlines() if text is not None else []
            stamp = sha256(text.encode()).digest() if text is not None else None
            previous = path
        lines = full[first-1:last]
        body = "\n".join(lines)
        if (last != min(len(full), first + CHUNK_LINES - 1)
                or not body.strip() or sha256(body.encode()).digest() != digest):
            yield None
        elif spec.accepts_text(body):
            yield score, path, first, lines, digest, stamp


def _still_current(root, path, stamp):
    text = _live(root, path)
    if text is not None and sha256(text.encode()).digest() == stamp:
        return text
    return None


def verified_lookup(idx, root, spec, limit):
    root = _resolve(root)
    matches, _ = _verified(idx, root, spec, limit, distinct=False)
    current = {}
    hits = []
    for score, path, start, lines, stamp in matches:
        if (path, stamp) not in current:
            current[path, stamp] = _still_current(root, path, stamp) is not None
        if current[path, stamp]:
            hits.append(dict(path=path, line=start, end_line=start+len(lines)-1, score=score,
                             preview=next(line.strip()[:140] for line in lines if line.strip())))
    return dict(root=str(root), hits=hits)


def context(idx, root, query, budget, *, path=None, ext=None, exclude=None):
    """Return at most seven distinct, live-verified sources within budget."""
    spec = FileQuery(query, path=path, ext=ext, exclude=exclude)
    root = _resolve(root)
    for _ in range(2):
        matches, skipped = _verified(idx, root, spec, 7, distinct=True)
        packet, changed = _pack(root, spec, matches, skipped, budget)
        if not changed or len(matches) < 7:
            break
        # A late write invalidated a full window. Backfill once, without
        # looping indefinitely on files which are still changing.
    return packet


def _pack(root, spec, matches, skipped, budget):
    sources = []
    stamps = []

    def fits(candidate):
        return budget.count(_serialize([*sources, candidate], skipped)) <= budget.limit

    for _, name, first, lines, stamp in matches:
        result = _fit(name, first, lines, spec, fits, allow_partial=not sources)
        if result:
            sources.append(result)
            stamps.append(stamp)

    # Re-read after packing, so a change during tokenization cannot leak
    # stale text. Add headings only with remaining space, never at the cost
    # of a ranked passage. The skipped count also contributes to the cap.
    valid = []
    changed = False
    for item, stamp in zip(sources, stamps):
        name = item["path"]
        text = _still_current(root, name, stamp)
        if text is None:
            changed = True
            skipped += 1
            continue
        valid.append(item)
        if name.lower().endswith((".md", ".markdown")):
            headings = _headings(text.splitlines(), item["line"]-1)
            if headings:
                item["headings"] = headings
                if budget.count(_serialize(sources, skipped)) > budget.limit:
                    del item["headings"]
    while valid and budget.count(_serialize(valid, skipped)) > budget.limit:
        valid.pop()
    return _serialize(valid, skipped), changed
