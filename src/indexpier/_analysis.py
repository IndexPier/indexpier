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
