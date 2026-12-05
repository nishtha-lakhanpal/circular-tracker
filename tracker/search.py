"""Week 1 keyword search (BM25) over paragraphs in force on a date. Week 2 adds embeddings."""

import math
import re
from collections import Counter

STOP = set("a an the of to in for on and or is are be by with as at from that this which what any shall may".split())


def tokens(text):
    return [t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in STOP]


def bm25(query, docs, k1=1.5, b=0.75):
    """docs: list of strings -> list of scores"""
    toks = [tokens(d) for d in docs]
    n = len(docs) or 1
    avg = sum(map(len, toks)) / n or 1
    df = Counter(t for ts in toks for t in set(ts))
    q = tokens(query)
    scores = []
    for ts in toks:
        tf = Counter(ts)
        s = 0.0
        for t in q:
            if t in tf:
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * len(ts) / avg))
        scores.append(s)
    return scores


def search_as_of(store, query, as_of, direction_id=None, k=5):
    rows = store.paragraphs_as_of(as_of, direction_id)
    if not rows:
        return []
    scores = bm25(query, [r["text"] for r in rows])
    ranked = sorted(zip(scores, range(len(rows))), reverse=True)
    return [dict(rows[i], score=round(s, 3)) for s, i in ranked[:k] if s > 0]
