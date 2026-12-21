"""Return bounded, source-checked JSON for local tools. No user-supplied paths."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path

from ._catalog_search import headings, literal_ids, path_ids, title_ids
from ._analysis import FileQuery, words
from ._documents import FORMATS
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

    def clipped(best, text):
        fragment = dict(best, text=text, partial=True)
        if Path(path).suffix.lower() in FORMATS:
            # Preserve the original locator even if it was cut off.
            original = lines[best["line"] - start]
            label, sep, _ = original.partition("] ")
            if sep and label.startswith("["):
                fragment["location"] = label[1:]
        return fragment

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
        fragment = clipped(best, body[left:right])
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
    # Label fragments explicitly. A clipped sentence can lose a condition.
    if not allow_partial:
        return None
    anchor = min((folded[pivot].find(t) for t in terms if t in folded[pivot]), default=0)
    width = min(32768, len(line))
    while width:
        left = min(max(0, anchor - width//4), len(line)-width)
        trial = clipped(best, line[left:left+width])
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
    with _catalog(idx, refresh=True) as db:
        _require_root(db, root)

        def row(doc):
            found = db.execute("SELECT path,line,end_line,digest FROM passages WHERE id=?",
                               (doc,)).fetchone()
            if found is None:
                raise ValueError("the file catalog is incomplete")
            return found

        emitted = set()
        allowed = None
        if spec.phrases:
            allowed = literal_ids(db, spec.phrases)
            if allowed is not None and not allowed:
                return
        else:
            for doc in path_ids(idx, db, spec.text) + title_ids(db, spec.text):
                if doc not in emitted:
                    emitted.add(doc)
                    yield 0., row(doc)
        for batch in idx._rank_batches(spec.text, exhaustive=exhaustive):
            for doc_id, score in batch:
                if doc_id in emitted or (allowed is not None and doc_id not in allowed):
                    continue
                if spec.phrases:
                    emitted.add(doc_id)
                yield score, row(doc_id)
            if allowed is not None and len(emitted) == len(allowed):
                return
        if spec.phrases:
            # Literal substrings can match without any word-level hits.
            if allowed is not None:
                for doc in sorted(allowed - emitted):
                    yield 0., row(doc)
            else:
                for doc, *fields in db.execute(
                        "SELECT id,path,line,end_line,digest FROM passages ORDER BY id"):
                    if doc not in emitted:
                        yield 0., fields


def _headings(lines, before):
    stack = {}
    for depth, number, title in headings(lines[:before]):
        stack = {k: v for k, v in stack.items() if k < depth}
        stack[depth] = dict(line=number, text=title[:160])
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
    if distinct and matches and matches[0][0] and not (spec.filtered or skipped or duplicates):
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
        if not changed:
            break
        # A late write invalidated a source. Backfill once, without
        # looping indefinitely on files which are still changing.
    return packet


def _pack(root, spec, matches, skipped, budget):
    sources = []
    stamps = []

    # Reserve space for up to three independent sources. Account for JSON
    # syntax, the path and escaping rather than budgeting only raw text.
    envelope = budget.count(_serialize([], skipped))
    share = (budget.limit - envelope) // max(1, min(3, len(matches)))

    def fits(candidate):
        if capped and budget.count(_serialize([candidate], skipped)) > share + envelope:
            return False
        return budget.count(_serialize([*sources, candidate], skipped)) <= budget.limit

    def collect():
        for _, name, first, lines, stamp in matches:
            result = _fit(name, first, lines, spec, fits, allow_partial=capped or not sources)
            if result:
                sources.append(result)
                stamps.append(stamp)

    capped = len(matches) > 1
    collect()
    if capped and len(sources) < 2:
        # A single usable source (e.g. a long required phrase) gets the
        # whole budget if no second citation could fit its share.
        sources.clear()
        stamps.clear()
        capped = False
        collect()

    valid = []
    live = {}
    for item, stamp in zip(sources, stamps):
        name = item["path"]
        if (name, stamp) not in live:
            live[name, stamp] = _still_current(root, name, stamp)
        if live[name, stamp] is None:
            skipped += 1
        else:
            valid.append((item, live[name, stamp]))

    changed = len(valid) != len(sources)
    sources = [item for item, _ in valid]
    while sources and budget.count(_serialize(sources, skipped)) > budget.limit:
        sources.pop()
    # Only budget against survivors. Preserve the literal heading line as
    # evidence as well as the short ancestry label when space permits.
    for item, text in valid[:len(sources)]:
        name = item["path"]
        if not name.lower().endswith((".md", ".markdown")):
            continue
        lines = text.splitlines()
        chain = _headings(lines, item["line"]-1)
        if not chain:
            continue
        item["headings"] = chain
        if budget.count(_serialize(sources, skipped)) > budget.limit:
            del item["headings"]
        for heading in reversed(chain):
            line = heading["line"]
            if len(sources) == 7 or any(
                    s["path"] == name and s["line"] <= line <= s["end_line"] for s in sources):
                continue
            raw = lines[line-1]
            if len(raw) > 512 or not spec.accepts_text(raw):
                continue
            extra = dict(path=name, line=line, end_line=line, text=raw)
            if budget.count(_serialize([*sources, extra], skipped)) <= budget.limit:
                sources.append(extra)
    return _serialize(sources, skipped), changed
