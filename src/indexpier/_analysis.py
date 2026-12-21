"""Tokenize source text and queries into the same normalized runs."""

from functools import lru_cache
import re
import unicodedata

import snowballstemmer

WORD = re.compile(r"[^\W_]+")
# Common Han, Hangul syllables, hiragana and katakana, including supplementary Han.
CJK = re.compile(r"[ぁ-ゖァ-ヺー々가-힣㐀-䶿一-鿿豈-﫿\U00020000-\U0002ee5f\U00030000-\U000323af]+")

def words(text: str) -> list[str]:
    return WORD.findall(unicodedata.normalize("NFC", text.casefold()))


class Analyzer:
    def __init__(self, name: str):
        if name not in ("multilingual", "cjk"):
            raise ValueError("expected multilingual or cjk")
        self.name = name
        if name == "multilingual":
            stemmer = snowballstemmer.stemmer("english")

            @lru_cache(maxsize=65536)
            def stem(word: str) -> str:
                if word.isascii() and word.isalpha():
                    return stemmer.stemWord(word)
                return word

            self._stem = stem
        else:
            self._stem = str

    def runs(self, text: str) -> list[str]:
        """Prefix words with w and keep CJK runs intact for native expansion."""
        if not isinstance(text, str):
            raise TypeError("expected text")
        stem = self._stem
        if text.isascii():
            return ["w"+stem(word) for word in words(text)]
        result = []
        for word in words(text):
            if word.isascii():
                result.append("w"+stem(word))
            elif CJK.fullmatch(word):
                result.append(word)
            else:
                start = 0
                for match in CJK.finditer(word):
                    if start < match.start():
                        result.append("w"+stem(word[start:match.start()]))
                    result.append(match.group())
                    start = match.end()
                if start < len(word):
                    result.append("w"+stem(word[start:]))
        return result


class FileQuery:
    """Positive terms rank by relevance. All explicit constraints must hold."""

    def __init__(self, query, *, path=None, ext=None, exclude=None):
        if not isinstance(query, str) or not query.strip() or len(query) > 256 or "\0" in query:
            raise ValueError("supply a query of 1 to 256 characters")
        query.encode()
        self.paths = []
        self.extensions = []
        self.phrases = []
        self.excluded = set()
        positive = []
        for name, option in (("path", path), ("ext", ext), ("exclude", exclude)):
            if option is not None:
                if (not isinstance(option, str) or not option.strip()
                        or len(option) > 256 or "\0" in option):
                    raise ValueError(f"invalid {name} filter")
                option.encode()
        # Parse only complete quoted phrases. Never evaluate user regexes or
        # turn a path pattern into a filesystem path.
        for token in re.findall(r'"[^"]*"|[^"\s]+|"', query):
            if token.startswith('"'):
                phrase = token[1:-1]
                if not phrase.strip():
                    raise ValueError("expected a nonempty, closed phrase")
                self.phrases.append(phrase)
                positive.append(phrase)
            elif token.startswith("path:"):
                self.paths.append(token[5:])
            elif token.startswith("ext:"):
                self.extensions.append(token[4:])
            elif token.startswith("-") and len(token) > 1:
                self._exclude(token[1:])
            else:
                positive.append(token)
        if path:
            self.paths.append(path)
        if ext:
            self.extensions.append(ext)
        if exclude:
            self._exclude(exclude)
        self.paths = [p.removeprefix("./") for p in self.paths]
        self.extensions = [item.lstrip(".").casefold() for item in self.extensions]
        if any(not p or p.startswith("/") or ".." in p.split("/") for p in self.paths):
            raise ValueError("expected a relative path or glob")
        if any(not e or "/" in e for e in self.extensions):
            raise ValueError("expected a file extension")
        self.text = " ".join(positive)
        if not self.text:
            raise ValueError("include a positive term or quoted phrase")

    def _exclude(self, text):
        terms = words(text)
        if not terms:
            raise ValueError("expected at least one word to exclude")
        self.excluded.update(terms)

    @property
    def filtered(self):
        return bool(self.paths or self.extensions or self.phrases or self.excluded)

    def accepts_path(self, name):
        from fnmatch import fnmatchcase

        return (all(name.casefold().endswith("." + e) for e in self.extensions)
                and all(name.startswith(p.rstrip("/") + "/") or fnmatchcase(name, p)
                        for p in self.paths))

    def accepts_text(self, text):
        return (all(phrase in text for phrase in self.phrases)
                and (not self.excluded or self.excluded.isdisjoint(words(text))))
