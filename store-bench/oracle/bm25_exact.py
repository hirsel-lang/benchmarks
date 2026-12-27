"""Unquantized BM25 with whitespace tokens and ascending numeric document-key ties."""

from array import array
from collections import Counter
from heapq import nsmallest
import json
import math
import re

K = 10
K1 = 1.2
B = 0.75
PLAIN = re.compile(r"[a-z0-9]+\Z")


def tokenize(text):
    return text.split()


def encode_terms(text):
    # Lowercase ASCII alphanumerics pass through, with zz reserved as the escape prefix.
    return " ".join(
        token if PLAIN.fullmatch(token) and not token.startswith("zz")
        else "zz" + token.encode("utf-8").hex()
        for token in tokenize(text)
    )


class ExactBM25:
    """Retain lengths for all documents and postings only for the supplied query terms."""

    def __init__(self, queries):
        self.postings = {t: array("I") for query in queries for t in tokenize(query)}
        self.lengths = array("I", [0])
        self.total = 0

    def append(self, text):
        counts = Counter(tokenize(text))
        length = sum(counts.values())
        key = len(self.lengths)
        self.lengths.append(length)
        self.total += length
        for term, freq in counts.items():
            posting = self.postings.get(term)
            if posting is not None:
                posting.append(key)
                posting.append(freq)

    def rank(self, text):
        n = len(self.lengths) - 1
        if not self.total:
            return []
        mean = self.total / n
        scores = {}
        for term in dict.fromkeys(tokenize(text)):
            posting = self.postings[term]
            df = len(posting) // 2
            if df == 0:
                continue
            idf = math.log1p((n - df + 0.5) / (df + 0.5))
            for key, tf in zip(posting[::2], posting[1::2]):
                norm = 1 - B + B * (self.lengths[key] / mean)
                contribution = idf * (tf / (tf / (K1 + 1) + (K1 / (K1 + 1)) * norm))
                scores[key] = scores.get(key, 0.0) + contribution
        return nsmallest(K, scores, key=lambda key: (-scores[key], key))


def read_rankings(path, queries, docs):
    with path.open() as stream:
        rows = [json.loads(line) for line in stream]
    if len(rows) != queries or not any(rows):
        raise ValueError(f"{path.name}: empty or incomplete rankings ({len(rows)} rows for {queries} queries)")
    for rank in rows:
        if (not isinstance(rank, list) or len(rank) > K
                or any(type(key) is not int or not 1 <= key <= docs for key in rank)
                or len(set(rank)) != len(rank)):
            raise ValueError(f"{path.name}: invalid top-{K} row {rank!r}")
    return rows


def agreement(expected, actual):
    pairs = list(zip(expected, actual, strict=True))
    if not pairs or not any(expected):
        raise ValueError("exact oracle produced no hits")
    bad = [i for i, (want, got) in enumerate(pairs) if want != got]
    result = {
        "queries": len(pairs),
        "exact": len(pairs) - len(bad),
        "overlap": sum(
            len(set(want) & set(got)) / max(len(want), len(got), 1)
            if want or got else 1 for want, got in pairs
        ) / len(pairs),
    }
    if bad:
        i = bad[0]
        result["first_mismatch"] = {"query_offset": i, "expected": expected[i], "actual": actual[i]}
    return result


def relevance(rankings, qrels):
    def dcg(grades):
        return sum((2**grade - 1) / math.log2(i + 2) for i, grade in enumerate(grades))

    ndcg = []
    reciprocal = []
    for rank, truth in zip(rankings, qrels, strict=True):
        grades = [truth.get(key, 0) for key in rank]
        ideal = dcg(sorted(truth.values(), reverse=True)[:K])
        ndcg.append(dcg(grades) / ideal if ideal else 0.0)
        reciprocal.append(next((1 / i for i, grade in enumerate(grades, 1) if grade > 0), 0.0))
    return {"queries": len(qrels), "ndcg": sum(ndcg) / len(ndcg), "mrr": sum(reciprocal) / len(reciprocal)}
