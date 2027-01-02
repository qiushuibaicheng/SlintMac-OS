"""Bounded, read-only Pinyin2Hanzi index reader for the LinkPad input worker."""
from functools import lru_cache, partial
import json
import math
from pathlib import Path
import re
import sqlite3

INDEX_PATH = Path(__file__).resolve().with_name("pinyin-index.sqlite3")
LIMIT = 24
_ALIASES = {c + "ue": c + "ve" for c in "lnjqxy"}


def _read(db, key):
    row = db.execute("SELECT candidates FROM entries WHERE kind=? AND py=?",
                     (int("," in key), key)).fetchone()
    if not row:
        return ()
    length = key.count(",") + 1
    words = []
    try:
        for word, weight in json.loads(row[0])[:LIMIT]:
            if (isinstance(word, str) and len(word) == length
                    and word.isalpha() and math.isfinite(weight) and weight > 0):
                words.append((word, math.log(weight)))
    except (ValueError, TypeError, KeyError, OverflowError):
        return ()
    if not words:
        return ()
    # Scores are conditional on the key. Prefer whole words over separately
    # guessed characters, preserving the dictionary order within each key.
    best = words[0][1]
    return tuple((word, score - best - 3.0) for word, score in words)


class Pinyin:
    """Create and use on one worker thread. No raw input is stored on disk."""

    def __init__(self, path=INDEX_PATH):
        self._db = None
        try:
            uri = Path(path).resolve().as_uri() + "?mode=ro&immutable=1"
            self._db = sqlite3.connect(uri, uri=True, timeout=0)
            self._db.execute("PRAGMA trusted_schema=OFF")
            self._db.execute("PRAGMA cache_size=-512")
            # Only load the syllable names. Initials such as 'sh' are also
            # indexed, but should never turn an unfinished suffix into text.
            self._keys = {key for key, in self._db.execute(
                "SELECT py FROM entries WHERE kind=0 LIMIT 768")
                if re.fullmatch("[a-z]{1,6}", key) and re.search("[aeiouv]", key)}
            if not self._keys:
                self.close()
                return
            self._read = lru_cache(maxsize=192)(partial(_read, self._db))
        except (sqlite3.Error, OSError, ValueError, TypeError):
            self.close()

    @property
    def available(self):
        return self._db is not None

    def close(self):
        if self._db is not None:
            if hasattr(self, "_read"):
                self._read.cache_clear()
            self._db.close()
            self._db = None

    def _split(self, raw):
        # Work backwards so an apparently valid prefix cannot eat the start
        # of the next syllable. Keep alternative readings such as fang'an/fan'gan.
        paths = [[] for _ in range(len(raw) + 1)]
        paths[-1] = [()]
        for i in range(len(raw) - 1, -1, -1):
            if raw[i] == "'":
                paths[i] = paths[i + 1]
                continue
            for j in range(min(len(raw), i + 6), i, -1):
                key = raw[i:j]
                if key not in self._keys:
                    key = _ALIASES.get(key)
                if key in self._keys:
                    paths[i].extend((key,) + tail for tail in paths[j])
            paths[i] = sorted(paths[i], key=len)[:3]
        return paths[0]

    def _compose(self, keys):
        # Keep a bounded set of phrases at each complete syllable boundary.
        paths = [{"": 0.0}]
        for end in range(1, len(keys) + 1):
            scores = {}
            # With equal scores prefer an established prefix. Otherwise a
            # rare longer tail (你 + 好时节) can displace 你好 + 世界.
            for start in range(end - 1, max(0, end - 6) - 1, -1):
                choices = self._read(",".join(keys[start:end]))
                for prefix, base in paths[start].items():
                    for word, score in choices:
                        text = prefix + word
                        value = base + score
                        if text in scores:
                            if scores[text] >= value:
                                continue
                            # An earlier, worse segmentation must not reserve
                            # a higher place in the stable sort for tied words.
                            del scores[text]
                        scores[text] = value
            limit = LIMIT if end == len(keys) else 8
            paths.append(dict(sorted(scores.items(), key=lambda pair: -pair[1])[:limit]))
        return paths[-1]

    def lookup(self, raw):
        if not self.available or not isinstance(raw, str) or not 1 <= len(raw) <= 32:
            return []
        raw = raw.lower().replace("ü", "v").replace(" ", "'")
        if not re.fullmatch("[a-z]+(?:'[a-z]+)*", raw):
            return []
        results = {}
        try:
            for rank, keys in enumerate(self._split(raw)):
                for text, score in self._compose(keys).items():
                    results[text] = max(results.get(text, -math.inf), score - 1.5 * rank)
        except sqlite3.Error:
            self.close()
            return []
        return sorted(results, key=results.get, reverse=True)[:LIMIT]
